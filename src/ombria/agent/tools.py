"""Tools for the model: ``ls``, ``read``, ``grep`` and, with a confirmation, ``write``, ``edit``, ``bash`` and ``python``."""

import csv
import difflib
import functools
import io
import itertools
import json
import logging
import os
import re
import shlex
import shutil
import sys
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from ombria.agent.instructions import Passage, load_instructions
from ombria.agent.scripts import (
    RUN_TIMEOUT,
    ToolScriptError,
    check_arguments,
    command_name,
    load_user_tools,
    run_program,
    script_problem,
    tool_description,
    tool_names,
)
from ombria.agent.skills import Skill, find_skills
from ombria.config.files import move_to_trash, private_paths
from ombria.execution.git import STATE_NAMES, Git
from ombria.execution.sandbox import (
    SandboxResult,
    SandboxUnavailableError,
    UnsafeWorkdirError,
    glob_filter,
    literal_filter,
    parent_filters,
    run_sandboxed,
    run_shell,
)
from ombria.formats.audio import AUDIO_EXTENSIONS
from ombria.formats.cards import describe_file, summarize_file
from ombria.formats.extract import (
    IMAGE_EXTENSIONS,
    PDF_PAGE_MARK,
    ExtractedDocument,
    ExtractionError,
    extract_text,
)
from ombria.formats.preview import PreviewError, pictures_for_model
from ombria.formats.structure import STRUCTURE_SUFFIXES, StructureError, describe_structure
from ombria.formats.tables import TABLE_SUFFIXES, WORKBOOK_SUFFIXES, TableError, TableSchema, infer_schemas
from ombria.masking.masker import ENTITY_LABELS
from ombria.policy.rules import (
    DEFAULT_SECRET_GLOBS,
    NOISY_NAMES,
    Level,
    Rules,
    classify_tree,
    data_write_globs,
    match_depth,
)

MAX_READ_CHARS = 20000
MAX_LS_ENTRIES = 200
# the names of at most this many project paths are kept in clear: past it, a name is masked like any text
MAX_VISIBLE_PATHS = 20000
MAX_GREP_MATCHES = 100
MAX_GREP_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 300
MAX_WRITE_CHARS = 200_000
MAX_PREVIEW_LINES = 40

# A placeholder that the unmasking could not resolve: it must never be written to disk. Only the labels of the masker
# count, so that text such as ``<T_1>`` in code is not mistaken for one.
UNRESOLVED_PLACEHOLDER = re.compile(
    r"<\s*(?:" + "|".join(sorted({*ENTITY_LABELS.values(), "SECRET"})) + r")\s*_\s*\d+\s*>"
)

# What the model may ask of git: reading, and what changes files or history only when the user can confirm each one.
GIT_READ_ACTIONS = ("status", "log", "diff", "fetch")
GIT_WRITE_ACTIONS = ("pull", "commit")

# the most commits one ``log`` shows, and how many it shows when the model does not say
MAX_GIT_LOG = 50
DEFAULT_GIT_LOG = 10

# how a ``move`` or ``copy`` is told after it is done
RELOCATE_DONE = {"move": "moved", "copy": "copied"}

# one entry of a move or a copy of several files at once
RELOCATION_ITEM = {
    "type": "object",
    "properties": {"source": {"type": "string"}, "destination": {"type": "string"}},
    "required": ["source", "destination"],
}

# What the user is asked to confirm: the action, the path inside the root and a clear text preview of the change.
Confirm = Callable[[str, str, str], bool]

# Where the full output of a command goes: ``(title, text)``, for the user only, never for the model.
ShowLocal = Callable[[str, str], None]

# Before code changes the data files, a copy of them is kept so the user can refuse the change; above this total
# size the remaining files stay read-only for the code.
MAX_SNAPSHOT_BYTES = 200_000_000

# the diff of the data files shown to the user is cut after this many lines
MAX_DATA_DIFF_LINES = 400

# data files whose change is shown line by line; any other format is shown by size
TEXT_DATA_SUFFIXES = {".csv", ".tsv", ".json", ".jsonl", ".txt"}

# scripts often write a temporary file next to a table and rename it; these may be written and are removed after
TEMP_WRITE_GLOB = "*.tmp"

# How a refused file access reads in an output: macOS and Python say "Operation not permitted", shells "Permission
# denied". Only then are the closed files looked for in the output, to tell the model why the code failed.
REFUSED_ACCESS = re.compile(r"Operation not permitted|Permission denied")

# Told to the model when the code tried a file the user hid: the file is not named, as level 1 paths never are. It
# speaks of those files only, so that the model still runs again the steps that failed for other reasons
HIDDEN_REFUSAL_NOTE = (
    "note: some files the code tried are hidden from you by the user (level 1): no code can open them, whatever its "
    "flags. Only the steps that need them cannot be done: go on with the others, and tell the user which step "
    "needs the hidden files."
)

# Told to the model when the code tried a structure-only file without the data flag; it comes first, as it is the one
# failure the model can fix by itself
STRUCTURE_REFUSAL_NOTE = (
    "note: these files are structure-only, so they were closed to the code because `data` was false: {names}. "
    "They open with data=true: run the steps that need them again with data=true, and their output then stays with "
    "the user."
)

# Told to the user above the same error, which would look like something broken
REFUSAL_FOR_USER = (
    "Nothing is broken: Ombria kept the code away from {names}, because of the level you gave. The model is told, and "
    "can go on another way.\n\n"
)

# The kinds of error told to the model when the code worked on the data; the message stays with the user.
ERROR_KINDS = frozenset(
    {
        "AttributeError",
        "FileNotFoundError",
        "ImportError",
        "IndexError",
        "KeyError",
        "ModuleNotFoundError",
        "NameError",
        "PermissionError",
        "SyntaxError",
        "TableError",
        "TypeError",
        "UnicodeDecodeError",
        "ValueError",
    }
)

# How many new data files one run may create: which of them it creates is told to the model, so each name could carry one
# yes or no about the values.
MAX_NEW_NAMES = 12

# Told in place of the card of a data file that code wrote: the names of its columns, and how many rows it has, were
# chosen by code that could read the values.
WRITTEN_BY_CODE = (
    "written by code that could read the values: its structure is not shown. You know it from your script, and the "
    "user sees the file."
)

# the model cannot give a script the internet, but the user can: without this it sends the user to a terminal
INTERNET_HINT = (
    "When a script of the project needs the internet and is not one of your tools, do not try it here: tell the user to "
    "select it in the file tree and choose Model tool > Internet (or `ombria --add-tool <script> --internet`), then to "
    "ask again."
)

# What the ``data`` argument of the tools that run code means.
DATA_FLAG = (
    "Default false. Set true only when the code must read or change the user's data files (csv, xlsx, json, sqlite) "
    "that you can only see as a structure: the output is then hidden from you. With false those files cannot be "
    "opened and the output is yours."
)

# Told to the model when the folder has structure-only files: it never sees their values, only their schema.
TABLE_GUIDANCE = (
    "The data files in the working folder (csv, tsv, xlsx, json, jsonl, sqlite) cannot be read: `read` on one returns "
    "only its structure (fields, types, formats, how often a field is present, row counts), never a value. Call "
    "`read` on a data file first and never guess its fields. The structure does not list the values of a field, "
    "for example the categories of a column: read them at run time with a script. To analyze a data file, write a "
    "Python script and run it with the `python` tool: `from ombria.formats import load` then `load('file.csv')` "
    "gives the rows of a table as dictionaries with typed values, a JSON file as parsed data, a JSON lines file as a "
    "list of documents and a SQLite database as a read-only connection. You never see the values, not even the "
    "result of your script: its output and the data files it writes stay on the user's computer. So run the script "
    "once with `data` true and print the result. Any command that does not need those data files (reading help, "
    "running tests, working on code) is run with `data` false: then the data files cannot be opened and you see the "
    "output. To learn how a script is used, read its source with `read`. To change a data file (for example to delete "
    "rows), run the script with `data` true: the change is applied, the user sees exactly which lines changed and "
    "can undo it, and you are told only which files changed. Write the name of a new data file in full in the code: a "
    "name built while the code runs is refused. You are not told the structure of a file your code wrote, nor the "
    "text of an error, only its kind: the user sees both. The printed output is shown to the user in a box under your answer and never to "
    "you. So your answer is one plain sentence in the user's language that says what you computed and that the "
    "result is shown below, visible only to the user. Do not say you saved a file unless the user asked for one, "
    "do not say you could not read the result, and do not apologize or repeat the question. If the user wants you to read or discuss the values, tell "
    "them to set that file to level 3 (Masked) in the file panel. Never run more scripts to try to see the result. "
    "With `data` true the script can write only data files (csv, xlsx, sqlite) and `.tmp` files: any other file is "
    "refused. For a chart or a picture, save a `.svg` or `.png` file in the folder `os.environ['OMBRIA_OUTPUT']`: it "
    "is shown to the user under your answer, never to you, and it is not kept in the working folder. Plotting "
    "libraries may not be installed: then write the SVG yourself. If a run fails, say why in one sentence, and do not "
    "offer to retry something that these rules refuse."
)

# Binary formats that the extractor reads: their text can be read and searched, but never written back.
DOCUMENT_SUFFIXES = (".pdf", ".docx", ".eml")
BINARY_SUFFIXES = (".pdf", ".docx", *WORKBOOK_SUFFIXES, *sorted(IMAGE_EXTENSIONS), *sorted(AUDIO_EXTENSIONS))

# Logger of the tools: names, durations and sizes only, never arguments or results.
log = logging.getLogger(__name__)


class ToolError(Exception):
    """A tool could not do what was asked. The message is shown to the model."""


def structure_card(file: Path, label: str) -> str:
    """
    Describe the structure of a file for level 2: a table, a JSON document, a database, or any other file by its counts.
    It never shows a value.

    :param file: the data file
    :param label: the name to show
    :return: the card; fields, types, formats, how often a field is present and row counts
    :raises ToolError: if the file is not valid
    """
    # every other kind of file has its own card, made of numbers only (see ``formats/cards.py``)
    suffix = file.suffix.lower()
    header = f"table {label}: structure only, the values are not shown"
    if suffix not in (*TABLE_SUFFIXES, *STRUCTURE_SUFFIXES):
        try:
            return "\n".join([f"{label}: structure only, the values are not shown", *describe_file(file)])
        except OSError as error:
            raise ToolError(f"cannot describe {label}: {error.strerror}") from error

    # trees and databases have their own reader
    if suffix in STRUCTURE_SUFFIXES:
        try:
            return "\n".join([f"{label}: structure only, the values are not shown", *describe_structure(file)])
        except StructureError as error:
            raise ToolError(f"{error}: {label}") from error

    # infer the schema of every table in the file; a workbook has one per sheet
    try:
        schemas = infer_schemas(file)
    except TableError as error:
        raise ToolError(f"{error}: {label}") from error
    lines = [header]
    for sheet, schema in schemas.items():
        lines += ([f"sheet {sheet}:"] if sheet else []) + _schema_lines(schema)
    return "\n".join(lines)


