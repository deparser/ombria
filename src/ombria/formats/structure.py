"""Describe the structure of a data file without showing any value: JSON, JSON lines and SQLite.

Tables (csv, tsv, xlsx) are described by ``tables.py``. This module covers the formats that are trees or databases. The
description is built from counters only: names of fields, types, how often a field is present, lengths of arrays and the
shape of a string (a date, an email). A value is never stored in the counters, so it cannot reach the text; the keys of
an object whose keys are data (names, emails, ids) are dropped too.
"""

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

# The formats, by suffix: a document, documents one per line, and a database.
JSON_SUFFIXES = (".json",)
LINES_SUFFIXES = (".jsonl", ".ndjson")
SQLITE_SUFFIXES = (".sqlite", ".sqlite3", ".db")
STRUCTURE_SUFFIXES = (*JSON_SUFFIXES, *LINES_SUFFIXES, *SQLITE_SUFFIXES)

# Limits: a larger JSON file is not read, and an object with more distinct keys than this is a map.
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_FIXED_KEYS = 40

# The shape of a string worth naming; the first pattern that fits every string of a field is its format.
STRING_FORMATS = (
    ("date-time", re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")),
    ("date", re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}")),
    ("email", re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")),
    ("uuid", re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")),
    ("uri", re.compile(r"[a-z][a-z0-9+.-]*://\S+")),
)

# A key that looks like a value and not like the name of a field: it makes its object a map.
DATA_KEY = re.compile(r"\d+|[^@\s]+@[^@\s]+\.[^@\s]+|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|\d{4}-\d{2}-\d{2}")

TYPE_NAMES = {
    bool: "boolean",
    int: "integer",
    float: "number",
    str: "string",
    type(None): "null",
    dict: "object",
    list: "array",
}


class StructureError(Exception):
    """A file cannot be described. The message never contains a value of the file."""


class Node:
    """
    What is known about all the values found at one place of a document: only counts, never the values.

    :ivar seen: how many values were found here
    :ivar kinds: how many values of each JSON type
    :ivar formats: for strings, how many fit each format, and how many strings were looked at under ``""``
    :ivar keys: for objects, a child node by key name
    :ivar present: for objects, how many objects have each key
    :ivar items: for arrays, the node that merges every element
    :ivar lengths: the shortest and the longest array, or None
    :ivar objects: how many objects were found here
    """

    def __init__(self) -> None:
        """
        Start a place where nothing was found yet.

        :return: nothing
        """
        # counters only
        self.seen = 0
        self.kinds: Counter[str] = Counter()
        self.formats: Counter[str] = Counter()
        self.keys: dict[str, Node] = {}
        self.present: Counter[str] = Counter()
        self.items: Node | None = None
        self.lengths: tuple[int, int] | None = None
        self.objects = 0

    def add(self, value: Any) -> None:
        """
        Take one more value into account, with everything inside it.

        :param value: a parsed JSON value
        :return: nothing
        """
        # the type of the value, and then what is inside it
        self.seen += 1
        self.kinds[TYPE_NAMES.get(type(value), "string")] += 1
        if isinstance(value, dict):
            self._add_object(value)
        elif isinstance(value, list):
            self._add_array(value)
        elif isinstance(value, str):
            self._add_string(value)

    def _add_object(self, value: dict[str, Any]) -> None:
        """
        Count the keys of an object and look inside its values.

        :param value: the object
        :return: nothing
        """
        # one child node for each key, merged across all the objects found here
        self.objects += 1
        for key, child in value.items():
            self.keys.setdefault(key, Node()).add(child)
            self.present[key] += 1

    def _add_array(self, value: list[Any]) -> None:
        """
        Count the length of an array and look inside its elements.

        :param value: the array
        :return: nothing
        """
        # the elements share one node, and the lengths give a range
        low, high = self.lengths or (len(value), len(value))
        self.lengths = (min(low, len(value)), max(high, len(value)))
        self.items = self.items or Node()
        for element in value:
            self.items.add(element)

    def _add_string(self, value: str) -> None:
        """
        Count the formats that a string fits.

        :param value: the string, which is not kept
        :return: nothing
        """
        # how many strings, and how many fit each format
        self.formats[""] += 1
        for name, pattern in STRING_FORMATS:
            if pattern.fullmatch(value):
                self.formats[name] += 1

    @property
    def is_map(self) -> bool:
        """
        Tell whether the keys of the objects found here are data and not field names.

        :return: True when there are many distinct keys, or a key looks like a number, an email, an id or a date
        """
        # a record has a handful of fixed names; a map has as many keys as it has entries
        return len(self.keys) > MAX_FIXED_KEYS or any(DATA_KEY.fullmatch(key) for key in self.keys)

    def string_format(self) -> str:
        """
        Name the format that every string found here fits.

        :return: the format, or an empty text
        """
        # all the strings must fit, otherwise nothing is said
        return next((name for name, _ in STRING_FORMATS if self.formats[name] == self.formats[""] > 0), "")


def _merge(nodes: list[Node]) -> Node:
    """
    Merge the children of a map into one node, as if every entry had been found at the same place.

    :param nodes: the nodes of the entries
    :return: a node whose counters are the sum of the others
    """
    # counters add up, keys and elements merge recursively
    merged = Node()
    for node in nodes:
        merged.seen += node.seen
        merged.objects += node.objects
        merged.kinds.update(node.kinds)
        merged.formats.update(node.formats)
        merged.present.update(node.present)
        for key, child in node.keys.items():
            merged.keys[key] = _merge([merged.keys[key], child]) if key in merged.keys else child
        if node.items is not None:
            merged.items = _merge([merged.items, node.items]) if merged.items else node.items
        if node.lengths is not None:
            low, high = merged.lengths or node.lengths
            merged.lengths = (min(low, node.lengths[0]), max(high, node.lengths[1]))
    return merged


def _type_text(node: Node) -> str:
    """
    Write the types found at one place.

    :param node: the place
    :return: for example ``string`` or ``integer or null``; a date written in text says ``string (date)``
    """
    # every type, the ones that are not null first
    names = sorted(node.kinds, key=lambda name: (name == "null", name))
    named = [
        f"{name} ({node.string_format()})" if name == "string" and node.string_format() else name for name in names
    ]
    return " or ".join(named)


def _render(node: Node, name: str, parent: Node | None, depth: int) -> list[str]:
    """
    Write the lines that describe a place and everything below it.

    :param node: the place
    :param name: its name: a key, ``item`` for an element or ``value`` for the entry of a map
    :param parent: the object it is a key of, to say if it is optional; None elsewhere
    :param depth: how many levels are above it
    :return: the lines, indented by depth
    """
    # the type, whether the key may be missing, and the range of an array
    line = f"{'  ' * depth}{name}: {_type_text(node)}"
    if parent is not None and parent.present[name] < parent.objects:
        line += f" (absent in {parent.objects - parent.present[name]} of {parent.objects})"
    if node.lengths is not None:
        low, high = node.lengths
        line += f", {low} items" if low == high else f", {low} to {high} items"
    lines = [line]

    # an object lists its keys, or says that they vary when the keys are data
    if node.objects and node.keys:
        if node.is_map:
            lines.append(f"{'  ' * (depth + 1)}keys vary (they are data, not shown); every entry:")
            lines += _render(_merge(list(node.keys.values())), "value", None, depth + 2)
        else:
            for key, child in node.keys.items():
                lines += _render(child, key, node, depth + 1)

    # an array shows the structure of its elements
    if node.items is not None and node.items.seen:
        lines += _render(node.items, "item", None, depth + 1)
    return lines


def _read_json(path: Path, lines: bool) -> Node:
    """
    Read a JSON document, or the documents of a JSON lines file, into one node.

    :param path: the file
    :param lines: whether every line is a document
    :return: the node that merges what was found at the top
    :raises StructureError: if the file is too large or is not valid JSON; the message has no content
    """
    # a very large file is not loaded in memory
    if path.stat().st_size > MAX_JSON_BYTES:
        raise StructureError("the file is too large to describe")

    # one document, or one per non-empty line
    root = Node()
    try:
        with path.open(encoding="utf-8-sig") as handle:
            if lines:
                for text in handle:
                    if text.strip():
                        root.add(json.loads(text))
            else:
                root.add(json.load(handle))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise StructureError("not valid JSON") from error
    return root


def describe_json(path: Path) -> list[str]:
    """
    Describe a JSON or JSON lines file.

    :param path: the file
    :return: the lines of the description; they contain names of fields, never values
    :raises StructureError: if the file cannot be read as JSON
    """
    # one document per line is a stream of records, a document is a single value
    lines = path.suffix.lower() in LINES_SUFFIXES
    root = _read_json(path, lines)
    head = f"JSON lines: {root.seen} documents" if lines else "JSON document"
    return [f"{head}", *_render(root, "root", None, 0)]


def _quote(name: str) -> str:
    """
    Quote an SQL identifier.

    :param name: a table or column name
    :return: the name in double quotes
    """
    # a quote inside a name is doubled
    return '"' + name.replace('"', '""') + '"'


def describe_sqlite(path: Path) -> list[str]:
    """
    Describe a SQLite database: tables and views, columns with their declared types, keys and row counts.

    :param path: the database file
    :return: the lines of the description; they contain names and types, never values
    :raises StructureError: if the file cannot be opened as a database; the message has no content
    """
    # open read only, so describing can never change the file
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise StructureError("not a valid database") from error
    lines = ["SQLite database"]
    try:
        entries = connection.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
        ).fetchall()
        for name, kind in sorted(entries):
            lines += _describe_table(connection, name, kind)
    except sqlite3.Error as error:
        raise StructureError("not a valid database") from error
    finally:
        connection.close()
    return lines


def _describe_table(connection: sqlite3.Connection, name: str, kind: str) -> list[str]:
    """
    Describe one table or view of a database.

    :param connection: an open connection
    :param name: the table or view
    :param kind: ``table`` or ``view``
    :return: the lines: columns, primary key, foreign keys and the number of rows
    """
    # the number of rows, then every column with its declared type and constraints
    count = connection.execute(f"SELECT COUNT(*) FROM {_quote(name)}").fetchone()[0]
    lines = [f"{kind} {name}: {count} rows"]
    for _, column, declared, not_null, _, primary in connection.execute(f"PRAGMA table_info({_quote(name)})"):
        flags = ", primary key" * bool(primary) + ", not null" * bool(not_null)
        lines.append(f"  {column}: {declared or 'no declared type'}{flags}")

    # the links to other tables
    for _, _, target, source, destination, *_ in connection.execute(f"PRAGMA foreign_key_list({_quote(name)})"):
        lines.append(f"  foreign key {source} -> {target}.{destination}")
    return lines


def describe_structure(path: Path) -> list[str]:
    """
    Describe a data file that is not a table, choosing the reader by suffix.

    :param path: the file
    :return: the lines of the description
    :raises StructureError: if the format is not supported or the file is not valid
    """
    # databases and JSON have their own readers
    suffix = path.suffix.lower()
    if suffix in SQLITE_SUFFIXES:
        return describe_sqlite(path)
    if suffix in (*JSON_SUFFIXES, *LINES_SUFFIXES):
        return describe_json(path)
    raise StructureError("the structure of this format is not available yet")
