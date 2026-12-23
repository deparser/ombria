"""Read a data file from a script that runs on this computer: ``from ombria.formats import load``.

The values are typed Python values, so a script can add, group and compare them. This module never prints a value.
"""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ombria.formats.structure import JSON_SUFFIXES, LINES_SUFFIXES, SQLITE_SUFFIXES
from ombria.formats.tables import TableSchema, data_rows, infer_schema


class Table:
    """
    A table read lazily: the rows are converted one by one, so a large file never sits in memory.

    :ivar path: the table file
    :ivar sheet: the sheet of a workbook, or None for the first one
    :ivar schema: the schema that the values are converted with
    """

    def __init__(self, path: Path, schema: TableSchema, sheet: str | None = None) -> None:
        """
        Create a table over a file whose schema is known.

        :param path: the table file
        :param schema: its schema
        :param sheet: the sheet of a workbook, or None for the first one
        :return: nothing
        """
        # keep what is needed to read the rows again
        self.path = path
        self.schema = schema
        self.sheet = sheet

    @property
    def columns(self) -> list[str]:
        """
        List the column names.

        :return: the names, in order
        """
        # the names of the schema
        return self.schema.columns

    def __len__(self) -> int:
        """
        Count the data rows.

        :return: the number of rows, header excluded
        """
        # counted while the schema was inferred
        return self.schema.row_count

    def __iter__(self) -> Iterator[dict[str, Any]]:
        """
        Read the rows with typed values.

        :return: one dictionary per row, by column name; missing values are None
        :raises TableError: if a value does not have the type of its column
        """
        # convert each row with the schema, numbering the rows from one
        for number, cells in enumerate(data_rows(self.path, self.sheet), start=1):
            yield self.schema.convert_row(cells, number)


def load(path: str | Path, sheet: str | None = None) -> Any:
    """
    Open a data file: a table, a JSON document, a JSON lines file or a SQLite database.

    A relative path is resolved from the current directory, which is the working folder in the sandbox.

    :param path: the data file
    :param sheet: the sheet of a workbook, or None for the first one
    :return: a ``Table`` for csv, tsv, xlsx and xls (iterate over it to get the rows as dictionaries); the parsed data
        for json; a list of the parsed documents for jsonl; a read-only ``sqlite3.Connection`` whose rows are
        ``sqlite3.Row`` for a database
    :raises TableError: if a table file is not valid
    """
    # trees are parsed as they are, and a database is opened read only so a script cannot change it
    file = Path(path)
    suffix = file.suffix.lower()
    if suffix in JSON_SUFFIXES:
        return json.loads(file.read_text(encoding="utf-8-sig"))
    if suffix in LINES_SUFFIXES:
        return [json.loads(line) for line in file.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if suffix in SQLITE_SUFFIXES:
        connection = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        return connection

    # the schema is inferred with the same code as the description the model receives
    return Table(file, infer_schema(file, sheet), sheet)
