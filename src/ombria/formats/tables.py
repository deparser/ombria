"""Describe a table without showing it: dialect, Table Schema and row counts.

The schema follows the Frictionless "Table Schema" shape (fields with ``name``, ``type``, ``format``, ``decimalChar``,
``groupChar``, ``bareNumber``, plus ``missingValues`` and a ``dialect``). It is computed locally and automatically from
every row of the file, and it never contains a real value: no minimum, maximum, mean, distinct or frequent value.
"""

import codecs
import csv
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from functools import cache
from itertools import chain, islice, product
from pathlib import Path
from typing import Any, TextIO

# Opens the text of a table: a file, or a text kept in memory.
TextSource = Callable[[], TextIO]

# Formats that are tables: text ones are streamed, workbooks are read by the extractor.
TEXT_TABLE_SUFFIXES = (".csv", ".tsv")
WORKBOOK_SUFFIXES = (".xlsx", ".xls")
TABLE_SUFFIXES = (*TEXT_TABLE_SUFFIXES, *WORKBOOK_SUFFIXES)

# How much of a table is looked at: types are inferred from the first rows only, the rows are always all counted.
MAX_INFERENCE_ROWS = 200_000
HEADER_SAMPLE_ROWS = 1000
DIALECT_SAMPLE_ROWS = 200
ENCODING_CHUNK_BYTES = 1 << 20

# What the dialect may be: the encodings tried in order and the separators looked for.
ENCODINGS = ("utf-8", "cp1252", "latin-1")
DELIMITERS = (",", ";", "\t", "|")

# Tokens that mean "no value", compared in lowercase; the empty cell always does.
MISSING_TOKENS = frozenset({"n/d", "n/a", "-", "null", "nan"})

# Date formats, most likely first: with a day and a month that cannot be told apart the first one wins (Italian).
DATE_FORMATS = ("%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d")
TIME_FORMATS = ("%H:%M:%S", "%H:%M")
DATETIME_FORMATS = tuple(f"{day}{join}{hour}" for day, join, hour in product(DATE_FORMATS, " T", TIME_FORMATS))

# Boolean vocabularies, as ``(true, false)``, compared in lowercase.
BOOLEAN_PAIRS = (("true", "false"), ("yes", "no"), ("si", "no"), ("sì", "no"), ("vero", "falso"))

# Number formats as ``(decimal, group)``, most likely first (Italian), and the symbols that may surround a number.
NUMBER_SEPARATORS = ((",", "."), (".", ","))
AFFIX = re.compile(r"(?P<prefix>[€$£¥]\s?)?(?P<core>.*?)(?P<suffix>\s?[%€$£¥])?")


class TableError(Exception):
    """A table cannot be read or converted. The message never contains a value of the table."""


@dataclass
class Dialect:
    """
    How a text table is written.

    :ivar encoding: ``utf-8``, ``utf-8-sig`` (with a byte order mark), ``cp1252`` or ``latin-1``
    :ivar delimiter: the field separator
    :ivar quote_char: the character that quotes a field
    :ivar header: whether the first row holds the column names
    """

    encoding: str = "utf-8"
    delimiter: str = ","
    quote_char: str = '"'
    header: bool = True

    def to_dict(self) -> dict[str, Any]:
        """
        Describe the dialect in the Table Schema vocabulary.

        :return: ``delimiter``, ``quoteChar``, ``header`` and ``encoding``
        """
        # the names of the Table Schema dialect, plus the encoding
        return {
            "delimiter": self.delimiter,
            "quoteChar": self.quote_char,
            "header": self.header,
            "encoding": self.encoding,
        }


