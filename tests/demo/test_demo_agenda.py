"""Tests for the agenda of the demo: the script itself, and how Ombria offers, confirms and masks it as a tool.

Every test works on a copy of the demo in a temporary folder, as ``demo/run.sh`` does, so the committed files never change.
"""

import importlib.util
import shutil
from datetime import date
from pathlib import Path

import pytest

from ombria.agent.scripts import add_tool
from ombria.agent.tools import ToolBox
from ombria.policy.rules import load_rules
from tests.conftest import tool_call

DEMO = Path(__file__).resolve().parents[2] / "demo"
SCRIPT = DEMO / "second_brain/scripts/agenda.py"
TODAY = date(2026, 12, 20)


def load_script():
    """
    Import the agenda of the demo from its file.

    :return: the module
    """
    # it is not part of a package, so it is loaded by path
    spec = importlib.util.spec_from_file_location("demo_agenda", SCRIPT)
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
    module = load_script()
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
def box(copy):
    """
    Make the agenda a tool of the copy, the way ``demo/run.sh`` does.

    :param copy: the copy of the demo
    :return: the tools of a session, and the questions asked to the user, who says yes
    """
    add_tool(copy, "scripts/agenda.py", internet=True)
    asked = []
    tools = ToolBox(copy.resolve(), load_rules(copy), lambda *question: asked.append(question) or True)
    tools.offer_user_tools()
    return tools, asked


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


def test_the_agenda_is_a_tool_of_the_copy_and_nowhere_else(box, tmp_path):
    tools, _ = box
    schema = next(item["function"] for item in tools.schemas if item["function"]["name"] == "agenda")
    assert schema["description"].startswith("Read and change a small invented agenda")
    other = ToolBox(tmp_path.resolve(), confirm=lambda *_: True)
    other.offer_user_tools()
    assert "agenda" not in {item["function"]["name"] for item in other.schemas}


def test_each_command_shows_what_will_run_and_a_change_is_kept(box, copy):
    tools, asked = box
    assert "ev1" in tools.execute("agenda", {"args": ["list"]})
    added = tools.execute("agenda", {"args": ["add", "--title", "Pick up the tickets", "--day", "2027-01-05"]})
    assert added.startswith("added ev6")
    assert asked[0] == ("tool", "scripts/agenda.py list", "scripts/agenda.py list")
    assert asked[1][2] == "scripts/agenda.py add --title 'Pick up the tickets' --day 2027-01-05"
    assert "Pick up the tickets" in tools.execute(
        "agenda", {"args": ["list", "--start=2027-01-05", "--end=2027-01-05"]}
    )

    # a failure tells the model only the exit code
    assert tools.execute("agenda", {"args": ["delete", "ev99"]}).startswith("error: the script failed (exit code 1)")


def test_the_names_of_the_agenda_are_masked_before_the_model_sees_them(box, make_gateway):
    gateway, client = make_gateway([[tool_call("agenda", {"args": ["list"]})], "Done."], tools=box[0])
    gateway.send("What is coming up?")

    # only the answer of the tool is checked, not the whole request
    result = "\n".join(message["content"] for message in client.requests[1]["messages"] if message["role"] == "tool")
    assert "Check-up" in result
    for name in ("Priya Nair", "Samuel Okoye", "Jonas Berg", "Harbour Street"):
        assert name not in result, name


def test_the_model_cannot_change_the_agenda(copy):
    box = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True)
    original = SCRIPT.read_bytes()
    assert "protected by the user" in box.execute("write", {"path": "scripts/agenda.py", "content": "x\n"})
    assert (copy / "scripts/agenda.py").read_bytes() == original
