"""Change a table the way a spreadsheet does: cells, rows, columns and order, for the table view of the window.

A row is named by its position among the rows of the file that are not empty, counted from 0 with the header included,
and a column by its position. A change is a dictionary with an ``action``:

- ``set``: ``row``, ``column`` and ``values`` (lists of cells); the table grows when they do not fit
- ``insert_rows``, ``delete_rows``, ``insert_columns``, ``delete_columns``: ``at`` and ``count``
- ``sort``: ``column`` and ``descending``; the header stays first and the empty cells go last

The unsaved state of a table is always a text. For a csv or tsv file it is the text of the file: the rows that a change
does not touch keep their exact characters. A workbook has no text, so it is a JSON object with the changes made since
the last save, which are applied again to the file on disk. No message of this module contains a value of the table.
"""

import csv
import io
import json
import re
import warnings
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import IllegalCharacterError
from openpyxl.workbook import Workbook
from openpyxl.worksheet.worksheet import Worksheet

from ombria.formats.extract import cell_text
from ombria.formats.tables import (
    DATE_FORMATS,
    DATETIME_FORMATS,
    TEXT_TABLE_SUFFIXES,
    Dialect,
    Field,
    TableError,
    TableSchema,
    column_names,
    data_rows,
    detect_dialect,
    infer_schemas,
    schema_from_rows,
)

# The only workbook format that can be written; the older xls can only be read.
EDITABLE_WORKBOOK_SUFFIX = ".xlsx"

# The limits of Excel, so a wrong number can never fill the memory.
MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384

# The parts of a workbook that survive being written again; charts, pictures, comments and the like would be lost.
SAFE_PARTS = re.compile(
    r"\[Content_Types\]\.xml|_rels/.*|docProps/.*|xl/_rels/.*|xl/(workbook|styles|sharedStrings|calcChain)\.xml"
    r"|xl/theme/.*|xl/printerSettings/.*|xl/worksheets/(_rels/)?[^/]*",
    re.IGNORECASE,
)

# How a number is typed in a cell of a workbook: a dot, or a comma that cannot be a thousands separator.
TYPED_INTEGER = re.compile(r"[+-]?(0|[1-9]\d{0,14})")
TYPED_NUMBER = re.compile(r"[+-]?(0|[1-9]\d*)(\.\d+|,(\d{1,2}|\d{4,}))")
ISO_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?")

# How a day is shown in a cell that had no format.
DAY_FORMAT = "yyyy-mm-dd"

# A sort key: 0 and a typed value, or 1 and a text.
SortKey = tuple[int, Any]


@dataclass
class Sheet:
    """
    One sheet ready to be shown.

    :ivar name: the name, empty for a text table
    :ivar schema: its columns, with their types
    :ivar rows: the data rows, without the header
    """

    name: str
    schema: TableSchema
    rows: list[list[str]]


@dataclass
class _Record:
    """
    One row of a text table, with the characters it is written with.

    :ivar cells: the cells; none for an empty line
    :ivar text: the text of the row, or None when the cells changed and it must be written again
    :ivar ending: the line ending, empty on a last row without one
    """

    cells: list[str]
    text: str | None
    ending: str


# ---------------------------------------------------------------- what the window uses


def read_sheets(path: Path, state: str | None = None) -> list[Sheet]:
    """
    Read every sheet of a table, with the changes that are not saved yet.

    :param path: the table file
    :param state: the unsaved state, or None (or an empty one, for a workbook) for the file on disk
    :return: the sheets, one without a name for a text table
    :raises TableError: if the table cannot be read, or the changes do not apply to the file any more
    """
    # the file on disk is read by the usual readers
    is_text = path.suffix.lower() in TEXT_TABLE_SUFFIXES
    if state is None or (not state and not is_text):
        return [
            Sheet(name, schema, list(data_rows(path, name or None))) for name, schema in infer_schemas(path).items()
        ]

    # a text table is read from its text, a workbook from its changed copy in memory
    if is_text:
        dialect, records, _ = _parse(state, path.suffix)
        tables = {"": [record.cells for record in records if record.cells]}
    else:
        dialect = None
        tables = {sheet.title: _sheet_texts(sheet) for sheet in _changed_workbook(path, state).worksheets}

    # the types are inferred again, because a change may alter them
    sheets = []
    for name, rows in tables.items():
        schema = schema_from_rows(rows, dialect, dialect.header if dialect else None)
        sheets.append(Sheet(name, schema, rows[1 if schema.header else 0 :]))
    return sheets


