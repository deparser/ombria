"""Tests for the ``bash`` and ``python`` tools: confirmation, sandbox arguments, output policy and structure cards."""

import openpyxl
import pytest

from ombria.agent.tools import MAX_ERROR_CHARS, ToolBox, shorten_error, structure_card
from ombria.config.files import CONFIG_DIR
from ombria.execution.sandbox import SandboxResult, SandboxUnavailableError, glob_filter
from ombria.policy.rules import DEFAULT_DATA_GLOBS, load_rules, merge_layers
from tests.agent.test_write_tools import Asker
from tests.conftest import like, tool_call

# fictional table used by the tests: none of these values may reach the model at level 3
TABLE = (
    "name,age,price,joined\n"
    "Anna Bianchi,31,12.50,2020-03-15\n"
    "Luca Verdi,47,8.25,2019-11-02\n"
    "Sara Neri,29,100.10,2021-07-30\n"
    "Paolo Gialli,,3.75,2018-01-09\n"
)
REAL_VALUES = (
    "Anna",
    "Bianchi",
    "Luca",
    "Verdi",
    "Sara",
    "Neri",
    "Paolo",
    "Gialli",
    "12.50",
    "8.25",
    "100.10",
    "3.75",
    "2020-03-15",
    "2019-11-02",
    "2021-07-30",
    "2018-01-09",
    "31",
    "47",
    "29",
)


class FakeRunner:
    """
    A stand-in for the sandbox runners that records its calls and returns a prepared result.

    :ivar result: what to return, or an exception to raise
    :ivar calls: the ``(command, workdir, options)`` of every call
    """

    def __init__(self, result):
        """
        Create the fake runner.

        :param result: the result to return, or an exception to raise
        :return: nothing
        """
        # remember the result and start with no calls
        self.result = result
        self.calls = []

    def __call__(self, command, workdir, **options):
        """
        Record a call and answer it.

        :param command: the command line or the argument list
        :param workdir: the working directory
        :param options: the other arguments, such as ``denied_paths``
        :return: the prepared result
        """
        # keep the call for the assertions
        self.calls.append((command, workdir, options))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def runner(monkeypatch):
    """
    Replace both sandbox runners used by the tools, so the tests never need ``sandbox-exec``.

    :param monkeypatch: the pytest fixture
    :return: the fake runner shared by ``bash`` and ``python``
    """
    # the tools look the runners up in their own module
    fake = FakeRunner(SandboxResult(0, "hello\n", ""))
    monkeypatch.setattr("ombria.agent.tools.run_shell", fake)
    monkeypatch.setattr("ombria.agent.tools.run_sandboxed", fake)
    return fake


def make_box(tmp_path, level=2, answer=True, table=True):
    """
    Create tools that can run code, on a folder with a table, a secret file and a note.

    :param tmp_path: the temporary folder
    :param level: the chosen level
    :param answer: what the confirmation answers
    :param table: whether to create the table
    :return: the tool box, the confirmation and the list of what was shown to the user
    """
    # a fictional table, a credential and a note
    if table:
        (tmp_path / "people.csv").write_text(TABLE)
    (tmp_path / ".env").write_text("TOKEN=abc\n")
    (tmp_path / "private").mkdir()
    (tmp_path / "note.txt").write_text("hello\n")
    asker, shown = Asker(answer), []
    box = ToolBox(tmp_path, merge_layers([like(level)]), asker, lambda title, text: shown.append((title, text)))
    return box, asker, shown


def test_run_tools_need_a_confirmation(tmp_path):
    """Without a confirmation the model is not offered ``bash`` and ``python``."""
    # no callback, no tools
    box = ToolBox(tmp_path)
    assert {schema["function"]["name"] for schema in box.schemas} == {"ls", "read", "grep"}
    assert "unknown tool" in box.execute("bash", {"command": "ls"})

    # with a callback they exist
    names = {schema["function"]["name"] for schema in make_box(tmp_path)[0].schemas}
    assert {"bash", "python"} <= names


def test_denied_command_is_not_run(tmp_path, runner):
    """When the user says no, nothing runs and the model is told."""
    # the user denies
    box, asker, _ = make_box(tmp_path, answer=False)
    assert "denied" in box.execute("bash", {"command": "rm note.txt"})
    assert not runner.calls

    # the user saw the command in clear text
    assert asker.calls == [("run", "bash", "rm note.txt")]


