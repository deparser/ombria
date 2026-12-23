"""Tests for the ``git`` tool of the model, on real repositories made in a temporary folder."""

import subprocess

import pytest

from ombria.agent.tools import ToolBox
from ombria.policy.rules import load_rules


def git(root, *args):
    """
    Run git in a folder, for the tests only.

    :param root: the folder
    :param args: the arguments after ``git``
    :return: the output
    """
    # a failure is a failure of the test
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return done.stdout


@pytest.fixture(autouse=True)
def fictional_identity(monkeypatch, tmp_path_factory):
    """
    Give git a fictional identity and no user configuration, so no test depends on the machine.

    :param monkeypatch: pytest monkeypatch
    :param tmp_path_factory: factory of temporary folders
    :return: nothing
    """
    # the identity is only for the commits of the tests
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path_factory.getbasetemp() / "no-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test Author")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "author@example.com")


@pytest.fixture
def repo(tmp_path):
    """
    Make a repository with one commit: a note, a table and a hidden credentials file kept out of git.

    :param tmp_path: the temporary folder
    :return: the folder
    """
    # the first commit holds the note and the table
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "note.md").write_text("first line\n")
    (tmp_path / "table.csv").write_text("a,b\n1,2\n")
    git(tmp_path, "add", "note.md", "table.csv")
    git(tmp_path, "commit", "-q", "-m", "Add the note and the table")
    return tmp_path


def make_box(root, confirm=None, config=""):
    """
    Create the tools for a folder, with the rules of a configuration.

    :param root: the folder
    :param confirm: the confirmation, or None for the tools that only read
    :param config: the text of ``.ombria.toml``
    :return: the tools
    """
    # the file is written first, so the rules see it
    if config:
        (root / ".ombria.toml").write_text(config)
    return ToolBox(root, load_rules(root), confirm)


def asking(answer=True):
    """
    Build a confirmation that records what it was asked.

    :param answer: what the user answers
    :return: the function and the list of questions
    """
    # each question is kept as a tuple
    asked: list[tuple[str, str, str]] = []

    def confirm(action, path, preview):
        asked.append((action, path, preview))
        return answer

    return confirm, asked


def test_without_a_repository_there_is_no_git_tool(tmp_path):
    box = make_box(tmp_path, confirm=lambda *_: True)
    assert "git" not in box._tools and all(schema["function"]["name"] != "git" for schema in box.schemas)


def test_status_names_what_the_model_may_see_and_nothing_else(repo):
    (repo / "note.md").write_text("changed\n")
    (repo / "table.csv").write_text("a,b\n3,4\n")
    (repo / "new.md").write_text("new\n")
    (repo / ".env").write_text("TOKEN=abc\n")
    (repo / "diary.md").write_text("private\n")
    box = make_box(repo, config='[paths]\nlevel1 = ["diary.md"]\n')
    text = box.execute("git", {"action": "status"})
    assert text.startswith("branch main")
    assert "modified note.md" in text and "modified table.csv" in text and "untracked new.md" in text
    assert ".env" not in text and "diary" not in text and ".ombria.toml" not in text


def test_a_clean_repository_says_so(repo):
    assert "no changes to show" in make_box(repo).execute("git", {"action": "status"})


def test_log_has_no_author_and_no_file_names(repo):
    (repo / "note.md").write_text("second\n")
    git(repo, "commit", "-q", "-a", "-m", "Change the note")
    text = make_box(repo).execute("git", {"action": "log"})
    assert [line.split(" ", 2)[2] for line in text.splitlines()] == ["Change the note", "Add the note and the table"]
    assert "Author" not in text and "note.md" not in text


def test_log_follows_one_path_and_is_cut_to_the_limit(repo):
    (repo / "other.md").write_text("x\n")
    git(repo, "add", "other.md")
    git(repo, "commit", "-q", "-m", "Add other")
    box = make_box(repo)
    assert box.execute("git", {"action": "log", "count": "1"}).count("\n") == 0
    assert "Add other" not in box.execute("git", {"action": "log", "path": "note.md"})
    assert box.execute("git", {"action": "log", "count": "x"}) == "error: count must be a number"
    assert len(box.execute("git", {"action": "log", "count": 500}).splitlines()) == 2


