"""Tests for the skills of a project."""

import pytest

from ombria.agent.skills import find_skills
from ombria.agent.tools import ToolBox
from ombria.policy.rules import load_rules
from tests.agent.test_gateway import sent_text
from tests.conftest import tool_call


def add_skill(root, name, description, body="Do the thing.", folder=".agents/skills"):
    """
    Write a skill file.

    :param root: the working folder
    :param name: the folder name of the skill
    :param description: the text of its description
    :param body: the instructions
    :param folder: the folder that holds the skills
    :return: nothing
    """
    # a header with the description, then the instructions
    (root / folder / name).mkdir(parents=True)
    (root / folder / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n")


def test_skills_are_found_with_their_descriptions(tmp_path):
    add_skill(tmp_path, "b_skill", "Sort the inbox")
    add_skill(tmp_path, "a_skill", "Clean the diary")
    (tmp_path / ".agents/skills/a_skill/SKILL.md").write_text(
        "---\nname: a_skill\ndescription: >\n  Clean the\n  diary\n---\nBody\n"
    )
    skills = find_skills(tmp_path)
    assert [(skill.name, skill.description) for skill in skills] == [
        ("a_skill", "Clean the diary"),
        ("b_skill", "Sort the inbox"),
    ]
    assert find_skills(tmp_path / "missing") == []


def test_a_name_found_in_two_folders_is_listed_once_from_the_first(tmp_path, monkeypatch):
    # two folders are searched in order, so the same name in both comes from the first one
    monkeypatch.setattr("ombria.agent.skills.SKILL_FOLDERS", ("first/skills", "second/skills"))
    add_skill(tmp_path, "shared", "From the first", folder="first/skills")
    add_skill(tmp_path, "shared", "From the second", folder="second/skills")
    add_skill(tmp_path, "only_second", "Only in the second", folder="second/skills")
    assert [(skill.name, skill.description) for skill in find_skills(tmp_path)] == [
        ("only_second", "Only in the second"),
        ("shared", "From the first"),
    ]


def test_skill_tool_loads_the_instructions_and_respects_levels(tmp_path):
    add_skill(tmp_path, "open", "Open one", "Step one.")
    add_skill(tmp_path, "secret", "Secret one", "Hidden steps.")
    (tmp_path / ".ombria.toml").write_text('[paths]\nlevel1 = [".agents/skills/secret/**"]\n')
    box = ToolBox(tmp_path, load_rules(tmp_path))

    # the hidden skill is neither listed nor loadable
    assert "skill" in box._tools
    assert "open: Open one" in box.skill_guidance() and "secret" not in box.skill_guidance()
    assert "Step one." in box.execute("skill", {"name": "open"})
    assert box.execute("skill", {"name": "secret"}).startswith("error: unknown skill")
    assert box.execute("skill", {"name": "../x"}).startswith("error")


def test_no_skills_means_no_tool(tmp_path):
    box = ToolBox(tmp_path)
    assert "skill" not in box._tools and box.skill_guidance() == ""
    assert all(schema["function"]["name"] != "skill" for schema in box.schemas)


@pytest.mark.parametrize("name", ["Mario Rossi"])
def test_descriptions_are_masked_in_the_system_prompt(make_gateway, tmp_path, name):
    # a description that holds a private value
    add_skill(tmp_path, "agenda", f"Prepare the agenda of {name}")
    gateway, client = make_gateway(["Fatto."], tools=ToolBox(tmp_path))
    gateway.send("Ciao")
    prompt = client.requests[0]["messages"][0]["content"]
    assert "agenda" in prompt and name not in prompt and "<PERSON_1>" in prompt
    assert name not in sent_text(client, 0)
    assert any(schema["function"]["name"] == "skill" for schema in client.requests[0]["tools"])
    assert tool_call("skill", {"name": "agenda"})