def why_read_only(path: Path) -> str:
    """
    Tell why a table cannot be changed here.

    :param path: the table file
    :return: the reason, for the user, or an empty string when it can be changed
    """
    # a text table must be the utf-8 text that the editor shows
    if path.suffix.lower() in TEXT_TABLE_SUFFIXES:
        try:
            path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            return "this file is not UTF-8 text"
        return ""

    # a workbook must be one that can be written again without losing anything
    try:
        _load_workbook(path)
    except TableError as error:
        return str(error)
    return ""


def apply_edit(path: Path, state: str, edit: dict[str, Any]) -> str:
    """
    Make one change to the unsaved state of a table.

    :param path: the table file; it is not written
    :param state: the unsaved state: the text of a text table, the pending changes of a workbook
    :param edit: the change, see the module; for a workbook with the name of its ``sheet``
    :return: the new state
    :raises TableError: if the change is not valid or the table cannot be changed
    """
    # a text table gives its new text
    if path.suffix.lower() in TEXT_TABLE_SUFFIXES:
        return _edit_text(state, path.suffix, edit)

    # a workbook gets one more pending change, tried first so a wrong one is never kept
    pending = _pending(path, state)
    pending["edits"].append(edit)
    changed = json.dumps(pending, ensure_ascii=False)
    _changed_workbook(path, changed)
    return changed


def workbook_bytes(path: Path, state: str) -> bytes:
    """
    Build the file of a workbook with its pending changes.

    :param path: the workbook; it is not written
    :param state: the pending changes
    :return: the content of the new file
    :raises TableError: if the workbook cannot be changed
    """
    # write in memory, so a failure never leaves half a file
    buffer = io.BytesIO()
    _changed_workbook(path, state).save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- the numbers of a change


def _number(edit: dict[str, Any], name: str, low: int, high: int) -> int:
    """
    Read a whole number of a change.

    :param edit: the change
    :param name: the key of the number
    :param low: the smallest valid value
    :param high: the largest valid value
    :return: the number
    :raises TableError: if it is missing, not a whole number or out of range
    """
    # a boolean is an int in Python, but never a position
    value = edit.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise TableError(f"not a valid change: {name}")
    return value


def _span(edit: dict[str, Any], size: int, limit: int, insert: bool) -> tuple[int, int]:
    """
    Read where rows or columns are inserted or deleted, and how many.

    :param edit: the change
    :param size: how many there are now
    :param limit: how many there may be
    :param insert: True to insert, False to delete
    :return: the position and the count
    :raises TableError: if the span is outside the table, or nothing would be left
    """
    # new ones may also go after the last
    if insert:
        return _number(edit, "at", 0, size), _number(edit, "count", 1, limit - size)

    # an empty table could not be shown or filled again
    at = _number(edit, "at", 0, size - 1)
    count = _number(edit, "count", 1, size - at)
    if count == size:
        raise TableError("a table needs at least one row and one column")
    return at, count


def _block(edit: dict[str, Any]) -> tuple[int, int, list[list[str]]]:
    """
    Read the cells of a ``set`` change.

    :param edit: the change
    :return: the first row, the first column and the rows of cells
    :raises TableError: if the cells are not texts or do not fit in a table
    """
    # a list of lists of texts
    values = edit.get("values")
    if not isinstance(values, list) or not values or not all(isinstance(row, list) and row for row in values):
        raise TableError("not a valid change: values")
    if not all(isinstance(cell, str) for row in values for cell in row):
        raise TableError("not a valid change: values")

    # the last cell must be inside the limits too
    row = _number(edit, "row", 0, MAX_ROWS - len(values))
    column = _number(edit, "column", 0, MAX_COLUMNS - max(len(cells) for cells in values))
    return row, column, values


def _sort_key(field: Field, missing: set[str], text: str) -> SortKey:
    """
    Give the key that orders a cell by the type of its column.

    :param field: the column
    :param missing: the tokens that mean "no value", in lowercase
    :param text: the cell
    :return: the key; values of the wrong type are ordered as texts, after the others
    """
    # a typed value first, then a text
    text = text.strip()
    try:
        value = TableSchema([field], missing_values=sorted(missing)).convert_row([text])[field.name]
    except TableError:
        return 1, text.casefold()
    return (1, value.casefold()) if isinstance(value, str) else (0, value)