def test_diff_shows_the_lines_by_level(repo):
    (repo / "note.md").write_text("changed\n")
    (repo / "table.csv").write_text("a,b\n3,4\n")
    (repo / "keys.md").write_text("SECRET LINES\n")
    box = make_box(repo, config='[paths]\nlevel1 = ["keys.md"]\n')

    # a masked file shows its lines, a table only its name, and a hidden file nothing
    text = box.execute("git", {"action": "diff"})
    assert "+changed" in text and "table.csv: changed (structure only" in text
    assert "3,4" not in text and "SECRET LINES" not in text and "keys.md" not in text
    assert box.last_secrets_only is False


def test_diff_of_level_4_files_keeps_only_the_secrets_masked(repo):
    (repo / "note.md").write_text("changed\n")
    box = make_box(repo, config='[paths]\nclear = ["note.md"]\n')
    assert "+changed" in box.execute("git", {"action": "diff"}) and box.last_secrets_only is True


def test_diff_can_look_at_the_staged_changes_and_at_one_file(repo):
    (repo / "note.md").write_text("staged change\n")
    git(repo, "add", "note.md")
    (repo / "other.md").write_text("other\n")
    box = make_box(repo)
    assert "staged change" in box.execute("git", {"action": "diff", "staged": True})
    assert box.execute("git", {"action": "diff"}).startswith("diff other.md")
    assert box.execute("git", {"action": "diff", "path": "note.md"}) == "no changes to show"


def test_a_hidden_or_outside_path_is_refused(repo):
    box = make_box(repo, config='[paths]\nlevel1 = ["secret_folder/**"]\n')
    assert box.execute("git", {"action": "log", "path": "secret_folder/a.md"}).startswith("error: no such file")
    assert box.execute("git", {"action": "diff", "path": "../x"}).startswith("error: path outside")
    assert box.execute("git", {"action": "log", "path": "<PERSON_9>"}).startswith("error: unknown placeholder")


def test_without_a_confirmation_the_model_can_only_look(repo):
    box = make_box(repo)
    schema = next(item for item in box.schemas if item["function"]["name"] == "git")["function"]
    assert schema["parameters"]["properties"]["action"]["description"] == "one of status, log, diff, fetch"
    assert "pull" not in schema["description"] and "must confirm" not in schema["description"]
    assert box.execute("git", {"action": "commit", "message": "x"}).startswith("error: unknown git action")
    assert box.execute("git", {"action": "push"}).startswith("error: unknown git action")


def test_a_commit_waits_for_the_user_and_shows_the_files(repo):
    (repo / "note.md").write_text("changed\n")
    confirm, asked = asking(False)
    box = make_box(repo, confirm)
    assert box.execute("git", {"action": "commit", "message": "Edit the note"}).startswith("error: user denied")
    assert asked[0][0] == "git" and asked[0][1] == "commit"
    assert "Edit the note" in asked[0][2] and "note.md" in asked[0][2]
    assert git(repo, "log", "--oneline").count("\n") == 1

    # when the user allows, the commit is made
    box.confirm = lambda *_: True
    assert box.execute("git", {"action": "commit", "message": "Edit the note"}).endswith(": 1 file(s)")
    assert git(repo, "log", "-1", "--format=%s") == "Edit the note\n"


def test_a_commit_never_takes_a_hidden_file_and_can_be_limited_to_a_path(repo):
    (repo / "note.md").write_text("changed\n")
    (repo / "docs").mkdir()
    (repo / "docs/a.md").write_text("a\n")
    (repo / "docs/.env").write_text("TOKEN=abc\n")
    (repo / "diary.md").write_text("private\n")
    confirm, asked = asking(True)
    box = make_box(repo, confirm, '[paths]\nlevel1 = ["diary.md"]\n')
    box.execute("git", {"action": "commit", "message": "Add the docs", "path": "docs"})
    committed = git(repo, "show", "--name-only", "--format=").split()
    assert committed == ["docs/a.md"]
    assert "note.md" not in asked[0][2] and ".env" not in asked[0][2]

    # everything else, apart from what is hidden, goes with the default path
    box.execute("git", {"action": "commit", "message": "The rest"})
    assert git(repo, "show", "--name-only", "--format=").split() == ["note.md"]
    assert "diary.md" in git(repo, "status", "--short") and "?? .env" not in git(repo, "ls-files")


def test_a_hidden_file_already_staged_stops_the_commit(repo):
    (repo / "diary.md").write_text("private\n")
    git(repo, "add", "diary.md")
    (repo / "note.md").write_text("changed\n")
    box = make_box(repo, lambda *_: True, '[paths]\nlevel1 = ["diary.md"]\n')
    assert box.execute("git", {"action": "commit", "message": "x"}).startswith("error: a hidden file is staged")
    assert git(repo, "log", "--oneline").count("\n") == 1


