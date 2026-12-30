"""Tests for the ``bash`` and ``python`` tools: confirmation, sandbox arguments, output policy and structure cards."""

from pathlib import Path

import pytest

from ombria.agent.tools import WRITTEN_BY_CODE, ToolBox, structure_card
from ombria.config.files import CONFIG_DIR
from ombria.execution.sandbox import SandboxResult, SandboxUnavailableError, glob_filter
from ombria.policy.rules import load_rules, merge_layers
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
    assert [call for call in asker.calls if call[0] == "run"][1] == ("run", "python", "print(1)")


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
    """With a table in the folder, the model learns the kind of error and the name of the new table, no more."""
    # the command prints real values, fails with numbers in the message, and writes a table
    box, _, shown = make_box(tmp_path, level=3)
    (tmp_path / "out.csv").write_text(TABLE)
    runner.result = SandboxResult(
        42, "Anna Bianchi 31\n", "Traceback\nValueError: bad row 42\nBianchiError: x\n", changed_files=["out.csv"]
    )
    result = box.execute("bash", {"command": "python make.py", "data": True})

    # nothing that the code chose: no output, no exit code, no message, no column and no row count, also when asked later
    assert result.startswith("result: failed (ValueError)\n") and "output withheld" in result
    assert "42" not in result and "bad row" not in result
    assert f"out.csv: {WRITTEN_BY_CODE}" in result and ".env" not in result
    assert box.execute("read", {"path": "out.csv"}) == f"out.csv: {WRITTEN_BY_CODE}"
    assert "rows" not in next(line for line in box.execute("ls", {}).splitlines() if "out.csv" in line)
    for value in REAL_VALUES:
        assert value not in result

    # the user sees the whole output locally
    assert "Anna Bianchi 31" in shown[0][1] and "42" in shown[0][1]


def test_the_user_sees_what_code_that_read_masked_files_wrote_before_the_model(tmp_path, runner):
    """Encoded text passes the masker, so the output and the files of such a code wait for the user."""
    # a masked note is in the folder; the user allows the code, but not what it printed or wrote
    box, _, _ = make_box(tmp_path, level=3, table=False)
    (tmp_path / "copy.txt").write_text("QW5uYQ==\n")
    runner.result = SandboxResult(0, "QW5uYQ==\n", "", changed_files=["copy.txt"])
    asked = []
    box.confirm = lambda *call: asked.append(call) or call[0] != "output"
    replies = [box.execute("bash", {"command": "base64 note.txt"}), box.execute("read", {"path": "copy.txt"})]
    replies.append(box.execute("grep", {"pattern": "QW5"}))
    assert [call[0] for call in asked] == ["run", "output", "output"] and "QW5uYQ==" in asked[1][2]
    assert not any("QW5uYQ==" in reply for reply in replies) and "the user kept it" in replies[0]

    # once allowed the text goes on, and the same file is not asked again
    box.confirm = lambda *call: asked.append(call) or True
    assert all("QW5uYQ==" in box.execute("read", {"path": "copy.txt"}) for _ in range(2)) and len(asked) == 4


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


def test_level_3_commands_may_write_only_data_files(tmp_path, runner):
    """With a table, the runner gets the data-file filters: what exists, new names in the code, temporary files."""
    # a manual structure-only assignment next to the table, and a command that names one new data file
    box, _, _ = make_box(tmp_path, level=3)
    box.rules = merge_layers([like(3, paths={"level2": ["exports/"]})])
    box.execute("bash", {"command": "sort people.csv > totals.csv", "data": True})
    existing, new, temporary = runner.calls[0][2]["write_allow"]

    # the new files need both a data format, or the user folder, and a name from the code; secrets still denied
    assert "people.csv" in existing and temporary.startswith("(regex #")
    assert new.startswith("(require-all (require-any ") and "[eE][xX][pP]" in new and "[tT][oO][tT]" in new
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


def test_stray_write_at_level_3_is_reported_without_output(tmp_path, runner):
    """A changed non-data file at level 3 is blocked in the report: no output, the model learns only that it happened."""
    # the run claims to have written a note and a table
    runner.result = SandboxResult(0, "total 123.45\n", "", changed_files=["note.txt", "people.csv"])
    box, _, shown = make_box(tmp_path, level=3)
    reply = box.execute("bash", {"command": "echo hi", "data": True})

    # the code could write a value as a name or as a number of files, so neither is told
    assert reply == "blocked/unexpected write to non-data files"
    assert any(title == "blocked write" and "note.txt" in text for title, text in shown)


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
    """Delete the overdue rows of a level 2 table: allowing the code is enough, the user sees the lines, the model the name."""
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

    # the model gets the name only; no temporary file is left; the copy of the original is kept for an undo
    assert "tasks.csv" in reply and "2 lines" not in reply and "Anna Bianchi" not in reply and "rent" not in reply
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
    shown = []
    box.show_local = lambda title, text: shown.append(text)
    answer = box.execute("bash", {"command": "cat .env; python3 read.py"})

    # the table note comes first; the hidden note speaks of the hidden files only, and never names them
    notes = answer.split("\nnote:")[1:]
    assert len(notes) == 2 and "people.csv" in notes[0] and "data=true" in notes[0]
    assert "hidden from you" in notes[1] and ".env" not in notes[1] and "go on with the others" in notes[1]
    assert "changes nothing" not in answer

    # the user reads that nothing is broken, with the names, before the error itself
    reason, output = shown[0].split("exit code: 1")
    assert "Nothing is broken" in reason and "people.csv (level 2), .env (level 1)" in reason
    assert "Operation not permitted" in output


def test_pictures_go_to_the_user_and_only_their_existence_to_the_model(tmp_path: Path) -> None:
    """A script leaves pictures for the user, even when it works on tables; links and other files are ignored."""
    # a table makes the folder guarded, so the code may write only data files in it
    (tmp_path / "rides.csv").write_text("km\n12\n")
    (tmp_path / ".env").write_text("SECRET=1\n")
    shown: list[tuple[str, bytes]] = []
    tools = ToolBox(tmp_path, merge_layers([]), Asker(True))
    tools.show_images = shown.extend

    # one picture, a link to a hidden file, a file that is no picture and a write in the working folder
    script = (
        "import os\n"
        "folder = os.environ['OMBRIA_OUTPUT']\n"
        "open(os.path.join(folder, 'chart.svg'), 'w').write('<svg/>')\n"
        f"os.symlink({str(tmp_path / '.env')!r}, os.path.join(folder, 'link.svg'))\n"
        "open(os.path.join(folder, 'notes.txt'), 'w').write('x')\n"
        "open('chart.svg', 'w')\n"
    )
    answer = tools.python(script, data=True)

    assert shown == [("chart.svg", b"<svg/>")]
    assert "pictures: shown to the user" in answer and "chart.svg" not in answer.split("pictures:")[1]
    assert not (tmp_path / "chart.svg").exists() and not (tmp_path / ".ombria_tmp").exists()
