"""Find the instructions of a project: ``AGENTS.md`` in the working folder, with the files it imports."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ombria.policy.rules import Level

# the files looked for in the working folder, in this order; each one found is loaded, once
INSTRUCTION_FILES = ("AGENTS.md",)

# an import is a line made only of ``@`` and a path, as other agents write it: a path inside a sentence is not one
IMPORT_LINE = re.compile(r"@(\S+)")

# imports inside imports go this deep, and no further
MAX_IMPORT_DEPTH = 5

# one file is read up to this many bytes, and all the instructions together are cut to this many characters, because
# they are sent with every request
MAX_FILE_BYTES = 200_000
MAX_INSTRUCTION_CHARS = 40_000

# the start of a fenced block of code, where an ``@`` line is code and not an import
FENCE = "```"

TRUNCATION_NOTE = "\n... the instructions are cut here: they are too long"


@dataclass(frozen=True)
class Passage:
    """
    A piece of the instructions, taken from one file.

    :ivar text: the text, with the imports of the file already replaced by their content
    :ivar secrets_only: True when the file is level 4 (clear), so only secrets are masked in it; False for level 3
    :ivar files: the files the text comes from, relative to the working folder, so the window can say which files
        were sent and how
    """

    text: str
    secrets_only: bool
    files: tuple[str, ...] = ()


def load_instructions(root: Path, level_of: Callable[[Path], Level]) -> list[Passage]:
    """
    Load the instruction files of a project, with their imports, as the model may see them.

    A file is loaded only when its level is 3 (masked) or 4 (clear): a hidden file, or one that is only described,
    is not instructions for the model. An import that cannot be loaded is dropped from the text without a word, so
    that the name of a hidden file is not repeated to the model.

    :param root: the resolved working folder; no file outside it is loaded
    :param level_of: gives the level of a resolved path inside the root, as the tools see it
    :return: the passages in reading order, at most ``MAX_INSTRUCTION_CHARS`` characters in all
    """
    # expand each instruction file in turn; a file reached twice, by name or by import, counts once
    passages: list[Passage] = []
    visited: set[Path] = set()
    for name in INSTRUCTION_FILES:
        _expand(root / name, root, level_of, visited, passages, depth=0)

    # join the neighbours of the same kind, then keep what fits in the limit
    return _fit(_merge(passages))


def _expand(
    file: Path,
    root: Path,
    level_of: Callable[[Path], Level],
    visited: set[Path],
    passages: list[Passage],
    depth: int,
) -> None:
    """
    Read one file and add its text to the passages, replacing each import line by the file it names.

    :param file: the file, possibly a link or a path that does not exist
    :param root: the resolved working folder
    :param level_of: gives the level of a resolved path
    :param visited: the files already loaded, which this call adds to
    :param passages: the passages found so far, which this call adds to
    :param depth: how many imports lead to this file
    :return: nothing
    """
    # a file is used only when it exists inside the root, was not loaded yet and the model may read it
    try:
        resolved = file.resolve()
        usable = resolved.is_file() and resolved.is_relative_to(root) and resolved not in visited
    except OSError:
        return
    if not usable or level_of(resolved) not in (Level.MASKED, Level.CLEAR):
        return
    visited.add(resolved)

    # read the start of the file; a text that is not valid is read with replacement characters
    with resolved.open("rb") as handle:
        text = handle.read(MAX_FILE_BYTES).decode("utf-8", errors="replace")
    secrets_only = level_of(resolved) == Level.CLEAR
    name = resolved.relative_to(root).as_posix()

    # walk the lines, keeping the text before an import apart so the imported file goes in its place
    pending: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith(FENCE):
            in_fence = not in_fence
        match = None if in_fence else IMPORT_LINE.fullmatch(line.strip())
        if match is None:
            pending.append(line)
            continue

        # an import: close the text so far, then load the file it names unless it is too deep
        if pending:
            passages.append(Passage("\n".join(pending), secrets_only, (name,)))
            pending = []
        if depth < MAX_IMPORT_DEPTH:
            _expand(resolved.parent / match.group(1), root, level_of, visited, passages, depth + 1)
    if pending:
        passages.append(Passage("\n".join(pending), secrets_only, (name,)))


def _merge(passages: list[Passage]) -> list[Passage]:
    """
    Join neighbouring passages that are masked in the same way, so the masker sees longer texts.

    :param passages: the passages in reading order
    :return: fewer passages, with the same text in the same order
    """
    # a passage with only blank lines is of no use
    merged: list[Passage] = []
    for passage in passages:
        if not passage.text.strip():
            continue
        if merged and merged[-1].secrets_only == passage.secrets_only:
            files = merged[-1].files + tuple(name for name in passage.files if name not in merged[-1].files)
            merged[-1] = Passage(merged[-1].text + "\n\n" + passage.text, passage.secrets_only, files)
        else:
            merged.append(passage)
    return merged


def _fit(passages: list[Passage]) -> list[Passage]:
    """
    Cut the instructions to ``MAX_INSTRUCTION_CHARS``, saying so at the end.

    :param passages: the passages in reading order
    :return: the passages, the last one cut when the limit is reached
    """
    # keep whole passages while they fit, then the start of the one that does not
    kept: list[Passage] = []
    left = MAX_INSTRUCTION_CHARS
    for passage in passages:
        if len(passage.text) <= left:
            kept.append(passage)
            left -= len(passage.text)
            continue
        kept.append(Passage(passage.text[:left] + TRUNCATION_NOTE, passage.secrets_only, passage.files))
        break
    return kept
