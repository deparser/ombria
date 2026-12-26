"""
Copies of the files the model changed, kept in memory, so that the user can undo a change with one click.

Nothing is written to disk: the copies hold real values, so they live only as long as the window.
"""

import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

from ombria.core.config import move_to_trash

# the oldest changes are forgotten after this many, so memory stays small
MAX_CHANGES = 50

# a file bigger than this is not copied by ``save``: the tools only edit text files up to this size anyway
MAX_COPY_BYTES = 2_000_000


@dataclass
class Change:
    """
    One change made by the model, to one file or to several at once.

    :ivar id: the number of the change
    :ivar before: the bytes of each file before the change, by path relative to the working folder; None when the
        file did not exist
    :ivar after: the bytes of each file after the change, set once the tool has finished
    :ivar undone: whether it was undone
    :ivar moves: the files and folders that changed place, as ``(where it was, where it is)``; where it was is None
        for a copy, which did not exist
    """

    id: int
    before: dict[str, bytes | None]
    after: dict[str, bytes | None] = field(default_factory=dict)
    undone: bool = False
    moves: list[tuple[Path | None, Path]] = field(default_factory=list)


class Checkpoints:
    """
    Remember what each file looked like before the model changed it.

    :ivar root: the resolved working folder
    """

    def __init__(self, root: Path) -> None:
        """
        Create an empty list.

        :param root: the resolved working folder
        :return: nothing
        """
        # a lock, because the agent thread saves while the window thread undoes
        self.root = root
        self._changes: dict[int, Change] = {}
        self._next = 1
        self._lock = threading.Lock()

    def save(self, file: Path) -> int | None:
        """
        Copy a file before the model changes it.

        :param file: the resolved file, which may not exist yet
        :return: the number of the change, or None when the file is too big to be copied
        """
        # a missing file is remembered as missing, so undoing deletes what the model created
        before = None
        if file.exists():
            if file.stat().st_size > MAX_COPY_BYTES:
                return None
            before = file.read_bytes()
        return self.record({file: before})

    def record(self, before: dict[Path, bytes | None]) -> int:
        """
        Remember copies taken before a change, for example of the data files a command may rewrite.

        :param before: the bytes of each resolved file before the change, None when it did not exist
        :return: the number of the change
        """
        # one change may cover several files, undone together
        with self._lock:
            change = Change(self._next, {file.relative_to(self.root).as_posix(): data for file, data in before.items()})
            self._changes[change.id] = change
            self._next += 1
            for old in sorted(self._changes)[:-MAX_CHANGES]:
                del self._changes[old]
        return change.id

    def record_moves(self, moves: list[tuple[Path | None, Path]]) -> int:
        """
        Remember files and folders that were moved, copied or put in the Trash. Nothing of them is kept in memory.

        :param moves: ``(where it was, where it is)`` for each one, absolute paths; None first for a copy
        :return: the number of the change
        """
        # an empty change of bytes, with the places to go back to
        change_id = self.record({})
        self._changes[change_id].moves = list(moves)
        return change_id

    def seal(self, change_id: int) -> None:
        """
        Record what the files look like after the change, so an undo can tell if they changed again.

        :param change_id: the change
        :return: nothing
        """
        # a file that does not exist has no content after
        change = self._changes.get(change_id)
        if change is not None:
            change.after = {path: self._current(path) for path in change.before}

    def discard(self, change_id: int) -> None:
        """
        Forget a change that did not happen, for example when the tool failed after the copy.

        :param change_id: the change
        :return: nothing
        """
        # nothing to undo
        with self._lock:
            self._changes.pop(change_id, None)

    def undo(self, change_id: int) -> str:
        """
        Put the files back as they were before the change.

        :param change_id: the change
        :return: the paths of the files, separated by commas
        :raises ValueError: if the change is unknown, was undone, or a file changed again since
        """
        # only untouched results can be undone: the user's own later edits are never thrown away
        with self._lock:
            change = self._changes.get(change_id)
            if change is None:
                raise ValueError("this change can no longer be undone")
            if change.undone:
                raise ValueError("this change was already undone")
            for path in change.before:
                if self._current(path) != change.after.get(path):
                    raise ValueError(f"{path} changed after this edit: undo the later change first")

            # nothing is replaced: every place to go back to must be free, and what moved must still be there
            for origin, current in change.moves:
                if not current.exists():
                    raise ValueError(f"{self._label(current)} is not there any more: undo the later change first")
                if origin is not None and origin.exists():
                    raise ValueError(f"already exists: {self._label(origin)}")

            # move back, last first; a copy goes to the Trash, so later work in it is not lost
            for origin, current in reversed(change.moves):
                if origin is None:
                    move_to_trash(current)
                else:
                    origin.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(current, origin)

            # restore the old bytes, or remove the files the model created
            for path, data in change.before.items():
                file = self.root / path
                if data is None:
                    file.unlink(missing_ok=True)
                else:
                    file.write_bytes(data)
            change.undone = True
        return ", ".join([*change.before, *(self._label(origin or current) for origin, current in change.moves)])

    def _label(self, file: Path) -> str:
        """
        Name a path for the user.

        :param file: an absolute path
        :return: relative to the working folder when it is inside it, else the whole path
        """
        # the Trash is outside the folder
        return file.relative_to(self.root).as_posix() if file.is_relative_to(self.root) else str(file)

    def _current(self, path: str) -> bytes | None:
        """
        Read a file as it is now.

        :param path: the file, relative to the working folder
        :return: its bytes, or None when it does not exist
        """
        # a missing file counts as no content
        file = self.root / path
        return file.read_bytes() if file.exists() else None
