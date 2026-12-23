"""Tests for the structure of JSON, JSON lines and SQLite files, and for ``load`` on every data format."""

import json
import sqlite3

import openpyxl
import pytest

from ombria.agent.tools import ToolBox, ToolError, structure_card
from ombria.formats import load
from ombria.formats.structure import StructureError, describe_structure
from ombria.policy.rules import merge_layers

# Fictional values that must never appear in a description: names, an email, a category word, numbers and dates.
SENTINELS = (
    "Zelda Quartz",
    "zelda.quartz@example.org",
    "categoriaxyzzy",
    "7654321",
    "98765.4321",
    "keyvalueqwerty",
    "orbital-77",
    "2031-02-03",
)


def orders() -> list[dict]:
    """
    Build fictional orders: nested objects, arrays, an optional field and a date.

    :return: the documents
    """
    # every third order has a note; the arrays have one to three lines
    return [
        {
            "id": 7654321 + number,
            "customer": {"name": "Zelda Quartz", "email": "zelda.quartz@example.org"},
            "lines": [{"sku": "orbital-77", "kind": "categoriaxyzzy", "price": 98765.4321}] * (1 + number % 3),
            "paid": bool(number % 2),
            "created": "2031-02-03",
            **({"note": "keyvalueqwerty"} if number % 3 == 0 else {}),
        }
        for number in range(12)
    ]


def make_files(folder) -> dict:
    """
    Write one file of every structured format, all full of the sentinels.

    :param folder: the folder to write in
    :return: the paths by name
    """
    # json document, json lines, a map keyed by emails, a database and a workbook
    docs = orders()
    (folder / "orders.json").write_text(json.dumps(docs))
    (folder / "orders.jsonl").write_text("\n".join(json.dumps(item) for item in docs))
    (folder / "people.json").write_text(json.dumps({"zelda.quartz@example.org": {"age": 7654321}, "b@example.org": {}}))
    connection = sqlite3.connect(folder / "shop.db")
    connection.executescript(
        "create table country(id integer primary key, name text not null);"
        "create table customer(id integer primary key, country_id integer references country(id), name text);"
        "insert into customer values (7654321, 1, 'Zelda Quartz');"
        "insert into country values (1, 'categoriaxyzzy');"
    )
    connection.commit()
    connection.close()
    book = openpyxl.Workbook()
    book.active.append(["label", "amount"])
    book.active.append(["Zelda Quartz", 98765.4321])
    book.save(folder / "book.xlsx")
    return {name: folder / name for name in ("orders.json", "orders.jsonl", "people.json", "shop.db", "book.xlsx")}


def test_no_description_contains_a_value(tmp_path):
    """Whatever the format, the card has no value of the file: names, numbers, emails, dates, categories, map keys."""
    # one card for every format, read through the same function as the model
    for name, file in make_files(tmp_path).items():
        card = structure_card(file, name)
        for sentinel in SENTINELS:
            assert sentinel not in card, (name, sentinel)
        assert "structure only" in card


def test_json_describes_nesting_arrays_and_optional_fields(tmp_path):
    """Objects, arrays with their length range, formats and absent fields are described."""
    # the card of the orders
    card = structure_card(make_files(tmp_path)["orders.json"], "orders.json")
    lines = card.splitlines()

    # an array of objects, a nested object, string formats and an optional field with its counts
    assert "root: array, 12 items" in lines
    assert "      email: string (email)" in lines and "    created: string (date)" in lines
    assert "    lines: array, 1 to 3 items" in lines and "        price: number" in lines
    assert "    paid: boolean" in lines and "    note: string (absent in 8 of 12)" in lines


def test_json_lines_count_the_documents(tmp_path):
    """One document per line: the card says how many and describes the merged structure."""
    # the same orders as lines
    card = structure_card(make_files(tmp_path)["orders.jsonl"], "orders.jsonl")
    assert "JSON lines: 12 documents" in card and "note: string (absent in 8 of 12)" in card


def test_keys_that_are_data_are_not_listed(tmp_path):
    """An object keyed by emails says that the keys vary, and describes what every entry has."""
    # a map from emails to records
    card = structure_card(make_files(tmp_path)["people.json"], "people.json")
    assert "keys vary" in card and "age: integer" in card and "example.org" not in card


def test_many_distinct_keys_make_a_map(tmp_path):
    """More fixed names than a record can have is a map, even if no key looks like data."""
    # sixty keys made of plain words
    (tmp_path / "wide.json").write_text(json.dumps({"w" + "a" * number: 1 for number in range(60)}))
    assert "keys vary" in structure_card(tmp_path / "wide.json", "wide.json")


def test_sqlite_lists_tables_columns_keys_and_rows(tmp_path):
    """A database is described with declared types, keys and the number of rows."""
    # the shop database
    card = structure_card(make_files(tmp_path)["shop.db"], "shop.db")
    lines = card.splitlines()
    assert "table customer: 1 rows" in lines and "  id: INTEGER, primary key" in lines
    assert "  name: TEXT, not null" in lines and "  foreign key country_id -> country.id" in lines


def test_describing_a_database_never_changes_it(tmp_path):
    """The file is opened read only: it has the same bytes afterwards."""
    # describe, then compare
    file = make_files(tmp_path)["shop.db"]
    before = file.read_bytes()
    structure_card(file, "shop.db")
    assert file.read_bytes() == before


def test_broken_files_raise_an_error_without_content(tmp_path):
    """A file that is not valid says so, without showing any of its text."""
    # invalid JSON and a file that is not a database
    (tmp_path / "bad.json").write_text('{"name": "Zelda Quartz", ')
    (tmp_path / "bad.db").write_text("Zelda Quartz is not a database")
    for name in ("bad.json", "bad.db"):
        with pytest.raises(ToolError) as error:
            structure_card(tmp_path / name, name)
        assert "Zelda" not in str(error.value)
    with pytest.raises(StructureError):
        describe_structure(tmp_path / "notes.txt")


def test_structure_only_json_is_hidden_and_text_json_is_not(tmp_path):
    """A JSON file is masked text by default; at level 2 the model gets its structure and nothing else."""
    # the same file with the defaults and with a manual level 2
    make_files(tmp_path)
    plain = ToolBox(tmp_path, merge_layers([])).execute("read", {"path": "orders.json"})
    hidden = ToolBox(tmp_path, merge_layers([{"paths": {"level2": ["orders.json"]}}])).execute(
        "read", {"path": "orders.json"}
    )
    assert "categoriaxyzzy" in plain
    assert "categoriaxyzzy" not in hidden and "root: array, 12 items" in hidden


def test_load_reads_every_data_format(tmp_path):
    """A script gets the parsed data of a JSON file, the documents of JSON lines and a read-only database."""
    # the same files as before
    files = make_files(tmp_path)
    assert len(load(files["orders.json"])) == 12 and load(files["orders.json"])[0]["paid"] is False
    assert len(load(files["orders.jsonl"])) == 12
    assert len(load(files["book.xlsx"])) == 1

    # the database can be queried and cannot be written
    connection = load(files["shop.db"])
    assert connection.execute("select count(*) from customer").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("insert into country values (2, 'x')")
