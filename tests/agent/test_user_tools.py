"""Tests for the tools of the user: scripts of a project the model can call by name, in the sandbox or with internet."""

import io
import json

import pytest

from ombria.agent.scripts import (
    ToolScriptError,
    add_tool,
    allow_command,
    command_name,
    describe_user_tools,
    is_allowed,
    load_user_tools,
    remove_tool,
    tool_description,
    tool_names,
    tools_config_path,
)
from ombria.agent.tools import ToolBox
from ombria.cli.main import confirm_action, main
from ombria.policy.rules import load_rules

SCRIPT = '''"""Keep the diary of
the garden.

More words the model does not need here.
"""
import os, socket, sys
print("args:", sys.argv[1:])
if "net" in sys.argv:
    try:
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    except PermissionError:
        print("network closed")
    except OSError:
        print("network open")
if "fail" in sys.argv:
    print("private detail", file=sys.stderr)
    sys.exit(4)
print("key:", os.environ.get("OPENROUTER_API_KEY", "none"))
'''


@pytest.fixture
def project(tmp_path, monkeypatch):
    """
    Make a project with a script in a folder that is not protected yet.

    :param tmp_path: pytest temporary folder
    :param monkeypatch: pytest fixture
    :return: the project
    """
    # a plain shell finds the programs faster than the one of the user
    monkeypatch.setenv("SHELL", "/bin/sh")
    root = tmp_path.resolve() / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "garden.py").write_text(SCRIPT)
    return root


def tools_of(root, answer=True):
    """
    Open a session with the tools of the user.

    :param root: the project
    :param answer: what the user answers
    :return: the tools, the questions, and what was shown to the user only
    """
    asked, shown = [], []
    box = ToolBox(
        root,
        load_rules(root),
        lambda *question: asked.append(question) or answer,
        lambda title, text: shown.append(text),
    )
    box.offer_user_tools()
    return box, asked, shown


def names(box):
    """
    List the names of the tools offered to the model.

    :param box: the tools
    :return: the names
    """
    return {schema["function"]["name"] for schema in box.schemas}


def test_a_script_is_not_a_tool_until_the_user_says_so_but_runs_in_the_sandbox(project):
    box, _, _ = tools_of(project)
    assert "garden" not in names(box) and box.execute("garden", {}).startswith("error: unknown tool")
    assert "network closed" in box.execute("bash", {"command": "python3 scripts/garden.py net"})

    # the model is told what the user can do about it, instead of sending the user to a terminal
    about = {schema["function"]["name"]: schema["function"]["description"] for schema in box.schemas}
    assert all("Model tool > Internet" in about[name] for name in ("bash", "python"))

    # a list inside the project counts for nothing, and a damaged one gives no tool
    (project / "tools.json").write_text(json.dumps({str(project): {"scripts/garden.py": {"program": "python3"}}}))
    assert load_user_tools(project) == {}
    tools_config_path().write_text("{broken")
    assert load_user_tools(project) == {}


def test_a_tool_in_the_sandbox_has_no_network_and_protects_nothing(project):
    assert add_tool(project, "scripts/garden.py", internet=False) == []
    box, asked, _ = tools_of(project)
    assert "network closed" in box.execute("garden", {"args": ["net"]}) and box.place("garden") == "sandbox"
    assert asked[0][0] == "run" and not (project / ".ombria.toml").exists()


