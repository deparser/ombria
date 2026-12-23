"""Store the mapping between placeholders and original values for one chat session."""

import json
import re
import time
from pathlib import Path

from ombria.config.files import write_private_file

DEFAULT_BASE_DIR = Path.home() / ".ombria" / "temp"
SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class SessionStore:
    """
    Keep the placeholder mapping of one chat session, optionally persisted on disk.

    The file contains original sensitive values: it must stay outside the working folder, readable only by the
    owner, and must never be logged.

    :ivar session_id: identifier of the session
    :ivar placeholders: dictionary from placeholder to original value
    :ivar keys: dictionary from normalized value key to placeholder
    :ivar aliases: dictionary from every written form of a value, as seen in the text, to its placeholder
    """

    def __init__(self, session_id: str, base_dir: Path | None = None) -> None:
        """
        Create a store, loading the saved mapping if the session file already exists.

        :param session_id: identifier of the session, letters, digits, dash and underscore only
        :param base_dir: folder where the session file is saved, or None to keep the mapping in memory only
        :return: nothing
        :raises ValueError: if the session id contains unsafe characters
        """
        # reject ids that could escape the base folder
        if not SESSION_ID_PATTERN.match(session_id):
            raise ValueError(f"Invalid session id: {session_id!r}")

        # start empty and remember where the file lives
        self.session_id = session_id
        self.base_dir = base_dir
        self.placeholders: dict[str, str] = {}
        self.keys: dict[str, str] = {}
        self.aliases: dict[str, str] = {}

        # load the previous mapping when the session file exists
        if self.path is not None and self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.placeholders = data["placeholders"]
            self.keys = data["keys"]
            self.aliases = data["aliases"]

    @property
    def path(self) -> Path | None:
        """
        Return the path of the session file.

        :return: the file path, or None when the store is in memory only
        """
        # an in-memory store has no file
        if self.base_dir is None:
            return None

        # build the file path from the session id
        return self.base_dir / f"{self.session_id}.json"

    def next_placeholder(self, label: str) -> str:
        """
        Build the next free placeholder for a label, for example ``<PERSON_2>``.

        :param label: the entity label, for example ``PERSON``
        :return: a placeholder that is not used yet
        """
        # count the placeholders already created for this label
        prefix = f"<{label}_"
        used = sum(1 for placeholder in self.placeholders if placeholder.startswith(prefix))

        # return the next number
        return f"{prefix}{used + 1}>"

    def add(self, key: str, placeholder: str, original: str) -> None:
        """
        Register a new value and its placeholder.

        :param key: normalized key that identifies the value
        :param placeholder: the placeholder that replaces the value
        :param original: the original value, as first seen
        :return: nothing
        """
        # keep both directions of the mapping
        self.keys[key] = placeholder
        self.placeholders[placeholder] = original

    def add_alias(self, form: str, placeholder: str) -> None:
        """
        Remember a written form of a value, so it can be masked again wherever it appears.

        :param form: the value exactly as it was written in the text
        :param placeholder: the placeholder that replaces it
        :return: nothing
        """
        # keep the form, the first placeholder wins
        self.aliases.setdefault(form, placeholder)

    def save(self) -> None:
        """
        Write the mapping to disk, readable only by the owner. Do nothing for an in-memory store.

        :return: nothing
        """
        # skip persistence for an in-memory store
        if self.path is None:
            return

        # a whole private file in a private folder, never written through a link
        data = {"placeholders": self.placeholders, "keys": self.keys, "aliases": self.aliases}
        write_private_file(self.path, json.dumps(data, ensure_ascii=False))

    def delete(self) -> None:
        """
        Forget the mapping and remove the session file.

        :return: nothing
        """
        # clear the memory
        self.placeholders = {}
        self.keys = {}
        self.aliases = {}

        # remove the file if there is one
        if self.path is not None and self.path.exists():
            self.path.unlink()


def purge_stale(base_dir: Path, max_age_seconds: float) -> int:
    """
    Remove session files that were not modified for a long time, left by sessions that ended badly.

    :param base_dir: folder that contains the session files
    :param max_age_seconds: files older than this are removed
    :return: the number of removed files
    """
    # nothing to do when the folder does not exist
    if not base_dir.exists():
        return 0

    # remove every session file older than the limit
    removed = 0
    limit = time.time() - max_age_seconds
    for path in base_dir.glob("*.json"):
        if path.stat().st_mtime < limit:
            path.unlink()
            removed += 1

    # report how many files were removed
    return removed
