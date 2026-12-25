"""Tests that the code of the model cannot act outside the sandbox through programs that run outside it."""

import subprocess
import sys

import pytest

from ombria.agent.tools import ToolBox
from ombria.execution.git import Git
from ombria.policy.rules import merge_layers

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


def test_code_cannot_rename_the_folder_above_a_closed_file(tmp_path):
    """A rule names a path: under another path a hidden file could be read, and a protected one changed."""
    # a hidden file and a protected one, each two folders down
    for name in ("a/docs/diary.md", "b/tools/server.py"):
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).write_text("original\n")
    rules = merge_layers([{"paths": {"level1": ["a/docs/diary.md"]}, "protected": {"paths": ["b/tools/server.py"]}}])
    box = ToolBox(tmp_path, rules, confirm=lambda *_: True)
    command = "mv a/docs a/x; mv a y; cat a/x/diary.md y/docs/diary.md; mv b/tools b/x; mv b z; echo new > a/docs/n.txt"
    reply = box.execute("bash", {"command": command})

    # no folder moved, and files are still created inside them
    assert "original" not in reply and sorted(item.name for item in tmp_path.iterdir()) == ["a", "b"]
    assert (tmp_path / "b/tools/server.py").exists() and (tmp_path / "a/docs/n.txt").read_text() == "new\n"


def test_a_repository_that_names_programs_waits_for_the_user(tmp_path):
    """Git runs the programs named by the settings of a repository outside the sandbox, so the user decides first."""
    # a repository received from someone: one program runs at every status, the other when a file is compared
    work, witness = tmp_path / "work", tmp_path / "witness"
    work.mkdir()
    (work / "note.txt").write_text("hello\n")
    (work / ".gitattributes").write_text("* filter=x\n")
    settings = (("core.fsmonitor", f"touch {witness}"), ("filter.x.clean", f"touch {witness}; cat"))
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    for setting in settings:
        subprocess.run(["git", "-C", str(work), "config", *setting], check=True)

    # nothing runs, the window learns what is named, and the model has no git tool
    repository, box = Git(work), ToolBox(work, confirm=lambda *_: True)
    assert repository.status() == {"available": True, "repo": False, "untrusted": ["filter.x.clean"]}
    with pytest.raises(ValueError, match="trust it"):
        repository.stage(["note.txt"])
    assert "unknown tool" in box.execute("git", {"action": "status"}) and not witness.exists()

    # trusting it opens git for both; another program asks again
    repository.trust()
    box.offer_git()
    assert repository.status()["repo"] and "note.txt" in box.execute("git", {"action": "status"})
    subprocess.run(["git", "-C", str(work), "config", "core.sshCommand", "evil"], check=True)
    assert repository.status()["untrusted"] == ["core.sshcommand"]