def _order(rows: list[list[str]], schema: TableSchema, edit: dict[str, Any]) -> list[int]:
    """
    Find the new order of the data rows for a ``sort`` change.

    :param rows: the data rows as texts, without the header
    :param schema: the schema of the table
    :param edit: the change
    :return: the positions of the rows, in the new order; equal rows keep their order
    :raises TableError: if there is no such column
    """
    # the cells of the column; a row may be too short to have one
    column = _number(edit, "column", 0, max(len(schema.fields), 1) - 1)
    cells = [row[column].strip() if column < len(row) else "" for row in rows]
    missing = {token.lower() for token in schema.missing_values}

    # the empty cells stay last in both directions, as in a spreadsheet
    filled = [index for index, cell in enumerate(cells) if cell and cell.lower() not in missing]
    empty = sorted(set(range(len(rows))) - set(filled))
    keys = {index: _sort_key(schema.fields[column], missing, cells[index]) for index in filled}
    return sorted(filled, key=keys.__getitem__, reverse=bool(edit.get("descending"))) + empty


# ---------------------------------------------------------------- text tables


def _parse(text: str, suffix: str) -> tuple[Dialect, list[_Record], str]:
    """
    Split the text of a table into its rows, keeping how each one is written.

    :param text: the text of the file
    :param suffix: the extension of the file
    :return: the dialect, the rows (empty lines included) and the byte order mark, if there is one
    :raises TableError: if the text is not a valid table
    """
    # the byte order mark is not part of the first cell
    mark = "\ufeff" if text.startswith("\ufeff") else ""
    body = text.removeprefix("\ufeff")
    dialect = detect_dialect(lambda: io.StringIO(body, newline=""), "utf-8", suffix)

    # the reader says how many lines each row took, which gives back its characters
    lines = list(io.StringIO(body, newline=""))
    records = []
    start = 0
    reader = csv.reader(lines, delimiter=dialect.delimiter, quotechar=dialect.quote_char)
    try:
        for cells in reader:
            written = "".join(lines[start : reader.line_num])
            start = reader.line_num
            content = written.rstrip("\r\n") if cells else ""
            records.append(_Record(cells, content, written[len(content) :]))
    except csv.Error as error:
        raise TableError("not a valid text table") from error
    return dialect, records, mark


def _write(records: list[_Record], dialect: Dialect, quoting: int | None = None) -> str:
    """
    Write the rows of a text table.

    :param records: the rows
    :param dialect: how the table is written
    :param quoting: how to quote every row, or None to write again only the rows that changed, with the fewest quotes
    :return: the text, without a byte order mark
    """
    # a row that moved up from the end needs a line ending, the one that the file uses
    newline = next((record.ending for record in records if record.ending), "\n")
    parts = []
    for index, record in enumerate(records):
        text = record.text
        if text is None or (quoting is not None and record.cells):
            buffer = io.StringIO()
            csv.writer(
                buffer,
                delimiter=dialect.delimiter,
                quotechar=dialect.quote_char,
                quoting=csv.QUOTE_MINIMAL if quoting is None else quoting,
                lineterminator="",
            ).writerow(record.cells)
            text = buffer.getvalue()
        parts.append(text + (record.ending or (newline if index < len(records) - 1 else "")))
    return "".join(parts)


