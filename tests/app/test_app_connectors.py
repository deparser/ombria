"""Tests for the connectors in the desktop app: listing, trying, adding, turning off and removing, with a real server."""

import json

import pytest

from ombria.agent.connectors import reset_shared_connectors
from tests.app.test_app_api import collect, make_api, workdir  # noqa: F401 - the fixture is used by name


@pytest.fixture
def config(tmp_path, monkeypatch):
    """
    Give the test its own configuration of servers, and stop the servers it started.

    :param tmp_path: temporary folder
    :param monkeypatch: pytest monkeypatch
    :return: the configuration file, missing at first
    """
    # the servers of other tests are stopped before and after
    path = tmp_path / "mcp.json"
    monkeypatch.setenv("OMBRIA_MCP_CONFIG", str(path))
    reset_shared_connectors()
    yield path
    reset_shared_connectors()


def offered(client, index):
    """
    Name the tools offered to the model in one request.

    :param client: the fake client
    :param index: the request
    :return: the names of the tools
    """
    # the schemas the gateway sent
    return {tool["function"]["name"] for tool in client.requests[index].get("tools", [])}


def test_a_new_connector_is_created_protected_tried_added_and_offered(workdir, analyzer, config):  # noqa: F811
    api, client = make_api(workdir, analyzer, ["first", "second", "third"])

    # the scripts of the project are listed, never a hidden file, and nothing is configured yet
    listing = api.connectors()
    assert listing["servers"] == [] and "run.py" in listing["scripts"] and ".env" not in listing["scripts"]

    # the skeleton is created and protected: the model can no longer change it
    created = api.new_connector("notes")
    assert created == {"path": "scripts/notes_mcp.py"}
    assert api._rules.is_protected("scripts/notes_mcp.py")

    # trying it shows the command and the tools before anything is saved
    trial = api.probe_connector("scripts/notes_mcp.py")
    assert trial["status"] == "ready" and "scripts/notes_mcp.py" in trial["command"]
    assert [tool["name"] for tool in trial["tools"]] == ["say_hello"] and trial["warnings"] == []
    assert not config.exists()

    # a conversation is open before the connector is added
    api.send("hello")
    collect(api, lambda event: event["type"] == "done")
    assert "notes__say_hello" not in offered(client, 0)

    # added: saved for this project only, and offered at once in the open conversation
    listing = api.add_connector("scripts/notes_mcp.py", "notes", "masked")
    (row,) = listing["servers"]
    assert row["server"] == "notes" and row["status"] == "ready" and row["warnings"] == []
    assert json.loads(config.read_text())["servers"]["notes"]["folders"] == [str(workdir.resolve())]
    api.send("again")
    collect(api, lambda event: event["type"] == "done")
    assert "notes__say_hello" in offered(client, 1)

    # turned off: kept in the file, no longer offered
    listing = api.change_connector("notes", False)
    assert listing["servers"][0]["status"] == "off"
    api.send("once more")
    collect(api, lambda event: event["type"] == "done")
    assert "notes__say_hello" not in offered(client, 2)

    # removed: gone from the file; the script stays
    assert api.change_connector("notes", None, True)["servers"] == []
    assert (workdir / "scripts" / "notes_mcp.py").is_file()


def test_the_window_cannot_point_a_server_outside_the_project(workdir, analyzer, config, tmp_path_factory):  # noqa: F811
    api, _ = make_api(workdir, analyzer)
    outside = tmp_path_factory.mktemp("outside") / "elsewhere.py"
    outside.write_text("print()\n")
    assert "error" in api.probe_connector(str(outside))
    assert "error" in api.add_connector(str(outside), "x", "masked")
    assert "error" in api.add_connector("run.py", "x", "hidden")
    assert "error" in api.new_connector("../up")
    assert not config.exists()


def test_an_action_is_tried_from_the_window_and_the_documents_are_shown(workdir, analyzer, config):  # noqa: F811
    api, client = make_api(workdir, analyzer)
    api.new_connector("notes")

    # the schema of each action comes with the trial, so the window can build a form
    trial = api.probe_connector("scripts/notes_mcp.py")
    assert trial["tools"][0]["parameters"]["properties"]["name"]["type"] == "string"

    # the answer goes to the window only: nothing is sent to the model
    assert api.try_connector_action("scripts/notes_mcp.py", "say_hello", {"name": "Ada"}) == {
        "ok": True,
        "text": "Hello, Ada!",
    }
    assert "error" in api.try_connector_action("scripts/notes_mcp.py", "say_hello", ["Ada"])
    assert client.requests == []

    # the brief and the recipes, and nothing else
    assert api.connector_document("recipes")["text"].startswith("# Recipes")
    assert "error" in api.connector_document("other")
