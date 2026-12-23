"""Tests for the MCP connectors, with a real server process that speaks the protocol over stdio."""

import json
import sys
from pathlib import Path

import pytest

from ombria.agent.connectors import (
    ConnectorError,
    Connectors,
    connector_folders,
    connector_level,
    load_connector_config,
)
from ombria.agent.tools import ToolBox
from ombria.policy.rules import Level
from tests.agent.test_gateway import sent_text
from tests.conftest import tool_call

SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


@pytest.fixture(scope="module")
def connectors():
    """
    Start the fake server once for the module.

    :return: the started connectors
    """
    # one server, with one tool blocked and the read-only hint on the search
    hub = Connectors({"mail": {"command": sys.executable, "args": [SERVER], "blocked": ["delete_mail"]}})
    hub.start()
    yield hub
    hub.close()


def test_tools_are_listed_with_their_hints_and_blocked_ones_are_left_out(connectors):
    found = {tool.name: tool.read_only for tool in connectors.tools}
    assert found == {"mail__search_mail": True, "mail__send_mail": False}
    assert connectors.failed == []


def test_a_server_that_does_not_start_is_skipped():
    hub = Connectors({"broken": {"command": "/nonexistent/program"}})
    hub.start()
    assert hub.tools == [] and hub.failed == ["broken"]
    hub.close()


def test_read_runs_at_once_and_writes_wait_for_the_user(connectors, tmp_path):
    asked = []
    box = ToolBox(tmp_path, confirm=lambda action, path, preview: asked.append((action, path, preview)) or False)
    box.add_connectors(connectors)

    # reading needs no question
    assert "Invoice" in box.execute("mail__search_mail", {"query": "invoice"})
    assert asked == []

    # a denied write sends nothing; the user saw the real arguments
    assert box.execute("mail__send_mail", {"to": "mario@example.com", "body": "Hi"}).startswith("error: user denied")
    assert asked[0][0] == "connector" and "mario@example.com" in asked[0][2]

    # an allowed write goes through
    box.confirm = lambda *_: True
    assert box.execute("mail__send_mail", {"to": "mario@example.com", "body": "Hi"}) == "sent to mario@example.com"


def test_without_a_confirmation_only_reading_tools_exist(connectors, tmp_path):
    box = ToolBox(tmp_path)
    box.add_connectors(connectors)
    assert [schema["function"]["name"] for schema in box.schemas if "__" in schema["function"]["name"]] == [
        "mail__search_mail"
    ]


def test_results_are_masked_before_the_model_sees_them(connectors, tmp_path, make_gateway):
    box = ToolBox(tmp_path)
    box.add_connectors(connectors)
    gateway, client = make_gateway([[tool_call("mail__search_mail", {"query": "invoice"})], "Done."], tools=box)
    gateway.send("Check my mail")
    assert "Mario Rossi" not in sent_text(client, 1) and "<PERSON_1>" in sent_text(client, 1)


def test_configuration_file(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"a": {"command": "x"}, "b": {"args": []}, "c": "no"}}))
    assert list(load_connector_config(path)) == ["a"]
    assert load_connector_config(tmp_path / "missing.json") == {}
    path.write_text("not json")
    assert load_connector_config(path) == {}


def test_the_level_of_a_server_is_hidden_masked_or_clear():
    assert connector_level(None) == Level.MASKED and connector_level("masked") == Level.MASKED
    assert connector_level("Clear") == Level.CLEAR and connector_level(4) == Level.CLEAR
    assert connector_level("hidden") == Level.HIDDEN and connector_level(1) == Level.HIDDEN

    # structure only makes no sense for a result, and a mistake never opens a server
    for value in ("structure", 2, "open", True, 5):
        with pytest.raises(ConnectorError):
            connector_level(value)


def test_a_hidden_server_is_not_started_and_a_wrong_level_is_a_failure():
    hub = Connectors(
        {
            "off": {"command": "/nonexistent/program", "level": "hidden"},
            "typo": {"command": sys.executable, "args": [SERVER], "level": "clea"},
        }
    )
    hub.start()
    assert hub.hidden == ["off"] and hub.failed == ["typo"] and hub.tools == []
    assert [(row["server"], row["status"], row["level"]) for row in hub.describe()] == [
        ("off", "hidden", 1),
        ("typo", "failed", None),
    ]
    hub.close()


def test_describe_lists_names_and_flags_only(connectors):
    (row,) = connectors.describe()
    assert row == {
        "server": "mail",
        "here": True,
        "status": "ready",
        "level": 3,
        "folders": 0,
        "command": f"{sys.executable} {SERVER}",
        "tools": [{"name": "mail__search_mail", "read_only": True}, {"name": "mail__send_mail", "read_only": False}],
        "warnings": ["offered in every project: add folders to limit it"],
    }


@pytest.fixture(scope="module")
def clear_connectors():
    """
    Start the fake server once at level clear.

    :return: the started connectors
    """
    # the same server, trusted to return nothing private
    hub = Connectors({"mail": {"command": sys.executable, "args": [SERVER], "level": "clear"}})
    hub.start()
    yield hub
    hub.close()


def test_a_clear_server_keeps_its_names_but_its_secrets_are_still_masked(clear_connectors, tmp_path, make_gateway):
    token = "sk-abc123def456ghi789jkl012mno345"
    box = ToolBox(tmp_path)
    box.add_connectors(clear_connectors)
    gateway, client = make_gateway([[tool_call("mail__search_mail", {"query": f"key {token}"})], "Done."], tools=box)
    gateway.send("Check my mail")
    sent = sent_text(client, 1)
    assert "Mario Rossi" in sent and token not in sent and box.last_secrets_only is True


def test_a_masked_server_does_not_set_the_secrets_only_flag(connectors, tmp_path):
    box = ToolBox(tmp_path)
    box.add_connectors(connectors)
    box.execute("mail__search_mail", {"query": "invoice"})
    assert box.last_secrets_only is False


def test_the_folders_of_a_server_are_a_list_of_paths(tmp_path):
    assert connector_folders(None) == ()
    assert connector_folders([str(tmp_path), "~"])[0] == tmp_path.resolve()
    assert connector_folders(["~"])[0] == Path.home().resolve()

    # an empty list, a text or a list of other things never opens a server everywhere
    for value in ([], str(tmp_path), [1], ["", "a"], {"a": "b"}):
        with pytest.raises(ConnectorError):
            connector_folders(value)


def test_a_server_with_folders_is_offered_only_inside_them(tmp_path):
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    entry = {"command": sys.executable, "args": [SERVER], "folders": [str(project)], "blocked": ["delete_mail"]}
    hub = Connectors({"mail": entry})
    hub.start()

    def offered(folder):
        box = ToolBox(folder, confirm=lambda *_: True)
        box.add_connectors(hub)
        return sorted(name for name in (item["function"]["name"] for item in box.schemas) if "__" in name)

    # the folder itself and what is inside it get the tools; any other folder, and a folder with a similar name, do not
    assert (
        offered(project.resolve()) == offered((project / "sub").resolve()) == ["mail__search_mail", "mail__send_mail"]
    )
    assert offered(other.resolve()) == []
    (tmp_path / "project2").mkdir()
    assert offered((tmp_path / "project2").resolve()) == []
    assert hub.describe()[0]["folders"] == 1
    hub.close()


def test_wrong_folders_make_the_server_fail_instead_of_opening_it_everywhere():
    hub = Connectors({"mail": {"command": sys.executable, "args": [SERVER], "folders": []}})
    hub.start()
    assert hub.failed == ["mail"] and hub.tools == []
    hub.close()