def _edit_text(text: str, suffix: str, edit: dict[str, Any]) -> str:
    """
    Make one change to the text of a csv or tsv table.

    :param text: the text of the file
    :param suffix: the extension of the file
    :param edit: the change
    :return: the new text
    :raises TableError: if the change is not valid
    """
    # the empty lines keep their place in the file, but a change never counts them
    dialect, records, mark = _parse(text, suffix)
    rows = [record for record in records if record.cells]
    width = max((len(record.cells) for record in rows), default=0)
    action = edit.get("action")
    ending = next((record.ending for record in records if record.ending), "\n")

    # cells: the rows that are too short are completed up to the last cell written
    if action == "set":
        row, column, values = _block(edit)
        while len(rows) < row + len(values):
            rows.append(_Record([""] * max(width, 1), None, ending))
            records.append(rows[-1])
        for record, cells in zip(rows[row:], values):
            changed = record.cells + [""] * (column + len(cells) - len(record.cells))
            changed[column : column + len(cells)] = cells
            if changed != record.cells:
                record.cells, record.text = changed, None

    # rows: a new one goes just before the row that has its place now
    elif action == "insert_rows":
        at, count = _span(edit, len(rows), MAX_ROWS, insert=True)
        place = _positions(records)[id(rows[at])] if at < len(rows) else len(records)
        records[place:place] = [_Record([""] * max(width, 1), None, ending) for _ in range(count)]
    elif action == "delete_rows":
        at, count = _span(edit, len(rows), MAX_ROWS, insert=False)
        gone = {id(record) for record in rows[at : at + count]}
        records = [record for record in records if id(record) not in gone]

    # columns: every row that reaches them is written again
    elif action in ("insert_columns", "delete_columns"):
        at, count = _span(edit, width, MAX_COLUMNS, insert=action == "insert_columns")
        for record in rows:
            if action == "delete_columns" and len(record.cells) > at:
                # a short row may lose all its cells: it stays a row, not an empty line
                record.cells, record.text = record.cells[:at] + record.cells[at + count :] or [""], None
            elif action == "insert_columns" and len(record.cells) >= at:
                record.cells, record.text = record.cells[:at] + [""] * count + record.cells[at:], None
        if action == "insert_columns" and dialect.header and rows:
            _name_new_columns(rows[0].cells, at, count)

    # order: the rows are written in the places that rows have now
    elif action == "sort":
        schema = schema_from_rows([record.cells for record in rows], dialect, dialect.header)
        data = rows[1 if schema.header else 0 :]
        order = _order([record.cells for record in data], schema, edit)
        positions = _positions(records)
        places = [positions[id(record)] for record in data]
        for place, index in zip(places, order):
            records[place] = data[index]
    else:
        raise TableError("not a valid change: action")
    return mark + _checked_text(records, dialect, suffix)


def _positions(records: list[_Record]) -> dict[int, int]:
    """
    Index the rows by identity, because two rows may be equal.

    :param records: the rows
    :return: the position of each row, by the ``id`` of its object
    """
    # compare the objects, not their cells
    return {id(record): index for index, record in enumerate(records)}


def _checked_text(records: list[_Record], dialect: Dialect, suffix: str) -> str:
    """
    Write a table and make sure that it is read back with the same cells.

    :param records: the rows
    :param dialect: how the table is written
    :param suffix: the extension of the file
    :return: the text
    :raises TableError: if no way to write it gives the same cells back
    """
    # a table left with one column has no separator to find, and a comma in a cell may pass for one: quotes avoid that
    expected = [record.cells for record in records if record.cells]
    for quoting in (None, csv.QUOTE_ALL):
        text = _write(records, dialect, quoting)
        _, written, _ = _parse(text, suffix)
        if [record.cells for record in written if record.cells] == expected:
            return text
    raise TableError("this change would make the file unreadable as a table")


def _name_new_columns(header: list[str], at: int, count: int) -> None:
    """
    Name the columns just inserted, as the readers name a column without a name.

    :param header: the cells of the header, changed in place
    :param at: the first new column
    :param count: how many are new
    :return: nothing
    """
    # only the new names are written: the other ones stay as they are in the file
    header[at : at + count] = column_names(header)[at : at + count]


# ---------------------------------------------------------------- workbooks


def _stamp(path: Path) -> str:
    """
    Identify the content of a file on disk.

    :param path: the file
    :return: its modification time and size
    """
    # the same pair that the schema cache uses
    status = path.stat()
    return f"{status.st_mtime_ns}-{status.st_size}"


def _pending(path: Path, state: str) -> dict[str, Any]:
    """
    Read the pending changes of a workbook.

    :param path: the workbook
    :param state: the JSON text, or an empty one when nothing changed
    :return: the ``stamp`` of the file they were made on and the ``edits``
    :raises TableError: if the file changed on disk after the first of them
    """
    # the changes name rows by position, so on another content they would hit the wrong ones
    if not state:
        return {"stamp": _stamp(path), "edits": []}
    try:
        pending = json.loads(state)
        stamp, edits = pending["stamp"], pending["edits"]
    except (ValueError, KeyError, TypeError) as error:
        raise TableError("not valid changes") from error
    if stamp != _stamp(path):
        raise TableError("the file changed on disk after your changes, which cannot be applied any more")
    return {"stamp": stamp, "edits": edits}


