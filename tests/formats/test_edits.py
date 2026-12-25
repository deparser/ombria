"""Tests for the changes of the table view: cells, rows, columns and order, in text tables and workbooks."""

import json
from datetime import datetime

import openpyxl
import pytest
from openpyxl.comments import Comment
from openpyxl.styles import Font

from ombria.formats.edits import apply_edit, read_sheets, why_read_only, workbook_bytes
from ombria.formats.tables import TableError

# fictional table with a needless quote, an empty line and no line ending at the end
CLIENTS = 'name,city,amount\n"Anna Bianchi",Turin,12.50\n\nLuca Verdi,Rome,8.25\nSara Neri,,100.00'


def edit_text(tmp_path, text, *edits, name="table.csv"):
    """
    Apply some changes to a text table.

    :param tmp_path: a folder for the file
    :param text: the text of the table
    :param edits: the changes, in order
    :param name: the file name
    :return: the new text
    """
    # the file only gives the format: the text is the unsaved state
    file = tmp_path / name
    file.write_text(text)
    for edit in edits:
        text = apply_edit(file, text, edit)
    return text


def make_book(tmp_path, change=None):
    """
    Write a small fictional workbook.

    :param tmp_path: a folder for the file
    :param change: a function that changes the sheet before it is saved
    :return: the file
    """
    # a sheet with a text, a number and a date, with a bold cell
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Costs"
    for row in (["Item", "Cost", "Day"], ["Lamp", 12.5, datetime(2026, 3, 1)], ["Desk", 90, datetime(2026, 1, 5)]):
        sheet.append(row)
    sheet["A2"].font = Font(bold=True)
    sheet.column_dimensions["B"].width = 30
    if change:
        change(sheet)
    file = tmp_path / "book.xlsx"
    book.save(file)
    return file


def saved_sheet(file, *edits):
    """
    Apply some changes to the first sheet of a workbook and save it.

    :param file: the workbook
    :param edits: the changes, without their sheet
    :return: the sheet, read again from the disk
    """
    # the pending changes, then the new file
    state = ""
    for edit in edits:
        state = apply_edit(file, state, {"sheet": "Costs", **edit})
    file.write_bytes(workbook_bytes(file, state))
    return openpyxl.load_workbook(file)["Costs"]


def values(sheet):
    """
    List the values of a sheet.

    :param sheet: the sheet
    :return: the rows of values
    """
    # as lists, to compare them easily
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def test_a_cell_changes_only_its_own_row(tmp_path):
    """The other rows keep their quotes, their empty lines and the missing last line ending."""
    text = edit_text(tmp_path, CLIENTS, {"action": "set", "row": 2, "column": 1, "values": [["Pisa, Lucca"]]})
    assert text == CLIENTS.replace("Rome", '"Pisa, Lucca"')


def test_cells_out_of_the_table_make_it_grow(tmp_path):
    """A block pasted over the last corner adds the rows and the columns it needs."""
    text = edit_text(
        tmp_path, "a,b\n1,2\n", {"action": "set", "row": 1, "column": 1, "values": [["3", "4"], ["5", "6"]]}
    )
    assert text == "a,b\n1,3,4\n,5,6\n"


def test_rows_are_inserted_and_deleted(tmp_path):
    """A row goes before the one that has its place, also after a last row without a line ending."""
    assert edit_text(tmp_path, "a,b\n1,2", {"action": "insert_rows", "at": 2, "count": 1}) == "a,b\n1,2\n,\n"
    assert (
        edit_text(tmp_path, "a,b\r\n1,2\r\n", {"action": "insert_rows", "at": 1, "count": 1}) == "a,b\r\n,\r\n1,2\r\n"
    )
    assert edit_text(tmp_path, CLIENTS, {"action": "delete_rows", "at": 1, "count": 2}) == (
        "name,city,amount\n\nSara Neri,,100.00"
    )


def test_columns_are_inserted_with_a_name_and_deleted(tmp_path):
    """A new column takes the name that the readers give to a column without one."""
    text = edit_text(tmp_path, "a;b\n1;2\n", {"action": "insert_columns", "at": 1, "count": 1})
    assert text == "a;column_2;b\n1;;2\n"
    assert edit_text(tmp_path, text, {"action": "delete_columns", "at": 0, "count": 2}) == "b\n2\n"


def test_a_single_column_with_commas_is_quoted(tmp_path):
    """Without the other column nothing tells the separator, so the cells are quoted and stay one column."""
    text = edit_text(tmp_path, "a;b\nx,y;2\nz,w;3\n", {"action": "delete_columns", "at": 1, "count": 1})
    file = tmp_path / "table.csv"
    assert [sheet.rows for sheet in read_sheets(file, text)] == [[["x,y"], ["z,w"]]]


def test_sort_follows_the_type_and_keeps_empty_cells_last(tmp_path):
    """Numbers are ordered as numbers and dates as dates; the header does not move."""
    by_amount = edit_text(tmp_path, CLIENTS, {"action": "sort", "column": 2, "descending": True})
    assert [line.split(",")[-1] for line in by_amount.splitlines() if line] == ["amount", "100.00", "12.50", "8.25"]
    for descending in (False, True):
        by_city = edit_text(tmp_path, CLIENTS, {"action": "sort", "column": 1, "descending": descending})
        assert by_city.splitlines()[-1].startswith("Sara Neri")
    days = edit_text(tmp_path, "day\n02/03/2026\n15/01/2026\n", {"action": "sort", "column": 0, "descending": False})
    assert days == "day\n15/01/2026\n02/03/2026\n"


