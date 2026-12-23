"""Tests for the ``write`` and ``edit`` tools and their confirmation."""

import pytest

from ombria.agent.tools import MAX_WRITE_CHARS, ToolBox
from ombria.policy.rules import load_rules, merge_layers
from tests.conftest import like, tool_call


class Asker:
    """
    A fake confirmation that records what the user would have seen.

    :ivar answer: what to answer
    :ivar calls: the ``(action, path, preview)`` of every question
    """

    def __init__(self, answer=True):
        """
        Create the fake confirmation.

        :param answer: what to answer
        :return: nothing
        """
        # remember the answer and start with no questions
        self.answer = answer
        self.calls = []

    def __call__(self, action, path, preview):
        """
        Record a question and answer it.

        :param action: the action
        :param path: the path
        :param preview: the preview
        :return: the prepared answer
        """
        # keep the question for the assertions
        self.calls.append((action, path, preview))
        return self.answer


def make_box(tmp_path, level=2, answer=True):
    """
    Create tools that can write, on a folder with a table.

    :param tmp_path: the temporary folder
    :param level: the chosen level
    :param answer: what the confirmation answers
    :return: the tool box and the confirmation
    """
    # a fictional table and a note
    (tmp_path / "people.csv").write_text("name,age\nAnna Bianchi,31\n")
    (tmp_path / "note.txt").write_text("hello\nworld\n")
    asker = Asker(answer)
    return ToolBox(tmp_path, merge_layers([like(level)]), asker), asker


def test_write_tools_need_a_confirmation(tmp_path):
    """Without a confirmation the model is not even offered the tools."""
    # a read-only box has no write schema and refuses the call
    box = ToolBox(tmp_path)
    assert [item["function"]["name"] for item in box.schemas] == ["ls", "read", "grep"]
    assert box.execute("write", {"path": "a.txt", "content": "x"}).startswith("error: unknown tool")


def test_write_creates_a_file_and_parent_folders(tmp_path):
    """A confirmed write creates the folders inside the root and shows a clear preview."""
    box, asker = make_box(tmp_path)
    result = box.execute("write", {"path": "new/deep/a.txt", "content": "line one\n"})

    # the file exists, and the user saw the content
    assert result == "wrote 9 characters to new/deep/a.txt"
    assert (tmp_path / "new/deep/a.txt").read_text() == "line one\n"
    assert asker.calls[0][:2] == ("create", "new/deep/a.txt") and "+line one" in asker.calls[0][2]


def test_write_overwrites_with_a_diff(tmp_path):
    """Overwriting shows what is removed and what is added."""
    box, asker = make_box(tmp_path)
    box.execute("write", {"path": "note.txt", "content": "hello\nthere\n"})
    assert (tmp_path / "note.txt").read_text() == "hello\nthere\n"
    assert asker.calls[0][0] == "overwrite" and "-world" in asker.calls[0][2] and "+there" in asker.calls[0][2]


def test_edit_replaces_one_occurrence(tmp_path):
    """An exact, unique piece of text is replaced."""
    box, asker = make_box(tmp_path)
    assert box.execute("edit", {"path": "note.txt", "old_text": "world", "new_text": "moon"}).startswith("replaced")
    assert (tmp_path / "note.txt").read_text() == "hello\nmoon\n"
    assert asker.calls[0][0] == "edit"


def test_edit_reports_missing_and_repeated_text(tmp_path):
    """No match and many matches are errors, and the count is reported."""
    box, asker = make_box(tmp_path)
    (tmp_path / "rep.txt").write_text("ab ab ab")
    assert box.execute("edit", {"path": "rep.txt", "old_text": "ab", "new_text": "x"}).endswith("3 occurrences")
    assert "not found" in box.execute("edit", {"path": "rep.txt", "old_text": "zz", "new_text": "x"})
    assert "empty" in box.execute("edit", {"path": "rep.txt", "old_text": "", "new_text": "x"})
    assert box.execute("edit", {"path": "none.txt", "old_text": "a", "new_text": "b"}).startswith("error: no such")
    assert (tmp_path / "rep.txt").read_text() == "ab ab ab" and not asker.calls


def test_denied_confirmation_writes_nothing(tmp_path):
    """The model learns that the user said no, and the disk is untouched."""
    box, _ = make_box(tmp_path, answer=False)
    assert "user denied" in box.execute("write", {"path": "a.txt", "content": "x"})
    assert "user denied" in box.execute("edit", {"path": "note.txt", "old_text": "hello", "new_text": "bye"})
    assert not (tmp_path / "a.txt").exists() and (tmp_path / "note.txt").read_text() == "hello\nworld\n"


@pytest.mark.parametrize("path", [".env", ".env.local", "server.pem", "my_credentials.json", ".ombria.toml"])
def test_level_one_paths_are_refused_without_revealing_them(tmp_path, path):
    """Secrets cannot be written, and the answer is the same whether the file exists or not."""
    box, asker = make_box(tmp_path)
    (tmp_path / ".env").write_text("TOKEN=fake-value\n")
    first = box.execute("write", {"path": path, "content": "x"})
    second = box.execute("write", {"path": "other/" + path, "content": "x"})
    assert first == f"error: cannot write to {path}" and second.startswith("error: cannot write")
    assert box.execute("edit", {"path": ".env", "old_text": "fake", "new_text": "y"}).startswith("error: cannot")
    assert (tmp_path / ".env").read_text() == "TOKEN=fake-value\n" and not asker.calls


def test_manual_level_one_paths_are_refused(tmp_path):
    """A path that the user marked as level 1 cannot be written either."""
    (tmp_path / "vault").mkdir()
    box = ToolBox(tmp_path, merge_layers([{"paths": {"level1": ["vault/"]}}]), Asker())
    assert box.execute("write", {"path": "vault/a.txt", "content": "x"}).startswith("error: cannot write")
    assert not (tmp_path / "vault" / "a.txt").exists()