def test_a_tool_with_internet_runs_outside_and_its_folder_is_protected(project, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-invented")
    assert add_tool(project, "scripts/garden.py", internet=True) == ["scripts/**"]
    box, asked, shown = tools_of(project)
    output = box.execute("garden", {"args": ["net", "; rm x"]})
    assert "network open" in output and "['net', '; rm x']" in output and "key: none" in output
    assert asked == [("tool", "scripts/garden.py net", "scripts/garden.py net '; rm x'")]
    assert box.place("garden") == "outside" and len(shown) == 1
    assert "protected" in box.execute("write", {"path": "scripts/json.py", "content": "x"})
    assert ".venv" not in load_user_tools(project)["scripts/garden.py"]["program"]

    # arguments that could hide something from the user are refused before the question
    for args in ("net", [1], ["two\nlines"], ["x" * 3000], ["x"] * 50):
        assert box.execute("garden", {"args": args}).startswith("error:") and len(asked) == 1, args


def test_no_runs_nothing_and_a_failure_tells_the_model_only_the_code(project):
    add_tool(project, "scripts/garden.py", internet=True)
    refused, _, shown = tools_of(project, answer=False)
    assert refused.execute("garden", {"args": ["net"]}).startswith("error: user denied") and shown == []
    box, _, shown = tools_of(project)
    failure = box.execute("garden", {"args": ["fail"]})
    assert "exit code 4" in failure and "private" not in failure and "private detail" in shown[0]


def test_the_protection_removed_or_the_tool_removed_stop_the_next_call(project):
    add_tool(project, "scripts/garden.py", internet=True)
    box, asked, _ = tools_of(project)
    (project / ".ombria.toml").write_text("")
    box.rules = load_rules(project)
    assert "is not protected" in box.execute("garden", {}) and asked == []
    assert "is not protected" in describe_user_tools(project)[0]["problem"]
    remove_tool(project, "scripts/garden.py")
    assert "not a tool any more" in box.execute("garden", {})
    box.offer_user_tools()
    assert "garden" not in names(box)


def test_a_hidden_script_or_one_outside_or_loose_cannot_be_a_tool(project):
    (project / "loose.py").write_text("")
    (project / "scripts" / "notes.txt").write_text("")
    (project.parent / "other.py").write_text("")
    (project / "scripts" / "link.py").symlink_to(project.parent / "other.py")
    for path in ("loose.py", "scripts/notes.txt", "../other.py", "scripts/link.py", "scripts/none.py"):
        with pytest.raises(ToolScriptError):
            add_tool(project, path, internet=True)
    (project / ".ombria.toml").write_text('[paths]\nlevel1 = ["scripts/**"]\n')
    with pytest.raises(ToolScriptError, match="level 1"):
        add_tool(project, "scripts/garden.py", internet=False)
    assert load_user_tools(project) == {}


def test_only_a_plain_command_is_remembered_and_only_for_its_mode(project):
    add_tool(project, "scripts/garden.py", internet=True)
    reading = command_name("scripts/garden.py", ["read", "--from=x"])
    allow_command(project, reading)
    allow_command(project, command_name("scripts/garden.py", ["--force", "read"]))
    assert load_user_tools(project)["scripts/garden.py"]["commands"] == ["scripts/garden.py read"]
    assert is_allowed(project, reading) and not is_allowed(project, "scripts/garden.py add")
    assert not is_allowed(project, command_name("scripts/garden.py", ["--force", "read"]))

    # giving or taking the internet asks everything again
    add_tool(project, "scripts/garden.py", internet=False)
    assert not is_allowed(project, reading)


def test_names_and_descriptions_come_from_the_file(project):
    assert tool_names(["a/x y.py", "b/bash.sh", "c/bash.py"], ["bash"]) == {
        "x_y": "a/x y.py",
        "bash_2": "b/bash.sh",
        "bash_3": "c/bash.py",
    }
    assert tool_description(project / "scripts/garden.py") == "Keep the diary of the garden."
    shell = project / "scripts/pull.sh"
    shell.write_text("#!/bin/sh\n# Get the news\n# of the day\necho 1\n# not this\n")
    assert tool_description(shell) == "Get the news of the day"


def test_the_name_of_a_person_in_a_description_is_masked(project, make_gateway):
    script = project / "scripts/garden.py"
    script.write_text(SCRIPT.replace("the garden.", "Judith Hargrove, judith.hargrove@example.com."))
    add_tool(project, "scripts/garden.py", internet=False)
    gateway, client = make_gateway(["Hello."], tools=tools_of(project)[0])
    gateway.send("Hello")
    sent = json.dumps(client.requests[0]["tools"])
    assert "garden" in sent and "judith.hargrove@example.com" not in sent


def test_the_command_line_adds_lists_and_removes(project):
    out = io.StringIO()
    assert main(["--workdir", str(project), "--add-tool", "scripts/garden.py", "--internet"], out=out) == 0
    assert "protected scripts/**" in out.getvalue() and "with internet" in out.getvalue()
    assert main(["--workdir", str(project), "--remove-tool", "scripts/garden.py"], out=io.StringIO()) == 0
    assert load_user_tools(project) == {}


def test_the_option_yes_does_not_cover_a_tool_with_internet(project, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    add_tool(project, "scripts/garden.py", internet=True)
    assert confirm_action(project, True, "edit", "x", "")
    assert not confirm_action(project, True, "tool", "scripts/garden.py read", "")
    allow_command(project, "scripts/garden.py read")
    assert confirm_action(project, False, "tool", "scripts/garden.py read", "")
