"""Tests that the code of the model cannot act outside the sandbox through programs that run outside it."""

import sys

import pytest

from ombria.agent.tools import ToolBox
from ombria.execution.git import Git

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is macOS only")


def test_code_cannot_create_the_files_that_programs_outside_the_sandbox_obey(tmp_path):
    """
    A ``.git`` folder made by the code would make every ``git status`` of the app run its ``core.fsmonitor`` command
    outside the sandbox; a ``.ombria.toml`` would change the levels; a ``.env`` is loaded by many tools.
    """
    # a folder that is not a repository and has no project file; the witness lives outside it
    work, witness = tmp_path / "work", tmp_path / "witness"
    work.mkdir()
    box = ToolBox(work, confirm=lambda *_: True)
    command = (
        f"git init -q; git config core.fsmonitor 'touch {witness}'; "
        "printf '[paths]\\n' > .ombria.toml; echo TOKEN=abc > .env; mkdir -p sub/.git"
    )
    box.execute("bash", {"command": command})

    # none of them exists, and git run by the app outside the sandbox finds no settings of the model
    assert not any((work / name).exists() for name in (".git", ".ombria.toml", ".env", "sub/.git"))
    Git(work.resolve()).status()
    assert not witness.exists()


def test_the_same_code_still_writes_ordinary_files(tmp_path):
    """The denial covers the level 1 names only: results, scripts and folders are written as before."""
    box = ToolBox(tmp_path, confirm=lambda *_: True)
    reply = box.execute("bash", {"command": "mkdir -p out && echo done > out/result.txt && echo ok"})
    assert "exit code: 0" in reply and (tmp_path / "out" / "result.txt").read_text() == "done\n"
