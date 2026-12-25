"""Tests for the demo second brain: its levels, its protected scripts and its inbox.

Every test works on a copy of the demo in a temporary folder, as ``demo/run.sh`` does, so the committed files never change.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ombria.agent.scripts import add_tool
from ombria.agent.tools import ToolBox
from ombria.policy.rules import Level, load_rules

DEMO = Path(__file__).resolve().parents[2] / "demo"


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


def test_the_levels_of_the_demo(copy):
    rules = load_rules(copy)
    levels = {
        "1_Inbox/diary/2026-12-18.md": Level.HIDDEN,
        "1_Inbox/inbox/flight_offer_lisbon.txt": Level.MASKED,
        "1_Inbox/inbox/idea_balcony_herbs.md": Level.MASKED,
        "scripts/agenda.py": Level.CLEAR,
    }
    assert {name: rules.classify_path(name).level for name in levels} == levels
    assert rules.is_protected("scripts/agenda.py")
    assert not rules.is_protected("1_Inbox/inbox/fan_receipt.txt")


def test_the_model_cannot_move_a_file_into_the_protected_scripts(copy):
    box = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True)
    assert "protected by the user" in box.execute(
        "move", {"source": "1_Inbox/inbox/fan_receipt.txt", "destination": "scripts/fan_receipt.txt"}
    )
    assert (copy / "1_Inbox/inbox/fan_receipt.txt").exists() and not (copy / "scripts/fan_receipt.txt").exists()


def test_the_inbox_is_filed_with_move_and_the_agent_can_see_it_in_git(copy):
    # the copy is a repository, as run.sh makes it
    git = ["git", "-C", str(copy), "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid"]
    for command in (["init", "-q"], ["add", "-A"], ["-c", "commit.gpgsign=false", "commit", "-q", "-m", "Demo folder"]):
        subprocess.run([*git, *command], check=True, capture_output=True)
    box = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True)
    assert "git" in {item["function"]["name"] for item in box.schemas}

    # a capture goes to its place, and git shows the change; the diary is not named
    assert box.execute(
        "move", {"source": "1_Inbox/inbox/fan_receipt.txt", "destination": "2_Management/purchases/fan_receipt.txt"}
    ).startswith("moved")
    status = box.execute("git", {"action": "status"})
    assert "fan_receipt.txt" in status and "diary" not in status


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["scripts/budget.py", "--year", "2027"], "total       1162.00"),
        (["scripts/expiries.py", "--days", "100000"], "Passport"),
    ],
)
def test_the_scripts_of_the_demo_run(copy, command, expected):
    done = subprocess.run([sys.executable, *command], cwd=copy, capture_output=True, text=True, check=True)
    assert expected in done.stdout and "X1234567" not in done.stdout


def test_the_budget_is_a_sandbox_tool_whose_numbers_stay_here(copy):
    add_tool(copy, "scripts/budget.py", internet=False)
    shown, pictures = [], []
    box = ToolBox(copy.resolve(), load_rules(copy), lambda *_: True, show_local=lambda *item: shown.append(item))
    box.show_images = pictures.extend
    box.offer_user_tools()
    answer = box.execute("budget", {"data": True})
    assert "1162" not in answer and "1162.00" in shown[-1][1] and len(pictures) == 1


def test_the_launcher_is_valid_shell():
    assert subprocess.run(["sh", "-n", str(DEMO / "run.sh")], check=False).returncode == 0
