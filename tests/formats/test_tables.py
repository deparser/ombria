"""Tests for the table schema: dialect, types, the model-facing card, ``load`` and the sandbox."""

import json
import sqlite3
import sys
from datetime import date, datetime, time
from decimal import Decimal

import openpyxl
import pytest

from ombria.agent.tools import TABLE_GUIDANCE, ToolBox, structure_card
from ombria.execution.sandbox import run_shell
from ombria.formats import load, tables
from ombria.formats.tables import TableError, infer_schema, read_dialect, schema_from_rows
from ombria.policy.rules import load_rules, merge_layers
from tests.agent.test_write_tools import Asker
from tests.conftest import like

# fictional Italian table: ";" separator, decimal comma, thousands dots, dates dd/mm/yyyy, an affix and a missing token
ITALIAN = (
    "data;importo;descrizione;pagato;quota\n"
    "31/12/2026;1.234,56;Cena da Mario;si;12,5%\n"
    '05/06/2026;99,10;"Spesa; extra";no;3%\n'
    "01/01/2027;12.000,00;;si;n/d\n"
    "15/02/2026;5,00;Affitto;no;4%\n"
)


def fields_by_name(schema):
    """
    Index the Table Schema fields of a schema by column name.

    :param schema: the table schema
    :return: the field dictionaries by name
    """
    # the Table Schema of the table, field by field
    return {item["name"]: item for item in schema.to_table_schema()["fields"]}


def test_italian_csv_is_read_with_its_separators(tmp_path):
    """Semicolons, decimal commas, thousands dots, dd/mm/yyyy dates, a percent and a quoted separator."""
    # infer the schema of the file
    file = tmp_path / "spese.csv"
    file.write_text(ITALIAN)
    schema = infer_schema(file)
    fields = fields_by_name(schema)

    # the dialect and every column
    assert schema.dialect.to_dict() == {"delimiter": ";", "quoteChar": '"', "header": True, "encoding": "utf-8"}
    assert schema.row_count == 4 and schema.columns == ["data", "importo", "descrizione", "pagato", "quota"]
    assert fields["data"] == {"name": "data", "type": "date", "format": "%d/%m/%Y"}
    assert fields["importo"] == {"name": "importo", "type": "number", "decimalChar": ",", "groupChar": "."}
    assert fields["descrizione"] == {"name": "descrizione", "type": "string"}
    assert fields["pagato"] == {"name": "pagato", "type": "boolean", "trueValues": ["si"], "falseValues": ["no"]}
    assert fields["quota"]["suffix"] == "%" and fields["quota"]["bareNumber"] is False

    # the token that means no value, and the empty cells
    assert schema.to_table_schema()["missingValues"] == ["", "n/d"]
    assert schema.empty_counts == {"data": 0, "importo": 0, "descrizione": 1, "pagato": 0, "quota": 1}


def test_iso_csv_with_dot_decimals_and_datetimes(tmp_path):
    """A comma file with ISO dates, plain integers, dot decimals and ISO datetimes with a ``T``."""
    # the types of an English style table
    file = tmp_path / "log.csv"
    file.write_text(
        "day,qty,price,at\n2026-03-04,5,12.50,2026-03-04T10:30:00\n2026-03-05,12,8.25,2026-03-05T09:05:59\n"
    )
    schema = infer_schema(file)
    fields = fields_by_name(schema)

    # nothing here is ambiguous
    assert schema.dialect.delimiter == "," and schema.dialect.header
    assert fields["day"] == {"name": "day", "type": "date", "format": "%Y-%m-%d"}
    assert fields["qty"] == {"name": "qty", "type": "integer"}
    assert fields["price"] == {"name": "price", "type": "number", "decimalChar": "."}
    assert fields["at"] == {"name": "at", "type": "datetime", "format": "%Y-%m-%dT%H:%M:%S"}