def test_a_byte_order_mark_stays_first(tmp_path):
    """Rows inserted at the top go after the byte order mark."""
    text = edit_text(tmp_path, "\ufeffa,b\n1,2\n", {"action": "insert_rows", "at": 0, "count": 1})
    assert text == "\ufeff,\na,b\n1,2\n"


@pytest.mark.parametrize(
    "edit",
    [
        {"action": "unknown"},
        {"action": "delete_rows", "at": 0, "count": 5},
        {"action": "delete_rows", "at": 0, "count": 4},
        {"action": "delete_columns", "at": 0, "count": 3},
        {"action": "insert_rows", "at": -1, "count": 1},
        {"action": "insert_rows", "at": 0, "count": 10**9},
        {"action": "set", "row": 0, "column": 0, "values": [[1]]},
        {"action": "set", "row": 0, "column": True, "values": [["x"]]},
        {"action": "sort", "column": 9},
    ],
)
def test_wrong_changes_are_refused(tmp_path, edit):
    """A change out of the table, too big or that leaves nothing raises, without a value in the message."""
    with pytest.raises(TableError) as error:
        edit_text(tmp_path, CLIENTS, edit)
    assert "Bianchi" not in str(error.value)


def test_workbook_cells_get_the_type_of_what_is_typed(tmp_path):
    """Numbers, dates and codes are told apart, and a formula is kept as a text."""
    typed = ["7", "1,5", "00123", "2026-04-01", "=1+1", "True", "1,234"]
    sheet = saved_sheet(
        make_book(tmp_path), {"action": "set", "row": 3, "column": 0, "values": [typed]},
        {"action": "set", "row": 1, "column": 2, "values": [["15/02/2026"]]},
    )  # fmt: skip
    assert values(sheet)[3] == [7, 1.5, "00123", datetime(2026, 4, 1), "=1+1", True, "1,234"]
    assert sheet["E4"].data_type == "s"
    assert sheet["C2"].value == datetime(2026, 2, 15)


def test_workbook_rows_columns_and_order(tmp_path):
    """Rows, columns, widths and styles move together."""
    sheet = saved_sheet(
        make_book(tmp_path),
        {"action": "sort", "column": 2, "descending": False},
        {"action": "insert_columns", "at": 1, "count": 1},
        {"action": "insert_rows", "at": 1, "count": 2},
        {"action": "delete_rows", "at": 1, "count": 2},
        {"action": "insert_rows", "at": 2, "count": 1},
    )
    assert values(sheet) == [
        ["Item", "column_2", "Cost", "Day"],
        ["Desk", None, 90, datetime(2026, 1, 5)],
        [None, None, None, None],
        ["Lamp", None, 12.5, datetime(2026, 3, 1)],
    ]
    assert sheet["A4"].font.bold and not sheet["A2"].font.bold
    assert sheet.column_dimensions["C"].width == 30


def test_workbook_view_shows_the_pending_changes(tmp_path):
    """The view reads the changed copy, and the file is not written."""
    file = make_book(tmp_path)
    before = file.read_bytes()
    state = apply_edit(file, "", {"sheet": "Costs", "action": "delete_rows", "at": 1, "count": 1})
    assert [row[0] for row in read_sheets(file, state)[0].rows] == ["Desk"]
    assert [row[0] for row in read_sheets(file, "")[0].rows] == ["Lamp", "Desk"]
    assert file.read_bytes() == before


def test_pending_changes_are_refused_on_another_content(tmp_path):
    """The changes name rows by position, so they never apply to a file that changed meanwhile."""
    file = make_book(tmp_path)
    state = apply_edit(file, "", {"sheet": "Costs", "action": "delete_rows", "at": 1, "count": 1})
    make_book(tmp_path, lambda sheet: sheet.append(["Chair", 40]))
    with pytest.raises(TableError, match="changed on disk"):
        workbook_bytes(file, state)
    with pytest.raises(TableError):
        read_sheets(file, json.dumps(["not", "changes"]))


def test_workbooks_that_would_lose_something_are_read_only(tmp_path):
    """Formulas and comments make a workbook read-only; the old format and other encodings are too."""
    assert why_read_only(make_book(tmp_path)) == ""
    assert "formulas" in why_read_only(make_book(tmp_path, lambda sheet: sheet.append(["Sum", "=SUM(B2:B3)"])))
    commented = make_book(tmp_path, lambda sheet: setattr(sheet["A1"], "comment", Comment("a note", "me")))
    assert "comments" in why_read_only(commented)
    (tmp_path / "old.xls").write_bytes(b"")
    assert ".xlsx" in why_read_only(tmp_path / "old.xls")
    (tmp_path / "latin.csv").write_bytes("città,a\nx,1\n".encode("cp1252"))
    assert "UTF-8" in why_read_only(tmp_path / "latin.csv")


def test_a_sheet_with_merged_cells_changes_only_its_cells(tmp_path):
    """Merged cells do not follow the rows, so only the values may change."""
    file = make_book(tmp_path, lambda sheet: sheet.merge_cells("A3:B3"))
    with pytest.raises(TableError, match="merged"):
        apply_edit(file, "", {"sheet": "Costs", "action": "insert_rows", "at": 1, "count": 1})
    assert saved_sheet(file, {"action": "set", "row": 1, "column": 0, "values": [["Sofa"]]})["A2"].value == "Sofa"