@dataclass
class Field:
    """
    One column: its name, its type and everything needed to write or read a value of that type.

    :ivar name: the column name
    :ivar type: ``string``, ``integer``, ``number``, ``boolean``, ``date``, ``datetime`` or ``time``
    :ivar format: a strftime pattern for dates and times, ``default`` otherwise
    :ivar decimal_char: the decimal separator of a number
    :ivar group_char: the thousands separator, empty when the column does not use one
    :ivar prefix: the symbol before a number (a currency), empty when none
    :ivar suffix: the symbol after a number (``%`` or a currency), empty when none
    :ivar ambiguous: whether the format was chosen between several that fit every value
    :ivar padded: whether days, months and hours are always written with two digits
    :ivar values: the ``(true, false)`` words of a boolean column
    """

    name: str
    type: str = "string"
    format: str = "default"
    decimal_char: str = "."
    group_char: str = ""
    prefix: str = ""
    suffix: str = ""
    ambiguous: bool = False
    padded: bool = True
    values: tuple[str, str] = ("true", "false")

    def to_dict(self) -> dict[str, Any]:
        """
        Describe the column as a Table Schema field.

        :return: the field, with only the properties that differ from the defaults
        """
        # name and type are always there
        described: dict[str, Any] = {"name": self.name, "type": self.type}

        # dates and times carry their pattern
        if self.format != "default":
            described["format"] = self.format
            if not self.padded:
                described["padded"] = False

        # numbers carry the separators and what surrounds them
        if self.type in ("integer", "number"):
            if self.type == "number" or self.group_char:
                described["decimalChar"] = self.decimal_char
            if self.group_char:
                described["groupChar"] = self.group_char
            if self.prefix or self.suffix:
                described.update({"bareNumber": False, "prefix": self.prefix, "suffix": self.suffix})

        # booleans carry their words, and a guess is marked
        if self.type == "boolean":
            described.update({"trueValues": [self.values[0]], "falseValues": [self.values[1]]})
        if self.ambiguous:
            described["ambiguous"] = True
        return described


@dataclass
class TableSchema:
    """
    The description of a table: its columns, how it is written and how many rows and empty cells it has.

    :ivar fields: the columns, in order
    :ivar dialect: how the file is written, or None for a table that was not read from a text file
    :ivar row_count: how many data rows the table has
    :ivar inferred_rows: how many of them the types were inferred from
    :ivar empty_counts: the empty or missing cells of each column, by column name, among the inferred rows
    :ivar missing_values: the texts that mean "no value", besides the empty cell
    :ivar header: whether the first row of the table holds the column names
    """

    fields: list[Field]
    dialect: Dialect | None = None
    row_count: int = 0
    inferred_rows: int = 0
    empty_counts: dict[str, int] = field(default_factory=dict)
    missing_values: list[str] = field(default_factory=list)
    header: bool = True

    @property
    def columns(self) -> list[str]:
        """
        List the column names.

        :return: the names, in order
        """
        # the names of the fields
        return [item.name for item in self.fields]

    def to_table_schema(self) -> dict[str, Any]:
        """
        Build the Table Schema of the table.

        :return: a dictionary with ``fields``, ``missingValues`` and, for a text table, ``dialect``
        """
        # the fields and the tokens that mean "no value"
        schema: dict[str, Any] = {
            "fields": [item.to_dict() for item in self.fields],
            "missingValues": ["", *self.missing_values],
        }

        # how the file is written
        if self.dialect is not None:
            schema["dialect"] = self.dialect.to_dict()
        return schema

    def convert_row(self, cells: list[str], row_number: int = 0) -> dict[str, Any]:
        """
        Turn the cells of a row into typed Python values.

        :param cells: the cells as text; a short row is completed with empty cells
        :param row_number: the position of the row, only used in an error
        :return: the values by column name: ``int``, ``Decimal``, ``bool``, ``date``, ``datetime``, ``time``, ``str``
            or None for a missing value
        :raises TableError: if a value does not have the type of its column; the value is not in the message
        """
        # convert every column, treating the missing tokens and the cells that are not there as no value
        missing = {token.lower() for token in self.missing_values}
        row: dict[str, Any] = {}
        for index, item in enumerate(self.fields):
            text = cells[index].strip() if index < len(cells) else ""
            if not text or text.lower() in missing:
                row[item.name] = None
                continue
            try:
                row[item.name] = _convert(item, text)
            except (ValueError, ArithmeticError) as error:
                raise TableError(f"row {row_number}, column {item.name}: the value does not have the type") from error
        return row