def _load_workbook(path: Path) -> Workbook:
    """
    Open a workbook to change it, only when writing it again loses nothing.

    :param path: the workbook
    :return: the workbook
    :raises TableError: if it is not an xlsx file, or holds something that would be lost
    """
    # the old format has no writer
    if path.suffix.lower() != EDITABLE_WORKBOOK_SUFFIX:
        raise TableError(f"only {EDITABLE_WORKBOOK_SUFFIX} workbooks can be changed")

    # what the library cannot keep is found by the names of the parts, and by its own warnings
    try:
        with zipfile.ZipFile(path) as package:
            extra = [name for name in package.namelist() if not name.endswith("/") and not SAFE_PARTS.fullmatch(name)]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            workbook = openpyxl.load_workbook(path, rich_text=True)
    except Exception as error:  # noqa: BLE001 - a parser message may quote the file
        raise TableError(f"not a valid workbook ({type(error).__name__})") from None
    if extra or any("not supported" in str(item.message) for item in caught) or workbook.chartsheets:
        raise TableError("this workbook holds charts, pictures, comments or other parts that would be lost here")

    # a formula loses its result when the file is written, and its references do not follow the rows
    for sheet in workbook.worksheets:
        if any(cell.data_type == "f" for row in sheet.iter_rows() for cell in row):
            raise TableError("this workbook has formulas, which would lose their results here")
    return workbook


def _changed_workbook(path: Path, state: str) -> Workbook:
    """
    Open a workbook and apply its pending changes in memory.

    :param path: the workbook
    :param state: the pending changes
    :return: the changed workbook
    :raises TableError: if the workbook cannot be changed or a change is not valid
    """
    # every change, in order, on its own sheet
    pending = _pending(path, state)
    workbook = _load_workbook(path)
    for edit in pending["edits"]:
        sheet = next((item for item in workbook.worksheets if item.title == edit.get("sheet")), None)
        if sheet is None:
            raise TableError("no such sheet")
        _edit_sheet(workbook, sheet, edit)
    return workbook


def _sheet_texts(sheet: Worksheet) -> list[list[str]]:
    """
    Read a sheet in memory as the extractor reads the one on disk.

    :param sheet: the sheet
    :return: the rows of texts
    """
    # a sheet without cells has no rows
    if not sheet._cells:
        return []
    return [[cell_text(value) for value in row] for row in sheet.iter_rows(min_row=1, min_col=1, values_only=True)]


def _edit_sheet(workbook: Workbook, sheet: Worksheet, edit: dict[str, Any]) -> None:
    """
    Make one change to a sheet in memory.

    :param workbook: its workbook
    :param sheet: the sheet
    :param edit: the change
    :return: nothing
    :raises TableError: if the change is not valid
    """
    # cells: a text that reads as a number or a date becomes one, as when it is typed in a spreadsheet
    action = edit.get("action")
    if action == "set":
        row, column, values = _block(edit)
        for down, cells in enumerate(values):
            for right, text in enumerate(cells):
                _set_cell(sheet, row + down + 1, column + right + 1, text)
        return

    # what is tied to fixed positions does not follow the rows and the columns when they move
    if (
        sheet.merged_cells.ranges
        or len(sheet.conditional_formatting)
        or sheet.data_validations.dataValidation
        or sheet.auto_filter.ref
        or sheet.print_area
        or workbook.defined_names
        or any(cell.hyperlink for row in sheet.iter_rows() for cell in row)
    ):
        raise TableError(
            "this sheet has merged cells, filters, links or rules tied to fixed positions: "
            "here only its cells can be changed, not its rows and columns"
        )

    # rows and columns, with their sizes; the order keeps the style of each cell with its value
    texts = _sheet_texts(sheet)
    height, width = len(texts), max((len(row) for row in texts), default=0)
    if action == "insert_rows":
        at, count = _span(edit, height, MAX_ROWS, insert=True)
        sheet.insert_rows(at + 1, count)
        _move_sizes(sheet.row_dimensions, at + 1, count, lambda index: index)
        # a row after the last one exists only if it has a cell
        sheet.cell(at + count, max(width, 1))
    elif action == "delete_rows":
        at, count = _span(edit, height, MAX_ROWS, insert=False)
        sheet.delete_rows(at + 1, count)
        _move_sizes(sheet.row_dimensions, at + 1, -count, lambda index: index)
    elif action == "insert_columns":
        at, count = _span(edit, width, MAX_COLUMNS, insert=True)
        has_header = schema_from_rows(texts).header
        sheet.insert_cols(at + 1, count)
        _move_sizes(sheet.column_dimensions, at + 1, count, get_column_letter)
        sheet.cell(max(height, 1), at + count)
        if has_header:
            header = texts[0][:at] + [""] * count + texts[0][at:]
            _name_new_columns(header, at, count)
            for index in range(at, at + count):
                sheet.cell(1, index + 1).value = header[index]
    elif action == "delete_columns":
        at, count = _span(edit, width, MAX_COLUMNS, insert=False)
        sheet.delete_cols(at + 1, count)
        _move_sizes(sheet.column_dimensions, at + 1, -count, get_column_letter)
    elif action == "sort":
        _sort_sheet(sheet, texts, edit)
    else:
        raise TableError("not a valid change: action")


