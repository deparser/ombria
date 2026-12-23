"""Tests for the ``move`` and ``copy`` tools."""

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


def test_a_copy_keeps_the_original(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF data")
    box = make_box(tmp_path)
    assert box.execute("copy", {"source": "a.pdf", "destination": "b.pdf"}) == "copied a.pdf to b.pdf"
    assert (tmp_path / "a.pdf").read_bytes() == (tmp_path / "b.pdf").read_bytes() == b"%PDF data"


def test_a_denied_change_moves_nothing(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    box = make_box(tmp_path, answer=False)
    assert box.execute("move", {"source": "a.txt", "destination": "b.txt"}) == (
        "error: user denied the change: nothing was moved"
    )
    assert box.execute("copy", {"source": "a.txt", "destination": "b.txt"}).startswith("error: user denied")
    assert (tmp_path / "a.txt").exists() and not (tmp_path / "b.txt").exists()


def test_nothing_is_overwritten_and_only_files_move(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    (tmp_path / "folder").mkdir()
    (tmp_path / "link.txt").symlink_to(tmp_path / "a.txt")
    box = make_box(tmp_path)
    assert box.execute("move", {"source": "a.txt", "destination": "b.txt"}) == "error: already exists: b.txt"
    assert box.execute("move", {"source": "a.txt", "destination": "folder"}) == "error: already exists: folder"
    assert box.execute("move", {"source": "folder", "destination": "other"}) == "error: not a file: folder"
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


def test_a_clear_file_may_go_to_a_closed_folder(tmp_path):
    (tmp_path / "open").mkdir()
    (tmp_path / "open/a.md").write_text("a")
    box = make_box(tmp_path, config='[paths]\nclear = ["open/**"]\n')
    assert box.execute("move", {"source": "open/a.md", "destination": "a.md"}) == "moved open/a.md to a.md"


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