def test_a_commit_needs_a_message_something_to_commit_and_known_placeholders(repo):
    box = make_box(repo, lambda *_: True)
    assert box.execute("git", {"action": "commit", "message": " "}) == "error: write a commit message"
    assert box.execute("git", {"action": "commit", "message": "ok"}) == "error: nothing to commit"
    (repo / "note.md").write_text("changed\n")
    assert box.execute("git", {"action": "commit", "message": "For <PERSON_9>"}).startswith(
        "error: unknown placeholder"
    )


def remote_with_news(tmp_path, repo):
    """
    Give a repository a remote that has one commit more than it.

    :param tmp_path: the temporary folder
    :param repo: the repository
    :return: nothing
    """
    # a bare remote, the repository as its first client, and a second client that pushes a change
    remote = tmp_path.parent / f"{tmp_path.name}-remote.git"
    git(tmp_path.parent, "init", "-q", "--bare", "-b", "main", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    other = tmp_path.parent / f"{tmp_path.name}-other"
    git(tmp_path.parent, "clone", "-q", str(remote), str(other))
    (other / "news.md").write_text("news\n")
    git(other, "add", "news.md")
    git(other, "commit", "-q", "-m", "News from the remote")
    git(other, "push", "-q")


def test_fetch_reads_the_remote_and_pull_waits_for_the_user(tmp_path_factory):
    base = tmp_path_factory.mktemp("work")
    repo = base / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "note.md").write_text("first\n")
    git(repo, "add", "note.md")
    git(repo, "commit", "-q", "-m", "First")
    remote_with_news(repo, repo)

    # a fetch needs no question and shows how far behind the branch is
    confirm, asked = asking(False)
    box = make_box(repo, confirm)
    assert box.execute("git", {"action": "fetch"}) == "fetched what is new on the remote"
    assert "behind 1" in box.execute("git", {"action": "status"}) and asked == []

    # a pull that the user denies changes nothing; an allowed one brings the file in
    assert box.execute("git", {"action": "pull"}).startswith("error: user denied")
    assert asked[0][0] == "git" and "behind 1" in asked[0][2] and not (repo / "news.md").exists()
    box.confirm = lambda *_: True
    assert box.execute("git", {"action": "pull"}) == "pulled the remote changes"
    assert (repo / "news.md").exists()


def test_fetch_without_a_remote_says_so(repo):
    assert make_box(repo).execute("git", {"action": "fetch"}) == "error: this repository has no remote"


def test_no_hook_runs_for_the_model_even_when_the_repository_keeps_them_in_a_folder_it_may_write(repo):
    # a repository that keeps its hooks in a tracked folder, as many projects do
    (repo / ".githooks").mkdir()
    hook = repo / ".githooks/pre-commit"
    hook.write_text("#!/bin/sh\ntouch hook-ran\n")
    hook.chmod(0o755)
    git(repo, "config", "core.hooksPath", ".githooks")
    (repo / "note.md").write_text("changed\n")

    # the commit of the model does not start it
    box = make_box(repo, lambda *_: True)
    assert box.execute("git", {"action": "commit", "message": "From the model"}).startswith("committed")
    assert not (repo / "hook-ran").exists()

    # the commit of the user still does
    (repo / "note.md").write_text("changed again\n")
    git(repo, "commit", "-q", "-a", "-m", "From the user")
    assert (repo / "hook-ran").exists()


def test_a_folder_inside_a_larger_repository_is_committed_without_what_is_staged_outside_it(repo):
    # the working folder is a part of the repository, and the user staged a file of another part
    (repo / "inside").mkdir()
    (repo / "outside.md").write_text("outside\n")
    git(repo, "add", "outside.md")
    (repo / "inside/a.md").write_text("a\n")
    box = make_box(repo / "inside", lambda *_: True)
    assert box.execute("git", {"action": "commit", "message": "Add a"}) == (
        "error: something outside this folder is staged: commit it yourself first"
    )

    # once that is done, the commit holds only the folder
    git(repo, "commit", "-q", "-m", "Outside")
    assert box.execute("git", {"action": "commit", "message": "Add a"}).endswith(": 1 file(s)")
    assert git(repo, "show", "--name-only", "--format=").split() == ["inside/a.md"]