def test_command_runs_in_the_sandbox_with_secret_paths_denied(tmp_path, runner):
    """The runner gets the workdir and every level 1 path, plus the user folder."""
    # run a command and a script
    box, asker, _ = make_box(tmp_path)
    box.execute("bash", {"command": "ls"})
    box.execute("python", {"script": "print(1)"})

    # both go through the runner with the same denied paths
    (command, workdir, options), (script_command, _, script_options) = runner.calls
    assert command == "ls" and workdir == tmp_path.resolve()
    assert script_command[1:] == ["-c", "print(1)"] and script_options == options
    denied = set(options["denied_paths"])
    assert {tmp_path.resolve() / ".env", CONFIG_DIR} <= denied
    assert tmp_path.resolve() / "note.txt" not in denied and tmp_path.resolve() / "people.csv" not in denied
    assert asker.calls[1] == ("run", "python", "print(1)")


def test_placeholders_and_empty_commands_are_refused_before_asking(tmp_path, runner):
    """A command with an unresolved placeholder or no text is not run."""
    box, asker, _ = make_box(tmp_path)
    assert "unknown placeholder" in box.execute("bash", {"command": "cat <PERSON_9>.txt"})
    assert "empty" in box.execute("bash", {"command": "  "})
    assert not asker.calls and not runner.calls


def test_level_two_output_goes_back_and_is_masked_by_the_gateway(tmp_path, runner, make_gateway):
    """Below level 3 stdout and stderr return to the model, through the masker like any tool result."""
    # a fictional name in the output
    runner.result = SandboxResult(0, "client: Mario Rossi\n", "warning\n", changed_files=["out.txt"])
    box, _, shown = make_box(tmp_path)
    (tmp_path / "out.txt").write_text("result\n")
    gateway, client = make_gateway([[tool_call("bash", {"command": "cat note.txt"})], "ok"], tools=box)
    gateway.send("run it")

    # the model gets the output with a placeholder, the user sees everything
    sent = str(client.requests[1]["messages"][-1]["content"])
    assert "Mario Rossi" not in sent and "<PERSON_1>" in sent and "exit code: 0" in sent and "out.txt" in sent
    assert "Mario Rossi" in shown[0][1]


def test_level_three_withholds_the_output_and_describes_produced_tables(tmp_path, runner):
    """With a table in the folder, the model gets the exit code, a short error and the card of the new table."""
    # the command prints real values, fails with numbers in the message, and writes a table
    box, _, shown = make_box(tmp_path, level=3)
    (tmp_path / "out.csv").write_text(TABLE)
    runner.result = SandboxResult(
        1, "Anna Bianchi 31\n", "Traceback\nValueError: bad row 42\n", changed_files=["out.csv"]
    )
    result = box.execute("bash", {"command": "python make.py", "data": True})

    # nothing from stdout, no digit from stderr, no real value anywhere
    assert "exit code: 1" in result and "output withheld" in result
    assert "ValueError: bad row ##" in result and "42" not in result
    assert "table out.csv: structure only" in result and "rows: 4" in result and ".env" not in result
    for value in REAL_VALUES:
        assert value not in result

    # the user sees the whole output locally
    assert "Anna Bianchi 31" in shown[0][1] and "42" in shown[0][1]


def test_level_three_without_tables_returns_the_output(tmp_path, runner):
    """Database mode only applies when the folder has a table."""
    # no table in the folder
    box, _, _ = make_box(tmp_path, level=3, table=False)
    runner.result = SandboxResult(0, "hello\n", "")
    assert "stdout:\nhello" in box.execute("bash", {"command": "echo hello"})


def test_timeout_is_reported(tmp_path, runner):
    """A timeout reaches the model, also in database mode."""
    box, _, _ = make_box(tmp_path, level=3)
    runner.result = SandboxResult(-9, "", "", timed_out=True)
    assert "timed out: yes" in box.execute("bash", {"command": "sleep 100"})


def test_sandbox_unavailable_is_an_error_and_nothing_runs(tmp_path, runner):
    """Without the sandbox the model gets a clear error, and the code is never run another way."""
    # the runner refuses
    runner.result = SandboxUnavailableError("missing")
    box, _, shown = make_box(tmp_path)
    assert "sandbox is not available" in box.execute("bash", {"command": "ls"})
    assert len(runner.calls) == 1 and not shown


