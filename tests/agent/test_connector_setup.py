"""Tests for adding connectors safely: the warnings, the configuration file, the skeleton and the command line."""

import io
import json
import logging
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from ombria.agent.connectors import (
    ConnectorError,
    Connectors,
    ConnectorTool,
    change_connector,
    connector_warnings,
    load_connector_config,
    new_connector,
    probe_connector,
    save_connector,
    script_entry,
)
from ombria.cli.main import main
from ombria.policy.rules import RulesError, add_protected_path, load_rules

SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


def tool(name, properties, read_only=True):
    """
    Build a tool of a server named ``demo`` with the given arguments.

    :param name: the name of the tool on the server
    :param properties: the JSON schema of each argument
    :param read_only: whether it only reads
    :return: the tool
    """
    # only the parameters matter for the warnings
    return ConnectorTool(f"demo__{name}", "demo", name, "", {"type": "object", "properties": properties}, read_only)


def test_add_protected_path_appends_and_keeps_the_rest(tmp_path):
    # a project with a comment and a table of levels, and a script to protect
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "tool_mcp.py").write_text("print()\n")
    (tmp_path / ".ombria.toml").write_text('# my notes\n[paths]\nlevel4 = ["docs/**"]\n')

    # the table is added once; a path already covered is left alone
    assert add_protected_path(tmp_path, "scripts/tool_mcp.py") == "scripts/tool_mcp.py"
    assert add_protected_path(tmp_path, "scripts/tool_mcp.py") is None
    text = (tmp_path / ".ombria.toml").read_text()
    assert text.startswith('# my notes\n[paths]\nlevel4 = ["docs/**"]\n')
    assert load_rules(tmp_path, user_config=tmp_path / "none.toml").is_protected("scripts/tool_mcp.py")

    # a folder is protected with what is inside it, added to the same list
    assert add_protected_path(tmp_path, "scripts") == "scripts/**"
    assert load_rules(tmp_path, user_config=tmp_path / "none.toml").protected == ("scripts/tool_mcp.py", "scripts/**")


def test_add_protected_path_refuses_what_is_outside_or_missing(tmp_path):
    with pytest.raises(RulesError):
        add_protected_path(tmp_path, "../elsewhere.py")
    with pytest.raises(RulesError):
        add_protected_path(tmp_path, "missing.py")


def test_warnings_name_what_to_check(tmp_path):
    # a script inside the project, not protected, for every project, with a free command and a fixed choice
    script = tmp_path / "scripts" / "run_mcp.py"
    script.parent.mkdir()
    script.write_text("import sys\n")
    entry = {"command": sys.executable, "args": [str(script)]}
    tools = [
        tool("run", {"command": {"type": "string"}, "when": {"type": "string"}}),
        tool("pick", {"file": {"type": "string", "enum": ["a.txt", "b.txt"]}}),
    ]
    warnings = connector_warnings(entry, tools, roots=(tmp_path.resolve(),))
    assert warnings == [
        "offered in every project: add folders to limit it",
        f"scripts/run_mcp.py is not protected in {tmp_path.name}: the model could change it",
        "run takes free text as command: check what it lets the model reach",
    ]

    # limited to the project and protected there: nothing about those
    add_protected_path(tmp_path, "scripts/run_mcp.py")
    entry["folders"] = [str(tmp_path)]
    assert connector_warnings(entry, tools[1:]) == []


def test_save_and_change_keep_the_other_servers_and_the_file_private(tmp_path):
    # a file written by another client, with its own key and another server
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "note": "kept"}))

    # adding writes into the same key, readable only by the user
    save_connector("notes", {"command": sys.executable, "args": ["a.py"], "level": "masked"}, path)
    data = json.loads(path.read_text())
    assert set(data["mcpServers"]) == {"other", "notes"} and data["note"] == "kept"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    # off is written, on removes the key, and remove drops only that entry
    change_connector("notes", enabled=False, path=path)
    assert load_connector_config(path)["notes"]["enabled"] is False
    change_connector("notes", enabled=True, path=path)
    assert "enabled" not in load_connector_config(path)["notes"]
    change_connector("notes", remove=True, path=path)
    assert set(load_connector_config(path)) == {"other"}


def test_save_refuses_bad_names_entries_and_broken_files(tmp_path):
    path = tmp_path / "mcp.json"
    for name, entry in [
        ("bad name", {"command": "x"}),
        ("../x", {"command": "x"}),
        ("ok", {"args": []}),
        ("ok", {"command": "x", "level": "open"}),
        ("ok", {"command": "x", "folders": []}),
    ]:
        with pytest.raises(ConnectorError):
            save_connector(name, entry, path)

    # a file the user broke is never overwritten
    path.write_text("{ not json")
    with pytest.raises(ConnectorError):
        save_connector("ok", {"command": "x"}, path)
    assert path.read_text() == "{ not json"
    with pytest.raises(ConnectorError):
        change_connector("missing", enabled=False, path=tmp_path / "none.json")