def test_ambiguous_dates_are_resolved_by_other_rows(tmp_path):
    """A day above twelve in any row says which part is the day, in the whole column."""
    # the first rows fit both orders, the last one only month first
    file = tmp_path / "dates.csv"
    file.write_text("d\n01/02/2026\n03/04/2026\n12/25/2026\n")
    field = fields_by_name(infer_schema(file))["d"]
    assert field["format"] == "%m/%d/%Y" and "ambiguous" not in field


def test_still_ambiguous_dates_use_the_italian_order_and_say_so(tmp_path):
    """When every row fits both orders the schema chooses day first and marks the guess."""
    # nothing tells the order
    file = tmp_path / "dates.csv"
    file.write_text("d\n01/02/2026\n03/04/2026\n")
    field = fields_by_name(infer_schema(file))["d"]
    assert field["format"] == "%d/%m/%Y" and field["ambiguous"] is True


def test_ambiguous_number_separators_are_marked(tmp_path):
    """``1.234`` is a thousand in the Italian convention and a decimal in the English one."""
    # only values that fit both conventions
    file = tmp_path / "n.csv"
    file.write_text("x\n1.234\n2.500\n")
    field = fields_by_name(infer_schema(file))["x"]
    assert field["decimalChar"] == "," and field["groupChar"] == "." and field["ambiguous"] is True

    # an English table with a thousands comma is not ambiguous
    file.write_text("x;y\n1,234.50;a\n99.10;b\n")
    field = fields_by_name(infer_schema(file))["x"]
    assert field == {"name": "x", "type": "number", "decimalChar": ".", "groupChar": ","}


def test_tsv_and_pipe_separators(tmp_path):
    """Tabs and pipes are found by the number of columns of the rows."""
    # a tab separated file and a pipe separated one
    (tmp_path / "a.tsv").write_text("name\tage\nAnna\t31\nLuca\t47\n")
    (tmp_path / "b.csv").write_text("name|age|city\nAnna|31|Roma\nLuca|47|Milano\n")
    assert read_dialect(tmp_path / "a.tsv").delimiter == "\t"
    assert read_dialect(tmp_path / "b.csv").delimiter == "|"


def test_latin_1_and_bom_files(tmp_path):
    """The encoding is found by decoding the file: a Latin file is not utf-8, a BOM is reported."""
    # a cp1252 file with an accent, a utf-8 file with a byte order mark and a plain utf-8 one
    (tmp_path / "latin.csv").write_bytes("città;n\nRoma;1\nMilano;2\n".encode("cp1252"))
    (tmp_path / "bom.csv").write_bytes(b"\xef\xbb\xbf" + "città,n\nRoma,1\n".encode())
    (tmp_path / "plain.csv").write_text("città,n\nRoma,1\n", encoding="utf-8")
    assert read_dialect(tmp_path / "latin.csv").encoding == "cp1252"
    assert read_dialect(tmp_path / "bom.csv").encoding == "utf-8-sig"
    assert read_dialect(tmp_path / "plain.csv").encoding == "utf-8"

    # the accent survives in the column name, and the BOM is not part of it
    assert infer_schema(tmp_path / "latin.csv").columns == ["città", "n"]
    assert infer_schema(tmp_path / "bom.csv").columns == ["città", "n"]


def test_booleans_are_conservative(tmp_path):
    """Words are booleans; a column of 0 and 1 stays an integer; a mixed column is text."""
    # three kinds of columns
    file = tmp_path / "b.csv"
    file.write_text("flag,bit,mix\nTrue,1,true\nfalse,0,maybe\nTRUE,1,false\n")
    fields = fields_by_name(infer_schema(file))
    assert fields["flag"]["type"] == "boolean" and fields["flag"]["trueValues"] == ["true"]
    assert fields["bit"]["type"] == "integer" and fields["mix"]["type"] == "string"