def test_shorten_error_strips_digits_and_keeps_the_end():
    """Every digit becomes ``#`` and only the last characters are kept."""
    assert shorten_error("line 12: value 3.14") == "line ##: value #.##"
    long_text = "x" * 2000 + "ValueError 99"
    short = shorten_error(long_text)
    assert len(short) == MAX_ERROR_CHARS and short.endswith("ValueError ##")


def test_shorten_error_keeps_every_failure_of_a_chained_command():
    """The frames of long tracebacks are dropped, so an early failure is not pushed out by the later ones."""
    # two steps fail with deep tracebacks, a third one with a shell message
    frames = "".join(f'  File "/lib/module_{n}.py", line {n}, in step\n    call_{n}()\n' for n in range(12))
    error = (
        f"Traceback (most recent call last):\n{frames}PermissionError: [Errno 1] Operation not permitted: 'a.md'\n"
        f"Traceback (most recent call last):\n{frames}FileNotFoundError: [Errno 2] No such file: 'b.csv'\n"
        "cat: c.csv: Operation not permitted\n"
    )
    short = shorten_error(error)

    # one line per failure, and none of the frames
    assert short.splitlines() == [
        "PermissionError: [Errno #] Operation not permitted: 'a.md'",
        "FileNotFoundError: [Errno #] No such file: 'b.csv'",
        "cat: c.csv: Operation not permitted",
    ]


def test_shorten_error_keeps_an_error_made_only_of_indented_lines():
    """An error with no line at the margin is not emptied by the filter of the frames."""
    assert shorten_error("    bad value 7\n") == "bad value #"


def test_withheld_output_shows_an_early_failure_when_the_last_step_succeeds(tmp_path, runner):
    """With the data flag the exit code is the one of the last step, so the error lines tell the model what failed."""
    # the first step fails deep in a traceback, the last one succeeds
    box, _, _ = make_box(tmp_path, level=3)
    frames = "".join(f'  File "/lib/module_{n}.py", line {n}, in step\n    call_{n}()\n' for n in range(20))
    runner.result = SandboxResult(0, "done\n", f"Traceback (most recent call last):\n{frames}KeyError: 'total'\n")
    result = box.execute("bash", {"command": "python3 report.py; echo done", "data": True})

    # the model sees that the run succeeded overall and that a step failed, with the kind of error
    assert "exit code: 0" in result and "output withheld" in result and "error: KeyError: 'total'" in result


def test_card_has_no_example_rows_and_no_real_value(tmp_path):
    """The card describes the format of every column and shows no row at all, invented or real."""
    # describe the table
    file = tmp_path / "people.csv"
    file.write_text(TABLE)
    card = structure_card(file, "people.csv")

    # the structure is there, the rows are not
    assert '"name":"price"' in card and "example rows" not in card and "rows: 4" in card
    for value in REAL_VALUES:
        assert value not in card


def test_card_of_a_workbook_uses_the_extracted_sheets(tmp_path):
    """An xlsx is described sheet by sheet."""
    # a fictional workbook with two columns
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["label", "amount"])
    sheet.append(["Anna Bianchi", 1234])
    sheet.append(["Luca Verdi", 5678])
    book.save(tmp_path / "book.xlsx")

    # structure, no value
    card = structure_card(tmp_path / "book.xlsx", "book.xlsx")
    assert "sheet Data:" in card and "rows: 2" in card and '{"name":"amount","type":"integer"}' in card
    for value in ("Anna", "Bianchi", "Verdi", "1234", "5678"):
        assert value not in card


def test_level_3_commands_may_write_only_data_files(tmp_path, runner):
    """With a table, the runner gets the data-file filters: the default formats and the paths set to level 2."""
    # a manual structure-only assignment next to the table
    box, _, _ = make_box(tmp_path, level=3)
    box.rules = merge_layers([like(3, paths={"level2": ["exports/"]})])
    box.execute("bash", {"command": "ls", "data": True})
    filters = runner.calls[0][2]["write_allow"]

    # one regex for each default format, one for the user folder and one for temporary files; secrets still denied
    assert len(filters) == len(DEFAULT_DATA_GLOBS) + 2 and all(item.startswith("(regex #") for item in filters)
    assert any("[eE][xX][pP]" in item for item in filters)
    assert tmp_path.resolve() / ".env" in runner.calls[0][2]["denied_paths"]