def _convert(item: Field, text: str) -> Any:
    """
    Convert one non-missing cell to the Python type of its column.

    :param item: the column
    :param text: the stripped cell
    :return: the typed value
    :raises ValueError: if the text does not match the type
    """
    # numbers: remove the symbols and the group separator, then use a dot for the decimals
    if item.type in ("integer", "number"):
        core = text.removeprefix(item.prefix.strip()).removesuffix(item.suffix.strip()).strip()
        core = core.replace(item.group_char, "") if item.group_char else core
        core = core.replace(item.decimal_char, ".")
        return int(core) if item.type == "integer" else Decimal(core)

    # booleans use the words of the column
    if item.type == "boolean":
        if text.lower() not in item.values:
            raise ValueError("not a boolean")
        return text.lower() == item.values[0]

    # dates and times use the pattern of the column
    if item.type in ("date", "datetime", "time"):
        parsed = datetime.strptime(text, item.format)
        return {"date": parsed.date, "datetime": lambda: parsed, "time": parsed.time}[item.type]()
    return text


@cache
def _number_pattern(decimal: str, group: str) -> re.Pattern[str]:
    """
    Build the pattern of a number written with some separators: no leading zeros, groups of three digits.

    :param decimal: the decimal separator
    :param group: the thousands separator
    :return: the compiled pattern
    """
    # a sign, an integer part (plain or grouped) and optional decimals
    whole = rf"(?:0|[1-9]\d{{0,2}}(?:{re.escape(group)}\d{{3}})+|[1-9]\d*)"
    return re.compile(rf"[+-]?{whole}(?:{re.escape(decimal)}\d+)?")


def _split_affix(cell: str) -> tuple[str, str, str]:
    """
    Separate a currency symbol or a percent sign from the rest of a cell.

    :param cell: the stripped cell
    :return: the prefix, the number part and the suffix
    """
    # the pattern always matches: every part is optional
    match = AFFIX.fullmatch(cell)
    return match.group("prefix") or "", match.group("core"), match.group("suffix") or ""


def _fits(candidate: tuple, cell: str) -> bool:
    """
    Tell whether a cell can be a value of a candidate type.

    :param candidate: ``("boolean", pair)``, ``(kind, pattern)`` for a date or a time, or
        ``("number", decimal, group, prefix, suffix)``
    :param cell: the stripped, non-missing cell
    :return: whether the cell is valid for the candidate
    """
    # booleans are two words
    kind = candidate[0]
    if kind == "boolean":
        return cell.lower() in candidate[1]

    # numbers: the same symbols around, then the separators of the candidate
    if kind == "number":
        _, decimal, group, prefix, suffix = candidate
        before, core, after = _split_affix(cell)
        return (before, after) == (prefix, suffix) and bool(_number_pattern(decimal, group).fullmatch(core))

    # dates and times: the pattern must parse the cell, which also checks the ranges
    try:
        datetime.strptime(cell, candidate[1])
    except ValueError:
        return False
    return True


def _number_candidates(cell: str) -> set[tuple]:
    """
    List the number candidates, one for each separator convention, with the symbols of a cell.

    :param cell: the stripped cell
    :return: the candidates, including the ones that the cell does not fit
    """
    # the symbols are taken from this cell and must be the same in the whole column
    prefix, _, suffix = _split_affix(cell)
    return {("number", decimal, group, prefix, suffix) for decimal, group in NUMBER_SEPARATORS}


def _all_candidates(cell: str) -> set[tuple]:
    """
    List every type a first cell could have.

    :param cell: the first stripped, non-missing cell of a column
    :return: all the candidates
    """
    # booleans, then dates and times, then numbers with the symbols of this cell
    candidates: set[tuple] = {("boolean", pair) for pair in BOOLEAN_PAIRS}
    for kind, formats in (("date", DATE_FORMATS), ("datetime", DATETIME_FORMATS), ("time", TIME_FORMATS)):
        candidates |= {(kind, pattern) for pattern in formats}
    return candidates | _number_candidates(cell)


@dataclass
class _Shape:
    """
    The decimals of the cells of a column read with one separator convention.

    :ivar fractions: how many cells have each number of decimals, for the cells that have decimals
    :ivar grouped: whether a cell writes a thousands separator
    """

    fractions: Counter[int] = field(default_factory=Counter)
    grouped: bool = False


# The kinds that are not numbers, in the order in which a column is given a type, with their formats.
KINDS = (("boolean", BOOLEAN_PAIRS), ("date", DATE_FORMATS), ("datetime", DATETIME_FORMATS), ("time", TIME_FORMATS))


