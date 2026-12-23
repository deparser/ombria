"""Tests for the command line interface, with a fake client."""

import io
import json
from pathlib import Path

from ombria.agent.gateway import Gateway
from ombria.agent.tools import ToolBox
from ombria.cli.main import main, resolve_rules
from ombria.masking.masker import Masker
from ombria.masking.session import SessionStore
from tests.conftest import FakeClient


def run(analyzer, argv, answers, tmp_path, stdin=None, monkeypatch=None):
    """
    Run the program with a fake client.

    :param analyzer: the shared analyzer
    :param argv: the command line arguments
    :param answers: the texts the fake client answers with
    :param tmp_path: folder for the session file
    :param stdin: text to type in the chat, or None
    :param monkeypatch: pytest monkeypatch, needed when ``stdin`` is given
    :return: the exit code, the printed output, and the fake client
    """
    # build the gateway on the fake client
    client = FakeClient(answers)

    def builder(args):
        """
        Create the gateway for the test.

        :param args: the parsed arguments
        :return: the gateway
        """
        # session file in the temporary folder, to check that it is removed
        rules = resolve_rules(args)
        masker = Masker(analyzer, SessionStore("cli", tmp_path), **rules.masker_options())
        tools = ToolBox(Path(args.workdir), rules)
        return Gateway(masker, client, "test/model", effort=args.effort, tools=tools)

    # type the lines of the chat when given
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))

    # run and collect the output
    out = io.StringIO()
    code = main(argv, gateway_builder=builder, out=out)
    return code, out.getvalue(), client


def test_one_question_prints_the_unmasked_answer(analyzer, tmp_path):
    """With -m the answer is printed in clear text."""
    # ask one question
    code, output, _ = run(analyzer, ["-m", "Mi chiamo Mario Rossi."], ["Ciao <PERSON_1>!"], tmp_path)

    # the answer has the real name and nothing else is printed
    assert code == 0
    assert output == "Ciao Mario Rossi!\n"


def test_verbose_shows_what_was_sent(analyzer, tmp_path):
    """With --verbose the masked request and the raw response are shown."""
    # ask one question with details
    _, output, _ = run(analyzer, ["-m", "Mi chiamo Mario Rossi.", "--verbose"], ["Ciao <PERSON_1>!"], tmp_path)

    # the request is masked, the response is raw, and the answer follows
    sent, rest = output.split("--- received ---")
    assert "Mi chiamo <PERSON_1>." in sent
    assert "Mario Rossi" not in sent
    assert "Ciao <PERSON_1>!" in rest
    assert "Ciao Mario Rossi!" in rest

    # the summary has counts and no values
    assert "level 3: PERSON 1" in rest
    assert "Mario" not in rest.split("--- local summary")[1]


def test_the_removed_protection_options_are_rejected(analyzer, tmp_path):
    """--level and --no-mask are gone: the level of every file comes from the configuration."""
    # the parser refuses both
    import pytest

    for option in (["--level", "2"], ["--no-mask"]):
        with pytest.raises(SystemExit):
            main([*option, "-m", "x"])


def test_classify_prints_json_without_a_session(tmp_path):
    """--classify lists the level of the files below the workdir and needs no key or gateway."""
    # a secret file, a table and a note
    (tmp_path / ".env").write_text("A=1")
    (tmp_path / "data.csv").write_text("a\n1\n")
    (tmp_path / "note.txt").write_text("hi")

    # run it with a builder that must not be called
    out = io.StringIO()

    def fail(args):
        raise AssertionError("no session expected")

    code = main(["--workdir", str(tmp_path), "--classify"], gateway_builder=fail, out=out)

    # one entry per file with level and source
    levels = {item["path"]: (item["level"], item["source"]) for item in json.loads(out.getvalue())}
    assert code == 0
    assert levels == {".env": (1, "default-glob"), "data.csv": (2, "format"), "note.txt": (3, "default")}