def _schema_lines(schema: TableSchema) -> list[str]:
    """
    Write the card of one table: dialect, rows, Table Schema fields and empty cells.

    :param schema: the schema of the table
    :return: the lines of the card; they never contain a value
    """
    # an empty table has nothing else to say
    description = schema.to_table_schema()
    if not schema.fields:
        return ["rows: 0", "columns: 0"]

    # how the file is written, how many rows, and the Table Schema with one field per line
    lines = [f"dialect: {_compact(description['dialect'])}"] if "dialect" in description else []
    lines.append(f"rows: {schema.row_count}")
    if schema.inferred_rows < schema.row_count:
        lines.append(f"types inferred from the first {schema.inferred_rows} rows")
    lines.append(f"columns: {len(schema.fields)}")
    lines.append("fields (Table Schema):")
    lines += [f"  {_compact(item)}" for item in description["fields"]]
    lines.append(f"missingValues: {_compact(description['missingValues'])}")

    # empty cells by column
    lines.append("empty cells: " + ", ".join(f"{name} {number}" for name, number in schema.empty_counts.items()))
    return lines


def _compact(value: Any) -> str:
    """
    Write a JSON value on one line.

    :param value: a JSON value
    :return: the compact JSON text, with non-ASCII characters kept
    """
    # no spaces after separators, so each field fits one short line
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def table_summary(file: Path) -> str:
    """
    Describe a table in a few words for a listing.

    :param file: the table file
    :return: for example ``(table: 60 rows, 4 columns)``, or an empty text when the file cannot be read as a table
    """
    # a text table has its own numbers, a workbook is summarized by its sheets
    try:
        schemas = infer_schemas(file)
    except (TableError, OSError):
        return ""
    if len(schemas) == 1:
        schema = next(iter(schemas.values()))
        return f"(table: {schema.row_count} rows, {len(schema.fields)} columns)"
    return f"(table: {len(schemas)} sheets)"