class _ColumnStats:
    """
    Follow the cells of one column and keep only what is needed to name its type: never the values.

    :ivar empty: the empty cells seen
    :ivar tokens: how many times each missing token was seen
    :ivar alive: the candidate types that every cell so far fits, or None before the first cell
    :ivar unpadded: whether a day, month or hour was written with one digit
    :ivar separated: whether a cell has a dot or a comma
    :ivar shapes: the digits of the cells, for each number candidate
    """

    def __init__(self) -> None:
        """
        Start a column with no cell.

        :return: nothing
        """
        # nothing seen yet
        self.empty = 0
        self.tokens: Counter[str] = Counter()
        self.alive: set[tuple] | None = None
        self.unpadded = False
        self.separated = False
        self.shapes: dict[tuple, _Shape] = {}

    def add(self, cell: str) -> None:
        """
        Take one more cell into account.

        :param cell: the cell, not stripped
        :return: nothing
        """
        # empty cells and missing tokens say nothing about the type
        cell = cell.strip()
        if not cell:
            self.empty += 1
            return
        if cell.lower() in MISSING_TOKENS:
            self.tokens[cell.lower()] += 1
            return

        # keep the candidates that this cell fits, starting from every type at the first cell
        pool = _all_candidates(cell) if self.alive is None else self.alive
        self.alive = {candidate for candidate in pool if _fits(candidate, cell)}

        # remember how the surviving types write the cell: separators, leading zeros of dates, digits of numbers
        self.separated = self.separated or "." in cell or "," in cell
        if any(candidate[0] != "number" for candidate in self.alive):
            self.unpadded = self.unpadded or any(len(part) == 1 for part in re.findall(r"\d+", cell))
        self._track_numbers(cell)

    def _track_numbers(self, cell: str) -> None:
        """
        Count the digits of a cell for each number candidate that is still possible.

        :param cell: the stripped cell
        :return: nothing
        """
        # digits before and after the decimal separator of each convention
        _, core, _ = _split_affix(cell)
        for candidate in (item for item in self.alive or () if item[0] == "number"):
            whole, _, decimals = core.lstrip("+-").partition(candidate[1])
            shape = self.shapes.setdefault(candidate, _Shape())
            shape.grouped = shape.grouped or bool(candidate[2] in whole)
            if decimals:
                shape.fractions[len(decimals)] += 1

    def fits(self, cell: str) -> bool:
        """
        Tell whether a cell has the type of the column.

        :param cell: the cell, not stripped
        :return: True for an empty cell, a missing token, a string column, or a value that a candidate accepts
        """
        # nothing can be said about missing values, and strings accept everything
        cell = cell.strip()
        if not cell or cell.lower() in MISSING_TOKENS or not self.alive:
            return True
        return any(_fits(candidate, cell) for candidate in self.alive)

    def resolve(self, name: str) -> Field:
        """
        Choose the type of the column among the candidates that every cell fits.

        :param name: the column name
        :return: the column; a string when no type fits every cell or when there are no cells
        """
        # booleans first, then dates and times; the order of the formats says which is the most likely
        alive = self.alive or set()
        for kind, formats in KINDS:
            found = [candidate for candidate in alive if candidate[0] == kind]
            if found:
                best = min(found, key=lambda candidate: formats.index(candidate[1]))
                if kind == "boolean":
                    return Field(name, kind, values=best[1])
                return Field(name, kind, best[1], padded=not self.unpadded, ambiguous=len(found) > 1)

        # then numbers, then anything else is text
        numbers = [candidate for candidate in alive if candidate[0] == "number"]
        return self._number_field(name, numbers) if numbers else Field(name)

    def _number_field(self, name: str, numbers: list[tuple]) -> Field:
        """
        Build a number column from the separators that were chosen and the digits that were counted.

        :param name: the column name
        :param numbers: the number candidates that every cell fits
        :return: an ``integer`` or ``number`` column
        """
        # the Italian convention wins when several fit; that is a guess only when a separator is written
        best = min(numbers, key=lambda candidate: NUMBER_SEPARATORS.index(candidate[1:3]))
        _, decimal, group, prefix, suffix = best
        shape = self.shapes[best]

        # the usual number of digits before and after the decimal separator
        return Field(
            name,
            "number" if shape.fractions else "integer",
            decimal_char=decimal,
            group_char=group if shape.grouped else "",
            prefix=prefix,
            suffix=suffix,
            ambiguous=len(numbers) > 1 and self.separated,
        )