def test_level_3_denies_writes_to_secret_names_and_data_files_of_other_levels(tmp_path, runner):
    """At level 3 the runner also gets explicit denials: level 1 names, and data files moved to another level."""
    # a table the user moved to level 4, and one left at level 3
    (tmp_path / "notes.csv").write_text("a,b\n")
    box, _, _ = make_box(tmp_path, level=3)
    box.rules = merge_layers([like(3, paths={"level4": ["notes.csv"]})])
    box.execute("bash", {"command": "ls", "data": True})
    deny = runner.calls[0][2]["write_deny"]

    # the existing level 4 file is denied literally, the secret names by regex, the normal table is not listed
    assert f'(literal "{tmp_path.resolve() / "notes.csv"}")' in deny
    assert any("[sS][eE][cC][rR][eE][tT]" in item for item in deny)

    # the user's original table is copied first, so the code may change it and the user accepts or refuses after
    assert f'(literal "{tmp_path.resolve() / "people.csv"}")' not in deny


def test_originals_and_files_the_agent_created_are_writable_with_the_data_flag(tmp_path, runner):
    """A structure-only original is open because it was copied; a result file the code created stays writable."""
    box, _, _ = make_box(tmp_path, level=3)
    original = f'(literal "{tmp_path.resolve() / "people.csv"}")'
    result = f'(literal "{tmp_path.resolve() / "result.csv"}")'

    # first run: the original is open; the command creates result.csv
    runner.result = SandboxResult(0, "", "", changed_files=["result.csv"])
    box.execute("bash", {"command": "make result", "data": True})
    assert original not in runner.calls[0][2]["write_deny"]
    (tmp_path / "result.csv").write_text("a\n1\n")

    # second run: neither is denied
    box.execute("bash", {"command": "make result again", "data": True})
    deny = runner.calls[1][2]["write_deny"]
    assert original not in deny and result not in deny


@pytest.mark.parametrize("level", [1, 2])
def test_below_level_3_writes_are_not_restricted(tmp_path, runner, level):
    """Below level 3 the runner gets no write restriction but the level 1 names, which no code may create."""
    box, _, _ = make_box(tmp_path, level=level)
    box.execute("python", {"script": "print(1)", "data": True})
    assert "write_allow" not in runner.calls[0][2]
    assert runner.calls[0][2]["write_deny"] == box._hidden_write_denials()


def test_without_structure_only_files_writes_are_not_restricted(tmp_path, runner):
    """With no file whose values must stay here there is nothing to protect, so any file may be written."""
    box, _, _ = make_box(tmp_path, level=3, table=False)
    box.execute("bash", {"command": "ls", "data": True})
    assert "write_allow" not in runner.calls[0][2]


def test_stray_write_at_level_3_is_reported_without_output(tmp_path, runner):
    """A changed non-data file at level 3 is blocked in the report: no output, only the count and the user is told."""
    # the run claims to have written a note and a table
    runner.result = SandboxResult(0, "total 123.45\n", "", changed_files=["note.txt", "people.csv"])
    box, _, shown = make_box(tmp_path, level=3)
    reply = box.execute("bash", {"command": "echo hi", "data": True})

    # the model learns that one non-data file was written, and no output value reaches it
    assert "blocked/unexpected write to non-data files: 1 file(s)" in reply
    assert "123.45" not in reply and "hello" not in reply and "people.csv" not in reply
    assert "files: note.txt" in reply
    assert any(title == "blocked write" and "note.txt" in text for title, text in shown)


def test_data_only_writes_at_level_3_are_not_flagged(tmp_path, runner):
    """Changing only data files at level 3 gives the normal database-mode report."""
    runner.result = SandboxResult(0, "x\n", "", changed_files=["out.csv"])
    box, _, shown = make_box(tmp_path, level=3)
    assert "blocked" not in box.execute("bash", {"command": "echo hi", "data": True})
    assert not any(title == "blocked write" for title, _ in shown)