def test_missing_tokens_do_not_change_the_type(tmp_path):
    """Tokens such as N/A, - and NULL are no value, and are counted as empty cells."""
    # numbers with several tokens for "no value"
    file = tmp_path / "m.csv"
    file.write_text("v,w\n1,a\nN/A,b\n3,-\n-,c\nNULL,d\n")
    schema = infer_schema(file)
    assert fields_by_name(schema)["v"]["type"] == "integer"
    assert schema.empty_counts["v"] == 3 and schema.missing_values == ["-", "n/a", "null"]


def test_leading_zeros_and_mixed_columns_are_text(tmp_path):
    """Codes such as 00123 are not integers, and a column with a bad date is text."""
    # a code with leading zeros and dates with a typo
    file = tmp_path / "c.csv"
    file.write_text("code,d\n00123,2026-01-05\n00456,2026-13-45\n")
    fields = fields_by_name(infer_schema(file))
    assert fields["code"]["type"] == "string" and fields["d"]["type"] == "string"


def test_header_detection(tmp_path):
    """A header is found when a typed column does not accept its first cell, and numbered columns are made otherwise."""
    # with a header
    with_header = tmp_path / "h.csv"
    with_header.write_text("name,age\nAnna,31\nLuca,47\n")
    assert read_dialect(with_header).header and infer_schema(with_header).row_count == 2

    # without a header the first row is data and the columns are numbered
    without = tmp_path / "n.csv"
    without.write_text("Anna,31\nLuca,47\nSara,29\n")
    schema = infer_schema(without)
    assert not schema.dialect.header and schema.row_count == 3 and schema.columns == ["column_1", "column_2"]

    # an explicit answer wins, and names are never empty or repeated
    schema = schema_from_rows([["a", "", "a"], ["1", "2", "3"]], header=True)
    assert schema.columns == ["a", "column_2", "a_2"]


def test_unpadded_dates_and_times_stay_unpadded(tmp_path):
    """A column written without leading zeros says so in its field."""
    # days and months with one digit
    file = tmp_path / "u.csv"
    file.write_text("d,t\n1/2/2026,9:05\n3/4/2026,8:15\n")
    schema = infer_schema(file)
    assert fields_by_name(schema)["d"]["padded"] is False


def test_the_schema_and_the_card_contain_no_real_value(tmp_path):
    """A table of unique markers and numbers never shows any of them: no min, max, distinct or frequent values."""
    # unique marker strings, numbers, dates and a repeated word
    lines = ["label;amount;day;kind"]
    markers = []
    for number in range(40):
        label, amount, day = f"zq{number}marker", f"{7000 + number * 13},{number:02d}", f"{number % 28 + 1:02d}/03/2025"
        markers += [label, amount]
        lines.append(f"{label};{amount};{day};frequentword")
    file = tmp_path / "marker.csv"
    file.write_text("\n".join(lines) + "\n")

    # the card and the schema
    card = structure_card(file, "marker.csv")
    schema = infer_schema(file)
    text = card + json.dumps(schema.to_table_schema())
    for marker in markers:
        assert marker not in text
    assert "frequentword" not in text and "marker" not in text.replace("marker.csv", "")
    assert not any(key in text.lower() for key in ("minimum", "maximum", '"min"', '"max"', "mean", "distinct"))


def test_card_shape_at_level_three(tmp_path):
    """The card has the file name, the dialect, the Table Schema fields, and the counts."""
    # read a table at level 3
    (tmp_path / "spese.csv").write_text(ITALIAN)
    box = ToolBox(tmp_path, merge_layers([like(3)]))
    card = box.execute("read", {"path": "spese.csv"})

    # one line per field, written as compact JSON
    lines = card.splitlines()
    assert lines[0] == "table spese.csv: structure only, the values are not shown"
    assert lines[1] == 'dialect: {"delimiter":";","quoteChar":"\\"","header":true,"encoding":"utf-8"}'
    assert "rows: 4" in lines and "columns: 5" in lines
    assert '  {"name":"data","type":"date","format":"%d/%m/%Y"}' in lines
    assert 'missingValues: ["","n/d"]' in lines
    assert "empty cells: data 0, importo 0, descrizione 1, pagato 0, quota 1" in lines
    assert not any(line.startswith("example") for line in lines)
    assert "Mario" not in card and "1.234,56" not in card