def test_a_server_turned_off_is_not_started(tmp_path):
    hub = Connectors({"mail": {"command": sys.executable, "args": [SERVER], "enabled": False}})
    hub.start()
    assert hub.tools == [] and hub.failed == []
    assert hub.describe()[0]["status"] == "off"
    hub.close()


def test_servers_close_cleanly(caplog):
    # the task that opened the servers closes them, so nothing is left behind and nothing is logged
    hub = Connectors({"mail": {"command": sys.executable, "args": [SERVER]}})
    hub.start()
    with caplog.at_level(logging.WARNING, logger="ombria.agent.connectors"):
        hub.close()
    assert "did not close cleanly" not in caplog.text


def test_new_connector_makes_a_protected_working_server(tmp_path):
    # the file is created executable and protected in the project
    script = new_connector(tmp_path, "notes")
    assert script == tmp_path / "scripts" / "notes_mcp.py"
    assert script.stat().st_mode & stat.S_IXUSR and script.read_text().startswith("#!/usr/bin/env python3\n")
    assert 'SERVER_NAME = "notes"' in script.read_text()
    assert load_rules(tmp_path, user_config=tmp_path / "none.toml").is_protected("scripts/notes_mcp.py")

    # a second one with the same name, or a name that is not one, is refused
    with pytest.raises(ConnectorError):
        new_connector(tmp_path, "notes")
    with pytest.raises(ConnectorError):
        new_connector(tmp_path, "../up")

    # the skeleton starts, offers its example as a read and answers through the protocol
    trial = probe_connector(script_entry(script, tmp_path))
    assert trial["status"] == "ready" and trial["warnings"] == []
    assert [(item["name"], item["read_only"]) for item in trial["tools"]] == [("say_hello", True)]


def test_the_skeleton_checks_every_argument(tmp_path):
    script = new_connector(tmp_path, "notes")
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "say_hello", "arguments": {"name": "Ada"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "say_hello", "arguments": {"name": "a\nb"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "say_hello", "arguments": {"cmd": "ls"}},
        },
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rm", "arguments": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    result = subprocess.run(
        [sys.executable, str(script)],
        input="".join(json.dumps(item) + "\n" for item in messages),
        capture_output=True,
        text=True,
        check=True,
    )
    answers = [json.loads(line)["result"] for line in result.stdout.splitlines()]
    assert answers[0] == {"content": [{"type": "text", "text": "Hello, Ada!"}], "isError": False}
    assert [item["isError"] for item in answers[1:]] == [True, True, True]
    assert answers[2]["content"][0]["text"] == "unknown arguments: cmd" and len(answers) == 4


def test_command_line_creates_adds_and_lists(tmp_path, monkeypatch):
    # the configuration of this test only
    config = tmp_path / "mcp.json"
    monkeypatch.setenv("OMBRIA_MCP_CONFIG", str(config))
    project = tmp_path / "project"
    project.mkdir()

    # create, then add: offered only in the project, results masked
    out = io.StringIO()
    assert main(["--workdir", str(project), "--new-connector", "notes"], out=out) == 0
    assert "created scripts/notes_mcp.py, protected" in out.getvalue()
    out = io.StringIO()
    assert main(["--workdir", str(project), "--add-connector", "scripts/notes_mcp.py"], out=out) == 0
    assert "notes__say_hello  reads" in out.getvalue() and "check:" not in out.getvalue()
    entry = load_connector_config(config)["notes"]
    assert entry["folders"] == [str(project.resolve())] and entry["level"] == "masked"
    assert entry["args"] == [str((project / "scripts" / "notes_mcp.py").resolve())]

    # a file outside the project is refused
    outside = tmp_path / "outside.py"
    outside.write_text("print()\n")
    assert main(["--workdir", str(project), "--add-connector", str(outside)], out=io.StringIO()) == 1