def test_stray_write_below_level_3_is_normal(tmp_path, runner):
    """At level 2 writing any file is allowed and not flagged."""
    runner.result = SandboxResult(0, "x\n", "", changed_files=["note.txt"])
    box, _, _ = make_box(tmp_path, level=2)
    assert "blocked" not in box.execute("bash", {"command": "echo hi", "data": True})


def test_stray_write_to_a_level_1_file_hides_its_name(tmp_path, runner):
    """A changed level 1 file counts in the report but its name is not given to the model."""
    runner.result = SandboxResult(0, "", "", changed_files=[".env", "note.txt"])
    box, _, _ = make_box(tmp_path, level=3)
    reply = box.execute("bash", {"command": "echo hi", "data": True})
    assert "2 file(s)" in reply and ".env" not in reply


def test_without_the_data_flag_a_command_cannot_open_the_data_and_its_output_is_the_models(tmp_path):
    """The level of the files decides: a command that does not work on the data sees its output, never the table."""
    # a level 2 table and a level 4 script that prints its help
    (tmp_path / "t.csv").write_text("name,age\nAnna Bianchi,31\n")
    (tmp_path / "tool.py").write_text("print('usage: tool.py list')\n")
    box = ToolBox(tmp_path, load_rules(tmp_path), confirm=lambda *_: True)

    # the output of a command that does not touch the data goes to the model
    assert "usage: tool.py list" in box.execute("bash", {"command": "python3 tool.py"})

    # the same command cannot read the table, and the model learns nothing from the failure but the exit code
    result = box.execute("bash", {"command": "cat t.csv"})
    assert "Anna Bianchi" not in result and "exit code: 0" not in result

    # a mistaken flag does not open the data: only the literal true does
    assert "Anna Bianchi" not in box.execute("bash", {"command": "cat t.csv", "data": "true"})

    # with the flag the command reads the table but the output is withheld from the model
    result = box.execute("bash", {"command": "cat t.csv", "data": True})
    assert "output withheld" in result and "Anna Bianchi" not in result


TASKS = "ID,Task,Due\n1,Call Anna Bianchi,2026-01-10\n2,Pay rent,2027-03-01\n3,Renew passport,2026-02-01\n"

# a script that rewrites the table through a temporary file, as the user's own scripts do
DELETE_OVERDUE = """
import csv, os
rows = list(csv.DictReader(open('tasks.csv')))
keep = [row for row in rows if row['Due'] >= '2026-12-20']
with open('.tasks.csv.tmp', 'w', newline='') as out:
    writer = csv.DictWriter(out, fieldnames=['ID', 'Task', 'Due'])
    writer.writeheader()
    writer.writerows(keep)
os.replace('.tasks.csv.tmp', 'tasks.csv')
print(len(rows) - len(keep), 'deleted')
"""


def test_code_changes_a_data_file_the_model_cannot_see_and_the_user_can_undo_it(tmp_path):
    """Delete the overdue rows of a level 2 table: allowing the code is enough, the user sees the lines, the model counts."""
    # a real sandbox run on a fictional task list; only the code is confirmed
    (tmp_path / "tasks.csv").write_text(TASKS)
    asked, shown, kept = [], [], []
    box = ToolBox(
        tmp_path,
        load_rules(tmp_path),
        confirm=lambda *call: asked.append(call) or True,
        show_local=lambda title, text: shown.append((title, text)),
    )
    box.keep_copies = lambda copies: kept.append(copies) or 7
    reply = box.execute("python", {"script": DELETE_OVERDUE, "data": True})
    assert [call[0] for call in asked] == ["run"]

    # the change is applied, and the user saw exactly which lines went, with their values
    assert (tmp_path / "tasks.csv").read_text().replace("\r\n", "\n") == "ID,Task,Due\n2,Pay rent,2027-03-01\n"
    diff = dict(shown)["changes to the data files"]
    assert "-1,Call Anna Bianchi,2026-01-10" in diff and "-3,Renew passport" in diff

    # the model gets counts only; no temporary file is left; the copy of the original is kept for an undo
    assert "tasks.csv: 2 lines removed, 0 added" in reply and "Anna Bianchi" not in reply and "rent" not in reply
    assert not (tmp_path / ".tasks.csv.tmp").exists()
    assert kept == [{tmp_path.resolve() / "tasks.csv": TASKS.encode()}] and box.last_change == 7