def test_workbook_card_uses_the_same_inference(tmp_path):
    """The rows of a workbook go through the same schema code, one schema per sheet."""
    # in-memory rows as the extractor gives them
    schema = schema_from_rows([["when", "amount"], ["2026-03-04 10:30:00", "12.5"], ["2026-03-05 00:00:00", "7"]])
    fields = fields_by_name(schema)
    assert fields["when"]["format"] == "%Y-%m-%d %H:%M:%S" and fields["amount"]["type"] == "number"
    assert schema.dialect is None and "dialect" not in schema.to_table_schema()


def test_types_are_inferred_from_a_limited_number_of_rows(tmp_path, monkeypatch):
    """Rows beyond the limit are counted but not used for the types."""
    # a limit of two rows: the bad value after it does not change the type, and the card says so
    monkeypatch.setattr(tables, "MAX_INFERENCE_ROWS", 2)
    file = tmp_path / "big.csv"
    file.write_text("n\n1\n2\nabc\n")
    schema = infer_schema(file)
    assert schema.row_count == 3 and schema.inferred_rows == 2 and fields_by_name(schema)["n"]["type"] == "integer"
    assert "types inferred from the first 2 rows" in structure_card(file, "big.csv")


def test_ls_summarizes_tables_only_when_hidden(tmp_path):
    """At level 3 a table is listed with its size, below it is listed by name."""
    # a table, a note and a folder
    (tmp_path / "spese.csv").write_text(ITALIAN)
    (tmp_path / "note.txt").write_text("x\n")
    (tmp_path / "sub").mkdir()
    level_3 = ToolBox(tmp_path, merge_layers([like(3)])).execute("ls", {})
    level_2 = ToolBox(tmp_path, merge_layers([like(2)])).execute("ls", {})
    assert level_3.splitlines() == ["sub/", "note.txt", "spese.csv  (table: 4 rows, 5 columns)"]
    assert level_2.splitlines() == ["sub/", "note.txt", "spese.csv"]


def test_system_prompt_mentions_tables_only_at_level_three_with_tools_and_data(tmp_path, make_gateway):
    """The extra guidance needs tools that run code, level 3 and a data file in the folder."""

    def system(box, folder_has_table=True):
        """Send one message and return the system prompt that left."""
        gateway, client = make_gateway(["ok"], tools=box)
        gateway.send("hello")
        return client.requests[0]["messages"][0]["content"]

    # level 3, a table and tools that run code
    (tmp_path / "spese.csv").write_text(ITALIAN)
    rules = merge_layers([like(3)])
    assert TABLE_GUIDANCE in system(ToolBox(tmp_path, rules, Asker(True)))
    assert "from ombria.formats import load" in TABLE_GUIDANCE

    # no code tool, another level, or no data file: the plain prompt
    assert TABLE_GUIDANCE not in system(ToolBox(tmp_path, rules))
    assert TABLE_GUIDANCE not in system(ToolBox(tmp_path, merge_layers([like(2)]), Asker(True)))
    empty = tmp_path / "empty"
    empty.mkdir()
    assert TABLE_GUIDANCE not in system(ToolBox(empty, rules, Asker(True)))


def test_python_tool_describes_load(tmp_path):
    """The python tool says how to read a table."""
    # the description is part of the schema sent to the model
    box = ToolBox(tmp_path, None, Asker(True))
    description = next(item for item in box.schemas if item["function"]["name"] == "python")["function"]["description"]
    assert "from ombria.formats import load" in description


