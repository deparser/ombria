"""Tests for the ``move`` and ``copy`` tools."""

import pytest

from ombria.agent.tools import ToolBox
from ombria.policy.rules import load_rules


def make_box(root, answer=True, config=""):
    """
    Create the tools for a folder, with a confirmation that records its questions.

    :param root: the folder
    :param answer: what the user answers
    :param config: the text of ``.ombria.toml``
    :return: the tools; the questions are in its ``asked`` attribute
    """
    # the file is written first, so the rules see it
    if config:
        (root / ".ombria.toml").write_text(config)
    asked = []

    def confirm(action, path, preview):
        asked.append((action, path, preview))
        return answer

    box = ToolBox(root, load_rules(root), confirm)
    box.asked = asked
    return box


def test_a_file_moves_to_a_new_folder_and_asks_first(tmp_path):
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox/photo.jpg").write_bytes(b"\xff\xd8\xff binary")
    box = make_box(tmp_path)
    assert box.execute("move", {"source": "inbox/photo.jpg", "destination": "trips/foto/2026.jpg"}) == (
        "moved inbox/photo.jpg to trips/foto/2026.jpg"
    )
    assert not (tmp_path / "inbox/photo.jpg").exists()
    assert (tmp_path / "trips/foto/2026.jpg").read_bytes() == b"\xff\xd8\xff binary"
    assert box.asked == [("move", "inbox/photo.jpg -> trips/foto/2026.jpg", box.asked[0][2])]
    assert "inbox/photo.jpg" in box.asked[0][2] and "trips/foto/2026.jpg" in box.asked[0][2]