def test_review_points_at_dangerous_code(tmp_path):
    from ombria.agent.connector_review import review_script

    # one line of each kind, with fictional values
    script = tmp_path / "risky_mcp.py"
    script.write_text(
        "import os, subprocess, pickle\n"
        "API_TOKEN = 'abcd1234efgh5678'\n"
        "subprocess.run('ls ' + name, shell=True)\n"
        "os.system('date')\n"
        "eval(text)\n"
        "pickle.loads(data)\n"
        "open('out.txt', 'w').write('x')\n"
        "print('hello')\n"
        "label = 'a-b'.replace('-', '_')\n"
    )
    findings = review_script(script)
    assert findings == [
        "lines 3, 4: runs a shell: a text from the model could become a command",
        "line 5: runs code or imports a module chosen while it runs",
        "line 6: loads pickled data, which can run code",
        "line 2: has a key or a password in the code: keep it in a hidden file such as service.key",
        "line 7: writes, moves or deletes files: the action that does it must ask first",
        "line 8: prints to the output that carries the protocol: return the text from the action instead",
    ]

    # the skeleton, and a file that is not Python, are told apart
    assert review_script(new_connector(tmp_path, "clean")) == []
    broken = tmp_path / "broken_mcp.py"
    broken.write_text("def (:\n")
    assert review_script(broken)[0].startswith("broken_mcp.py is not valid Python")


def test_review_findings_are_shown_with_the_warnings(tmp_path):
    script = tmp_path / "loud_mcp.py"
    script.write_text("print('x')\n")
    entry = {"command": sys.executable, "args": [str(script)], "folders": [str(tmp_path)]}
    add_protected_path(tmp_path, "loud_mcp.py")
    assert connector_warnings(entry, []) == [
        "loud_mcp.py, line 1: prints to the output that carries the protocol: return the text from the action instead"
    ]


def test_a_virtual_environment_next_to_the_script_is_used_and_protected(tmp_path):
    # a .venv next to the script, with a python that links to the real one
    script = new_connector(tmp_path, "notes")
    python = script.parent / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)

    # the entry uses it, and protecting the connector protects the whole folder
    entry = script_entry(script, tmp_path)
    assert entry["command"] == str(tmp_path.resolve() / "scripts" / ".venv" / "bin" / "python")
    assert "scripts/.venv/bin/python is not protected" in " ".join(connector_warnings(entry, []))
    from ombria.agent.connectors import protect_connector

    assert protect_connector(entry, tmp_path) == ["scripts/.venv/**"]
    assert connector_warnings(entry, []) == []
    assert probe_connector(entry)["status"] == "ready"


def test_an_action_can_be_tried_with_typed_arguments(tmp_path):
    from ombria.agent.connectors import try_connector_action

    entry = script_entry(new_connector(tmp_path, "notes"), tmp_path)
    assert try_connector_action(entry, "say_hello", {"name": "Ada"}) == {"ok": True, "text": "Hello, Ada!"}
    failed = try_connector_action(entry, "say_hello", {"name": ""})
    assert failed["ok"] is False and "name:" in failed["text"]
    assert try_connector_action(entry, "missing", {}) == {"ok": False, "text": "no action named missing"}


def test_the_patterns_of_the_skeleton_work(tmp_path, monkeypatch):
    from ombria.agent import connector_template as template

    # pattern 1: only the lines that look like an event come back
    tool = tmp_path / "calendar_tool.py"
    tool.write_text("print('09:30 Yoga')\nprint('debug: token=abc')\nprint('18:00 Dinner with Ada Rossi')\n")
    monkeypatch.setattr(template, "HERE", tmp_path)
    assert template.wrap_program({"day": "2030-01-31"}) == "09:30 Yoga\n18:00 Dinner with Ada Rossi"
    with pytest.raises(template.ArgumentError):
        template.wrap_program({"day": "tomorrow"})

    # pattern 2: no key file is a clear error, before any network
    monkeypatch.setattr(template, "KEY_FILE", tmp_path / "service.key")
    with pytest.raises(template.RunError, match="no key: write it in service.key"):
        template.call_service({"count": 3})
    with pytest.raises(template.ArgumentError):
        template.call_service({"count": 99})

    # the key file has a name the model never sees
    assert load_rules(tmp_path, user_config=tmp_path / "none.toml").classify_path("service.key").level == 1


def test_documents_are_shipped():
    from ombria.agent.connectors import connector_document

    assert connector_document("brief").startswith("# Brief")
    assert connector_document("recipes").startswith("# Recipes")
    with pytest.raises(ConnectorError):
        connector_document("../secrets")


def test_command_line_tries_an_action(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    new_connector(project, "notes")
    out = io.StringIO()
    code = main(
        ["--workdir", str(project), "--try-connector", "scripts/notes_mcp.py", "say_hello", '{"name": "Ada"}'], out=out
    )
    assert code == 0 and out.getvalue() == "Hello, Ada!\n"
    assert main(["--workdir", str(project), "--try-connector", "scripts/notes_mcp.py", "say_hello", "[1]"]) == 1