def detect_header(rows: list[list[str]]) -> bool:
    """
    Tell whether the first row holds the column names, by comparing it with the types of the other rows.

    :param rows: the first rows of the table
    :return: True when a typed column does not accept its first cell, or when no column is typed
    """
    # a single row can only be a header
    if len(rows) < 2:
        return True

    # infer the types of the rows below the first
    first = rows[0]
    stats = [_ColumnStats() for _ in first]
    for row in rows[1:]:
        for index, column in enumerate(stats):
            column.add(row[index] if index < len(row) else "")

    # a name in a typed column shows a header; typed columns that accept the first row show there is none
    typed = [(column, cell) for column, cell in zip(stats, first) if column.alive]
    return not typed or any(not column.fits(cell) for column, cell in typed)


def column_names(cells: list[str]) -> list[str]:
    """
    Turn the cells of a header into column names: stripped, never empty and never repeated.

    :param cells: the cells of the first row
    :return: the names; an empty one becomes ``column_N`` and a repeated one gets ``_2``, ``_3``...
    """
    # empty names are numbered, repeated ones get a suffix
    names: list[str] = []
    for number, cell in enumerate(cells, start=1):
        name = cell.strip() or f"column_{number}"
        candidate, suffix = name, 2
        while candidate in names:
            candidate, suffix = f"{name}_{suffix}", suffix + 1
        names.append(candidate)
    return names


def schema_from_rows(
    rows: Iterable[list[str]], dialect: Dialect | None = None, header: bool | None = None
) -> TableSchema:
    """
    Infer the schema of a table from its rows, as a stream.

    :param rows: the rows as lists of cells, the first one is the header when there is one
    :param dialect: how the rows were written, or None when they do not come from a text file
    :param header: whether the first row is a header, or None to detect it
    :return: the schema; types come from the first ``MAX_INFERENCE_ROWS`` rows, the count from all of them
    """
    # an empty table has no columns
    iterator = iter(rows)
    head = list(islice(iterator, HEADER_SAMPLE_ROWS + 1))
    if not head:
        return TableSchema([], dialect, header=False)

    # the names come from the header, or are numbered when there is none
    has_header = detect_header(head) if header is None else header
    width = len(head[0]) if has_header else max(len(row) for row in head)
    names = column_names(head[0]) if has_header else [f"column_{number}" for number in range(1, width + 1)]
    data = chain(head[1:] if has_header else head, iterator)

    # read every row: count it, and look at its cells while the inference limit is not reached
    stats = [_ColumnStats() for _ in names]
    count = 0
    for row in data:
        count += 1
        if count <= MAX_INFERENCE_ROWS:
            for index, column in enumerate(stats):
                column.add(row[index] if index < len(row) else "")

    # the columns, and the tokens that mean "no value": the ones in typed columns or seen more than once
    fields = [column.resolve(name) for column, name in zip(stats, names)]
    seen = sum((column.tokens for column in stats), Counter())
    missing = {token for token, number in seen.items() if number > 1}
    for column, described in zip(stats, fields):
        if described.type != "string":
            missing |= set(column.tokens)

    # empty cells are the empty ones plus the missing tokens
    empty = {
        name: column.empty + sum(number for token, number in column.tokens.items() if token in missing)
        for column, name in zip(stats, names)
    }
    if dialect is not None:
        dialect.header = has_header
    return TableSchema(fields, dialect, count, min(count, MAX_INFERENCE_ROWS), empty, sorted(missing), has_header)


def _codec(encoding: str) -> str:
    """
    Give the codec that opens a file written in an encoding, ignoring a byte order mark in every utf-8 file.

    :param encoding: the name in the dialect
    :return: the name to give to ``open``
    """
    # utf-8 files are opened with the codec that drops a byte order mark when there is one
    return "utf-8-sig" if encoding.startswith("utf-8") else encoding