def test_paths_outside_the_root_are_refused(tmp_path):
    """Parent paths and links that leave the root are refused."""
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    (root / "file_link.txt").symlink_to(outside / "target.txt")
    box = ToolBox(root, merge_layers([{}]), Asker())

    # none of them reaches the outside folder
    for path in ("../x.txt", "link/x.txt", "file_link.txt", str(outside / "x.txt")):
        assert "outside the working directory" in box.execute("write", {"path": path, "content": "x"})
    assert list(outside.iterdir()) == []


def test_tables_hidden_from_the_model_are_not_written(tmp_path):
    """At level 3 the model has no values, so it cannot write or edit a table: it must use a script."""
    box, asker = make_box(tmp_path, level=3)
    assert "script" in box.execute("write", {"path": "people.csv", "content": "a\n1\n"})
    assert "script" in box.execute("edit", {"path": "people.csv", "old_text": "31", "new_text": "32"})
    assert "script" in box.execute("write", {"path": "new.csv", "content": "a\n"})
    assert "Anna" in (tmp_path / "people.csv").read_text() and not asker.calls


def test_tables_can_be_written_below_level_three(tmp_path):
    """At level 2 a table is text for the model, so it can be edited."""
    box, _ = make_box(tmp_path, level=2)
    assert box.execute("edit", {"path": "people.csv", "old_text": "31", "new_text": "32"}).startswith("replaced")


def test_unresolved_placeholders_are_never_written(tmp_path):
    """A placeholder that was not restored is an error, not file content."""
    box, asker = make_box(tmp_path)
    assert "unknown placeholder" in box.execute("write", {"path": "a.txt", "content": "Hi <PERSON_9>"})
    assert "unknown placeholder" in box.execute("write", {"path": "<PERSON_9>.txt", "content": "x"})
    assert "unknown placeholder" in box.execute("edit", {"path": "note.txt", "old_text": "a", "new_text": "<IBAN_2>"})
    assert box.execute("write", {"path": "a.txt", "content": "List<T_1>"}).startswith("wrote")
    assert not asker.calls[1:] and not (tmp_path / "<PERSON_9>.txt").exists()


def test_size_limit(tmp_path):
    """Too much content is refused before asking."""
    box, asker = make_box(tmp_path)
    assert "too long" in box.execute("write", {"path": "big.txt", "content": "x" * (MAX_WRITE_CHARS + 1)})
    assert not asker.calls and not (tmp_path / "big.txt").exists()


def test_real_values_reach_the_disk_but_not_the_model(make_gateway, tmp_path):
    """A placeholder written by the model becomes the real value on disk; the result sent back has no real value."""
    # the user mentions a fictional person, so the placeholder exists; the model writes it into a file
    asker = Asker()
    gateway, client = make_gateway(
        [[tool_call("write", {"path": "letter.txt", "content": "Dear <PERSON_1>,\nbye\n"})], "done"],
        tools=ToolBox(tmp_path, merge_layers([{}]), asker),
    )
    gateway.send("Scrivi una lettera per Mario Rossi in letter.txt")

    # the disk and the local preview have the real name
    assert (tmp_path / "letter.txt").read_text() == "Dear Mario Rossi,\nbye\n"
    assert "Mario Rossi" in asker.calls[0][2]

    # nothing sent to the model has it
    assert "Mario Rossi" not in str(client.requests[1]["messages"])
    assert "<PERSON_1>" in str(client.requests[1]["messages"][2]["tool_calls"])
    assert client.requests[1]["messages"][-1]["content"].startswith("wrote")


def test_terminal_confirmation_defaults_to_no(monkeypatch, capsys):
    """Only an explicit yes applies the change, and the preview goes to the standard error."""
    from ombria.cli.main import confirm_on_terminal

    # yes, no, and no terminal at all
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert confirm_on_terminal("edit", "a.txt", "+new line")
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert not confirm_on_terminal("edit", "a.txt", "+new line")
    monkeypatch.setattr("builtins.input", lambda _: (_ for _ in ()).throw(EOFError()))
    assert not confirm_on_terminal("edit", "a.txt", "+new line")
    captured = capsys.readouterr()
    assert "+new line" in captured.err and captured.out == ""


def test_protected_files_cannot_be_written_edited_or_created(tmp_path):
    """A path the user protected is refused by ``write`` and ``edit``, even to create a file, and nothing is asked."""
    (tmp_path / ".ombria.toml").write_text('[protected]\npaths = ["scripts/**", "note.txt"]\n')
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/tool.py").write_text("print(1)\n")
    (tmp_path / "note.txt").write_text("hello\nworld\n")
    asker = Asker(True)
    box = ToolBox(tmp_path, load_rules(tmp_path), asker)

    # every way to change it is refused with the same message
    results = [
        box.execute("write", {"path": "scripts/tool.py", "content": "print(2)\n"}),
        box.execute("write", {"path": "scripts/new.py", "content": "print(3)\n"}),
        box.execute("edit", {"path": "note.txt", "old_text": "hello", "new_text": "bye"}),
        box.execute("write", {"path": "scripts/../note.txt", "content": "x"}),
    ]
    assert all("protected by the user" in result for result in results), results
    assert (tmp_path / "scripts/tool.py").read_text() == "print(1)\n" and not (tmp_path / "scripts/new.py").exists()
    assert (tmp_path / "note.txt").read_text() == "hello\nworld\n"
    assert asker.calls == []

    # a path that is not protected still works
    assert "error" not in box.execute("write", {"path": "free.txt", "content": "ok\n"})
