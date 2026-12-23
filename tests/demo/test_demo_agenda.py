"""Tests for the agenda of the demo: the MCP server itself, and how Ombria offers, confirms and masks it.

Every test works on a copy of the demo in a temporary folder, as ``demo/run.sh`` does, so the committed files never change.
"""

import importlib.util
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

from ombria.agent.connectors import Connectors
from ombria.agent.tools import ToolBox
from ombria.policy.rules import load_rules
from tests.conftest import tool_call

DEMO = Path(__file__).resolve().parents[2] / "demo"
SERVER = DEMO / "second_brain/scripts/agenda_server.py"
TODAY = date(2026, 12, 20)


def load_server():
    """
    Import the agenda server of the demo from its file.

    :return: the module
    """
    # it is not part of a package, so it is loaded by path
    spec = importlib.util.spec_from_file_location("demo_agenda_server", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def agenda():
    """
    Create the agenda of the demo on a fixed day.

    :return: the agenda and the module that defines it
    """
    # a fixed day makes the expected dates fixed
    module = load_server()
    return module.Agenda(TODAY), module


@pytest.fixture
def copy(tmp_path):
    """
    Copy the demo folder, the way ``demo/run.sh`` does.

    :param tmp_path: the temporary folder
    :return: the copy
    """
    # the committed demo must stay as it is
    target = tmp_path / "demo"
    shutil.copytree(DEMO / "second_brain", target)
    return target


@pytest.fixture
def hub(copy):
    """
    Start the real agenda server of the copy, the way ``demo/run.sh`` configures it.

    :param copy: the copy of the demo
    :return: the started connectors
    """
    # the same entry that run.sh writes: this interpreter, the copy's script, only its folder, masked results
    entry = {"command": sys.executable, "args": [str(copy / "scripts/agenda_server.py")], "folders": [str(copy)]}
    servers = Connectors({"agenda": {**entry, "level": "masked"}})
    servers.start()
    yield servers
    servers.close()


def test_the_agenda_lists_the_next_45_days_in_order(agenda):
    events, module = agenda
    lines = events.list_events().splitlines()
    assert [line.split(" | ")[0] for line in lines] == ["ev1", "ev2", "ev3", "ev4", "ev5"]
    assert lines[0] == "ev1 | 2026-12-21 09:30 | Check-up with Dr. Samuel Okoye | Lakeview Medical Centre"
    assert lines[4] == "ev5 | 2027-02-01 | Car insurance renews"

    # the window follows the day, and a period can be asked
    assert events.list_events("2026-12-21", "2026-12-22").count("\n") == 1
    assert len(module.Agenda(date(2026, 10, 1)).list_events().splitlines()) == 3
    assert events.list_events("2027-01-09", "2027-01-09") == (
        "ev4 | 2027-01-09 20:00 | Dinner with Priya Nair | Casa Verde, 14 Harbour Street"
    )
    assert events.list_events("2030-01-01") == "no events in this period"


def test_the_agenda_and_the_notes_disagree_where_the_demo_says(agenda, copy):
    # the cross-check of the skill has three findings: a match, a different date and a missing event
    events, _ = agenda
    notes = (copy / "CONTEXT.md").read_text()
    agenda_text = events.list_events()
    assert "Priya Nair" in notes and "Priya Nair" in agenda_text
    assert "2027-02-03" in notes and "2027-02-03" not in agenda_text and "2027-02-01" in agenda_text
    assert "Judith Hargrove" in notes and "Judith" not in agenda_text


def test_the_agenda_adds_and_deletes_one_event(agenda):
    events, _ = agenda
    assert events.add_event("Pick up the tickets", "2026-12-22", "10:15", "Central Station") == (
        "added ev6 | 2026-12-22 10:15 | Pick up the tickets | Central Station"
    )
    assert "ev6" in events.list_events("2026-12-22", "2026-12-22")
    assert events.delete_event("ev6").startswith("deleted ev6")
    assert "ev6" not in events.list_events()


@pytest.mark.parametrize(
    "call",
    [
        lambda a: a.list_events("tomorrow"),
        lambda a: a.list_events("2026-02-30"),
        lambda a: a.list_events("2026-12-22", "2026-12-21"),
        lambda a: a.add_event(" ", "2026-12-22"),
        lambda a: a.add_event("x", "22/12/2026"),
        lambda a: a.add_event("x", "2026-12-22", "9:5"),
        lambda a: a.add_event("x", "2026-12-22", "24:00"),
        lambda a: a.delete_event("ev99"),
    ],
)
def test_the_agenda_refuses_wrong_arguments(agenda, call):
    events, module = agenda
    with pytest.raises(module.AgendaError):
        call(events)
    assert len(events.events) == 5


def test_the_server_offers_one_reading_tool_and_two_that_ask(hub):
    assert hub.failed == []
    assert {tool.name: tool.read_only for tool in hub.tools} == {
        "agenda__list_events": True,
        "agenda__add_event": False,
        "agenda__delete_event": False,
    }


def test_the_agenda_is_offered_in_the_copy_and_nowhere_else(hub, copy, tmp_path):
    inside = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True)
    inside.add_connectors(hub)
    outside = ToolBox(tmp_path.resolve(), confirm=lambda *_: True)
    outside.add_connectors(hub)
    names = {item["function"]["name"] for item in inside.schemas}
    assert {"agenda__list_events", "agenda__add_event", "agenda__delete_event"} <= names
    assert not any("__" in item["function"]["name"] for item in outside.schemas)


def test_a_change_of_the_agenda_asks_first_and_a_reading_does_not(hub, copy):
    asked = []
    box = ToolBox(copy.resolve(), load_rules(copy), lambda action, path, preview: asked.append((action, path)) or False)
    box.add_connectors(hub)
    assert "ev1" in box.execute("agenda__list_events", {})
    assert asked == []
    assert box.execute("agenda__delete_event", {"event_id": "ev1"}).startswith("error: user denied")
    assert asked == [("connector", "agenda__delete_event")]
    assert "ev1" in box.execute("agenda__list_events", {})


def test_the_names_of_the_agenda_are_masked_before_the_model_sees_them(hub, copy, make_gateway):
    box = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True)
    box.add_connectors(hub)
    gateway, client = make_gateway([[tool_call("agenda__list_events", {})], "Done."], tools=box)
    gateway.send("What is coming up?")

    # only the answer of the tool is checked, not the whole request
    result = "\n".join(message["content"] for message in client.requests[1]["messages"] if message["role"] == "tool")
    assert "Check-up" in result
    for name in ("Priya Nair", "Samuel Okoye", "Jonas Berg", "Harbour Street"):
        assert name not in result, name


def test_the_model_cannot_change_the_agenda_server(copy):
    box = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True)
    original = SERVER.read_bytes()
    assert "protected by the user" in box.execute("write", {"path": "scripts/agenda_server.py", "content": "x\n"})
    assert (copy / "scripts/agenda_server.py").read_bytes() == original