def _detect_encoding(path: Path) -> str:
    """
    Find the encoding of a text file by decoding all of it, in chunks.

    :param path: the file
    :return: ``utf-8``, ``utf-8-sig`` when it starts with a byte order mark, ``cp1252`` or ``latin-1``
    """
    # the first encoding that decodes the whole file wins; latin-1 decodes anything
    chosen = ENCODINGS[-1]
    for encoding in ("utf-8-sig", *ENCODINGS[1:]):
        decoder = codecs.getincrementaldecoder(encoding)()
        try:
            with path.open("rb") as handle:
                while chunk := handle.read(ENCODING_CHUNK_BYTES):
                    decoder.decode(chunk)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            continue
        chosen = encoding
        break

    # a file that is utf-8 without a byte order mark is reported as plain utf-8
    with path.open("rb") as handle:
        starts_with_mark = handle.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8
    return "utf-8" if chosen == "utf-8-sig" and not starts_with_mark else chosen


def _choose_delimiter(sample: str, hint: str | None) -> str:
    """
    Choose the separator that gives the same number of columns in the most rows, as a judge of the sniffer.

    :param sample: the first lines of the file
    :param hint: the separator that the file extension suggests, or None
    :return: the separator; ties go to more columns, then to the sniffer, and a comma when no one splits the rows
    """
    # the sniffer is only an aid, and it may not find anything
    try:
        guess = hint or csv.Sniffer().sniff(sample, delimiters="".join(DELIMITERS)).delimiter
    except csv.Error:
        guess = hint

    # score each separator: how many rows have the usual number of columns, and how many columns that is
    scores: dict[str, tuple[float, int, bool]] = {}
    for delimiter in DELIMITERS:
        widths = Counter(len(row) for row in csv.reader(sample.splitlines(), delimiter=delimiter) if row)
        if not widths:
            continue
        width, rows = widths.most_common(1)[0]
        if width >= 2:
            scores[delimiter] = (round(rows / sum(widths.values()), 2), width, delimiter == guess)
    return max(scores, key=lambda delimiter: scores[delimiter], default=",")


def _choose_quote(sample: str, delimiter: str) -> str:
    """
    Choose the quote character: a double quote, unless the file quotes with single quotes only.

    :param sample: the first lines of the file
    :param delimiter: the separator
    :return: ``"`` or ``'``
    """
    # single quotes count only when no double quote exists and a field is wrapped in them
    around = re.escape(delimiter)
    wrapped = re.search(rf"(?m)(?:^|{around})'[^'\n]*'(?:{around}|$)", sample)
    return "'" if '"' not in sample and wrapped else '"'


def read_dialect(path: Path) -> Dialect:
    """
    Detect how a text table is written: encoding, separator, quote character and whether it has a header.

    :param path: the csv or tsv file
    :return: the dialect
    :raises TableError: if the file cannot be read as a table
    """
    # the encoding comes from decoding the whole file, the rest from its first lines
    encoding = _detect_encoding(path)
    return detect_dialect(lambda: path.open(encoding=_codec(encoding), newline=""), encoding, path.suffix)


def detect_dialect(source: TextSource, encoding: str, suffix: str) -> Dialect:
    """
    Detect how the text of a table is written, wherever the text comes from.

    :param source: opens the text, with its line endings as they are; it is called more than once
    :param encoding: the encoding of the file, kept in the dialect
    :param suffix: the extension of the file, with its dot
    :return: the dialect
    :raises TableError: if the text cannot be read as a table
    """
    # the separator and the quote come from the first lines
    try:
        with source() as handle:
            sample = "".join(islice(handle, DIALECT_SAMPLE_ROWS))
    except UnicodeDecodeError as error:
        raise TableError("not a valid text table") from error
    delimiter = _choose_delimiter(sample, "\t" if suffix.lower() == ".tsv" else None)
    dialect = Dialect(encoding, delimiter, _choose_quote(sample, delimiter))

    # the header is found by comparing the first row with the types of the next ones
    dialect.header = detect_header(list(islice(_source_rows(source, dialect), HEADER_SAMPLE_ROWS + 1)))
    return dialect


