"""Find the skills of a project: folders with a ``SKILL.md`` that explain how to do one kind of task."""

import re
from dataclasses import dataclass
from pathlib import Path

# the folders searched, relative to the working directory, in this order; the first skill with a name wins
SKILL_FOLDERS = (".agents/skills",)

# the name of a skill is the name of its folder, and must be plain so it can be typed in a tool call
SKILL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")

# only the start of the file is read to find the description
MAX_HEADER_BYTES = 8_000

# a description longer than this is cut, so the list stays small
MAX_DESCRIPTION_CHARS = 400


@dataclass(frozen=True)
class Skill:
    """
    One skill.

    :ivar name: the name of its folder
    :ivar description: when to use it, from the header of its file
    :ivar path: its ``SKILL.md``, relative to the working directory, with ``/`` separators
    """

    name: str
    description: str
    path: str


def find_skills(root: Path) -> list[Skill]:
    """
    List the skills of a working directory.

    :param root: the working directory
    :return: the skills, sorted by name; a name found in two folders is listed once
    """
    # look in each known folder, skipping names that are not plain and links that leave the folder
    found: dict[str, Skill] = {}
    base = root.resolve()
    for folder in SKILL_FOLDERS:
        for file in sorted((base / folder).glob("*/SKILL.md")):
            name = file.parent.name
            if name in found or not SKILL_NAME.fullmatch(name) or not file.resolve().is_relative_to(base):
                continue
            found[name] = Skill(name, _description(file), file.relative_to(base).as_posix())
    return sorted(found.values(), key=lambda skill: skill.name)


def _description(file: Path) -> str:
    """
    Read the ``description`` of the header of a skill file.

    :param file: the ``SKILL.md``
    :return: the description on one line, cut when long, or an empty text when there is none
    """
    # the header is between two lines of dashes at the top; a value may continue on indented lines
    with file.open("r", encoding="utf-8", errors="replace") as handle:
        text = handle.read(MAX_HEADER_BYTES)
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    description: list[str] = []
    collecting = False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line.startswith("description:"):
            collecting = True
            value = line.split(":", 1)[1].strip()
            if value not in {">", "|", ">-", "|-"}:
                description.append(value.strip("\"'"))
        elif collecting and line[:1] in {" ", "\t"}:
            description.append(line.strip())
        else:
            collecting = False
    result = " ".join(part for part in description if part)
    return result if len(result) <= MAX_DESCRIPTION_CHARS else result[: MAX_DESCRIPTION_CHARS - 1] + "…"