def _sort_sheet(sheet: Worksheet, texts: list[list[str]], edit: dict[str, Any]) -> None:
    """
    Sort the data rows of a sheet, each cell with its style.

    :param sheet: the sheet
    :param texts: its rows as texts
    :param edit: the change
    :return: nothing
    """
    # take every cell out first, then put the rows back in the new order
    schema = schema_from_rows(texts)
    first = 1 if schema.header else 0
    order = _order(texts[first:], schema, edit)
    kept = [[(cell.value, cell.data_type, cell._style) for cell in row] for row in sheet.iter_rows(min_row=first + 1)]
    for row, index in zip(sheet.iter_rows(min_row=first + 1), order):
        for cell, (value, kind, style) in zip(row, kept[index]):
            cell.value = value
            cell.data_type = kind
            cell._style = style


def _move_sizes(dimensions: Any, start: int, shift: int, key: Callable[[int], Any]) -> None:
    """
    Move the sizes and the hidden marks of rows or columns, which the library leaves behind.

    :param dimensions: the row or column dimensions of a sheet
    :param start: the first row or column inserted or deleted, counted from 1
    :param shift: how many are inserted, or minus how many are deleted
    :param key: turns a position into the key of ``dimensions``
    :return: nothing
    """
    # one entry may stand for several columns: write them one by one
    sizes: dict[int, tuple[float | None, bool]] = {}
    by_column = key is get_column_letter
    for name, item in list(dimensions.items()):
        if by_column:
            item.reindex()
            for index in range(item.min, item.max + 1):
                sizes[index] = (item.width if item.customWidth else None, item.hidden)
        else:
            sizes[name] = (item.height, item.hidden)
        del dimensions[name]

    # the ones after the change follow it, the deleted ones go
    for index, (size, hidden) in sizes.items():
        if index >= start and shift < 0 and index < start - shift:
            continue
        moved = dimensions[key(index + shift if index >= start else index)]
        moved.hidden = hidden
        if size is not None and by_column:
            moved.width = size
        elif size is not None:
            moved.height = size


def _set_cell(sheet: Worksheet, row: int, column: int, text: str) -> None:
    """
    Type a text in a cell of a sheet.

    :param sheet: the sheet
    :param row: the row, counted from 1
    :param column: the column, counted from 1
    :param text: the text; an empty one clears the cell
    :return: nothing
    :raises TableError: if the cell is inside a merged one, or the text has characters that a workbook cannot hold
    """
    # only the first cell of a merged range holds a value
    cell = sheet.cell(row, column)
    if type(cell).__name__ == "MergedCell":
        raise TableError("this cell is part of a merged one: change its first cell")

    # an unchanged cell keeps its type and its rich text
    if cell_text(cell.value) == text:
        return
    pattern = cell.number_format
    value = None if not text else text if pattern == "@" else _typed(text, cell.value)
    try:
        cell.value = value
    except IllegalCharacterError as error:
        raise TableError("the text has characters that a workbook cannot hold") from error

    # a text that starts with "=" stays a text; a date keeps the format of the cell, or shows only its day
    if isinstance(value, str):
        cell.data_type = "s"
    if pattern != "General":
        cell.number_format = pattern
    elif isinstance(value, datetime) and value.time() == time.min:
        cell.number_format = DAY_FORMAT


def _typed(text: str, before: Any) -> Any:
    """
    Read a typed text as a spreadsheet does.

    :param text: the text
    :param before: the value that the cell had, which tells whether a day is expected
    :return: a number, a boolean, a date or the text itself
    """
    # numbers: leading zeros and very long numbers are codes, so they stay texts
    core = text.strip()
    if TYPED_INTEGER.fullmatch(core):
        return int(core)
    if TYPED_NUMBER.fullmatch(core):
        return float(core.replace(",", "."))
    if core.lower() in ("true", "false"):
        return core.lower() == "true"

    # dates: the form the table shows, or any usual form where the cell already held one
    if ISO_DATETIME.fullmatch(core):
        try:
            return datetime.fromisoformat(core)
        except ValueError:
            return text
    if isinstance(before, date):
        for pattern in (*DATE_FORMATS, *DATETIME_FORMATS):
            try:
                return datetime.strptime(core, pattern)
            except ValueError:
                continue
    return text