def test_load_gives_typed_rows(tmp_path):
    """``load`` yields dictionaries with date, Decimal, int, bool and None values, and knows its columns."""
    # the Italian table with a missing token
    (tmp_path / "spese.csv").write_text(ITALIAN)
    table = load(tmp_path / "spese.csv")
    rows = list(table)

    # columns, length and typed values
    assert table.columns == ["data", "importo", "descrizione", "pagato", "quota"] and len(table) == 4
    assert table.schema.row_count == 4
    assert rows[0] == {
        "data": date(2026, 12, 31),
        "importo": Decimal("1234.56"),
        "descrizione": "Cena da Mario",
        "pagato": True,
        "quota": Decimal("12.5"),
    }
    assert rows[1]["descrizione"] == "Spesa; extra" and rows[1]["pagato"] is False
    assert rows[2]["descrizione"] is None and rows[2]["quota"] is None
    assert sum(row["importo"] for row in rows) == Decimal("13338.66")


def test_load_other_types_and_relative_paths(tmp_path, monkeypatch):
    """Datetimes and times are parsed, and a relative path starts from the current folder."""
    # a table read through a relative path
    (tmp_path / "t.csv").write_text("at,hour,n\n2026-03-04 10:30:00,9:05,5\n2026-03-05 11:00:00,10:15,\n")
    monkeypatch.chdir(tmp_path)
    rows = list(load("t.csv"))
    assert rows[0] == {"at": datetime(2026, 3, 4, 10, 30), "hour": time(9, 5), "n": 5}
    assert rows[1]["n"] is None


def test_load_error_does_not_show_the_value(tmp_path, monkeypatch):
    """A row beyond the inference limit that does not fit its type is reported by position, not by value."""
    # the limit hides the bad value from the inference
    monkeypatch.setattr(tables, "MAX_INFERENCE_ROWS", 1)
    (tmp_path / "bad.csv").write_text("n\n1\nsecretvalue\n")
    with pytest.raises(TableError) as error:
        list(load(tmp_path / "bad.csv"))
    assert "secretvalue" not in str(error.value) and "row 2" in str(error.value)


def test_load_reads_a_workbook(tmp_path):
    """A workbook is loaded through the same schema, one sheet at a time."""
    # a fictional workbook
    import openpyxl

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["label", "amount"])
    sheet.append(["a", 3])
    sheet.append(["b", 4.5])
    book.save(tmp_path / "book.xlsx")
    table = load(tmp_path / "book.xlsx")
    assert table.columns == ["label", "amount"] and [row["amount"] for row in table] == [Decimal(3), Decimal("4.5")]
    with pytest.raises(TableError):
        load(tmp_path / "book.xlsx", "Missing")


@pytest.fixture
def real_sandbox(tmp_path_factory):
    """
    Skip a test when the sandbox cannot be applied here, so that a test that must fail never passes by accident.

    :param tmp_path_factory: factory for temporary folders
    :return: nothing
    """
    # run a trivial command and skip when the profile cannot be applied
    if sys.platform != "darwin":
        pytest.skip("sandbox-exec is macOS only")
    if "sandbox_apply" in run_shell("true", tmp_path_factory.mktemp("probe")).stderr:
        pytest.skip("sandbox-exec cannot be applied here (nested sandbox)")


def test_script_with_load_runs_in_the_level_three_sandbox(tmp_path, real_sandbox):
    """A script that imports ``ombria.formats.table`` reads the table in the sandbox and writes totals to a csv."""
    # a level 3 session over the Italian table, with the real sandbox
    (tmp_path / "spese.csv").write_text(ITALIAN)
    box = ToolBox(tmp_path, merge_layers([like(3)]), Asker(True))
    script = (
        "from ombria.formats import load\n"
        "rows = list(load('spese.csv'))\n"
        "total = sum(row['importo'] for row in rows)\n"
        "print('secret-output', total)\n"
        "open('totali.csv', 'w').write(f'totale\\n{total}\\n')\n"
    )
    result = box.execute("python", {"script": script, "data": True})

    # the totals are in a csv, the output stayed local, and the model got only the exit code and the card
    assert "exit code: 0" in result and "output withheld" in result and "secret-output" not in result
    assert (tmp_path / "totali.csv").read_text() == "totale\n13338.66\n"
    assert "table totali.csv: structure only" in result and "13338.66" not in result