def test_a_denied_change_moves_nothing(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    box = make_box(tmp_path, answer=False)
    assert box.execute("move", {"source": "a.txt", "destination": "b.txt"}) == (
        "error: user denied the change: nothing was moved"
    )
    assert box.execute("copy", {"source": "a.txt", "destination": "b.txt"}).startswith("error: user denied")
    assert (tmp_path / "a.txt").exists() and not (tmp_path / "b.txt").exists()


def test_nothing_is_overwritten_and_links_do_not_move(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "folder").mkdir()
    (tmp_path / "link.txt").symlink_to(tmp_path / "a.txt")
    box = make_box(tmp_path)
    assert box.execute("move", {"source": "a.txt", "destination": "b.txt"}) == "error: already exists: b.txt"
    assert box.execute("move", {"source": "a.txt", "destination": "folder"}) == "error: already exists: folder"
    assert (
        box.execute("move", {"source": "link.txt", "destination": "c.txt"}) == "error: links are not followed: link.txt"
    )
    assert (tmp_path / "b.txt").read_text() == "b" and box.asked == []


def test_hidden_and_outside_paths_are_refused(tmp_path):
    (tmp_path / ".env").write_text("TOKEN=abc\n")
    (tmp_path / "a.txt").write_text("a")
    box = make_box(tmp_path)
    assert box.execute("move", {"source": ".env", "destination": "env.txt"}) == "error: no such file or directory: .env"
    assert box.execute("move", {"source": "a.txt", "destination": ".env.local"}).startswith("error: cannot write to")
    assert box.execute("copy", {"source": "a.txt", "destination": "../out.txt"}).startswith("error: path outside")
    assert box.execute("copy", {"source": "../x.txt", "destination": "y.txt"}).startswith("error: path outside")
    assert (tmp_path / "a.txt").exists() and box.asked == []


def test_a_name_cannot_open_a_file_to_the_model(tmp_path):
    (tmp_path / "table.csv").write_text("a,b\n1,2\n")
    (tmp_path / "note.md").write_text("text")
    (tmp_path / "open").mkdir()
    box = make_box(tmp_path, config='[paths]\nclear = ["open/**"]\n')

    # a table named as text would go from structure only to masked; a masked note put in a clear folder would be clear
    assert box.execute("move", {"source": "table.csv", "destination": "table.txt"}).startswith("error: the destination")
    assert box.execute("copy", {"source": "note.md", "destination": "open/note.md"}).startswith(
        "error: the destination"
    )
    assert box.asked == []

    # the same level, or a more closed one, is fine
    assert box.execute("move", {"source": "note.md", "destination": "note.csv"}).startswith("moved")
    assert box.execute("move", {"source": "table.csv", "destination": "archive/table.csv"}).startswith("moved")


def test_an_unknown_placeholder_is_refused(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    box = make_box(tmp_path)
    assert box.execute("move", {"source": "a.txt", "destination": "<PERSON_9>.txt"}).startswith(
        "error: unknown placeholder"
    )
    assert (tmp_path / "a.txt").exists()


def test_without_a_confirmation_the_tools_do_not_exist(tmp_path):
    box = ToolBox(tmp_path)
    assert "move" not in box._tools and "copy" not in box._tools
    assert box.execute("move", {"source": "a", "destination": "b"}) == "error: unknown tool 'move'"


PROTECTED = '[protected]\npaths = ["scripts/**", "Makefile"]\n'


def test_a_protected_file_cannot_be_moved_or_overwritten_by_a_move_or_a_copy(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/tool.py").write_text("print(1)\n")
    (tmp_path / "new.py").write_text("print(2)\n")
    box = make_box(tmp_path, config=PROTECTED)

    # it cannot leave its place, and nothing can be put in a protected folder, new names included
    assert "protected by the user" in box.execute("move", {"source": "scripts/tool.py", "destination": "old.py"})
    assert "protected by the user" in box.execute("move", {"source": "new.py", "destination": "scripts/new.py"})
    assert "protected by the user" in box.execute("copy", {"source": "new.py", "destination": "Makefile"})
    assert (tmp_path / "scripts/tool.py").read_text() == "print(1)\n" and not (tmp_path / "old.py").exists()
    assert not (tmp_path / "scripts/new.py").exists() and box.asked == []

    # reading it to copy it elsewhere changes nothing, so it is allowed
    assert box.execute("copy", {"source": "scripts/tool.py", "destination": "backup/tool.py"}) == (
        "copied scripts/tool.py to backup/tool.py"
    )


def test_a_folder_moves_and_copies_with_everything_in_it(tmp_path):
    (tmp_path / "inbox/trip").mkdir(parents=True)
    (tmp_path / "inbox/trip/a.txt").write_text("a")
    box = make_box(tmp_path)
    assert box.execute("copy", {"source": "inbox", "destination": "backup"}) == "copied inbox to backup"
    assert box.execute("move", {"source": "inbox", "destination": "archive/inbox"}) == "moved inbox to archive/inbox"
    assert (tmp_path / "backup/trip/a.txt").exists() and (tmp_path / "archive/inbox/trip/a.txt").exists()
    assert not (tmp_path / "inbox").exists()
    assert "1 files" in box.asked[0][2]


@pytest.mark.parametrize("inside", [".env", "link"])
def test_a_folder_with_a_hidden_file_or_a_link_stays(tmp_path, inside):
    (tmp_path / "folder").mkdir()
    if inside == "link":
        (tmp_path / "folder/link").symlink_to(tmp_path)
    else:
        (tmp_path / "folder" / inside).write_text("TOKEN=abc\n")
    box = make_box(tmp_path)
    result = box.execute("move", {"source": "folder", "destination": "other"})
    assert result.startswith("error: this folder cannot be moved") and inside not in result
    assert (tmp_path / "folder").exists() and box.asked == []


def test_a_folder_cannot_become_more_open_or_go_inside_itself(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private/a.txt").write_text("a")
    box = make_box(tmp_path, config='[paths]\nlevel2 = ["private/**"]\n')
    assert "more open" in box.execute("move", {"source": "private", "destination": "public"})
    assert "inside itself" in box.execute("move", {"source": "private", "destination": "private/deeper"})
    assert (tmp_path / "private/a.txt").exists() and box.asked == []


def test_several_files_move_with_one_question_or_not_at_all(tmp_path):
    for name in ("a.txt", "b.txt", "taken.txt"):
        (tmp_path / name).write_text(name)
    box = make_box(tmp_path)

    # one bad entry stops them all, before the user is asked
    moves = [{"source": "a.txt", "destination": "old/a.txt"}, {"source": "b.txt", "destination": "taken.txt"}]
    assert box.execute("move", {"moves": moves}).startswith("error: already exists")
    twice = [{"source": "a.txt", "destination": "x.txt"}, {"source": "b.txt", "destination": "x.txt"}]
    assert "twice" in box.execute("move", {"moves": twice})
    assert (tmp_path / "a.txt").exists() and box.asked == []

    # a good list asks once
    moves[1]["destination"] = "old/b.txt"
    assert box.execute("move", {"moves": moves}) == "moved a.txt to old/a.txt\nmoved b.txt to old/b.txt"
    assert [(action, label) for action, label, _ in box.asked] == [("move", "2 items")]


def test_the_trash_takes_files_and_folders_after_one_question(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    project = tmp_path / "project"
    (project / "old").mkdir(parents=True)
    (project / "old/a.txt").write_text("a")
    (project / "b.txt").write_text("b")
    (project / "secrets").mkdir()
    (project / "secrets/.env").write_text("TOKEN=abc\n")
    box = make_box(project)

    # a hidden file, also inside a folder, is never thrown away
    assert box.execute("trash", {"paths": ["b.txt", "secrets"]}).startswith("error:")
    assert box.execute("trash", {"paths": "b.txt"}).startswith("error:")
    assert (project / "b.txt").exists() and box.asked == []

    assert box.execute("trash", {"paths": ["old", "b.txt"]}) == "moved to the Trash: old, b.txt"
    assert (tmp_path / "home/.Trash/old/a.txt").exists() and not (project / "b.txt").exists()
    assert len(box.asked) == 1