def test_set_level_writes_the_project_file_without_a_session(tmp_path):
    """--set-level edits .ombria.toml, then --classify shows the new level; errors exit with 1."""
    # set a level on a note
    (tmp_path / "note.txt").write_text("hi")
    out = io.StringIO()

    def fail(args):
        raise AssertionError("no session expected")

    code = main(["--workdir", str(tmp_path), "--set-level", "4", "note.txt"], gateway_builder=fail, out=out)
    assert code == 0
    assert json.loads(out.getvalue())["rule"] == "note.txt"

    # the classification now says manual level 4
    out = io.StringIO()
    main(["--workdir", str(tmp_path), "--classify", "note.txt"], gateway_builder=fail, out=out)
    assert [(item["level"], item["source"]) for item in json.loads(out.getvalue())] == [(4, "manual")]

    # a missing path is an error, not a traceback
    assert main(["--workdir", str(tmp_path), "--set-level", "2", "nope"], gateway_builder=fail, out=io.StringIO()) == 1


def test_session_file_is_removed_at_the_end(analyzer, tmp_path):
    """The mapping on disk is deleted when the program ends."""
    # run a question that creates a mapping
    run(analyzer, ["-m", "Mi chiamo Mario Rossi."], ["ok"], tmp_path)

    # no session file is left
    assert list(tmp_path.iterdir()) == []


def test_chat_keeps_the_conversation(analyzer, tmp_path, monkeypatch):
    """In the chat each line is a turn and /exit ends it."""
    # type two lines and leave
    code, output, client = run(
        analyzer,
        [],
        ["Ciao <PERSON_1>!", "Certo."],
        tmp_path,
        stdin="Mi chiamo Mario Rossi.\nChi sono?\n/exit\n",
        monkeypatch=monkeypatch,
    )

    # both answers are printed and the second request carries the history
    assert code == 0
    assert "Ciao Mario Rossi!" in output and "Certo." in output
    assert len(client.requests[1]["messages"]) == 4


def test_failed_call_returns_an_error_code(analyzer, tmp_path, capsys):
    """A failing call prints an error, returns 1 and still removes the session file."""
    # the client fails
    code, output, _ = run(analyzer, ["-m", "Ciao"], [RuntimeError("network down")], tmp_path)

    # the error goes to stderr and the exit code says it failed
    assert code == 1
    assert output == ""
    assert "network down" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_missing_key_is_reported_without_traceback(capsys):
    """A configuration error prints a short message and returns 1."""

    # a builder that cannot find the key
    def builder(args):
        """
        Fail like a missing configuration.

        :param args: the parsed arguments
        :return: never returns
        """
        # simulate the missing key
        raise FileNotFoundError("No API key found")

    # the error is reported cleanly
    assert main(["-m", "Ciao"], gateway_builder=builder) == 1
    assert "No API key found" in capsys.readouterr().err


def test_connectors_option_lists_names_and_levels_only(monkeypatch, capsys):
    import io
    import sys
    from pathlib import Path

    from ombria.agent.connectors import Connectors
    from ombria.cli.main import list_connectors

    # a real server over stdio, and one that does not start
    server = str(Path(__file__).parents[1] / "agent" / "fake_mcp_server.py")
    hub = Connectors({"mail": {"command": sys.executable, "args": [server]}, "broken": {"command": "/nonexistent/x"}})
    hub.start()
    monkeypatch.setattr("ombria.cli.main.shared_connectors", lambda: hub)
    out = io.StringIO()
    code = list_connectors(out)
    hub.close()

    # the tools are named with whether they ask first; no description and no result is printed
    text = out.getvalue()
    assert "mail  level masked  ready" in text and "broken  level masked  failed" in text
    assert "mail__search_mail  reads" in text and "mail__send_mail  asks first" in text
    assert "Search the mailbox" not in text and code == 1


def test_connectors_option_without_servers_says_where_to_add_them(monkeypatch):
    import io

    from ombria.cli.main import list_connectors

    monkeypatch.setattr("ombria.cli.main.shared_connectors", lambda: None)
    out = io.StringIO()
    assert list_connectors(out) == 0 and "no MCP servers: add them to" in out.getvalue()


def test_the_home_folder_is_refused_as_a_workdir(capsys):
    """Code run by the model could change ``~/.zshrc`` or add a launch agent there: no session starts."""
    started = []
    code = main(["--workdir", str(Path.home()), "-m", "hello"], gateway_builder=lambda args: started.append(args))
    assert code == 1 and not started and "too broad" in capsys.readouterr().err