def test_protected_paths_are_denied_to_the_code_in_every_case(tmp_path, runner):
    """The runner gets a denial for the protected paths with and without the data flag, at any level."""
    for index, (level, data) in enumerate(((1, False), (2, True), (3, False), (3, True), (4, False))):
        folder = tmp_path / f"case{index}"
        folder.mkdir()
        box, _, _ = make_box(folder, level=level)
        box.rules = merge_layers([like(level, protected={"paths": ["scripts/**", "Makefile"]})])
        box.execute("bash", {"command": "ls", "data": data})
        deny = runner.calls[-1][2]["write_deny"]

        # one filter for the folder and one for the file, anchored at the working folder as the rules are
        assert glob_filter(folder.resolve(), "scripts/**", anchored=True) in deny, (level, data)
        assert glob_filter(folder.resolve(), "Makefile", anchored=True) in deny, (level, data)


def test_without_protected_paths_the_runner_gets_no_extra_denial(tmp_path, runner):
    """The denials of a run are the same with an empty protection list as without the key."""
    box, _, _ = make_box(tmp_path, level=4)
    box.execute("bash", {"command": "ls"})
    plain = runner.calls[0][2]["write_deny"]
    box.rules = merge_layers([like(4, protected={"paths": ["scripts/**"]})])
    box.execute("bash", {"command": "ls"})
    assert len(runner.calls[1][2]["write_deny"]) == len(plain) + 1


def test_refused_structure_file_tells_the_model_to_use_the_data_flag(tmp_path, runner):
    """A structure-only file closed to the code is named, with the way to open it."""
    # the code failed on the table because the data flag was false
    box, _, _ = make_box(tmp_path, level=3)
    runner.result = SandboxResult(1, "", "PermissionError: [Errno 1] Operation not permitted: 'people.csv'\n")
    answer = box.execute("python", {"script": "open('people.csv')"})

    # the model learns why, and the note names only the table
    assert "structure-only" in answer and "people.csv" in answer and "data=true" in answer
    assert "hidden from you" not in answer


def test_refused_hidden_file_is_explained_without_its_name(tmp_path, runner):
    """A level 1 file the code tried is explained, but the note never names it."""
    # the code failed on the credential file
    box, _, _ = make_box(tmp_path, level=3)
    runner.result = SandboxResult(1, "", f"cat: {tmp_path.resolve()}/.env: Operation not permitted\n")
    answer = box.execute("bash", {"command": "cat .env"})

    # the note says what happened and says nothing about the data flag
    note = answer.split("note:", 1)[1]
    assert "hidden from you" in note and ".env" not in note and "data=true" not in answer


def test_hidden_and_structure_refusals_keep_the_data_flag_first(tmp_path, runner):
    """When one command hits both kinds of closed file, the note the model can act on comes first and is not undone."""
    # one step failed on the credential file, another on the table
    box, _, _ = make_box(tmp_path, level=3)
    runner.result = SandboxResult(
        1,
        "",
        f"cat: {tmp_path.resolve()}/.env: Operation not permitted\n"
        "PermissionError: [Errno 1] Operation not permitted: 'people.csv'\n",
    )
    answer = box.execute("bash", {"command": "cat .env; python3 read.py"})

    # the table note comes first; the hidden note speaks of the hidden files only, and never names them
    notes = answer.split("\nnote:")[1:]
    assert len(notes) == 2 and "people.csv" in notes[0] and "data=true" in notes[0]
    assert "hidden from you" in notes[1] and ".env" not in notes[1] and "go on with the others" in notes[1]
    assert "changes nothing" not in answer


def test_no_refusal_note_without_a_refused_access(tmp_path, runner):
    """An output that merely names a closed file, without a refused access, gets no note."""
    # the table is listed, not opened
    box, _, _ = make_box(tmp_path, level=3)
    runner.result = SandboxResult(0, "people.csv\nnote.txt\n", "")
    assert "note:" not in box.execute("bash", {"command": "ls"})


def test_refused_table_with_the_data_flag_gets_no_data_flag_note(tmp_path, runner):
    """With the data flag the tables are open, so a refusal there is not about the flag."""
    box, _, _ = make_box(tmp_path, level=3)
    runner.result = SandboxResult(1, "", "ls: people.csv: Permission denied\n")
    assert "data=true" not in box.execute("python", {"script": "print(1)", "data": True})