def test_script_with_load_reads_json_and_sqlite_in_the_level_three_sandbox(tmp_path, real_sandbox):
    """In the real sandbox a script reads a JSON file and a database (read only) and writes its result to a csv."""
    # a fictional JSON file and database, both marked as level 3
    (tmp_path / "orders.json").write_text(json.dumps([{"total": 5}, {"total": 7}]))
    connection = sqlite3.connect(tmp_path / "shop.db")
    connection.execute("create table item(price integer)")
    connection.executemany("insert into item values (?)", [(3,), (4,)])
    connection.commit()
    connection.close()
    box = ToolBox(tmp_path, merge_layers([like(3)]), Asker(True))
    script = (
        "from ombria.formats import load\n"
        "orders = load('orders.json')\n"
        "database = load('shop.db')\n"
        "total = sum(row['total'] for row in orders) + database.execute('select sum(price) from item').fetchone()[0]\n"
        "open('sums.csv', 'w').write(f'sum\\n{total}\\n')\n"
        "try:\n"
        "    database.execute('insert into item values (1)')\n"
        "except Exception:\n"
        "    open('readonly.csv', 'w').write('ok\\n')\n"
    )
    result = box.execute("python", {"script": script, "data": True})

    # the script succeeded, the sum is right and the database could not be written
    assert "exit code: 0" in result
    assert (tmp_path / "sums.csv").read_text() == "sum\n19\n"
    assert (tmp_path / "readonly.csv").exists()


SECRET_VALUE = "Zelda-Quartz-4417"


def make_protected_files(root):
    """Create one file per protected format, each holding the same fictional value."""
    (root / "t.csv").write_text(f"name,amount\n{SECRET_VALUE},10\n")
    book = openpyxl.Workbook()
    book.active.append(["name", "amount"])
    book.active.append([SECRET_VALUE, 10])
    book.save(root / "t.xlsx")
    (root / "t.json").write_text(json.dumps({"rows": [{"name": SECRET_VALUE, "amount": 10}]}))
    (root / "t.jsonl").write_text(json.dumps({"name": SECRET_VALUE, "amount": 10}) + "\n")
    with sqlite3.connect(root / "t.sqlite") as database:
        database.execute("create table t (name text, amount integer)")
        database.execute("insert into t values (?, 10)", (SECRET_VALUE,))
    (root / ".ombria.toml").write_text('[paths]\nlevel2 = ["t.csv", "t.xlsx", "t.json", "t.jsonl", "t.sqlite"]\n')


SCRIPTS = {
    "t.csv": "print(next(iter(load('t.csv'))))",
    "t.xlsx": "print(next(iter(load('t.xlsx'))))",
    "t.json": "print(load('t.json'))",
    "t.jsonl": "print(load('t.jsonl'))",
    "t.sqlite": "print([dict(r) for r in load('t.sqlite').execute('select * from t')])",
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_result_box_is_general_for_every_protected_format(tmp_path, real_sandbox, name):
    """For each structure-only format the user's box shows the value and the model never gets it."""
    make_protected_files(tmp_path)
    shown = []
    box = ToolBox(
        tmp_path,
        load_rules(tmp_path),
        confirm=lambda *args: True,
        show_local=lambda title, text: shown.append((title, text)),
    )
    script = f"from ombria.formats import load\n{SCRIPTS[name]}\n"
    returned = box.execute("python", {"script": script, "data": True})

    # the user's box has the real value; what goes back to the model has none of it
    assert any(SECRET_VALUE in text for _, text in shown), (name, shown)
    assert SECRET_VALUE not in returned and "output withheld" in returned