def _schema(
    name: str,
    description: str,
    properties: dict[str, str],
    required: list[str],
    flags: dict[str, str] | None = None,
    arrays: dict[str, tuple[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """
    Build the description of one tool in the OpenAI-compatible ``tools`` format.

    :param name: the name of the tool
    :param description: what the tool does, for the model
    :param properties: the string arguments of the tool, from name to description
    :param required: the names of the arguments that must be given
    :param flags: the true or false arguments of the tool, from name to description
    :param arrays: the list arguments of the tool, from name to description and schema of one item
    :return: the tool definition
    """
    # describe every argument as a string, the flags as booleans, and wrap everything in the function format
    arguments = {key: {"type": "string", "description": text} for key, text in properties.items()}
    arguments |= {key: {"type": "boolean", "description": text} for key, text in (flags or {}).items()}
    for key, (text, item) in (arrays or {}).items():
        arguments[key] = {"type": "array", "description": text, "items": item}
    parameters = {"type": "object", "properties": arguments, "required": required}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


def _data_diff(name: str, before: bytes, after: bytes | None) -> list[str]:
    """
    Describe the change of one data file for the user.

    :param name: the file, relative to the working folder
    :param before: the bytes before the run
    :param after: the bytes after the run, or None when the code deleted it
    :return: the lines of a diff with real values, for the user only
    """
    # a text table is compared line by line, anything else only by size
    if PurePosixPath(name).suffix.lower() not in TEXT_DATA_SUFFIXES:
        size = "deleted" if after is None else f"{len(before)} -> {len(after)} bytes"
        return [f"--- {name}: binary file changed ({size})"]
    old = before.decode("utf-8", errors="replace").splitlines()
    new = after.decode("utf-8", errors="replace").splitlines() if after is not None else []
    return list(difflib.unified_diff(old, new, f"{name} (before)", f"{name} (after)", n=0, lineterm=""))


def error_kind(text: str) -> str:
    """
    Tell the kind of the last error of a run that worked on the data, and nothing of its message.

    The code writes the message, so it could hold a value: only a name of ``ERROR_KINDS`` is ever told.

    :param text: the standard error of a command
    :return: the name of the error, or an empty text when it is not a known one
    """
    # a traceback ends with the name of the error, with or without its module, before the message
    found = [match for match in re.findall(r"^(?:\w+\.)*(\w+)(?=:|$)", text, re.MULTILINE) if match in ERROR_KINDS]
    return found[-1] if found else ""


def _names_in_code(code: str) -> list[str]:
    """
    List the file names written in full in a piece of code.

    :param code: a command or a script
    :return: the words with a suffix, without their folder and without repeats
    """
    # whole quoted texts, which may hold spaces, and single words; only the last part of a path is the name
    texts = [text for pair in re.findall(r"'([^'\n]+)'|\"([^\"\n]+)\"", code) for text in pair if text]
    texts += re.split(r"[\s'\"`(){}<>|;&=,:]+", code)
    names = [text.strip().rsplit("/", 1)[-1] for text in texts]
    return list(dict.fromkeys(name for name in names if "." in name.strip(".") and not set(name) & set("*?")))


def _full_output(result: SandboxResult) -> str:
    """
    Write the whole output of a run, for the user.

    :param result: the result of the sandbox
    :return: exit code, then standard output and standard error
    """
    # one block per stream, skipping the empty ones
    lines = [f"exit code: {result.exit_code}" + (" (timed out)" if result.timed_out else "")]
    lines += [f"{label}:\n{text}" for label, text in (("stdout", result.stdout), ("stderr", result.stderr)) if text]
    return "\n".join(lines)


def _entry_level(entries: list[dict[str, Any]], name: str) -> Level | None:
    """
    Find the level of a file in a classified list.

    :param entries: the entries of ``classify_tree``
    :param name: a path relative to the working folder
    :return: its level, or None when it is not listed (for example below a level 1 folder)
    """
    # the first entry with that path
    for entry in entries:
        if entry["path"] == name:
            return Level(entry["level"])
    return None


class ToolBox:
    """
    The tools, confined to a working directory. ``write`` and ``edit`` exist only when a confirmation is given.

    :ivar root: the resolved working directory, outside of which nothing can be read
    :ivar rules: the rules that classify paths and say how far to protect
    :ivar schemas: the tool definitions to send to the model
    :ivar user_tools: the scripts of the user that are tools, by the name of the tool
    :ivar withheld: how many times a file was hidden (level 1) or only described (level 2), by level
    :ivar confirm: asked ``(action, path, preview)`` before every change or command; the preview is clear text, for the
        user only
    :ivar show_local: receives ``(title, text)`` with the full output of a command, for the user only, or None
    :ivar last_secrets_only: whether the last result comes only from level 4 files, so only secrets are masked
    :ivar last_pictures: the pictures and pages that go to the model with the last result, as ``data:`` URLs
    :ivar before_change: called with the file just before ``write`` or ``edit`` changes it; returns the number of the
        saved copy, or None
    :ivar keep_copies: called with the copies of the data files a command changed, so the user can undo; returns the
        number of the change, or None
    :ivar keep_moves: called with what was moved, copied or put in the Trash, so the user can undo; returns the number of
        the change
    :ivar last_change: the number of the copy saved by the last change of the model
    :ivar cancel: set to stop a running command at once, or None
    """

    def __init__(
        self,
        root: Path,
        rules: Rules | None = None,
        confirm: Confirm | None = None,
        show_local: ShowLocal | None = None,
    ) -> None:
        """
        Create the tools for a working directory.

        :param root: the working directory
        :param rules: the rules of the session, or None for the defaults
        :param confirm: asked before every change or command, or None to offer no tool that changes files or runs code
        :param show_local: where the full output of a command goes for the user, or None to show it nowhere
        :return: nothing
        """
        # resolve the root once, so every later check compares real paths
        self.root = root.resolve()
        self.rules = Rules() if rules is None else rules
        self.withheld: Counter[Level] = Counter()
        self._agent_files: set[str] = set()
        # data files written by code that could read the values: only their name is told
        self._data_results: set[str] = set()
        # other files written by code that could read masked files: always masked in full, and shown to the user before
        # their text goes to the model for the first time
        self._code_results: set[str] = set()
        self._unseen_results: set[str] = set()
        self.confirm = confirm
        self.show_local = show_local
        # receives the pictures a command made, ``[(name, content)]``, for the user only; only the app sets it
        self.show_images: Callable[[list[tuple[str, bytes]]], None] | None = None
        self.last_secrets_only = False
        self.last_pictures: list[str] = []
        self.before_change: Callable[[Path], int | None] | None = None
        self.keep_copies: Callable[[dict[Path, bytes | None]], int | None] | None = None
        self.keep_moves: Callable[[list[tuple[Path | None, Path]]], int | None] | None = None
        self.last_change: int | None = None
        self.cancel: threading.Event | None = None
        self._extracted: dict[Path, tuple[int, ExtractedDocument]] = {}

        # the key and the files of this program are level 1 even when the open folder contains them
        self.private = private_paths()

        # map each tool name to the method that runs it
        self._tools: dict[str, Callable[..., str]] = {"ls": self.ls, "read": self.read, "grep": self.grep}

        # the scripts of the project the user made tools, by the name the model uses; `offer_user_tools` fills it
        self.user_tools: dict[str, str] = {}

        # the skills of the project: a tool loads one of them, only when there is at least one the model may read
        self._skills = {skill.name: skill for skill in find_skills(self.root) if self._skill_readable(skill)}
        if self._skills:
            self._tools["skill"] = self.skill

        # describe the tools for the model
        self.schemas = [
            _schema("ls", "List the files and folders of a directory.", {"path": "directory, default '.'"}, []),
            _schema(
                "read",
                "Read a text file, a picture, or the text of a PDF, Word, email or spreadsheet file.",
                {"path": "file to read", "page": "for a long PDF, the page to start from, default 1"},
                ["path"],
            ),
            _schema(
                "grep",
                "Search a regular expression in the text files (also PDF, Word and email) of a file or directory.",
                {"pattern": "regular expression", "path": "file or directory, default '.'"},
                ["pattern"],
            ),
        ]

        if self._skills:
            self.schemas.append(
                _schema(
                    "skill", "Load the instructions of a skill, by name.", {"name": "the name of the skill"}, ["name"]
                )
            )

        # the tools that change files or run code exist only when the user can confirm each one
        if confirm is not None:
            self._tools.update(
                {
                    "write": self.write,
                    "edit": self.edit,
                    "move": self.move,
                    "copy": self.copy,
                    "trash": self.trash,
                    "bash": self.bash,
                    "python": self.python,
                }
            )
            self.schemas += [
                _schema(
                    "write",
                    "Create or overwrite a text file. The user must confirm.",
                    {"path": "file to write", "content": "the whole new content"},
                    ["path", "content"],
                ),
                _schema(
                    "edit",
                    "Replace one exact piece of text in a file. It must appear exactly once. The user must confirm.",
                    {"path": "file to edit", "old_text": "text to replace", "new_text": "replacement"},
                    ["path", "old_text", "new_text"],
                ),
                _schema(
                    "move",
                    "Move or rename a file, of any format, or a whole folder, to a new path. The destination must not "
                    "exist. The level of the destination cannot be more open than the level of the source. For several "
                    "at once give `moves` instead of source and destination: the user confirms them all together.",
                    {"source": "file or folder to move", "destination": "the new path, with the final name"},
                    [],
                    arrays={"moves": ("several to move, instead of source and destination", RELOCATION_ITEM)},
                ),
                _schema(
                    "copy",
                    "Copy a file, of any format, or a whole folder, to a new path. The destination must not "
                    "exist. The level of the destination cannot be more open than the level of the source. For several "
                    "at once give `moves` instead of source and destination: the user confirms them all together.",
                    {"source": "file or folder to copy", "destination": "the new path, with the final name"},
                    [],
                    arrays={"moves": ("several to copy, instead of source and destination", RELOCATION_ITEM)},
                ),
                _schema(
                    "trash",
                    "Move files or folders to the Trash, where the user can recover them. Prefer it to deleting with "
                    "code. The user must confirm.",
                    {},
                    ["paths"],
                    arrays={"paths": ("the files and folders", {"type": "string"})},
                ),
                _schema(
                    "bash",
                    "Run a shell command in the working directory, in a sandbox with no network. Write results to "
                    "files. The user must confirm. " + INTERNET_HINT,
                    {"command": "the command line"},
                    ["command"],
                    {"data": DATA_FLAG},
                ),
                _schema(
                    "python",
                    "Run a Python script in the working directory, in a sandbox with no network. Write results to "
                    "files. Read a table with `from ombria.formats import load`: `load('file.csv')` gives rows as "
                    "dictionaries with typed values (date, Decimal, int, bool, str, None when missing), `.columns`, "
                    "`.schema` and `len()`. The user must confirm. " + INTERNET_HINT,
                    {"script": "the Python source code"},
                    ["script"],
                    {"data": DATA_FLAG},
                ),
            ]

        # no hook runs for the model: a hook is a program, and the model may have written the folder that holds it
        self._git = Git(self.root, hooks=False)
        self.offer_git()

    def offer_git(self) -> None:
        """
        Offer the ``git`` tool in a repository that may be used; called again when the user trusts the repository.

        :return: nothing
        """
        # what changes files or history needs the user to confirm, like write
        if "git" not in self._tools and self._git.is_repo():
            self._tools["git"] = self.git
            self.schemas.append(self._git_schema())

    def _git_schema(self) -> dict[str, Any]:
        """
        Describe the ``git`` tool, naming only the actions this session can do.

        :return: the tool definition
        """
        # the actions that change files or history are named only when the user can confirm each one
        reading = (
            "status lists the changed files, log the latest commits, diff shows the changes of a file or folder, "
            "fetch downloads what is new on the remote."
        )
        writing = (
            " pull brings in the remote changes when no merge is needed, and commit commits the changed files "
            "under path (all of them by default) with a message; files you cannot see are never committed. The user "
            "must confirm both."
        )
        return _schema(
            "git",
            f"Use git on the project. {reading}{writing if self.confirm is not None else ''} Nothing else exists.",
            {
                "action": "one of " + ", ".join(self._git_actions()),
                "path": "file or folder for diff, log and commit; default the whole project",
                "message": "the commit message, for commit",
                "count": f"how many commits log shows, at most {MAX_GIT_LOG}; default {DEFAULT_GIT_LOG}",
            },
            ["action"],
            {"staged": "for diff: show the staged changes instead of the changes still to stage"},
        )

    def _git_actions(self) -> tuple[str, ...]:
        """
        List the git actions this session may use.

        :return: the reading actions, and the ones that change things when the user can confirm
        """
        # without a confirmation the model can only look
        return GIT_READ_ACTIONS + (GIT_WRITE_ACTIONS if self.confirm is not None else ())

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        """
        Run a tool, turning any failure into a message for the model.

        :param name: the name of the tool
        :param arguments: the arguments, already unmasked
        :return: the output of the tool, or an error message
        """
        # run the tool and report problems as text, so the model can correct itself
        self.last_secrets_only = False
        self.last_pictures = []
        try:
            if name not in self._tools:
                raise ToolError(f"unknown tool '{name}'")
            return self._tools[name](**arguments)
        except ToolError as error:
            return f"error: {error}"
        except TypeError:
            return f"error: invalid arguments for '{name}'"
        except OSError as error:
            return f"error: {error.strerror or type(error).__name__}"

    def ls(self, path: str = ".") -> str:
        """
        List a directory, folders first and with a trailing slash.

        :param path: the directory, relative to the working directory
        :return: one entry per line, truncated after ``MAX_LS_ENTRIES``
        :raises ToolError: if the path is outside the root or is not a directory
        """
        # check that the path is a directory inside the root
        directory = self._resolve(path)
        if not directory.is_dir():
            raise ToolError(f"not a directory: {path}")

        # list folders first, then files
        entries = sorted(directory.iterdir(), key=lambda item: (not item.is_dir(), item.name))
        visible = [item for item in entries if self._level(item) != Level.HIDDEN]
        self.withheld[Level.HIDDEN] += len(entries) - len(visible)
        entries = visible
        lines = [self._listing(item) for item in entries[:MAX_LS_ENTRIES]]

        # say when the list was cut and return it
        if len(entries) > MAX_LS_ENTRIES:
            lines.append(f"... {len(entries) - MAX_LS_ENTRIES} more entries not shown")
        return "\n".join(lines) or "(empty directory)"

    def visible_paths(self) -> list[str]:
        """
        List the files and folders the model may see, so their names are never masked: every path but level 1.

        :return: the paths relative to the working folder, at most ``MAX_VISIBLE_PATHS`` of them
        """
        # classify the tree by name only, without the noise folders, and leave level 1 out
        entries = classify_tree(self.rules, self.root, skip=NOISY_NAMES)
        visible = [
            entry["path"]
            for entry in entries
            if entry["level"] != Level.HIDDEN and not self._is_private(self.root / entry["path"])
        ]
        return visible[:MAX_VISIBLE_PATHS]

    def _listing(self, item: Path) -> str:
        """
        Write the line of a listing: the name, with a trailing slash for a folder or a summary for a hidden table.

        :param item: a file or folder
        :return: the name, followed by the size of a table whose values are hidden from the model
        """
        # folders end with a slash
        if item.is_dir():
            return f"{item.name}/"

        # a file the model cannot read says what it is, so the model knows to ask for its card
        hidden = self._level(item) == Level.STRUCTURE
        summary = ""
        if hidden and self._name(item) not in self._data_results:
            summary = table_summary(item) if item.suffix.lower() in TABLE_SUFFIXES else summarize_file(item)
        return f"{item.name}  {summary}" if summary else item.name

    def place(self, name: str) -> str:
        """
        Say where a tool does its work, for the flow view.

        :param name: the name of the tool
        :return: ``sandbox`` for the code the model writes, ``outside`` for the tools of the user with internet and git,
            which run with the network, ``files`` for the tools that only touch the files of the project
        """
        # everything that is not code and not a tool of the user is done by Ombria itself
        if name in {"bash", "python"}:
            return "sandbox"
        if name in self.user_tools:
            script = load_user_tools(self.root).get(self.user_tools[name])
            return "outside" if script is None or script["internet"] else "sandbox"
        return "outside" if name == "git" else "files"

    def offer_user_tools(self) -> None:
        """
        Offer the scripts the user made tools, each with its own name; called again when the list changes.

        They exist only when there is a user to ask.

        :return: nothing
        """
        # forget the ones offered before
        for name in self.user_tools:
            self._tools.pop(name, None)
        self.schemas = [schema for schema in self.schemas if schema["function"]["name"] not in self.user_tools]
        self.user_tools = {}
        if self.confirm is None:
            return
        scripts = {
            path: item
            for path, item in load_user_tools(self.root).items()
            if self._level(self.root / path) != Level.HIDDEN
        }
        self.user_tools = tool_names(list(scripts), [schema["function"]["name"] for schema in self.schemas])

        # one tool per script: what it does, in the words of the script when the model may read them, and where it runs
        for name, path in self.user_tools.items():
            readable = self._level(self.root / path) in {Level.MASKED, Level.CLEAR}
            about = tool_description(self.root / path) if readable else ""
            internet = scripts[path]["internet"]
            where = (
                "It runs outside the sandbox, with network access: bash and python have none. The user confirms the command."
                if internet
                else "It runs in the sandbox, with no network access."
            )
            hint = (
                f"Tool of the user, the script {path}. {where} Read the script, or pass --help, to learn its arguments."
            )
            properties: dict[str, Any] = {
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "the arguments of its command line, one text each; there is no shell",
                }
            }
            if not internet:
                properties["data"] = {"type": "boolean", "description": DATA_FLAG}
            self._tools[name] = functools.partial(self._run_user_tool, path)
            self.schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": f"{about} {hint}".strip(),
                        "parameters": {"type": "object", "properties": properties, "required": []},
                    },
                }
            )

    def _run_user_tool(self, path: str, args: list[str] | None = None, data: bool = False) -> str:
        """
        Run a script the user made a tool.

        :param path: the script
        :param args: its arguments, in clear text
        :param data: true when it works on the data files, see ``_run``; only for a tool in the sandbox
        :return: what it printed, which is masked before it leaves like the text of a level 3 file
        :raises ToolError: if it is not a tool any more, the user denies it or it fails
        """
        # looked up again at each call: the user may have changed it meanwhile
        script = load_user_tools(self.root).get(path)
        if script is None or self._level(self.root / path) == Level.HIDDEN:
            raise ToolError(f"not a tool any more: {path}")
        try:
            arguments = check_arguments(args)
        except ToolScriptError as error:
            raise ToolError(str(error)) from error

        # without the internet it is the same as running it with bash, with the same limits and the same questions
        if not script["internet"]:
            return self.bash(shlex.join([script["program"], path, *arguments]), data)

        # the code that runs outside must be out of the reach of the model, and so must the Python of the project
        for file in (self.root / path, Path(script["program"])):
            problem = script_problem(self.root, file, self.rules) if file.is_relative_to(self.root) else ""
            if problem:
                raise ToolError(problem)

        # the user sees the exact command, with the real values
        if not self.confirm("tool", command_name(path, arguments), shlex.join([path, *arguments])):
            raise ToolError("user denied the action: nothing was done")
        try:
            code, output, errors = run_program(
                [script["program"], str(self.root / path), *arguments], self.root, RUN_TIMEOUT, self.cancel
            )
        except ToolScriptError as error:
            raise ToolError(str(error)) from error

        # the user sees everything; the errors can hold paths and accounts, so the model only knows there were some
        if self.show_local is not None:
            self.show_local(f"output of {path}", "\n".join(part for part in (output.strip(), errors.strip()) if part))
        if code != 0:
            raise ToolError(f"the script failed (exit code {code}); the user can see why on this computer")
        output = output.strip()
        if len(output) > MAX_READ_CHARS:
            output = output[:MAX_READ_CHARS] + f"\n... truncated, {len(output) - MAX_READ_CHARS} more characters"
        return output or "done, with no output"

    def _skill_readable(self, skill: Skill) -> bool:
        """
        Say whether the model may see a skill: hidden and structure-only files are not offered.

        :param skill: the skill
        :return: True if its file has level 3 or 4
        """
        # the skill is text from a file, so it follows the level of that file like any other
        return self.rules.classify_path(skill.path).level in {Level.MASKED, Level.CLEAR}

    def skill(self, name: str) -> str:
        """
        Return the instructions of a skill, as ``read`` would return its file.

        :param name: the name of the skill
        :return: the content of its ``SKILL.md``, with the level of that file applied
        :raises ToolError: if there is no such skill
        """
        # only the listed skills can be loaded, and the file is read like any other
        if name not in self._skills:
            raise ToolError(f"unknown skill '{name}'; the skills are: {', '.join(sorted(self._skills))}")
        return self.read_as_model(self._skills[name].path)

    def skill_guidance(self) -> str:
        """
        Describe the skills for the system prompt, in clear text; the caller masks it.

        :return: one line per skill, or an empty text when there are none
        """
        # the model sees only names and descriptions until it loads one
        if not self._skills:
            return ""
        lines = [f"- {skill.name}: {skill.description}" for skill in self._skills.values()]
        return (
            "This folder has skills: instructions for a kind of task. When a request matches one, call the tool "
            "'skill' with its name first, then follow it.\n" + "\n".join(lines)
        )

    def instruction_passages(self) -> list[Passage]:
        """
        Load the instructions of the project (``AGENTS.md``, with its imports) for the system prompt.

        :return: the passages, in clear text; the caller masks each one by its level. Files that are hidden or only
            described are left out, like any file that the model may not read
        """
        # the same levels as every other tool, so a file closed to the model is closed here too
        return load_instructions(self.root, self._level)

    def table_guidance(self) -> str:
        """
        Explain to the model how to work with tables whose values it cannot read.

        :return: the text, or an empty text unless tools that run code exist and the working folder has a
            structure-only file
        """
        # only when the model can run scripts and there is at least one structure-only file
        if self.confirm is None or not self._has_level(Level.STRUCTURE):
            return ""
        return TABLE_GUIDANCE

    def _has_level(self, level: Level) -> bool:
        """
        Tell whether the working folder has a file of a level.

        :param level: the level to look for
        :return: True when at least one file has it
        """
        # a script may read any file that is open to it, so one is enough
        entries = classify_tree(self.rules, self.root)
        return any(entry["level"] == level and not entry["is_dir"] for entry in entries)

    def read(self, path: str, page: str = "1") -> str:
        """
        Read a text file, or the extracted text of a PDF, docx, email, workbook or picture with a one-line header.

        At level 4 everything that can be seen in the file is also sent as it is, in ``last_pictures``: the picture, the
        pages of a PDF, the pictures inside a document or an email.

        :param path: the file, relative to the working directory
        :param page: the page of a PDF to start from
        :return: the content, truncated after ``MAX_READ_CHARS`` characters
        :raises ToolError: if the path is outside the root, is not a file, is not text or cannot be extracted
        """
        # a model can write a number as a text
        try:
            start = max(1, int(page))
        except (TypeError, ValueError):
            raise ToolError("page must be a number") from None

        # the tool of the model always reads the file on disk; the pictures come last, when nothing can refuse any more
        text = self.read_as_model(path, start=start)
        return self._attach_pictures(self._resolve(path), start) + text if self.last_secrets_only else text

    def read_as_model(self, path: str, text: str | None = None, start: int = 1) -> str:
        """
        Return what the ``read`` tool gives the model for a file, optionally for a text not yet saved.

        This is not a tool of the model: the app uses it to show a file as the model would see it, with the text that
        the user is typing, using the same level and protection decisions as ``read``.

        :param path: the file, relative to the working directory, which decides the level
        :param text: the content to use instead of the one on disk, or None to read the file
        :param start: the page of a PDF to start from
        :return: the content, or the structure card of a table, truncated after ``MAX_READ_CHARS`` characters
        :raises ToolError: if the path is outside the root, is not a file, is not text or cannot be extracted
        """
        # check that the path is a file inside the root
        file = self._resolve(path)
        if not file.is_file():
            raise ToolError(f"not a file: {path}")

        # a structure-only file is only described; level 4 files are sent clear except secrets
        classification = self.rules.classify_path(file.relative_to(self.root))
        if classification.level == Level.STRUCTURE:
            self.withheld[Level.STRUCTURE] += 1
            return self._card(file, path)
        self.last_secrets_only = self._only_secrets(file)

        # return the text, cutting it when too long
        if text is None:
            text = self._read_content(file, path, with_header=True)
            if start > 1:
                header, mark, rest = text.partition(PDF_PAGE_MARK.format(start))
                text = mark + rest if mark else header
        if len(text) > MAX_READ_CHARS:
            text = text[:MAX_READ_CHARS] + f"\n... truncated, {len(text) - MAX_READ_CHARS} more characters"

        # what code wrote may hold values in a form the masker cannot see: the user looks at it first
        if self._name(file) in self._unseen_results:
            if not self.confirm("output", path, text):
                raise ToolError(f"the user kept the content of {path} on this computer")
            self._unseen_results.discard(self._name(file))
        return text

    def _attach_pictures(self, file: Path, start: int) -> str:
        """
        Put what can be seen in a file beside the result, to go to the model whole: nothing can be masked in it.

        :param file: a file whose level lets it leave in clear
        :param start: the first page or picture
        :return: a line that tells the model what it gets, or an empty text when there is nothing to see
        """
        # without the pictures the model still has the text
        try:
            self.last_pictures, total = pictures_for_model(file, start)
        except PreviewError as error:
            return f"[the file could not be sent as a picture: {error}]\n"
        if not total:
            return ""

        # say which ones they are, and how to see the others
        last = start + len(self.last_pictures) - 1
        more = f"; to see the next ones, read it again with page {last + 1}" if last < total else ""
        return (
            f"[what can be seen in the file comes with this result as pictures, {start} to {last} of {total}{more}. "
            "The text below was read from it by a program, and can have gaps and mistakes]\n"
        )

    def _name(self, file: Path) -> str:
        """
        Write a path as the lists of this class keep it.

        :param file: a path below the root
        :return: the path relative to the root, with ``/``
        """
        # the same form as the changed files of the sandbox
        return file.relative_to(self.root).as_posix()

    def _card(self, file: Path, label: str) -> str:
        """
        Describe a structure-only file for the model.

        :param file: the file
        :param label: the name to show
        :return: its card, or only a note when code that could read the values wrote it
        :raises ToolError: if the file is not valid
        """
        # code chooses the names and the numbers of what it writes, so they could be values
        if self._name(file) in self._data_results:
            return f"{label}: {WRITTEN_BY_CODE}"
        return structure_card(file, label)

    def _only_secrets(self, file: Path) -> bool:
        """
        Tell whether only the secrets of a file are masked: a level 4 file that no code wrote from masked ones.

        :param file: a path below the root
        :return: true when the rest of its text may leave in clear
        """
        # code could copy a level 3 file into a level 4 one
        return self._level(file) == Level.CLEAR and self._name(file) not in self._code_results

    def grep(self, pattern: str, path: str = ".") -> str:
        """
        Search a regular expression in a file or in the text files below a directory.

        :param pattern: the regular expression
        :param path: the file or directory, relative to the working directory
        :return: lines like ``file:number: text``, truncated after ``MAX_GREP_MATCHES`` matches
        :raises ToolError: if the pattern is not valid or the path is outside the root
        """
        # compile the pattern and find where to search
        try:
            regex = re.compile(pattern)
        except re.error as error:
            raise ToolError(f"invalid pattern: {error}") from error
        start = self._resolve(path)

        # collect matching lines, stopping one past the limit to know whether it was reached
        matches: list[str] = []
        skipped_before = sum(self.withheld.values())
        files = self._files(start)
        unseen = [file for file in files if self._name(file) in self._unseen_results]
        files = [file for file in files if file not in unseen]
        self.last_secrets_only = bool(files) and all(self._only_secrets(file) for file in files)
        for file in files:
            try:
                lines = self._read_content(file, str(file), searchable_only=True).splitlines()
            except (ToolError, OSError):
                continue
            for number, line in enumerate(lines, start=1):
                if regex.search(line):
                    matches.append(f"{file.relative_to(self.root)}:{number}: {line[:MAX_LINE_CHARS]}")
            if len(matches) > MAX_GREP_MATCHES:
                break

        # say when the output was cut, and when files were not searched: "no matches" would be misleading
        if len(matches) > MAX_GREP_MATCHES:
            matches = matches[:MAX_GREP_MATCHES] + [f"... more than {MAX_GREP_MATCHES} matches, truncated"]
        if sum(self.withheld.values()) > skipped_before:
            matches.append(
                "note: some files were not searched because they are hidden or structure only; "
                "this is final, do not search them again"
            )
        if unseen:
            matches.append(f"note: {len(unseen)} files written by code were not searched: `read` them first")
        return "\n".join(matches) or "no matches"

    def write(self, path: str, content: str) -> str:
        """
        Create or overwrite a text file, after the user confirms.

        :param path: the file, relative to the working directory
        :param content: the whole new content, already unmasked
        :return: a short message without the content
        :raises ToolError: if the path is not allowed, the content is too long or has unresolved placeholders, or the
            user denies
        """
        # check the target and the content, and read what is replaced
        file = self._writable(path, content)
        if file.is_dir():
            raise ToolError(f"not a file: {path}")
        old = self._read_text(file, path) if file.exists() else ""

        # ask the user, then create the folders inside the root and write
        self._ask("overwrite" if file.exists() else "create", file, old, content)
        self._save_copy(file)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        return f"wrote {len(content)} characters to {path}"

    def edit(self, path: str, old_text: str, new_text: str) -> str:
        """
        Replace one exact piece of text in a file, after the user confirms.

        :param path: the file, relative to the working directory
        :param old_text: the text to replace, already unmasked; it must appear exactly once
        :param new_text: the replacement, already unmasked
        :return: a short message without the text
        :raises ToolError: if the path is not allowed, the text is not found or not unique, or the user denies
        """
        # check the target, and that the text to replace identifies one place
        file = self._writable(path, new_text, old_text)
        if not file.is_file():
            raise ToolError(f"no such file or directory: {path}")
        if not old_text:
            raise ToolError("old_text must not be empty")
        old = self._read_text(file, path)
        count = old.count(old_text)
        if count != 1:
            raise ToolError("old_text not found" if count == 0 else f"old_text is not unique: {count} occurrences")

        # ask the user, then write the new content
        new = old.replace(old_text, new_text)
        self._ask("edit", file, old, new)
        self._save_copy(file)
        file.write_text(new, encoding="utf-8")
        return f"replaced 1 occurrence in {path}"

    def move(self, source: str = "", destination: str = "", moves: list[dict[str, str]] | None = None) -> str:
        """
        Move or rename files and folders, after the user confirms.

        :param source: the file or folder, relative to the working directory
        :param destination: the new path, with the final name
        :param moves: several ``{"source": ..., "destination": ...}`` at once, instead of the two above
        :return: a short message
        :raises ToolError: see ``_relocate``
        """
        # one confirmation covers everything that was asked
        return self._relocate("move", source, destination, moves)

    def copy(self, source: str = "", destination: str = "", moves: list[dict[str, str]] | None = None) -> str:
        """
        Copy files and folders, after the user confirms.

        :param source: the file or folder, relative to the working directory
        :param destination: the new path, with the final name
        :param moves: several ``{"source": ..., "destination": ...}`` at once, instead of the two above
        :return: a short message
        :raises ToolError: see ``_relocate``
        """
        # one confirmation covers everything that was asked
        return self._relocate("copy", source, destination, moves)

    def trash(self, paths: list[str]) -> str:
        """
        Move files and folders to the Trash, after the user confirms.

        :param paths: the files and folders, relative to the working directory
        :return: a short message
        :raises ToolError: if a path is missing, hidden, outside the root, a link or protected, a folder holds a hidden
            file, one path is inside another, or the user denies
        """
        # a text would be read as a list of letters
        if not isinstance(paths, list) or not paths or not all(isinstance(path, str) for path in paths):
            raise ToolError("give the paths as a list of names")
        self._reject_placeholders("moved to the Trash", *paths)

        # check every path, and all that a folder holds, before anything moves
        entries = []
        lines = []
        for path in paths:
            entry = self._resolve(path)
            if (self.root / path).is_symlink():
                raise ToolError(f"links are not followed: {path}")
            if entry == self.root:
                raise ToolError("the project folder itself cannot be moved to the Trash")
            inside = self._contents(entry)
            if any(self._level(item) == Level.HIDDEN for item in inside):
                raise ToolError(f"{path} cannot be moved to the Trash as a whole: do it file by file")
            for item in [entry, *inside]:
                self._reject_protected(item)
            entries.append(entry)
            count = sum(item.is_file() for item in inside)
            lines.append(f"{path}  (a folder with {count} files)" if entry.is_dir() else path)
        self._reject_overlaps(entries)

        # ask once, then move; if one fails, the ones already moved come back
        label = paths[0] if len(paths) == 1 else f"{len(paths)} items"
        if not self.confirm("trash", label, "move to the Trash\n  " + "\n  ".join(lines)):
            raise ToolError("user denied the change: nothing was moved to the Trash")
        moved: list[tuple[Path | None, Path]] = []
        try:
            for entry in entries:
                moved.append((entry, move_to_trash(entry)))
        except OSError:
            for origin, current in reversed(moved):
                shutil.move(current, origin)
            raise
        self.last_change = self.keep_moves(moved) if self.keep_moves is not None else None
        return f"moved to the Trash: {', '.join(paths)}"

    def _relocate(self, action: str, source: str, destination: str, moves: list[dict[str, str]] | None = None) -> str:
        """
        Move or copy files and folders inside the working directory, all of them or none.

        Each destination must be a new name. Nothing may become more open than it was, so the model cannot make a file
        visible by changing its name or folder: a table named ``.txt`` would go from structure only to masked text.

        :param action: ``move`` or ``copy``
        :param source: the file or folder, relative to the working directory
        :param destination: the new path, with the final name
        :param moves: several ``{"source": ..., "destination": ...}`` at once, instead of the two above
        :return: a short message
        :raises ToolError: if the arguments are not one pair or a list of pairs, two of them overlap, one is refused by
            ``_check_relocation``, or the user denies
        """
        # one pair, or a list of them, never both
        if moves is None:
            requested = [(source, destination)]
        elif source or destination or not isinstance(moves, list) or not moves:
            raise ToolError("give source and destination, or a list of moves")
        elif not all(isinstance(item, dict) and set(item) == {"source", "destination"} for item in moves):
            raise ToolError("each move needs a source and a destination")
        else:
            requested = [(str(item["source"]), str(item["destination"])) for item in moves]
        if not all(old and new for old, new in requested):
            raise ToolError("give a source and a destination")

        # check everything before anything changes, then that no two of them touch each other
        checked = [self._check_relocation(action, old, new) for old, new in requested]
        self._reject_overlaps([origin for origin, _, _ in checked])
        self._reject_overlaps([target for _, target, _ in checked])

        # ask the user once for all of them
        lines = []
        for (old, new), (origin, _, pairs) in zip(requested, checked):
            count = sum(item.is_file() for item, _ in pairs)
            folder = f"\n  a folder with {count} files" if origin.is_dir() else ""
            lines.append(f"{action} {old}\n  to {new}{folder}")
        label = f"{requested[0][0]} -> {requested[0][1]}" if len(requested) == 1 else f"{len(requested)} items"
        if not self.confirm(action, label, "\n".join(lines)):
            raise ToolError(f"user denied the change: nothing was {RELOCATE_DONE[action]}")

        # what code wrote keeps its mark under the new name
        for _, _, pairs in checked:
            for old_path, new_path in pairs:
                for results in (self._data_results, self._code_results, self._unseen_results):
                    if self._name(old_path) in results:
                        results.add(self._name(new_path))

        # do it; if one fails, undo the ones already done
        done: list[tuple[Path, Path]] = []
        try:
            for origin, target, _ in checked:
                target.parent.mkdir(parents=True, exist_ok=True)
                done.append((origin, target))
                if action == "move":
                    shutil.move(origin, target)
                elif origin.is_dir():
                    shutil.copytree(origin, target)
                else:
                    shutil.copy2(origin, target)
        except OSError:
            self._roll_back(action, done)
            raise
        if self.keep_moves is not None:
            self.last_change = self.keep_moves([(old if action == "move" else None, new) for old, new in done])
        return "\n".join(f"{RELOCATE_DONE[action]} {old} to {new}" for old, new in requested)

    def _check_relocation(
        self, action: str, source: str, destination: str
    ) -> tuple[Path, Path, list[tuple[Path, Path]]]:
        """
        Check one move or copy, without changing anything.

        :param action: ``move`` or ``copy``
        :param source: the file or folder, relative to the working directory
        :param destination: the new path, with the final name
        :return: the resolved source and destination, and the pairs of ``_relocation_pairs``
        :raises ToolError: if a path is outside the root or hidden, a placeholder is unknown, the source is a link, the
            destination exists, is inside the source or is more open than it, a path to change is protected, or a
            folder holds something that cannot be moved
        """
        # unresolved placeholders would end up in the name of a file as they are
        self._reject_placeholders("changed", source, destination)

        # the source is something the model may know about; links are not followed, so no one can move their target
        origin = self._resolve(source)
        if (self.root / source).is_symlink():
            raise ToolError(f"links are not followed: {source}")
        if origin == self.root:
            raise ToolError("the project folder itself cannot be moved or copied")

        # the destination is a new name outside the source
        target = self._resolve(destination, must_exist=False)
        if target.exists():
            raise ToolError(f"already exists: {destination}")
        if target.is_relative_to(origin):
            raise ToolError("a folder cannot go inside itself")

        # every path that changes place is checked, the folder and what it holds
        return origin, target, self._relocation_pairs(action, origin, target)

    @staticmethod
    def _reject_overlaps(paths: list[Path]) -> None:
        """
        Refuse a list where one path is another one or is inside it.

        :param paths: the resolved paths
        :return: nothing
        :raises ToolError: if two of them overlap
        """
        # sorted by parts, a path comes right before what is inside it
        ordered = sorted(paths, key=lambda path: path.parts)
        if any(second.is_relative_to(first) for first, second in itertools.pairwise(ordered)):
            raise ToolError("the same path, or one inside another, is given twice")

    @staticmethod
    def _roll_back(action: str, done: list[tuple[Path, Path]]) -> None:
        """
        Undo the moves or copies of a list that could not be finished.

        :param action: ``move`` or ``copy``
        :param done: the source and destination of what was started, in order
        :return: nothing
        """
        # a moved entry goes back; a copy that was just made, maybe in part, is removed
        for origin, target in reversed(done):
            if action == "move":
                if target.exists() and not origin.exists():
                    shutil.move(target, origin)
            elif target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            else:
                target.unlink(missing_ok=True)

    @staticmethod
    def _contents(folder: Path) -> list[Path]:
        """
        List everything inside a folder, noise folders too.

        :param folder: a file or a folder
        :return: the files and folders below it, none for a file
        """
        # links are listed, never followed
        return [Path(parent) / name for parent, folders, names in os.walk(folder) for name in folders + names]

    def _relocation_pairs(self, action: str, origin: Path, target: Path) -> list[tuple[Path, Path]]:
        """
        List what a move or a copy changes, and refuse it when one of those paths may not change place.

        :param action: ``move`` or ``copy``
        :param origin: the resolved source
        :param target: the resolved destination
        :return: the old and the new path of the source and of everything inside it
        :raises ToolError: if something inside is hidden or a link, a path to change is protected, or a new path is
            more open than the old one
        """
        # walk the whole folder, noise folders too, since all of it moves
        pairs = [(item, target / item.relative_to(origin)) for item in [origin, *self._contents(origin)]]
        for old, new in pairs:
            # the answer for a hidden file and for a link is the same, and names neither
            if old.is_symlink() or self._level(old) == Level.HIDDEN:
                raise ToolError("this folder cannot be moved or copied as a whole: do it file by file")

            # a protected file cannot be moved away, and nothing can be put in a protected place
            if action == "move":
                self._reject_protected(old)
            self._reject_protected(new)
            if self._level(new) > self._level(old):
                raise ToolError(
                    "the destination is more open than the source: choose a name or folder at the same level"
                )
        return pairs

    def git(
        self, action: str, path: str = "", message: str = "", count: str = str(DEFAULT_GIT_LOG), staged: bool = False
    ) -> str:
        """
        Run one of the few git actions of the model, showing only what its level allows.

        :param action: ``status``, ``log``, ``diff`` and ``fetch``; with a confirmation also ``pull`` and ``commit``
        :param path: the file or folder for ``diff``, ``log`` and ``commit``; empty for the whole project
        :param message: the commit message, for ``commit``
        :param count: how many commits ``log`` shows
        :param staged: for ``diff``, show the staged changes instead of the others
        :return: the result as text, without the files that are hidden from the model
        :raises ToolError: if the action is unknown or not allowed here, git fails, or the user denies
        """
        # only the actions of this session exist
        if action not in self._git_actions():
            raise ToolError(f"unknown git action '{action}'; use one of: {', '.join(self._git_actions())}")
        target = self._git_target(path)

        # git reports its failures as ValueError, with the first line of its message
        try:
            if action == "status":
                return self._git_status()
            if action == "log":
                return self._git_log(target, count)
            if action == "diff":
                return self._git_diff(target, staged)
            if action == "fetch":
                self._git.fetch()
                return "fetched what is new on the remote"
            if action == "pull":
                return self._git_pull()
            return self._git_commit(target, message)
        except ValueError as error:
            raise ToolError(str(error)) from error

    def _git_target(self, path: str) -> str:
        """
        Check the path given to git and write it as git wants it.

        :param path: a file or folder, relative to the working directory, or an empty text for all of it
        :return: the path relative to the root with ``/``, or an empty text for the whole project
        :raises ToolError: if the path is outside the root or hidden from the model
        """
        # a path that may be deleted need not exist, but a hidden one is never named
        if not path or path == ".":
            return ""
        self._reject_placeholders("changed", path)
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root):
            raise ToolError(f"path outside the working directory: {path}")
        if self._level(resolved) == Level.HIDDEN:
            self.withheld[Level.HIDDEN] += 1
            raise ToolError(f"no such file or directory: {path}")
        return resolved.relative_to(self.root).as_posix()

    def _git_status_of_repo(self) -> dict[str, Any]:
        """
        Read the status of the repository.

        :return: the status of git, see ``Git.status``
        :raises ToolError: if the folder is not a repository any more
        """
        # the repository may have been removed since the tool was offered
        status = self._git.status()
        if not status.get("repo"):
            raise ToolError("this folder is not a git repository")
        return status

    def _git_changes(self, status: dict[str, Any], key: str, target: str) -> list[dict[str, str]]:
        """
        List the changed files under a path, without those hidden from the model.

        :param status: the status of git
        :param key: ``staged`` or ``changes``, as in the status of git
        :param target: the path from ``_git_target``
        :return: the entries of the status, each with ``path`` and ``state``
        """
        # a hidden file is counted and left out, so not even its name is shown
        found = []
        for item in status[key]:
            if target and item["path"] != target and not item["path"].startswith(target + "/"):
                continue
            if self._level(self.root / item["path"]) == Level.HIDDEN:
                self.withheld[Level.HIDDEN] += 1
                continue
            found.append(item)
        return found

    def _git_status(self) -> str:
        """
        Describe the branch and the changed files.

        :return: the branch, how far it is from the remote, and the staged and unstaged files that are not hidden
        """
        # the branch line first, then the two lists with the name of each state
        status = self._git_status_of_repo()
        lines = [f"branch {status['branch']}" + self._distance(status["ahead"], status["behind"])]
        for title in ("staged", "changes"):
            items = self._git_changes(status, title, "")
            if items:
                lines.append(f"{title}:")
                lines += [f"  {STATE_NAMES.get(item['state'], item['state'])} {item['path']}" for item in items]
        return "\n".join(lines) if len(lines) > 1 else lines[0] + "\nno changes to show"

    @staticmethod
    def _distance(ahead: int, behind: int) -> str:
        """
        Write how far a branch is from its remote.

        :param ahead: commits the branch has and the remote has not
        :param behind: commits the remote has and the branch has not
        :return: for example `` (ahead 1, behind 2)``, or an empty text when both are zero
        """
        # nothing to say when the branch is level with the remote
        return f" (ahead {ahead}, behind {behind})" if ahead or behind else ""

    def _git_log(self, target: str, count: str) -> str:
        """
        List the latest commits, with no author and no file names.

        :param target: the path to follow, or an empty text
        :param count: how many, as text, at most ``MAX_GIT_LOG``
        :return: one line per commit, or a note when there is none
        :raises ToolError: if ``count`` is not a number
        """
        # the number is cut to the limit, not refused
        try:
            number = min(max(int(count), 1), MAX_GIT_LOG)
        except (TypeError, ValueError):
            raise ToolError("count must be a number") from None
        return "\n".join(self._git.log(number, target)) or "no commits"

    def _git_diff(self, target: str, staged: bool) -> str:
        """
        Show the changes of the files the model may see.

        A file that is only described (level 2) is named without its lines; a hidden one is not named. The text is
        masked like any result, and only its secrets when every file shown is level 4.

        :param target: the path to look at, or an empty text for all of them
        :param staged: true for the staged changes
        :return: the diffs, cut when long, or a note when there is nothing to show
        """
        # one section per file, by the level of the file
        sections: list[str] = []
        only_secrets: list[bool] = []
        status = self._git_status_of_repo()
        for item in self._git_changes(status, "staged" if staged else "changes", target):
            level = self._level(self.root / item["path"])
            if level == Level.STRUCTURE:
                self.withheld[Level.STRUCTURE] += 1
                sections.append(f"{item['path']}: changed (structure only, the lines are not shown)")
                continue
            if item["path"] in self._unseen_results:
                sections.append(f"{item['path']}: written by code, `read` it first")
                continue
            only_secrets.append(self._only_secrets(self.root / item["path"]))
            sections.append(f"diff {item['path']}\n" + self._git.diff(item["path"], staged, item["state"] == "?"))

        # level 4 alone keeps its text clear except the secrets; anything else is masked in full
        self.last_secrets_only = bool(only_secrets) and all(only_secrets)
        text = "\n".join(sections) or "no changes to show"
        if len(text) > MAX_READ_CHARS:
            return text[:MAX_READ_CHARS] + f"\n... truncated, {len(text) - MAX_READ_CHARS} more characters"
        return text

    def _git_pull(self) -> str:
        """
        Bring in the remote changes of the current branch, after the user confirms.

        :return: a short message
        :raises ToolError: if the user denies
        """
        # the files of the folder change, so the user decides
        status = self._git_status_of_repo()
        preview = f"git pull --ff-only\nbranch {status['branch']}{self._distance(status['ahead'], status['behind'])}"
        if not self.confirm("git", "pull", preview):
            raise ToolError("user denied the action: nothing was done")
        self._git.pull()
        return "pulled the remote changes"

    def _git_commit(self, target: str, message: str) -> str:
        """
        Stage the changed files under a path that the model may see, and commit them, after the user confirms.

        What was staged before is committed too, and the user sees it in the question. A hidden file is never staged,
        and one that is staged already stops the commit.

        :param target: the path to commit, or an empty text for all of it
        :param message: the commit message
        :return: the short hash of the commit and how many files it holds
        :raises ToolError: if there is nothing to commit, a hidden file is staged or something is staged outside the
            folder, the message is empty or has an unknown placeholder, or the user denies
        """
        # the message goes into the history as it is written, so it needs no unknown placeholder
        if not message.strip():
            raise ToolError("write a commit message")
        self._reject_placeholders("committed", message)

        # a hidden file already in the index would be committed with the rest
        status = self._git_status_of_repo()
        if any(self._level(self.root / item["path"]) == Level.HIDDEN for item in status["staged"]):
            raise ToolError("a hidden file is staged: take it out of the commit first")
        if self._git.staged_outside():
            raise ToolError("something outside this folder is staged: commit it yourself first")
        staged = [item["path"] for item in self._git_changes(status, "staged", "")]
        wanted = [item["path"] for item in self._git_changes(status, "changes", target)]
        files = sorted({*staged, *wanted})
        if not files:
            raise ToolError("nothing to commit")

        # the user sees the message and every file that goes in
        preview = f"{message}\n\n" + "\n".join(f"  {path}" for path in files)
        if not self.confirm("git", "commit", preview):
            raise ToolError("user denied the action: nothing was done")
        self._git.stage(wanted)
        return f"committed {self._git.commit(message)}: {len(files)} file(s)"

    def bash(self, command: str, data: bool = False) -> str:
        """
        Run a shell command in the sandbox, after the user confirms.

        :param command: the command line, already unmasked
        :param data: true when the command works on the data files, see ``_run``
        :return: what the model may know about the run, see ``_run``
        :raises ToolError: if the command is not acceptable, the user denies or the sandbox is not available
        """
        # the same path as every code the model writes
        return self._run("bash", command, lambda **options: run_shell(command, self.root, **options), data)

    def python(self, script: str, data: bool = False) -> str:
        """
        Run a Python script in the sandbox, after the user confirms.

        :param script: the source code, already unmasked
        :param data: true when the script works on the data files, see ``_run``
        :return: what the model may know about the run, see ``_run``
        :raises ToolError: if the script is not acceptable, the user denies or the sandbox is not available
        """
        # the interpreter reads the code from the command line, so no file is left behind
        return self._run(
            "python",
            script,
            lambda **options: run_sandboxed([sys.executable, "-c", script], self.root, **options),
            data,
        )

    def _save_copy(self, file: Path) -> None:
        """
        Keep a copy of a file before it changes, so the user can undo.

        :param file: the resolved file
        :return: nothing
        """
        # without a hook there is nothing to keep
        self.last_change = self.before_change(file) if self.before_change is not None else None

    def _run(self, name: str, code: str, runner: Callable[..., SandboxResult], data: bool = False) -> str:
        """
        Confirm and run code in the sandbox, show the full output to the user and describe it to the model.

        :param name: ``bash`` or ``python``
        :param code: the command or the script, in clear text
        :param runner: runs the code given ``denied_paths`` and, with structure-only files, ``write_allow``
        :param data: whether the code works on the structure-only files. When it does not, those files cannot even be
            opened, so what the code prints cannot hold their values and the model gets the output. Only the literal
            value ``True`` counts, so a mistaken argument never opens the data
        :return: the output of the run, or a description of it without any value when tables must not leave
        :raises ToolError: if the code is empty or has a placeholder, the user denies, or the sandbox is not available
        """
        # unresolved placeholders would run as they are, and an empty command does nothing
        self._reject_placeholders("run", code)
        if not code.strip():
            raise ToolError(f"empty {name} input")

        # the user decides on the whole code, and is told when it may read the data files
        guarded = self._has_level(Level.STRUCTURE)
        works_on_data = guarded and data is True
        preview = f"# works on your data files: its output stays on this computer\n{code}" if works_on_data else code
        if not self.confirm("run", name, preview):
            raise ToolError("user denied the command: nothing was run")

        # without the data flag the structure-only files are closed to the code, like the level 1 ones; no code creates
        # a level 1 file, such as a `.git` folder whose settings would make git run a command outside the sandbox
        options: dict[str, Any] = {
            "denied_paths": self._secret_paths(),
            "write_deny": self._hidden_write_denials(),
            "cancel": self.cancel,
        }
        if guarded and not works_on_data:
            options["denied_paths"] = options["denied_paths"] + self._structure_paths()

        # with the data flag the code may write only data files, so no value can land in a file the model reads, and new
        # ones only under a name written in the code, so no value can be a name; the originals are copied first, so the user can refuse what the code did to them
        existing: set[str] = set()
        snapshot: dict[str, bytes] = {}
        if works_on_data:
            snapshot = self._snapshot_data()
            names = self._new_data_names(code)
            options["write_allow"] = self._data_write_filters(names) + [glob_filter(self.root, TEMP_WRITE_GLOB)]
            options["write_deny"] = self._data_write_denials(set(snapshot), names)
            existing = {entry["path"] for entry in classify_tree(self.rules, self.root) if not entry["is_dir"]}

        # the protected paths are closed to the code in every case, and the filters win over the allowances
        denials = self._protected_denials()
        if denials:
            options["write_deny"] = options.get("write_deny", []) + denials

        # run it; without the sandbox nothing runs
        try:
            result = runner(**options)
        except SandboxUnavailableError as error:
            raise ToolError("the sandbox is not available on this computer: nothing was run") from error
        except UnsafeWorkdirError as error:
            raise ToolError(f"{error}: nothing was run") from error

        # a stop request killed the command: nothing it printed is used
        if result.cancelled:
            raise ToolError("stopped by the user")

        # temporary files left by the code are removed, then the user is shown what changed in the data
        review = ""
        if works_on_data:
            self._remove_temp_leftovers(result, existing)
            review = self._review_data_changes(snapshot)

        # files the command created are the agent's own results: it may rewrite them, the user's originals stay read-only
        self._agent_files |= {changed for changed in result.changed_files if changed not in existing}

        # what the code wrote may hold what it read, in a form that is not recognized
        reads_masked = not works_on_data and self._has_level(Level.MASKED)
        if works_on_data:
            self._data_results |= set(result.changed_files)
        elif reads_masked:
            self._code_results |= set(result.changed_files)
            self._unseen_results |= set(result.changed_files)

        # the user always sees the whole output, the model only what the level allows
        tables, hidden = self._refused_files(result, structure_closed=guarded and not works_on_data)
        if self.show_local is not None:
            names = ", ".join([f"{path} (level 2)" for path in tables] + [f"{path} (level 1)" for path in hidden])
            reason = REFUSAL_FOR_USER.format(names=names) if names else ""
            self.show_local(f"output of {name}", reason + _full_output(result))

        # the pictures are for the user only; the model is told how many, never their names, which could hold values
        if result.images and self.show_images is not None:
            self.show_images(result.images)

        # a write to a file that is not data means the profile did not hold: report it and reveal nothing
        stray = self._stray_writes(result) if works_on_data else []
        if stray:
            return self._describe_stray_writes(stray)
        withhold = works_on_data or (reads_masked and not self._release_output(name, result))
        description = self._describe_run(result, works_on_data, withhold)
        if result.images:
            shown = "shown to the user" if self.show_images is not None else "not shown: only the app displays them"
            description += f"\npictures: {shown}"

        # the model learns why a file was closed; the structure-only ones come first, as it can open them, and the hidden
        # ones are never named back
        notes = [STRUCTURE_REFUSAL_NOTE.format(names=", ".join(tables))] if tables else []
        notes += [HIDDEN_REFUSAL_NOTE] if hidden else []
        return "\n".join([description, *notes] + ([review] if review else []))

    def _release_output(self, name: str, result: SandboxResult) -> bool:
        """
        Ask the user whether what a command printed may go to the model.

        The masker reads the text as it is written: a script can encode a name, or put a sign between its letters, and
        only a person sees that the text is not what it should be.

        :param name: ``bash`` or ``python``
        :param result: the result of the run
        :return: true when it may go, also when nothing was printed
        """
        # an empty output needs no question
        if not (result.stdout.strip() or result.stderr.strip()):
            return True
        return self.confirm("output", name, _full_output(result))

    def _snapshot_data(self) -> dict[str, bytes]:
        """
        Copy the structure-only files in memory before code may change them.

        :return: the bytes of each file, by path; files past ``MAX_SNAPSHOT_BYTES`` in total are left out
        """
        # the copies never leave the process; a file that does not fit stays read-only for the code
        copies: dict[str, bytes] = {}
        total = 0
        for entry in classify_tree(self.rules, self.root):
            if entry["is_dir"] or entry["level"] != Level.STRUCTURE:
                continue
            file = self.root / entry["path"]
            size = file.stat().st_size
            if total + size > MAX_SNAPSHOT_BYTES:
                continue
            copies[entry["path"]] = file.read_bytes()
            total += size
        return copies

    def _remove_temp_leftovers(self, result: SandboxResult, existing: set[str]) -> None:
        """
        Delete the temporary files that the code created and left behind, so no value stays in a readable file.

        :param result: the result of the run; its list of changed files loses the removed ones
        :param existing: the files that existed before the run
        :return: nothing
        """
        # only new files with the temporary suffix; anything else is judged by the usual checks
        left = [name for name in result.changed_files if name.endswith(".tmp") and name not in existing]
        for name in left:
            (self.root / name).unlink(missing_ok=True)
        result.changed_files = [name for name in result.changed_files if name not in left]

    def _review_data_changes(self, snapshot: dict[str, bytes]) -> str:
        """
        Show the user what the code changed in the data files, and keep the copies so the user can undo it.

        The user already allowed the code, so the change is not asked again.

        :param snapshot: the copies taken before the run
        :return: for the model, which files changed; empty when nothing changed
        """
        # compare each original with its copy
        changed = []
        for name, before in snapshot.items():
            file = self.root / name
            after = file.read_bytes() if file.exists() else None
            if after != before:
                changed.append((name, before, after))
        if not changed:
            return ""

        # the user sees the real lines, the model only which files changed: the code could write a value as a count
        diff_lines = [line for change in changed for line in _data_diff(*change)]
        names = [name if after is not None else f"{name} (deleted)" for name, _, after in changed]
        if len(diff_lines) > MAX_DATA_DIFF_LINES:
            diff_lines = diff_lines[:MAX_DATA_DIFF_LINES] + [f"... {len(diff_lines) - MAX_DATA_DIFF_LINES} more lines"]
        if self.show_local is not None:
            self.show_local("changes to the data files", "\n".join(diff_lines))

        # the copies of the changed files let the user undo the whole run
        if self.keep_copies is not None:
            self.last_change = self.keep_copies({self.root / name: before for name, before, _ in changed})
        return "\n".join(["data files changed:", *names, "the user sees the changed lines and can undo them"])

    def _new_data_names(self, code: str) -> list[str]:
        """
        List the names that a run may give to new data files: written in full in the code, in a data format.

        :param code: the command or the script
        :return: at most ``MAX_NEW_NAMES`` names, without their folder
        """
        # words such as ``csv.reader`` look like names, but have no data format
        folders = [entry["path"] for entry in classify_tree(self.rules, self.root) if entry["is_dir"]]
        places = [PurePosixPath(), *map(PurePosixPath, folders)]
        names = [
            name
            for name in _names_in_code(code)
            if any(self.rules.classify_path(place / name).level == Level.STRUCTURE for place in places)
        ]
        return names[:MAX_NEW_NAMES]

    def _data_write_filters(self, new_names: list[str]) -> list[str]:
        """
        Build the sandbox filters of the files that a command may write with structure-only files: data files only.

        The data files that exist, and new ones with a data name that is written in full in the code. Level 1 paths are
        never allowed, because they are denied after the allowances. A glob or a name that cannot be written as a
        filter is left out, which only makes the restriction stricter.

        :param new_names: the names a new data file may have
        :return: the SBPL filters
        """
        # the files that are there
        filters = [literal_filter(file) for file in self._structure_paths()]

        # a new one must match a data glob and have one of the names
        globs = [glob_filter(self.root, glob, anchored) for glob, anchored in data_write_globs(self.rules)]
        names = [glob_filter(self.root, name) for name in new_names]
        globs, names = ([item for item in found if item is not None] for found in (globs, names))
        if names:
            filters.append(f"(require-all (require-any {' '.join(globs)}) (require-any {' '.join(names)}))")
        return filters

    def _hidden_write_denials(self) -> list[str]:
        """
        Build the sandbox filters of the level 1 names, which no code may create or change, even when they do not exist.

        Programs that run outside the sandbox read some of these files and act on them: ``git`` runs the commands named
        in ``.git/config``, this program reads its rules from ``.ombria.toml``, and many tools load ``.env`` files.
        The existing level 1 paths are denied in full anyway; these filters stop the code from creating them.

        :return: the SBPL filters to deny: the default globs at any depth, and the user's level 1 globs from the root
        """
        # the default globs float as the classification applies them; a glob that cannot be written is left out
        globs = [(glob, False) for glob in DEFAULT_SECRET_GLOBS]
        globs += [(rule.glob, True) for rule in self.rules.path_rules if rule.level == Level.HIDDEN]
        filters = [glob_filter(self.root, glob, anchored) for glob, anchored in globs]
        return [item for item in filters if item is not None]

    def _data_write_denials(self, open_originals: set[str], new_names: list[str]) -> list[str]:
        """
        Build the sandbox filters of the files that look like data but must not be written with structure-only files.

        These are the files with a level 1 name (``*secret*``, ``.env*`` and the other default globs, even when they
        do not exist yet), the existing files with a data format that the user assigned to another level, and the
        structure-only files that the agent did not create itself. The filters come after the allowances, so they win.

        :param open_originals: structure-only originals that the code may change, because a copy of them was taken
        :param new_names: the names a new data file may have
        :return: the SBPL filters to deny
        """
        # the level 1 names, which no code may write
        filters = self._hidden_write_denials()

        # a new data file in a folder the user opened to the model would be read from there
        entries = classify_tree(self.rules, self.root)
        folders = [PurePosixPath(), *(PurePosixPath(entry["path"]) for entry in entries if entry["is_dir"])]
        if any(rule.level > Level.STRUCTURE for rule in self.rules.path_rules):
            places = [folder / name for folder in folders for name in new_names]
            filters += [
                literal_filter(self.root / place)
                for place in places
                if self.rules.classify_path(place).level > Level.STRUCTURE
            ]

        # existing files that a data glob would allow but that the user moved to another level
        data_globs = [*data_write_globs(self.rules), (TEMP_WRITE_GLOB, False)]
        for entry in entries:
            parts = PurePosixPath(entry["path"]).parts
            if entry["is_dir"] or entry["level"] == Level.HIDDEN:
                continue

            # a structure-only original is the user's: code may read it but never change or delete it
            if entry["level"] == Level.STRUCTURE:
                protected = entry["path"] not in self._agent_files and entry["path"] not in open_originals
            else:
                protected = any(match_depth(parts, glob, anchored) for glob, anchored in data_globs)
            if protected:
                filters.append(literal_filter(self.root / entry["path"]))
        return [item for item in filters if item is not None]

    def _stray_writes(self, result: SandboxResult) -> list[str]:
        """
        List the files a command changed that are not data files, when the folder has structure-only files.

        :param result: the result of the sandbox
        :return: the changed files that are not level 2, or nothing when the folder has no structure-only file
        """
        # without structure-only files any file may be written, with them only data files
        if not self._has_level(Level.STRUCTURE):
            return []
        return [name for name in result.changed_files if self.rules.classify_path(name).level != Level.STRUCTURE]

    def _describe_stray_writes(self, stray: list[str]) -> str:
        """
        Describe a run that wrote non-data files with structure-only files, without its output or the content of the files.

        :param stray: the changed files that are not data
        :return: a note without names or numbers; the user is told on this computer
        """
        # the user sees what happened, the model only that it did
        message = "blocked/unexpected write to non-data files"
        if self.show_local is not None:
            self.show_local("blocked write", f"{message}: {', '.join(stray)}")
        self.withheld[Level.STRUCTURE] += 1
        return message

    def _refused_files(self, result: SandboxResult, structure_closed: bool) -> tuple[list[str], list[str]]:
        """
        Find the files the code could not open because of their level, when the output shows a refused access to them.

        Without this the output only says "Operation not permitted", which does not tell a file the user hid from a
        structure-only file that opens with the data flag, nor either of them from a fault.

        :param result: the result of the sandbox
        :param structure_closed: whether the structure-only files were closed to the code
        :return: the structure-only files and the hidden ones that the output names
        """
        # nothing to explain when no access was refused
        output = f"{result.stdout}\n{result.stderr}"
        if not REFUSED_ACCESS.search(output):
            return [], []

        # a closed path counts when the output names it, alone or as the folder of a file below it
        def named(relative: str) -> bool:
            return re.search(rf"(?<![\w.-]){re.escape(relative)}(?![\w.-])", output) is not None

        # the structure-only files are open when the code works on the data
        found = [entry for entry in classify_tree(self.rules, self.root) if named(entry["path"])]
        tables = [entry["path"] for entry in found if entry["level"] == Level.STRUCTURE and not entry["is_dir"]]
        hidden = [entry["path"] for entry in found if entry["level"] == Level.HIDDEN]
        return tables if structure_closed else [], hidden

    def _structure_paths(self) -> list[Path]:
        """
        List the structure-only files of the working folder.

        :return: their paths, to deny to the code that does not work on the data
        """
        # only files: the folders that hold them stay open
        entries = classify_tree(self.rules, self.root)
        return [self.root / e["path"] for e in entries if e["level"] == Level.STRUCTURE and not e["is_dir"]]

    def _secret_paths(self) -> list[Path]:
        """
        List what a command must not touch: the level 1 paths of the working folder and the user's own folder.

        :return: the paths to deny
        """
        # classify_tree lists a level 1 folder without entering it, which is what the sandbox needs
        entries = classify_tree(self.rules, self.root)
        return [self.root / entry["path"] for entry in entries if entry["level"] == Level.HIDDEN] + self.private

    def _describe_run(self, result: SandboxResult, worked_on_data: bool, withhold: bool) -> str:
        """
        Describe a run for the model.

        :param result: the result of the sandbox
        :param worked_on_data: whether the code could read the structure-only files: then nothing it chose is told
        :param withhold: whether the output stays on this computer
        :return: the output, or whether the run finished, with the kind of error and the data files it wrote
        """
        # classify after the run, so that a table created by the command counts
        entries = [entry for entry in classify_tree(self.rules, self.root) if not entry["is_dir"]]
        changed = [name for name in result.changed_files if _entry_level(entries, name) not in (None, Level.HIDDEN)]
        timed_out = ["timed out: yes"] if result.timed_out else []

        # the code did not work on the data: the output is a tool result like any other, masked by the gateway, unless
        # the user kept it
        if not worked_on_data:
            lines = [f"exit code: {result.exit_code}", *timed_out]
            if withhold:
                lines.append("output withheld: the user kept it on this computer. Do not run code again to see it.")
            else:
                streams = (("stdout", result.stdout), ("stderr", result.stderr))
                lines += [f"{label}:\n{text}" for label, text in streams if text.strip()]
            return "\n".join(lines + ([f"changed files: {', '.join(changed)}"] if changed else []))

        # database mode: the exit code, the message of an error and the shape of a file are chosen by the code
        self.withheld[Level.STRUCTURE] += 1
        kind = error_kind(result.stderr)
        lines = [
            "result: " + ("finished" if result.exit_code == 0 else "failed") + (f" ({kind})" if kind else ""),
            *timed_out,
            (
                "output withheld: the user sees it on this computer, you never get it. Do not run code again to look at "
                "values: answer from the structure you already have, or write a file with the result and stop. "
                "To learn how a script is used, read its source."
            ),
        ]
        return "\n".join(lines + [f"{name}: {WRITTEN_BY_CODE}" for name in changed])

    @staticmethod
    def _reject_placeholders(effect: str, *texts: str) -> None:
        """
        Refuse texts that still hold a placeholder the masker cannot resolve, because it would end up on disk as it is.

        :param effect: what did not happen, for the message: ``written``, ``run``, ``changed`` or ``committed``
        :param texts: the arguments to check
        :return: nothing
        :raises ToolError: if one of the texts has an unknown placeholder
        """
        # only the labels of the masker count, see ``UNRESOLVED_PLACEHOLDER``
        for text in texts:
            if UNRESOLVED_PLACEHOLDER.search(text):
                raise ToolError(f"unknown placeholder in the arguments: nothing was {effect}, use only known ones")

    def _reject_protected(self, file: Path) -> None:
        """
        Refuse to change a protected path.

        :param file: the resolved path
        :return: nothing
        :raises ToolError: if the user protected the path in the project file
        """
        # the message names the path the model already knows and says nothing else
        if self.rules.is_protected(file.relative_to(self.root)):
            raise ToolError(f"protected by the user: {file.relative_to(self.root).as_posix()} cannot be changed")

    def _protected_denials(self) -> list[str]:
        """
        Build the sandbox filters of the protected paths, so the code the model runs cannot change or delete them.

        :return: the SBPL filters to deny, which also cover renaming and deleting
        """
        # the same globs and the same anchoring as ``Rules.is_protected``
        if not self.rules.protected:
            return []
        filters = [glob_filter(self.root, glob, anchored=True) for glob in self.rules.protected]

        # the folders that hold a protected file stay where they are, or it could be changed under another path
        entries = classify_tree(self.rules, self.root)
        protected = [self.root / entry["path"] for entry in entries if self.rules.is_protected(entry["path"])]
        return [item for item in filters if item is not None] + parent_filters(self.root, protected)

    def _writable(self, path: str, *texts: str) -> Path:
        """
        Check that a path may be changed and that the texts to write are acceptable.

        :param path: a path relative to the root
        :param texts: the texts that would go to disk
        :return: the resolved path, which may not exist yet
        :raises ToolError: if the path is a binary format, level 1, protected or outside the root, is a table hidden from
            the model, or a text is too long or still has a placeholder
        """
        # unresolved placeholders in the path or in the texts would end up on disk as they are
        self._reject_placeholders("written", path, *texts)
        for text in (path, *texts):
            if len(text) > MAX_WRITE_CHARS:
                raise ToolError(f"content too long: the limit is {MAX_WRITE_CHARS} characters")

        # a binary format cannot be rewritten from text
        if Path(path).suffix.lower() in BINARY_SUFFIXES:
            raise ToolError(f"binary format: cannot edit {Path(path).suffix.lower()} files directly")

        # level 1 and outside paths are refused; a file whose content the model does not see cannot be rewritten blind
        file = self._resolve(path, must_exist=False)
        self._reject_protected(file)
        if self._level(file) == Level.STRUCTURE:
            self.withheld[Level.STRUCTURE] += 1
            raise ToolError(f"the content is not visible at this level: change {path} with a script")
        return file

    def _ask(self, action: str, file: Path, old: str, new: str) -> None:
        """
        Ask the user to confirm a change, showing a clear text diff that stays on this computer.

        :param action: ``create``, ``overwrite`` or ``edit``
        :param file: the resolved file
        :param old: the current content, empty for a new file
        :param new: the content after the change
        :return: nothing
        :raises ToolError: if the user denies
        """
        # build a short unified diff
        name = str(file.relative_to(self.root))
        diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), "before", "after", lineterm="", n=2))
        if len(diff) > MAX_PREVIEW_LINES:
            diff = diff[:MAX_PREVIEW_LINES] + [f"... {len(diff) - MAX_PREVIEW_LINES} more lines"]

        # the preview goes only to the callback, never to the model
        if not self.confirm(action, name, "\n".join(diff)):
            raise ToolError("user denied the change: nothing was written")

    def _resolve(self, path: str, must_exist: bool = True) -> Path:
        """
        Resolve a path, following links, and make sure it stays inside the root.

        :param path: a path relative to the root, or absolute
        :param must_exist: whether the path must exist; False to resolve the target of a write
        :return: the resolved path
        :raises ToolError: if the path is outside the root, is level 1, or does not exist when it must
        """
        # resolve links and '..' before comparing with the root
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root):
            raise ToolError(f"path outside the working directory: {path}")

        # refuse paths that do not exist
        if must_exist and not resolved.exists():
            raise ToolError(f"no such file or directory: {path}")

        # level 1 paths do not exist for the model
        if self._level(resolved) == Level.HIDDEN:
            self.withheld[Level.HIDDEN] += 1
            raise ToolError(f"no such file or directory: {path}" if must_exist else f"cannot write to {path}")
        return resolved

    def _level(self, path: Path) -> Level:
        """
        Return the level of a path inside the root.

        :param path: a path below the root
        :return: its level
        """
        # the files of this program first, then by the name relative to the root
        if self._is_private(path):
            return Level.HIDDEN
        return self.rules.classify_path(path.relative_to(self.root)).level

    def _is_private(self, path: Path) -> bool:
        """
        Tell whether a path is the key or a file of this program, which the model never reads.

        :param path: an absolute path, resolved or not
        :return: True when it is one of ``private`` or inside one
        """
        # compare the path as given and as resolved, so a link into the folder of the key is caught too
        candidates = {path.absolute(), path.resolve()}
        return any(candidate.is_relative_to(private) for candidate in candidates for private in self.private)

    def _files(self, start: Path) -> list[Path]:
        """
        List the files to search, skipping hidden folders, big files and links that leave the root.

        :param start: a resolved file or directory
        :return: the files in a stable order
        """
        # a single file is searched as it is
        if start.is_file():
            return [start] if self._searchable(start) else []

        # walk the directory in order, without hidden folders and level 1 folders
        files: list[Path] = []
        for folder, subfolders, names in os.walk(start):
            subfolders[:] = sorted(
                name
                for name in subfolders
                if not name.startswith(".") and self._level(Path(folder) / name) != Level.HIDDEN
            )
            for name in sorted(names):
                candidate = (Path(folder) / name).resolve()
                if (
                    candidate.is_relative_to(self.root)
                    and candidate.is_file()
                    and candidate.stat().st_size <= MAX_GREP_FILE_BYTES
                    and self._searchable(candidate)
                ):
                    files.append(candidate)
        return files

    def _searchable(self, file: Path) -> bool:
        """
        Tell whether grep may look inside a file: not level 1, and not a table when tables must not leave.

        :param file: a resolved file below the root
        :return: True when it can be searched
        """
        # count the files that were skipped for protection
        level = self._level(file)
        hidden = level in (Level.HIDDEN, Level.STRUCTURE)
        if hidden:
            self.withheld[level] += 1
        return not hidden

    def _extract(self, file: Path, label: str) -> ExtractedDocument:
        """
        Extract a document, reusing the result while the file is unchanged.

        :param file: the resolved file
        :param label: the name to show in an error
        :return: the extracted document
        :raises ToolError: if the file cannot be read
        """
        # reuse the cached result when the modification time is the same
        modified = file.stat().st_mtime_ns
        cached = self._extracted.get(file)
        if cached is not None and cached[0] == modified:
            return cached[1]

        # extract, turning a failure into a message that never has file content
        try:
            document = extract_text(file)
        except ExtractionError as error:
            raise ToolError(f"cannot read {label}: {error}") from error
        self._extracted[file] = (modified, document)
        return document

    def _read_content(self, file: Path, label: str, with_header: bool = False, searchable_only: bool = False) -> str:
        """
        Read the text of a file: plain text as it is, documents and workbooks through the extractor.

        :param file: the resolved file
        :param label: the name to show in an error
        :param with_header: whether to put a header with the format and the warnings before an extracted text
        :param searchable_only: whether to refuse formats that are not searched (images and audio)
        :return: the text
        :raises ToolError: if the file is not text and cannot be extracted
        """
        # plain files and unknown binaries keep the text reader and its refusal
        suffix = file.suffix.lower()
        media = suffix in IMAGE_EXTENSIONS or suffix in AUDIO_EXTENSIONS
        if media and searchable_only:
            raise ToolError(f"not a text file: {label}")
        if suffix not in (*DOCUMENT_SUFFIXES, *WORKBOOK_SUFFIXES) and not media:
            return self._read_text(file, label)

        # the text of a document, or the sheets of a workbook as csv rows
        document = self._extract(file, label)
        body = document.text
        for sheet, rows in document.tables.items():
            buffer = io.StringIO()
            csv.writer(buffer, lineterminator="\n").writerows(rows)
            body += f"## sheet: {sheet}\n{buffer.getvalue()}"

        # add the format and the warnings when asked
        if not with_header:
            return body
        return "\n".join([f"[{'; '.join([document.kind, *document.warnings])}]", body])

    @staticmethod
    def _read_text(file: Path, label: str) -> str:
        """
        Read a file as UTF-8 text.

        :param file: the file to read
        :param label: the name to show in the error message
        :return: the text
        :raises ToolError: if the file is not text
        """
        # binary content is refused with a clear message
        try:
            data = file.read_bytes()
            if b"\0" in data:
                raise UnicodeDecodeError("utf-8", b"", 0, 1, "binary")
            return data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ToolError(f"not a text file: {label}") from error


def parse_arguments(raw: str) -> dict[str, Any]:
    """
    Parse the JSON arguments of a tool call.

    :param raw: the JSON text produced by the model
    :return: the arguments, or an empty dictionary when they are not a valid JSON object
    """
    # accept only a JSON object
    try:
        parsed = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}