def _text_rows(path: Path, dialect: Dialect) -> Iterator[list[str]]:
    """
    Stream the rows of a text table, skipping empty lines.

    :param path: the csv or tsv file
    :param dialect: how it is written
    :return: the rows as lists of cells, header included
    :raises TableError: if the file is not a valid text table; the message has no content
    """
    # the rows of the file, opened with its encoding
    return _source_rows(lambda: path.open(encoding=_codec(dialect.encoding), newline=""), dialect)


def _source_rows(source: TextSource, dialect: Dialect) -> Iterator[list[str]]:
    """
    Stream the rows of the text of a table, skipping empty lines.

    :param source: opens the text, with its line endings as they are
    :param dialect: how it is written
    :return: the rows as lists of cells, header included
    :raises TableError: if the text is not a valid table; the message has no content
    """
    # read lazily, so a large file never sits in memory
    try:
        with source() as handle:
            for row in csv.reader(handle, delimiter=dialect.delimiter, quotechar=dialect.quote_char):
                if row:
                    yield row
    except (UnicodeDecodeError, csv.Error) as error:
        raise TableError("not a valid text table") from error


def workbook_tables(path: Path) -> dict[str, list[list[str]]]:
    """
    Read the sheets of a workbook as rows of text.

    :param path: the xlsx or xls file
    :return: the rows of each sheet, by sheet name
    :raises TableError: if the file is not a valid workbook
    """
    # the extractor never keeps the values in its errors; it is imported here because it needs heavy libraries
    from ombria.formats.extract import ExtractionError, extract_text

    try:
        return extract_text(path).tables
    except ExtractionError as error:
        raise TableError(f"not a valid table ({error})") from error


# The schemas already inferred, by file, modification time and size, so a listing and a read share the work.
MAX_CACHED_TABLES = 16
_SCHEMAS: dict[tuple[str, int, int], dict[str, TableSchema]] = {}


def infer_schemas(path: Path) -> dict[str, TableSchema]:
    """
    Infer the schema of a table file: one for a csv or tsv, one for each sheet of a workbook.

    :param path: the table file
    :return: the schemas by sheet name (an empty name for a text table)
    :raises TableError: if the file is not a valid table
    :raises OSError: if the file cannot be opened
    """
    # reuse the result while the file is the same
    status = path.stat()
    key = (str(path.resolve()), status.st_mtime_ns, status.st_size)
    if key in _SCHEMAS:
        return _SCHEMAS[key]

    # a workbook is read by the extractor, a text table is streamed with its own dialect
    if path.suffix.lower() in WORKBOOK_SUFFIXES:
        schemas = {sheet: schema_from_rows(rows) for sheet, rows in workbook_tables(path).items()}
    else:
        dialect = read_dialect(path)
        schemas = {"": schema_from_rows(_text_rows(path, dialect), dialect, dialect.header)}

    # keep a few results
    if len(_SCHEMAS) >= MAX_CACHED_TABLES:
        _SCHEMAS.pop(next(iter(_SCHEMAS)))
    _SCHEMAS[key] = schemas
    return schemas


def infer_schema(path: Path, sheet: str | None = None) -> TableSchema:
    """
    Infer the schema of a table: the file itself, or one sheet of a workbook.

    :param path: the table file
    :param sheet: the sheet of a workbook, or None for the first one
    :return: the schema
    :raises TableError: if the file is not a valid table or has no such sheet
    """
    # pick the sheet that was asked for, or the first
    schemas = infer_schemas(path)
    if sheet is None and schemas:
        return next(iter(schemas.values()))
    if sheet not in schemas:
        raise TableError("no such sheet")
    return schemas[sheet]


def data_rows(path: Path, sheet: str | None = None) -> Iterator[list[str]]:
    """
    Stream the data rows of a table, without the header.

    :param path: the table file
    :param sheet: the sheet of a workbook, or None for the first one
    :return: the rows as lists of cells
    :raises TableError: if the file is not a valid table
    """
    # the schema knows how the file is written and whether it has a header
    schema = infer_schema(path, sheet)
    if path.suffix.lower() in WORKBOOK_SUFFIXES:
        tables = workbook_tables(path)
        rows: Iterator[list[str]] = iter(tables[sheet] if sheet is not None else next(iter(tables.values())))
    else:
        rows = _text_rows(path, schema.dialect)
    return islice(rows, 1 if schema.header else 0, None)
