"""Tests for the API of the desktop app, with a temporary working folder and a fake model. No window is opened."""

import base64
import json
import stat
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ombria.agent import catalog
from ombria.agent.catalog import CatalogError
from ombria.app.api import MAX_BACKGROUND_BYTES, MAX_SAVED_RESULT_CHARS, NEVER_SENT_TEXT, AppApi
from ombria.app.preferences import DEFAULTS
from ombria.config.files import load_api_key
from ombria.policy.rules import load_rules
from tests.conftest import FakeClient, like, tool_call

# fictional values: none of them may reach the model at the levels that protect them
NAME = "Mario Rossi"
IBAN = "IT60X0542811101000000123456"
TABLE = "name,city,amount\nAnna Bianchi,Turin,12.50\nLuca Verdi,Rome,8.25\n"
WAIT_SECONDS = 20.0


@pytest.fixture
def workdir(tmp_path):
    """
    Create a small project with a credentials file, a note, a table, a folder and a script.

    :param tmp_path: temporary folder
    :return: the working folder
    """
    # one file per level of interest
    (tmp_path / ".env").write_text("API_TOKEN=abc123\n")
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "meeting.md").write_text(f"Attendee: {NAME}\nRefund to IBAN {IBAN}\n")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "clients.csv").write_text(TABLE)
    (tmp_path / "run.py").write_text("print('hello')\n")
    return tmp_path


def make_api(workdir, analyzer, answers=(), level=3, client_factory=None, confirm_timeout=5.0):
    """
    Create an API that talks to a fake client.

    :param workdir: the working folder
    :param analyzer: the shared analyzer
    :param answers: the replies of the fake client
    :param level: the removed protection threshold, turned into path rules by ``like``
    :param client_factory: replaces the factory of the fake client
    :param confirm_timeout: seconds to wait for the user
    :return: the API and the fake client
    """
    # the old protection threshold becomes path rules in the project file
    paths = like(level).get("paths", {})
    if paths:
        lines = [f"{key} = {json.dumps(globs)}" for key, globs in paths.items()]
        (workdir / ".ombria.toml").write_text("[paths]\n" + "\n".join(lines) + "\n")

    # keep the session mapping in memory only
    client = FakeClient(answers)
    api = AppApi(
        workdir,
        model="test/model",
        client_factory=client_factory or (lambda: client),
        analyzer=analyzer,
        base_dir=None,
        confirm_timeout=confirm_timeout,
        background=False,
        settings_path=workdir.parent / "settings.json",
        chats_dir=workdir.parent / "chats",
        findings_dir=workdir.parent / "findings",
        keys_dir=workdir.parent / "keys",
    )
    return api, client


def collect(api, until, timeout=WAIT_SECONDS):
    """
    Poll the API until an event satisfies a condition, collecting every event.

    :param api: the API
    :param until: function that tells whether an event ends the wait
    :param timeout: seconds to wait
    :return: all the events received, the last one satisfying ``until``
    """
    # poll quickly and stop at the first matching event
    events = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for event in api.poll()["events"]:
            events.append(event)
            if until(event):
                return events
        time.sleep(0.01)
    raise AssertionError(f"timeout, events so far: {events}")


def flatten(node):
    """
    List every node of a tree by path.

    :param node: a node returned by ``tree``
    :return: dictionary from path to node
    """
    # walk the children
    found = {node["path"]: node}
    for child in node.get("children", []):
        found.update(flatten(child))
    return found


def test_tree_has_levels_sources_and_locks(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    nodes = flatten(api.tree())
    assert nodes[".env"]["level"] == 1 and nodes[".env"]["locked"]
    assert nodes["notes/meeting.md"]["level"] == 3 and not nodes["notes/meeting.md"]["locked"]
    assert nodes["data/clients.csv"]["level"] == 2 and nodes["data/clients.csv"]["source"] == "format"
    assert nodes["data"]["is_dir"] and "data/clients.csv" in [child["path"] for child in nodes["data"]["children"]]


def test_the_user_sees_inside_hidden_folders_and_the_model_does_not(workdir, analyzer):
    # a folder hidden whole, with a folder in it
    (workdir / "diary" / "old").mkdir(parents=True)
    (workdir / "diary" / "old" / "monday.md").write_text("walnut\n")
    (workdir / ".ombria.toml").write_text('[paths]\nlevel1 = ["diary/**"]\n')
    api, _ = make_api(workdir, analyzer)

    # the tree and the search of the window enter it, with the level of each file
    nodes = flatten(api.tree())
    assert nodes["diary/old/monday.md"]["level"] == 1 and not nodes["diary/old/monday.md"]["locked"]
    assert [item["path"] for item in api.search("walnut")["files"]] == ["diary/old/monday.md"]

    # the tools of the model and the names it may see do not
    tools, _ = api._preview_tools()
    assert "diary" not in tools.execute("ls", {"path": "."})
    assert "walnut" not in tools.execute("grep", {"pattern": "wal.ut", "path": "."})
    assert not any("diary" in path for path in tools.visible_paths())
    assert api.model_view("diary/old/monday.md") == {"kind": "never", "text": NEVER_SENT_TEXT}


def test_a_cut_tree_keeps_the_entries_nearest_to_the_root(workdir, analyzer, monkeypatch):
    # a deep folder that comes first by name does not push out the others
    (workdir / "a" / "b" / "c").mkdir(parents=True)
    monkeypatch.setattr("ombria.app.api.MAX_TREE_ENTRIES", 5)
    api, _ = make_api(workdir, analyzer)
    tree = api.tree()
    assert {child["name"] for child in tree["children"]} == {".env", "a", "data", "notes", "run.py"}
    assert tree["more"] == 4


def test_save_does_not_replace_a_version_the_user_has_not_seen(workdir, analyzer):
    # someone else writes the file after it was opened
    api, _ = make_api(workdir, analyzer)
    file = workdir / "notes" / "meeting.md"
    opened = api.open_file("notes/meeting.md")
    file.write_text("written by the agent\n")
    assert api.save_file("notes/meeting.md", "mine\n", opened["version"]) == {"conflict": True}
    assert file.read_text() == "written by the agent\n"

    # the user decides to overwrite, and goes on saving from the new version
    saved = api.save_file("notes/meeting.md", "mine\n")
    assert saved["ok"] and api.save_file("notes/meeting.md", "mine again\n", saved["version"])["ok"]
    assert file.read_text() == "mine again\n"


def test_every_file_opens_even_when_it_is_not_text(workdir, analyzer):
    # a picture, a PDF, an unknown binary, a text of another encoding, a big text and a table too big for the editor
    big = "x,y\n" * 600_000
    contents = {
        "photo.JPG": b"\xff\xd8\xff\0", "scan.pdf": b"%PDF-1.4", "blob.bin": b"\0\1", "old.txt": "perch\xe9".encode("latin-1"),
        "big.md": big.encode(), "big.csv": big.encode(), "book.xlsx": b"PK\0",
    }  # fmt: skip
    for name, content in contents.items():
        (workdir / name).write_bytes(content)
    api, _ = make_api(workdir, analyzer)
    opened = {name: api.open_file(name) for name in contents}
    assert {name: item["viewer"] for name, item in opened.items()} == {
        "photo.JPG": "image", "scan.pdf": "pdf", "blob.bin": "other", "old.txt": "other",
        "big.md": "other", "big.csv": "other", "book.xlsx": "",
    }  # fmt: skip
    assert all(item["read_only"] and item["message"] and not item["text"] for item in opened.values())
    assert api.open_file("run.py")["viewer"] == ""


def test_open_outside_never_runs_what_the_model_may_have_written(workdir, analyzer, monkeypatch):
    # record the command instead of starting an app
    api, _ = make_api(workdir, analyzer)
    commands = []

    def fake_run(command, **_):
        commands.append(command[1:-1])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("ombria.app.api.subprocess.run", fake_run)
    (workdir / "run.command").write_text("#!/bin/sh\necho hi\n")
    (workdir / "tool").write_bytes(b"\xcf\xfa\0\0")
    (workdir / "scan.pdf").write_bytes(b"%PDF-1.4\0")
    (workdir / "Fake.app").mkdir()

    # a script goes to the text editor, a program and a folder only to the Finder, a document to its app
    for path in ("run.command", "tool", "Fake.app", "scan.pdf"):
        assert api.open_outside(path)["ok"]
    assert commands == [["-t"], ["-R"], ["-R"], []]
    assert "error" in api.open_outside("../outside.txt")


def test_levels_have_one_name_and_meaning_each(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    levels = api.levels()
    assert [item["level"] for item in levels] == [1, 2, 3, 4]
    assert [item["name"] for item in levels] == ["Hidden", "Structure only", "Masked", "Clear"]
    assert all(item["meaning"] for item in levels)


def test_level_one_files_are_edited_by_hand_and_stay_hidden_from_the_model(workdir, analyzer):
    api, client = make_api(workdir, analyzer)

    # a file hidden by the user and a credentials file are both open to the user
    api.set_level("notes/meeting.md", 1)
    for path in ("notes/meeting.md", ".env"):
        opened = api.open_file(path)
        assert opened["level"] == 1 and not opened["read_only"] and opened["text"]
        assert api.save_file(path, "changed=by hand\n").get("ok")
        assert (workdir / path).read_text() == "changed=by hand\n"

        # the level is the same after the change, and nothing was sent
        assert api.open_file(path)["level"] == 1
        assert api.model_view(path) == {"kind": "never", "text": NEVER_SENT_TEXT}
    assert client.requests == []


def test_rules_edited_by_hand_are_checked_and_used_at_once(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    good = '[paths]\nlevel1 = ["notes/**"]\n'
    (workdir / ".ombria.toml").write_text("[paths]\n")
    assert api.save_file(".ombria.toml", good).get("ok")
    assert api.open_file("notes/meeting.md")["level"] == 1

    # rules that cannot be read are refused: the file and the levels stay as they were
    for broken in ("[paths\n", "[paths]\nlevel1 = 5\n"):
        assert "error" in api.save_file(".ombria.toml", broken)
        assert (workdir / ".ombria.toml").read_text() == good
        assert api.open_file("notes/meeting.md")["level"] == 1


def test_table_view_shows_the_real_rows_with_the_types_of_the_columns(workdir, analyzer):
    api, client = make_api(workdir, analyzer)
    sheet = api.table_view("data/clients.csv")["sheets"][0]
    assert sheet["name"] == ""
    assert sheet["columns"] == [
        {"name": "name", "type": "string"},
        {"name": "city", "type": "string"},
        {"name": "amount", "type": "number"},
    ]
    assert sheet["rows"] == [["Anna Bianchi", "Turin", "12.50"], ["Luca Verdi", "Rome", "8.25"]]
    assert sheet["row_count"] == sheet["shown"] == 2

    # the view is for the window only: nothing was sent to the model
    assert client.requests == []


def test_table_view_reads_every_sheet_of_a_workbook_and_cuts_long_tables(workdir, analyzer, monkeypatch):
    import openpyxl

    # a workbook with a short sheet and a long one
    book = openpyxl.Workbook()
    book.active.title = "Short"
    book.active.append(["Item", "Cost"])
    book.active.append(["Lamp", 12.5])
    long_sheet = book.create_sheet("Long")
    long_sheet.append(["Day"])
    for day in range(1, 8):
        long_sheet.append([day])
    book.save(workdir / "data" / "budget.xlsx")

    # only the first rows are shown, and the window learns how many there are
    monkeypatch.setattr("ombria.app.api.MAX_TABLE_VIEW_ROWS", 5)
    api, _ = make_api(workdir, analyzer)
    sheets = {sheet["name"]: sheet for sheet in api.table_view("data/budget.xlsx")["sheets"]}
    assert list(sheets) == ["Short", "Long"]
    assert [column["name"] for column in sheets["Short"]["columns"]] == ["Item", "Cost"]
    assert sheets["Short"]["rows"][0][0] == "Lamp"
    assert sheets["Long"]["shown"] == 5 and sheets["Long"]["row_count"] == 7


def test_table_view_refuses_what_is_not_a_table(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    assert "error" in api.table_view("notes/meeting.md")
    assert "error" in api.table_view("../outside.csv")
    (workdir / "data" / "broken.xlsx").write_bytes(b"not a workbook")
    assert "error" in api.table_view("data/broken.xlsx")


def test_edit_table_changes_the_text_and_save_file_writes_it(workdir, analyzer):
    api, client = make_api(workdir, analyzer)
    file = workdir / "data" / "clients.csv"
    before = file.read_text()

    # the change gives a new text with its table, and the file waits for the save
    changed = api.edit_table("data/clients.csv", before, {"action": "delete_rows", "at": 1, "count": 1})
    assert [row[0] for row in changed["view"]["sheets"][0]["rows"]] == ["Luca Verdi"]
    assert changed["view"]["read_only"] == "" and file.read_text() == before

    # the unsaved text can be shown again, then saved like the text of the editor
    assert api.table_view("data/clients.csv", changed["state"]) == changed["view"]
    assert api.save_file("data/clients.csv", changed["state"]).get("ok")
    assert file.read_text() == changed["state"] and "Bianchi" not in changed["state"]
    assert client.requests == []


def test_edit_table_changes_a_workbook_only_when_it_is_saved(workdir, analyzer):
    import openpyxl

    # a small workbook
    book = openpyxl.Workbook()
    book.active.title = "Costs"
    book.active.append(["Item", "Cost"])
    book.active.append(["Lamp", 12.5])
    file = workdir / "data" / "budget.xlsx"
    book.save(file)

    # the change waits for the save, which starts again from an empty state
    api, _ = make_api(workdir, analyzer)
    edit = {"sheet": "Costs", "action": "set", "row": 1, "column": 1, "values": [["20"]]}
    state = api.edit_table("data/budget.xlsx", "", edit)["state"]
    assert openpyxl.load_workbook(file)["Costs"]["B2"].value == 12.5
    assert api.save_file("data/budget.xlsx", state).get("ok")
    assert openpyxl.load_workbook(file)["Costs"]["B2"].value == 20
    assert "error" in api.save_file("data/budget.xlsx", state)


def test_edit_table_refuses_wrong_changes_but_not_a_hidden_table(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    file = workdir / "data" / "clients.csv"
    assert "error" in api.edit_table("data/clients.csv", file.read_text(), {"action": "unknown"})
    assert "error" in api.edit_table("notes/meeting.md", "", {"action": "delete_rows", "at": 0, "count": 1})

    # a hidden table is changed by hand like any other: the level limits the model only
    api.set_level("data/clients.csv", 1)
    assert api.table_view("data/clients.csv")["read_only"] == ""
    changed = api.edit_table("data/clients.csv", file.read_text(), {"action": "delete_rows", "at": 1, "count": 1})
    assert api.save_file("data/clients.csv", changed["state"]).get("ok")
    assert "Anna Bianchi" not in file.read_text() and "Luca Verdi" in file.read_text()


def test_set_level_changes_the_tree_and_can_be_undone(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    assert "rule" in api.set_level("notes/meeting.md", 4)
    node = flatten(api.tree())["notes/meeting.md"]
    assert node["level"] == 4 and node["source"] == "manual"
    api.set_level("notes/meeting.md", "auto")
    assert flatten(api.tree())["notes/meeting.md"]["level"] == 3

    # several entries at once, and none of them changes when one is refused
    api.set_level(["notes/meeting.md", "data"], 4)
    nodes = flatten(api.tree())
    assert nodes["notes/meeting.md"]["level"] == nodes["data/clients.csv"]["level"] == 4
    assert "error" in api.set_level(["notes/meeting.md", ".env"], 2)
    assert flatten(api.tree())["notes/meeting.md"]["level"] == 4


def test_file_operations_create_rename_and_trash(workdir, analyzer, tmp_path, monkeypatch):
    # the Trash is a fake home folder, so the test never touches the real one
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    api, _ = make_api(workdir, analyzer)

    # create a file and a folder; an existing name and a path outside the folder are refused
    assert api.create_entry("notes/new.md")["path"] == "notes/new.md"
    assert api.create_entry("notes/sub", True)["path"] == "notes/sub"
    assert "error" in api.create_entry("notes/new.md")
    assert "error" in api.create_entry("../outside.md")

    # a level chosen by hand follows the renamed file
    api.set_level("notes/meeting.md", 4)
    assert api.rename_entry("notes/meeting.md", "talk.md")["path"] == "notes/talk.md"
    nodes = flatten(api.tree())
    assert nodes["notes/talk.md"]["level"] == 4 and nodes["notes/talk.md"]["source"] == "manual"
    assert "notes/meeting.md" not in nodes
    assert "error" in api.rename_entry("notes/talk.md", "a/b.md")

    # a folder hidden by hand stays hidden with a new name, and so does what is inside it
    api.set_level("notes/sub", 1)
    (workdir / "notes" / "sub" / "plan.md").write_text("fictional plan\n")
    assert api.rename_entry("notes/sub", "private")["path"] == "notes/private"
    nodes = flatten(api.tree())
    assert nodes["notes/private"]["rule_level"] == 1
    assert api._rules.classify_path("notes/private/plan.md").level == 1

    # deleting moves the file to the Trash
    assert api.delete_entry("notes/talk.md") == {"ok": True}
    assert not (workdir / "notes" / "talk.md").exists()
    assert (tmp_path / "home" / ".Trash" / "talk.md").exists()
    assert "error" in api.delete_entry(".")


def test_moving_keeps_levels_and_asks_before_anything_becomes_more_open(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    (workdir / "archive").mkdir()

    # a level chosen for a folder follows it
    api.set_level("notes", 2)
    assert api.move_entry("notes", "archive") == {"path": "archive/notes"}
    assert api._rules.classify_path("archive/notes/meeting.md").level == 2

    # a file taken out of that folder would lose the level: nothing moves until the user accepts
    assert api.move_entry("archive/notes/meeting.md", "") == {"opens": 1}
    assert (workdir / "archive/notes/meeting.md").exists()
    assert api.move_entry("archive/notes/meeting.md", "", True) == {"path": "meeting.md"}

    # a folder cannot go into itself, and nothing is replaced or taken outside
    assert "error" in api.move_entry("archive", "archive/notes")
    (workdir / "archive/run.py").write_text("")
    assert "error" in api.move_entry("run.py", "archive")
    assert "error" in api.move_entry("run.py", "..")


def test_credentials_file_cannot_change_level(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    assert "error" in api.set_level(".env", 4)
    assert flatten(api.tree())[".env"]["level"] == 1


def joined(view, original=False):
    """
    Join the segments of a model view back into a text.

    :param view: the result of ``model_view`` with ``segments``
    :param original: True to join the original values, False to join the text the model receives
    :return: the text
    """
    # a masked segment shows its placeholder and keeps the original apart, a plain one has only text
    return "".join(item.get("original", item["text"]) if original else item["text"] for item in view["segments"])


def test_model_view_per_level(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, level=2)

    # level 1: never sent
    assert api.model_view(".env") == {"kind": "never", "text": NEVER_SENT_TEXT}

    # masked file (3): the original text with the changed values marked
    view = api.model_view("notes/meeting.md")
    original = (workdir / "notes" / "meeting.md").read_text()
    masked = [item for item in view["segments"] if "placeholder" in item]
    assert view["kind"] == "segments" and joined(view, original=True) == original
    assert {(item["original"], item["placeholder"], item["level"]) for item in masked} >= {
        (NAME, "<PERSON_1>", 3),
        (IBAN, "<IBAN_1>", 3),
    }
    assert NAME not in joined(view) and IBAN not in joined(view)

    # a table set to masked: masked text, not the structure card
    assert api.model_view("data/clients.csv")["kind"] == "segments"

    # level 4: only secrets are marked, so the name stays plain
    api.set_level("notes/meeting.md", 4)
    view = api.model_view("notes/meeting.md")
    assert view["kind"] == "segments" and NAME in joined(view)
    assert all(item["level"] == 1 for item in view["segments"] if "placeholder" in item)


def test_model_view_segments_match_what_is_sent(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, level=2)
    view = api.model_view("notes/meeting.md")
    text = (workdir / "notes" / "meeting.md").read_text()
    assert joined(view).startswith("Attendee: <PERSON_1>\n") and "<IBAN_1>" in joined(view)
    assert len(joined(view)) < len(text) + 20
    assert "error" in api.model_view("../outside.txt")


def test_model_view_uses_the_unsaved_text_but_the_level_of_the_path(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, level=2)
    view = api.model_view("notes/meeting.md", f"Typed now: {NAME}")
    assert joined(view) == "Typed now: <PERSON_1>" and joined(view, original=True) == f"Typed now: {NAME}"
    assert (workdir / "notes" / "meeting.md").read_text().startswith("Attendee")

    # a credentials file stays hidden whatever is typed, and a structure-only table keeps its card
    assert api.model_view(".env", "x")["kind"] == "never"
    api.set_level("data/clients.csv", 2)
    card = joined(api.model_view("data/clients.csv", "Anna Bianchi,Turin"))
    assert "structure only" in card and "Anna" not in card


def test_send_flow_with_confirmation(workdir, analyzer):
    answers = [
        [tool_call("read", {"path": "notes/meeting.md"}, "c1")],
        [tool_call("write", {"path": "summary.md", "content": f"Dear {NAME}"}, "c2")],
        "Done for <PERSON_1>.",
    ]
    api, client = make_api(workdir, analyzer, answers)
    assert api.send(f"Summarize the meeting with {NAME}") == {"ok": True}

    # the write waits for the user, who sees the real value
    events = collect(api, lambda event: event["type"] == "confirm")
    confirm = events[-1]
    assert confirm["action"] == "create" and NAME in confirm["preview"]
    assert api.poll()["busy"]
    assert api.answer_confirm(confirm["id"], True) == {"ok": True}

    # the answer comes back with the real name, and the file has the real value
    events += collect(api, lambda event: event["type"] == "done")
    assistant = [event["text"] for event in events if event["type"] == "assistant"]
    assert assistant == [f"Done for {NAME}."]
    assert (workdir / "summary.md").read_text() == f"Dear {NAME}"

    # the tool calls are listed with masked text and a status
    runs = api.model_runs()
    assert [run["kind"] for run in runs] == ["read", "write"]
    assert all(run["status"] == "done" for run in runs) and runs[0]["note"] == "masked text"
    assert NAME not in str(runs)

    # nothing in the request has a real value, and the counts have no values
    sent = api.sent()
    assert NAME not in sent["text"] and IBAN not in sent["text"] and "<PERSON_1>" in sent["text"]
    assert NAME not in str(sent["levels"]) and any("PERSON" in part for lv in sent["levels"] for part in lv["parts"])
    assert all(
        NAME not in str(request["messages"]) and IBAN not in str(request["messages"]) for request in client.requests
    )


def test_stop_ends_a_turn_that_waits_for_the_user(workdir, analyzer):
    # the model asks to write; the user presses Stop instead of answering
    answers = [[tool_call("write", {"path": "out.md", "content": "text"})], "Never reached."]
    api, client = make_api(workdir, analyzer, answers)
    api.send("write a file")
    collect(api, lambda event: event["type"] == "confirm")
    assert api.stop() == {"ok": True}
    events = collect(api, lambda event: event["type"] == "done")
    assert any(event["type"] == "stopped" for event in events)
    assert not any(event["type"] in ("assistant", "error") for event in events)
    assert not (workdir / "out.md").exists() and len(client.requests) == 1

    # the next message works, and the stopped turn left nothing in the history
    api.send("hello")
    assert any(event["type"] == "assistant" for event in collect(api, lambda event: event["type"] == "done"))


def test_stop_does_not_wait_for_the_answer_of_the_model(workdir, analyzer):
    # the model is slow to answer; the user presses Stop meanwhile
    asked, release = threading.Event(), threading.Event()
    api, client = make_api(workdir, analyzer, ["Too late.", "Hi."])
    create = client.chat.completions.create

    def slow_create(**request):
        asked.set()
        release.wait(5)
        return create(**request)

    client.chat.completions.create = slow_create
    api.send("hello")
    assert asked.wait(5)
    assert api.stop() == {"ok": True}

    # the turn ends while the request is still out, and its answer is never shown
    events = collect(api, lambda event: event["type"] == "done", timeout=2)
    assert any(event["type"] == "stopped" for event in events)
    assert not any(event["type"] in ("assistant", "error") for event in events)
    release.set()


def test_stop_while_the_session_gets_ready_sends_nothing(workdir, analyzer):
    # the first message waits for the session (the models load); the user presses Stop meanwhile
    ready = threading.Event()
    client = FakeClient(["Never sent."])

    def slow_factory():
        # stands in for the slow start of the first message
        ready.wait(5)
        return client

    api, _ = make_api(workdir, analyzer, client_factory=slow_factory)
    api.send("hello")
    assert api.stop() == {"ok": True}
    ready.set()

    # the turn ends as stopped, and nothing reached the model
    events = collect(api, lambda event: event["type"] == "done")
    assert any(event["type"] == "stopped" for event in events)
    assert client.requests == []


def test_unanswered_confirmation_times_out_as_denied(workdir, analyzer):
    answers = [[tool_call("write", {"path": "out.md", "content": "text"})], "Understood."]
    api, _ = make_api(workdir, analyzer, answers, confirm_timeout=0.1)
    api.send("write a file")
    collect(api, lambda event: event["type"] == "done")
    assert not (workdir / "out.md").exists()


def test_local_output_goes_only_to_the_window(workdir, analyzer, monkeypatch):
    # the sandbox is replaced, so no code really runs
    from ombria.execution.sandbox import SandboxResult

    monkeypatch.setattr("ombria.agent.tools.run_shell", lambda *args, **kwargs: SandboxResult(0, "secret output", ""))
    answers = [[tool_call("bash", {"command": "echo hi", "data": True})], "Finished."]
    api, client = make_api(workdir, analyzer, answers, level=3)
    api.send("run it")
    confirm = collect(api, lambda event: event["type"] == "confirm")[-1]
    api.answer_confirm(confirm["id"], True)
    events = collect(api, lambda event: event["type"] == "done")
    local = [event for event in events if event["type"] == "local"]
    assert local and "secret output" in local[0]["text"]
    assert "secret output" not in str(client.requests[1]["messages"])


def test_missing_api_key_is_reported_without_a_traceback(workdir, analyzer):
    def no_key():
        raise FileNotFoundError("No API key found: set OPENROUTER_API_KEY")

    api, _ = make_api(workdir, analyzer, client_factory=no_key)
    api.send("hello")
    events = collect(api, lambda event: event["type"] == "done")
    assert any(event["type"] == "error" and "No API key found" in event["text"] for event in events)
    assert not api.poll()["busy"]


def test_empty_message_and_busy_turn_are_refused(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, [[tool_call("write", {"path": "a.md", "content": "x"})], "ok"])
    assert "error" in api.send("   ")
    api.send("go")
    confirm = collect(api, lambda event: event["type"] == "confirm")[-1]
    assert "error" in api.send("another")
    api.answer_confirm(confirm["id"], False)
    collect(api, lambda event: event["type"] == "done")
    assert "error" in api.answer_confirm("999", True)


def read_terminal_until(api, text, seconds=5.0):
    """Collect the terminal output until it contains ``text``."""
    output = ""
    deadline = time.monotonic() + seconds
    while text not in output and time.monotonic() < deadline:
        output += api.term_read()["data"]
        time.sleep(0.02)
    return output


def test_terminal_is_a_real_shell_in_the_workdir(workdir, analyzer, monkeypatch):
    # a plain shell, and a fictional key that must not reach it
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-fictional-0000")
    monkeypatch.setenv("MISTRAL_API_KEY", "fictional-mistral-0000")
    api, _ = make_api(workdir, analyzer)
    assert "error" in api.term_write("ls\n")
    assert api.term_open(100, 30)["alive"]
    try:
        api.term_write(
            'pwd; test -t 0 && echo IS-A-TTY; stty size; echo "key=[$OPENROUTER_API_KEY$MISTRAL_API_KEY]"; echo END$((1+1))\n'
        )
        output = read_terminal_until(api, "END2")
        assert str(workdir.resolve()) in output and "IS-A-TTY" in output and "30 100" in output
        assert "key=[]" in output and "fictional" not in output

        # a resize reaches the shell, and exit ends it
        api.term_resize(120, 40)
        api.term_write("stty size\n")
        assert "40 120" in read_terminal_until(api, "40 120")
        api.term_write("exit\n")
        deadline = time.monotonic() + 5
        while api.term_read()["alive"] and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not api.term_read()["alive"]
    finally:
        api._shutdown()


def test_paths_outside_the_workdir_are_refused(workdir, analyzer):
    outside = workdir.parent / "outside.txt"
    outside.write_text("outside")
    api, _ = make_api(workdir, analyzer)
    (workdir / "link.txt").symlink_to(outside)
    for path in ("../outside.txt", str(outside), "link.txt"):
        assert "error" in api.open_file(path)
        assert "error" in api.save_file(path, "x")
        assert "error" in api.model_view(path)
        assert "error" in api.set_level(path, 1)
    assert outside.read_text() == "outside"
    assert "error" in api.open_file("notes")


def test_main_reports_a_missing_window_library(workdir, monkeypatch, capsys):
    # a module set to None makes the import fail, as if pywebview were not installed
    from ombria.app.main import main

    monkeypatch.setitem(__import__("sys").modules, "webview", None)

    # the log goes to the temporary folder, never to the real one in the home folder
    monkeypatch.setattr("ombria.app.main.setup_logging", lambda: workdir.parent / "app.log")
    assert main(["--workdir", str(workdir)]) == 1
    assert "pywebview is not installed" in capsys.readouterr().err


def test_the_whole_project_is_analyzed_in_the_background_most_useful_files_first(workdir, analyzer):
    (workdir / "README.md").write_text("Project notes by Anna Bianchi.\n")
    (workdir / "big.txt").write_text("x" * (MAX_BACKGROUND_BYTES + 1))
    api, _ = make_api(workdir, analyzer)
    idle = {
        "finished": 0,
        "total": 0,
        "files_finished": 0,
        "files_total": 0,
        "paused": False,
        "warning": "",
        "loading": False,
    }
    assert api.init()["project"] == workdir.name and api.analysis_status() == idle

    # every file the model may read is queued, but not credentials, structure-only tables or files that are too big
    api._schedule_all()
    queued = api._worker.progress()[1]
    assert queued >= 3
    order = []
    api._worker._analyze = order.append
    api._worker.run_pending()
    assert order[0] == "README.md" and {"run.py", "notes/meeting.md"} <= set(order)
    assert not {"data/clients.csv", ".env", "big.txt"} & set(order)
    assert api.analysis_status() == idle

    # a file that was opened is analyzed first, whatever the order of the rest
    api.open_file("run.py")
    assert api._worker.progress() == (0, 1)


def test_findings_are_kept_in_the_user_folder_by_default_and_never_in_the_project(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    api._schedule_all()
    api._worker.run_pending()

    # the sqlite file and its key are under the folder given for the findings (``~/.ombria/findings`` in real use)
    kept = list((workdir.parent / "findings").rglob("*"))
    assert any(item.is_file() for item in kept)
    assert not any("findings" in item.name for item in workdir.iterdir())
    assert not list(workdir.rglob("*.sqlite*")) and not list(workdir.rglob("*.db"))


def test_what_the_background_analyzed_paragraph_by_paragraph_is_found_whole_by_the_chat(workdir, analyzer):
    # a file with blank lines, a long block cut at line ends and a very long line: every way the text is split
    long_block = "".join(f"Line {number}: {NAME} wrote to Anna Bianchi about Turin.\n" for number in range(60))
    very_long_line = "Contact " + " and ".join(["Luca Verdi"] * 200) + "\n"
    (workdir / "notes" / "mixed.md").write_text(
        f"Title\n\n{long_block}\n\n   \n{very_long_line}\nLast paragraph, IBAN {IBAN}.\n"
    )
    api, _ = make_api(workdir, analyzer)

    # the worker analyzes the files; reading one whole, as the chat does, then costs the models nothing
    api._schedule_all()
    api._worker.run_pending()
    for path in ("notes/mixed.md", "notes/meeting.md"):
        misses, hits = api._cache.misses, api._cache.hits
        content, only = api._read_for_model(api._preview_tools()[0], path, None)
        api._preview_tools()[1].analyze(content, only)
        assert api._cache.misses == misses and api._cache.hits > hits


def test_saving_a_file_analyzes_only_the_changed_paragraph(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, level=2)
    api._schedule_all()
    api._worker.run_pending()
    misses = api._cache.misses

    # a new modification time puts the file back in the queue, and one new paragraph is one analysis
    api.save_file("notes/meeting.md", f"Attendee: {NAME}\nRefund to IBAN {IBAN}\n\nNew paragraph about Turin.\n")
    api._schedule_all()
    assert api._worker.progress()[1] == 1
    api._worker.run_pending()
    assert api._cache.misses - misses <= 3
    assert "Turin" in joined(api.model_view("notes/meeting.md"), original=True)


def test_changing_a_level_queues_the_opened_files_again(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, level=2)
    api.open_file("notes/meeting.md")
    api._worker.run_pending()
    api.set_level("notes/meeting.md", 4)

    # the version of the rules is part of the stamp, so every file is analyzed again, now with the new entities
    api._schedule_all()
    assert api._worker.progress()[1] >= 1 and not api._worker.is_current("notes/meeting.md")
    api._worker.run_pending()
    assert api._worker.is_current("notes/meeting.md")

    # a level 1 file is no longer analyzable
    api.set_level("notes/meeting.md", 1)
    assert "notes/meeting.md" not in api._analyzable()


def test_shutdown_clears_the_cache(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, level=2)
    api.model_view("notes/meeting.md")
    assert len(api._cache) > 0
    api._shutdown()
    assert len(api._cache) == 0


def test_app_settings_are_saved_and_used_by_the_conversation(workdir, analyzer):
    """The window saves the settings in its file, and the next request uses the new model and options."""
    # change the settings, then send a message
    api, client = make_api(workdir, analyzer, ["ok"])
    assert api.settings()["privacy"] == {"kind": "zdr", "zdr": True, "data_collection": "deny"}
    saved = api.save_settings({"model": "openai/gpt-oss-20b", "temperature": 0.1, "max_tokens": 2000, "sort": "price"})
    assert saved["settings"]["model"] == "openai/gpt-oss-20b"
    assert json.loads((workdir.parent / "settings.json").read_text())["temperature"] == 0.1
    api.send("hello")
    collect(api, lambda event: event["type"] == "done")

    # the request carries the model, the options and the privacy preferences
    request = client.requests[0]
    assert request["model"] == "openai/gpt-oss-20b" and request["temperature"] == 0.1 and request["max_tokens"] == 2000
    assert request["extra_body"]["provider"]["zdr"] is True
    assert "error" in api.save_settings({"model": "bad"})


def test_the_message_box_changes_only_the_model_and_the_effort(workdir, analyzer):
    """Choosing a model or an effort in the chat keeps every other setting, and the next request uses both."""
    # settings with other choices, and what the window learns at the start
    api, client = make_api(workdir, analyzer, ["ok", "ok"])
    before = api.save_settings({"model": "a/b", "temperature": 0.1, "sort": "latency"})["settings"]
    started = api.init()
    assert started["model"] == "a/b" and started["effort"] is None and "high" in started["efforts"]

    # only the model and the effort change, also in a conversation already started
    api.send("hello")
    collect(api, lambda event: event["type"] == "done")
    after = api.choose_model("c/d", "high")["settings"]
    assert after == {**before, "model": "c/d", "effort": "high", "models": {**before["models"], "openrouter": "c/d"}}
    assert json.loads((workdir.parent / "settings.json").read_text()) == after
    api.send("hello again")
    collect(api, lambda event: event["type"] == "done")
    request = client.requests[-1]
    assert request["model"] == "c/d" and request["extra_body"]["reasoning"] == {"effort": "high"}

    # the checks of the settings hold here too, and a refused choice changes nothing
    assert "error" in api.choose_model("c/d", "huge") and "error" in api.choose_model("bad")
    assert api.settings()["settings"] == after


def test_app_reports_a_catalog_that_cannot_be_read(workdir, analyzer, monkeypatch):
    """A network failure becomes an error the window can show, not an exception."""

    # the catalog fails without touching the network
    def broken(refresh=False):
        raise CatalogError("the OpenRouter catalog could not be read")

    monkeypatch.setattr("ombria.app.api.usable_models", broken)
    api, _ = make_api(workdir, analyzer)
    assert "catalog" in api.models()["error"]


def test_an_answer_says_where_the_real_values_were_put_back(workdir, analyzer):
    # the model writes one placeholder, and a name of its own that nobody masked
    api, _ = make_api(workdir, analyzer, ["Dear <PERSON_1>, from Ombria."])
    api.send(f"Write to {NAME}")
    events = collect(api, lambda event: event["type"] == "done")
    answer = next(event for event in events if event["type"] == "assistant")
    assert [answer["text"][start:end] for start, end in answer["restored"]] == [NAME]

    # the saved chat keeps the positions, so the answer looks the same when it is opened again
    chat = api.chats()["current"]
    api.new_chat()
    saved = api.open_chat(chat)["events"][-1]
    assert [saved["text"][start:end] for start, end in saved["restored"]] == [NAME]


def test_chats_are_saved_resumed_archived_and_deleted(workdir, analyzer):
    api, client = make_api(workdir, analyzer, ["First answer.", "Second answer.", "Back again."])
    assert api.chats() == {"chats": [], "current": None}

    # a first chat is saved after its turn, titled by its first message
    api.send("What is in the folder?")
    collect(api, lambda event: event["type"] == "done")
    first = api.chats()["current"]
    assert [c["title"] for c in api.chats()["chats"]] == ["What is in the folder?"]

    # a new chat starts empty and the old one stays
    assert api.new_chat() == {} and api.chats()["current"] is None
    api.send("Another topic")
    collect(api, lambda event: event["type"] == "done")
    assert len(api.chats()["chats"]) == 2

    # resuming the first one redraws it and continues with its history
    opened = api.open_chat(first)
    assert [e["type"] for e in opened["events"]] == ["user", "assistant"]
    # the flow view starts with a note: the masked form of the old messages went away with their session
    assert [step["step"] for step in api.flow()["steps"]] == ["resumed"] and api.flow()["steps"][0]["messages"] == 2
    api.send("And now?")
    collect(api, lambda event: event["type"] == "done")
    assert "answer." in str(client.requests[-1]["messages"]) and "What is in the folder?" in str(
        client.requests[-1]["messages"]
    )

    # archive keeps it listed as archived; delete removes it and resets the window when it was the current one
    assert api.archive_chat(first) == {}
    assert [c["archived"] for c in api.chats()["chats"] if c["id"] == first] == [True]
    assert api.delete_chat(first) == {"reset": True}
    assert [c["id"] for c in api.chats()["chats"]] == [c["id"] for c in api.chats()["chats"] if c["id"] != first]
    assert "error" in api.open_chat(first) and "error" in api.open_chat("../etc/passwd")


def test_chat_cannot_change_while_the_model_works(workdir, analyzer):
    answers = [[tool_call("write", {"path": "out.md", "content": "text"})], "Done."]
    api, _ = make_api(workdir, analyzer, answers)
    api.send("write")
    confirm = collect(api, lambda event: event["type"] == "confirm")[-1]
    assert "error" in api.new_chat()
    api.answer_confirm(confirm["id"], False)
    collect(api, lambda event: event["type"] == "done")
    assert api.new_chat() == {}


def test_allow_for_the_session_stops_the_questions_until_turned_off(workdir, analyzer):
    # two writes in a row: the user allows the first one for the whole session
    write = lambda name: [tool_call("write", {"path": name, "content": "text"})]
    api, _ = make_api(workdir, analyzer, [write("a.md"), write("b.md"), "Done.", write("c.md"), "Again.", "End."])
    api.send("write two files")
    confirm = collect(api, lambda event: event["type"] == "confirm")[-1]
    api.answer_confirm(confirm["id"], True, True)
    events = collect(api, lambda event: event["type"] == "done")
    assert (workdir / "a.md").exists() and (workdir / "b.md").exists()
    assert not any(event["type"] == "confirm" for event in events)
    assert api.auto_allow() == {"groups": ["file changes"], "mode": "edits"}

    # turning it off makes the next change ask again
    assert api.auto_allow(clear=True) == {"groups": [], "mode": "ask"}
    api.send("one more")
    assert collect(api, lambda event: event["type"] == "confirm")
    api.stop()
    collect(api, lambda event: event["type"] == "done")


def test_git_flow_status_stage_commit_and_branches(workdir, analyzer, monkeypatch):
    # a fictional identity for the commit, through the environment
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test User")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test User")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    api, _ = make_api(workdir, analyzer)
    assert api.git_status()["repo"] is False

    # a new repository lists the files as untracked, and a secrets file carries level 1
    assert api.git_init()["repo"] is True
    (workdir / ".env").write_text("TOKEN=fictional\n")
    status = api.git_status()
    assert status["branch"] == "main"
    levels = {item["path"]: item["level"] for item in status["changes"]}
    assert levels[".env"] == 1 and levels["notes/meeting.md"] == 3

    # a level 1 file cannot be staged by name, and "stage all" skips it
    assert "error" in api.git_stage([".env"]) and "error" in api.git_stage([".env"], True)
    staged = api.git_stage()
    assert ".env" not in [item["path"] for item in staged["staged"]]
    assert any(item["path"] == "notes/meeting.md" for item in staged["staged"])

    # a file hidden by the user is staged by name after a confirmation, and its changes are shown to the user
    api.set_level("run.py", 1)
    api.git_unstage(["run.py"])
    assert "run.py" not in [item["path"] for item in api.git_stage()["staged"]]
    assert "print('hello')" in api.git_diff("run.py", untracked=True)["text"]
    assert "error" in api.git_stage(["run.py"])
    assert "run.py" in [item["path"] for item in api.git_stage(["run.py"], True)["staged"]]

    # commit needs a message; then the work tree is clean except the credentials and the rules
    assert "error" in api.git_commit("  ")
    done = api.git_commit("First commit")
    assert done["commit"] and {item["path"] for item in done["changes"]} == {".env", ".ombria.toml"}

    # branches: create, list and go back
    assert api.git_checkout("feature/x", True)["branch"] == "feature/x"
    assert set(api.git_branches()["branches"]) == {"main", "feature/x"}
    assert api.git_checkout("main")["branch"] == "main"
    assert "error" in api.git_checkout("--bad")


def test_git_diff_discard_sync_merge_and_delete_branch(workdir, analyzer, tmp_path, monkeypatch):
    # a fictional identity, and a bare repository on disk that plays the remote
    for key, value in {"NAME": "Test User", "EMAIL": "test@example.com"}.items():
        monkeypatch.setenv(f"GIT_AUTHOR_{key}", value)
        monkeypatch.setenv(f"GIT_COMMITTER_{key}", value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    api, _ = make_api(workdir, analyzer)
    api.git_init()
    api.git_stage()
    api.git_commit("First commit")

    # sync needs a remote; after adding one, the first push sets the upstream
    assert "error" in api.git_sync("push")
    subprocess.run(["git", "-C", str(workdir), "remote", "add", "origin", str(remote)], check=True)
    assert api.git_sync("push")["ahead"] == 0
    assert api.git_sync("pull")["behind"] == 0
    assert "error" in api.git_sync("rm -rf")

    # a diff of a changed file, of a new file, and of a credentials file, which only the user sees
    (workdir / "notes" / "meeting.md").write_text("changed line\n")
    (workdir / "new.txt").write_text("brand new\n")
    assert "changed line" in api.git_diff("notes/meeting.md")["text"]
    assert "+brand new" in api.git_diff("new.txt", untracked=True)["text"]
    (workdir / ".env").write_text("TOKEN=fictional\n")
    assert "+TOKEN" in api.git_diff(".env", untracked=True)["text"]

    # discard: the tracked file returns to its commit, the new file goes to the Trash
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    (tmp_path / "home").mkdir()
    api.git_discard("notes/meeting.md")
    assert (workdir / "notes" / "meeting.md").read_text() != "changed line\n"
    api.git_discard("new.txt")
    assert not (workdir / "new.txt").exists()

    # a branch with a commit is merged, then deleted; the current branch cannot be deleted
    api.git_checkout("topic", True)
    (workdir / "topic.txt").write_text("from topic\n")
    api.git_stage(["topic.txt"])
    api.git_commit("Topic work")
    api.git_checkout("main")
    assert "error" in api.git_delete_branch("topic")
    api.git_merge("topic")
    assert (workdir / "topic.txt").exists()
    api.git_delete_branch("topic")
    assert api.git_branches()["branches"] == ["main"]


def test_search_finds_text_at_every_level_for_the_user(workdir, analyzer):
    api, _ = make_api(workdir, analyzer)
    (workdir / ".env").write_text("meeting=secret\n")

    # a match in the text, and in a name; the level limits the model only, so the hidden file is searched too
    found = api.search("MEETING")
    paths = {item["path"]: item for item in found["files"]}
    assert "notes/meeting.md" in paths and paths[".env"]["level"] == 1
    assert paths["notes/meeting.md"]["name"] is True
    assert "error" in api.search("  ") and "error" in api.search("(", regex=True)


def test_continue_card_and_manual_compaction(workdir, analyzer):
    # one tool round is allowed per batch: the model needs a second one, and the user is asked
    api, _ = make_api(
        workdir,
        analyzer,
        [
            [tool_call("ls", {"path": "."}, "a")],
            [tool_call("ls", {"path": "notes"}, "b")],
            "Final answer.",
            "Summary of the chat.",
            "Second answer.",
        ],
    )
    api._settings = replace(api._settings, max_tool_iterations=1)
    api.send("look around")
    first = collect(api, lambda event: event["type"] == "confirm")[-1]
    assert first["action"] == "continue" and "1 rounds" in first["preview"]
    api.answer_confirm(first["id"], True)

    # the model used its second round; asked again, the user says no and the model answers with what it has
    second = collect(api, lambda event: event["type"] == "confirm")[-1]
    api.answer_confirm(second["id"], False)
    events = collect(api, lambda event: event["type"] == "done")
    assert [e["text"] for e in events if e["type"] == "assistant"] == ["Final answer."]

    # a short conversation has nothing to summarize; after more turns the summary replaces the old messages
    assert api.compact_chat() == {"summarized": 0}
    api._gateway.history.extend(
        [
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "q3"},
            {"role": "assistant", "content": "a3"},
        ]
    )
    assert api.compact_chat()["summarized"] > 0
    assert api._gateway.history[0]["content"].startswith("Summary of the earlier")
    assert any(event["type"] == "compacted" for event in collect(api, lambda event: event["type"] == "compacted"))


def run_one_write(api, answer=True):
    """
    Send a message whose answer writes a file, and answer the question.

    :param api: the app API
    :param answer: what to answer to the confirmation, or None when no question is expected
    :return: the events of the turn
    """
    # wait for the question when one is expected, then for the end of the turn
    api.send("write a file")
    events = []
    if answer is not None:
        confirm = collect(api, lambda event: event["type"] == "confirm")[-1]
        api.answer_confirm(confirm["id"], answer)
    return events + collect(api, lambda event: event["type"] == "done")


def test_a_change_of_the_model_can_be_undone_unless_the_file_changed_again(workdir, analyzer):
    # the model creates a file and edits an existing one
    (workdir / "old.txt").write_text("before")
    answers = [
        [tool_call("write", {"path": "new.txt", "content": "text"}, "c1")],
        [tool_call("edit", {"path": "old.txt", "old_text": "before", "new_text": "after"}, "c2")],
        "Done.",
    ]
    api, _ = make_api(workdir, analyzer, answers)
    api.permission("edits")
    events = run_one_write(api, None)
    changes = [event["change"] for event in events if event["type"] == "tool_end" and event.get("change")]
    assert len(changes) == 2

    # undoing the edit restores the text; undoing the creation removes the file; a second undo is refused
    assert api.undo_change(changes[1]) == {"path": "old.txt"}
    assert (workdir / "old.txt").read_text() == "before"
    assert api.undo_change(changes[0]) == {"path": "new.txt"}
    assert not (workdir / "new.txt").exists()
    assert "error" in api.undo_change(changes[0])


def test_moves_copies_and_trash_of_the_model_can_be_undone(workdir, analyzer, tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    answers = [
        [tool_call("copy", {"source": "notes", "destination": "backup"}, "c1")],
        [tool_call("move", {"source": "run.py", "destination": "scripts/run.py"}, "c2")],
        [tool_call("trash", {"paths": ["notes"]}, "c3")],
        "Done.",
    ]
    api, _ = make_api(workdir, analyzer, answers)
    api.permission("auto")
    events = run_one_write(api, None)
    changes = [event["change"] for event in events if event["type"] == "tool_end" and event.get("change")]
    assert len(changes) == 3 and not (workdir / "notes").exists()

    # the last first: from the Trash, back to the old name, and the copy goes to the Trash
    for change in reversed(changes):
        assert "error" not in api.undo_change(change)
    assert (workdir / "notes/meeting.md").exists() and (workdir / "run.py").exists()
    assert not (workdir / "backup").exists() and (home / ".Trash/backup/meeting.md").exists()


def test_undo_refuses_when_the_file_changed_after_the_model(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, [[tool_call("write", {"path": "a.txt", "content": "model"}, "c1")], "Ok."])
    api.permission("edits")
    events = run_one_write(api, None)
    change = next(event["change"] for event in events if event["type"] == "tool_end")
    (workdir / "a.txt").write_text("my own edit")
    assert "changed after" in api.undo_change(change)["error"]
    assert (workdir / "a.txt").read_text() == "my own edit"


def test_permission_modes(workdir, analyzer):
    # read-only refuses without asking and writes nothing
    api, _ = make_api(workdir, analyzer, [[tool_call("write", {"path": "x.txt", "content": "t"}, "c1")], "Ok."])
    assert api.permission("readonly")["mode"] == "readonly"
    events = run_one_write(api, None)
    assert not (workdir / "x.txt").exists()
    assert not any(event["type"] == "confirm" for event in events)
    assert api.model_runs()[0]["status"] == "denied"

    # auto-edit writes files without asking but still asks before code
    assert api.permission("edits") == {"groups": ["file changes"], "mode": "edits"}
    assert api.permission("auto")["mode"] == "auto"
    assert api.permission("ask") == {"groups": [], "mode": "ask"}
    assert "error" in api.permission("nonsense")


def test_one_undo_restores_every_file_of_a_command(tmp_path):
    from ombria.app.checkpoints import Checkpoints

    # two files changed by one command: one rewritten, one created
    root = tmp_path.resolve()
    (root / "a.csv").write_text("old")
    checkpoints = Checkpoints(root)
    change = checkpoints.record({root / "a.csv": b"old", root / "b.csv": None})
    (root / "a.csv").write_text("new")
    (root / "b.csv").write_text("made")
    checkpoints.seal(change)

    # undo puts both back
    assert checkpoints.undo(change) == "a.csv, b.csv"
    assert (root / "a.csv").read_text() == "old" and not (root / "b.csv").exists()


def test_flow_shows_each_step_in_clear_next_to_what_the_model_got(workdir, analyzer):
    # a read and an answer, then a new chat
    answers = [[tool_call("read", {"path": "notes/meeting.md"}, "c1")], "Done for <PERSON_1>."]
    api, _ = make_api(workdir, analyzer, answers)
    api.send(f"Summarize the meeting with {NAME}")
    collect(api, lambda event: event["type"] == "done")
    flow = api.flow()

    # the message is reported at once, then the instructions; the tool is reported as it runs, between the two
    names = [step["step"] for step in flow["steps"]]
    assert names == ["message", "instructions", "sent", "received", "running", "sent", "received"]
    assert flow["steps"][1]["files"] == []
    steps = [step for step in flow["steps"][2:] if step["step"] != "running"]

    # the message: real name here, placeholder for the model, and the swap the window shows
    first = steps[0]
    assert first["step"] == "sent" and first["role"] == "user"
    assert NAME in first["clear"] and NAME not in first["sent"] and "<PERSON_" in first["sent"]
    assert {"placeholder": first["swaps"][0]["placeholder"], "value": NAME} in first["swaps"]
    assert {"placeholder": first["swaps"][0]["placeholder"], "value": NAME} in steps[-1]["swaps"]

    # the model asks for the read, its result goes out masked, the answer comes back restored
    assert steps[1]["step"] == "received" and steps[1]["calls"][0]["tool"] == "read"
    assert steps[2]["role"] == "tool" and steps[2]["tool"] == "read" and NAME not in steps[2]["sent"]
    assert steps[-1]["step"] == "received" and steps[-1]["clear"] == f"Done for {NAME}."

    # asking again gives nothing new; a new chat starts a new list
    assert api.flow(flow["next"], flow["generation"])["steps"] == []
    api.new_chat()
    again = api.flow(flow["next"], flow["generation"])
    assert again["generation"] != flow["generation"] and again["steps"] == []


def test_several_terminals_are_separate_and_close_for_good(workdir, analyzer):
    # the terminals of the window have their own ids; an unknown one is an error, and a closed one is forgotten
    api, _ = make_api(workdir, analyzer, [])
    assert "error" in api.term_write("ls\n", term_id="t2")
    assert api.term_open(80, 24, term_id="t2")["alive"]
    assert api.term_open(80, 24, term_id="t3")["alive"]
    assert api.term_close("t2") == {}
    assert "error" in api.term_read("t2")
    assert api.term_read("t3")["alive"]
    assert api.term_close("t3") == {}
    assert api.term_close("t3") == {}


def test_open_folder_starts_a_new_window_for_a_folder_only(workdir, analyzer, monkeypatch):
    # the folder opens in a new process of the app; a file or a missing path is refused and nothing starts
    started = []
    monkeypatch.setattr("ombria.app.api.subprocess.Popen", lambda args, **kwargs: started.append(args))
    api, _ = make_api(workdir, analyzer, [])
    assert "error" in api.open_folder(str(workdir / "missing"))
    (workdir / "notes.txt").write_text("not a folder\n")
    assert "error" in api.open_folder(str(workdir / "notes.txt"))
    assert api.open_folder(str(workdir)) == {}
    assert started and started[0][1:3] == ["-m", "ombria.app.main"] and started[0][-1] == str(workdir.resolve())


def test_the_home_folder_is_refused_as_a_project_in_every_way_to_open_it(workdir, analyzer, monkeypatch):
    """Code run by the model could change ``~/.zshrc`` or add a launch agent there: no window opens on it."""
    started = []
    monkeypatch.setattr("ombria.app.api.subprocess.Popen", lambda args, **kwargs: started.append(args))
    api, _ = make_api(workdir, analyzer, [])
    assert "too broad" in api.open_folder(str(Path.home()))["error"]
    assert "too broad" in api.switch_folder("~")["error"]
    assert not started


def test_close_folder_shows_the_start_screen_and_keeps_the_window(workdir, analyzer):
    # without a window nothing can be closed; with one, the start screen replaces the folder after the answer
    shown = threading.Event()
    calls = []

    class FakeWindow:
        # stands in for the window of the library
        def set_title(self, title):
            calls.append(("title", title))

        def load_url(self, url):
            calls.append(("url", url))
            shown.set()

        def destroy(self):
            calls.append(("destroy",))

    api, _ = make_api(workdir, analyzer, [])
    assert "error" in api.close_folder()
    api._window = FakeWindow()
    assert api.close_folder() == {}
    assert shown.wait(2)
    assert ("title", "Ombria") in calls and ("destroy",) not in calls
    assert calls[-1][1].endswith("start.html")


def test_switch_folder_opens_another_folder_in_the_same_window(workdir, analyzer, tmp_path):
    # refused while a folder is open or for a missing folder; then the folder is replaced in the same window
    shown = threading.Event()
    calls = []

    class FakeWindow:
        # stands in for the window of the library
        def set_title(self, title):
            calls.append(("title", title))

        def load_url(self, url):
            calls.append(("url", url))
            shown.set()

        def destroy(self):
            calls.append(("destroy",))

    other = tmp_path / "other"
    other.mkdir()
    (other / "notes.txt").write_text("fictional notes\n")
    api, _ = make_api(workdir, analyzer, [])
    window = FakeWindow()
    api._window = window
    api._options["recent_path"] = tmp_path / "recent.json"
    assert "error" in api.switch_folder(str(other))
    assert api.close_folder() == {}
    assert "error" in api.send("hello")
    assert shown.wait(2)
    shown.clear()
    assert "error" in api.switch_folder(str(tmp_path / "missing"))

    # the analyzer is kept, and so is its warning about the detectors that are missing
    kept = SimpleNamespace(missing_detectors=[("gliner", "model not installed")])
    api._analyzer = kept
    assert api.switch_folder(str(other)) == {}
    assert shown.wait(2)
    assert not api._busy
    assert api._root == other.resolve() and api._window is window
    assert api._analyzer is kept and "NOT detected" in api.analysis_status()["warning"]
    assert ("title", "Ombria - other") in calls and calls[-1][1].endswith("index.html")
    assert api.init()["project"] == "other"


def test_recent_folders_lists_opened_folders_that_still_exist(workdir, analyzer, tmp_path):
    # the newest folder is first, a repeated one moves up, and a deleted one is dropped
    from ombria.app.recent import load_recent, remember_folder

    path = tmp_path / "recent.json"
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    remember_folder(first, path)
    remember_folder(second, path)
    remember_folder(first, path)
    assert load_recent(path) == [str(first.resolve()), str(second.resolve())]
    # the list of folders is readable by this user only
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    second.rmdir()
    assert load_recent(path) == [str(first.resolve())]
    path.write_text("not json")
    assert load_recent(path) == []


def test_the_window_saves_the_key_and_the_session_uses_it(workdir, analyzer, tmp_path, monkeypatch):
    """The key is saved privately, never returned or logged, and a session already started gets a new client."""
    # no key from the real environment, an API with its own secrets file, and a factory that records the key it uses
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY_PATH", raising=False)
    secrets = workdir.parent / "keys" / "openrouter"
    built = []

    def factory():
        built.append(load_api_key(secrets, {}))
        return FakeClient(["ok"])

    api, _ = make_api(workdir, analyzer, client_factory=factory)
    absent = {"set": False, "source": "none", "needs_key": True, "provider": "OpenRouter"}
    assert api.api_key_status() == absent

    # a text that is not a key is refused with a message
    assert "does not look like" in api.save_api_key("nope")["error"]

    # a key is saved, the answer holds no key, and the next session is built with it
    key = "sk-or-v1-" + "f0e1d2c3" * 4
    status = api.save_api_key(key)
    assert status == {**absent, "set": True, "source": "secrets"} and key not in str(status)
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    api.send("hello")
    collect(api, lambda event: event["type"] == "done")
    assert built == [key]

    # removing it leaves the window without a key, and the session already started stops using the old one
    assert api.remove_api_key() == absent
    api.send("again")
    error = collect(api, lambda event: event["type"] == "error")[-1]
    assert "No API key" in error["text"] and key not in error["text"]


def test_preferences_survive_a_restart_and_reject_bad_input(workdir, analyzer, tmp_path):
    # the walkthrough is shown at startup until the user turns it off, and the choice is kept in a private file
    api, _ = make_api(workdir, analyzer, [])
    path = tmp_path / "preferences.json"
    api._options["preferences_path"] = path
    assert api.preferences() == {"preferences": DEFAULTS}
    assert api.set_preference("show_walkthrough", False)["preferences"]["show_walkthrough"] is False
    chosen = {**DEFAULTS, "show_walkthrough": False, "file_font_size": 11}
    assert api.set_preference("file_font_size", 11) == {"preferences": chosen}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    # a new API on the same file still has both choices
    other, _ = make_api(workdir, analyzer, [])
    other._options["preferences_path"] = path
    assert other.preferences() == {"preferences": chosen}

    # an unknown name, a value that is not allowed and a damaged file are handled without losing the choice
    wrong = (("theme", True), ("show_walkthrough", "no"), ("file_font", "url(x)"), ("file_font_size", 99))
    assert all("error" in api.set_preference(*choice) for choice in wrong)
    path.write_text("not json")
    assert api.preferences() == {"preferences": DEFAULTS}


def test_the_window_adds_and_switches_providers_with_the_users_agreement(workdir, analyzer):
    """A provider added by address is used only after the user agrees, and its requests carry no OpenRouter routing."""
    # the built-in providers are listed, OpenRouter is active
    api, client = make_api(workdir, analyzer, ["ok"])
    listed = api.settings()
    assert listed["active"] == "openrouter" and {"openai", "ollama"} <= {item["id"] for item in listed["providers"]}

    # plain http to another computer is refused; an https address is added, and the active provider stays
    assert "https" in api.add_provider("Work", "http://llm.example.invalid/v1")["error"]
    added = api.add_provider("Work gateway", "https://llm.example.invalid/v1")["provider"]
    assert added["id"] == "work-gateway" and added["privacy"] == "unverified" and added["host"] == "llm.example.invalid"
    assert api.settings()["active"] == "openrouter"

    # switching to it needs the agreement; with it, the next request goes out without OpenRouter preferences
    profiles = api.settings()["settings"]["providers"]
    data = {"provider": "work-gateway", "model": "fictional-model", "providers": profiles}
    assert "confirm" in api.save_settings(data)["error"]
    assert api.save_settings({**data, "privacy_confirmed": ["work-gateway"]})["active"] == "work-gateway"
    api.send("hello")
    collect(api, lambda event: event["type"] == "done")
    assert client.requests[0]["model"] == "fictional-model" and "extra_body" not in client.requests[0]
    assert api._gateway.provider.id == "work-gateway"

    # the active provider cannot be removed; after switching back it can, with its key
    assert "error" in api.remove_provider("work-gateway")
    assert api.save_api_key("fictional-work-key-0000", "work-gateway")["source"] == "secrets"
    api.save_settings({"provider": "openrouter", "model": "a/b", "providers": profiles})
    assert api._gateway.provider.id == "openrouter"
    assert api.remove_provider("work-gateway") == {"ok": True}
    assert "work-gateway" not in {item["id"] for item in api.settings()["providers"]}
    assert not (workdir.parent / "keys" / "work-gateway").exists()
    assert "error" in api.remove_provider("openai")


def test_the_window_lists_the_models_of_a_local_server_without_a_key(workdir, analyzer, monkeypatch):
    """A local server is asked for its models without a key; OpenRouter accounts are not asked for other providers."""
    asked = []

    def fake_models(name, base_url, api_key, refresh=False):
        asked.append((name, base_url, api_key))
        return [{"id": "qwen3:8b"}]

    # the list comes from the address of the server, with no key
    monkeypatch.setattr("ombria.app.api.provider_models", fake_models)
    api, _ = make_api(workdir, analyzer)
    assert api.models(False, "ollama") == {"models": [{"id": "qwen3:8b"}], "catalog": False}
    assert asked == [("Ollama (local)", "http://localhost:11434/v1", None)]
    assert api.provider_account("ollama") == {"supported": False}
    assert api.api_key_status("ollama") == {
        "set": False,
        "source": "none",
        "needs_key": False,
        "provider": "Ollama (local)",
    }

    # a provider that needs a key says so instead of asking without it
    assert "add the key of OpenAI" in api.models(False, "openai")["error"]


def is_done(event):
    """
    Tell whether an event closes a turn.

    :param event: an event from ``poll``
    :return: True for ``done``
    """
    # the turn is over when the window gets this event
    return event["type"] == "done"


def sent_roles(client):
    """
    List the roles of the messages of the last request, without the system prompt.

    :param client: the fake client
    :return: the roles in order
    """
    # the system prompt is always first and is not part of the conversation
    return [item["role"] for item in client.requests[-1]["messages"] if item["role"] != "system"]


def test_send_with_rewind_asks_again_for_the_last_answer(workdir, analyzer):
    api, client = make_api(workdir, analyzer, ["First try.", "Second try."])
    api.send("Write a haiku")
    collect(api, is_done)

    # the same message with rewind 1 replaces the answer: the model never sees the first try
    result = api.send("Write a haiku", rewind=1)
    assert result == {"ok": True, "events": []}
    collect(api, is_done)
    assert sent_roles(client) == ["user"] and "First try." not in str(client.requests[-1]["messages"])
    assert [(e["type"], e.get("text")) for e in api._observer.transcript] == [
        ("user", "Write a haiku"),
        ("assistant", "Second try."),
    ]


def test_an_edited_message_replaces_the_original_and_what_followed(workdir, analyzer):
    api, client = make_api(workdir, analyzer, ["A1", "A2", "A3", "A4"])
    for question in ("Q1", "Q2", "Q3"):
        api.send(question)
        collect(api, is_done)

    # going back two messages keeps only the first turn, which is drawn again
    result = api.send("Edited Q2", rewind=2)
    assert [(e["type"], e.get("text")) for e in result["events"]] == [("user", "Q1"), ("assistant", "A1")]
    collect(api, is_done)
    sent = str(client.requests[-1]["messages"])
    assert "Q1" in sent and "A1" in sent and "Edited Q2" in sent
    assert not any(old in sent for old in ("'Q2'", "A2", "Q3", "A3"))
    assert sent_roles(client) == ["user", "assistant", "user"]


def test_a_message_that_was_summarized_cannot_be_changed(workdir, analyzer):
    api, client = make_api(workdir, analyzer, ["A1", "A2", "A3", "The first turn was about Q1.", "A5"])
    for question in ("Q1", "Q2", "Q3"):
        api.send(question)
        collect(api, is_done)
    assert api.compact_chat()["summarized"] > 0

    # the first turn is now a summary: asking to change it fails and changes nothing
    refused = api.send("Edited Q1", rewind=3)
    assert "summarized" in refused["error"] and api.poll()["busy"] is False
    assert [e["type"] for e in api._observer.transcript].count("user") == 3

    # the later turns can still be changed
    assert api.send("Edited Q2", rewind=2)["ok"]
    collect(api, is_done)
    assert "Q3" not in str(client.requests[-1]["messages"]) and "Edited Q2" in str(client.requests[-1]["messages"])


def test_rewind_with_nothing_to_go_back_to_is_refused(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, ["Hello."])
    refused = api.send("hello", rewind=1)
    assert "no longer in the conversation" in refused["error"]

    # the refusal leaves the window free to send
    assert api.send("hello")["ok"]
    collect(api, is_done)


def test_a_reopened_chat_can_be_rewound_before_the_model_has_answered_in_it(workdir, analyzer):
    api, client = make_api(workdir, analyzer, ["Old answer.", "New answer."])
    api.send("Question")
    collect(api, is_done)
    chat = api.chats()["current"]

    # the chat is reopened, so its history waits to be used by the next turn
    api.new_chat()
    api.open_chat(chat)
    result = api.send("Question", rewind=1)
    assert result["events"] == []
    collect(api, is_done)
    assert sent_roles(client) == ["user"] and "Old answer." not in str(client.requests[-1]["messages"])


def test_results_of_scripts_are_kept_with_the_chat_cut_to_a_size(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, ["Done."])
    api.send("run it")
    collect(api, is_done)

    # a short result is kept as it is, a long one is cut, and the window still gets all of it
    api._show_local("output of python", "total: 63.98")
    api._show_local("output of python", "x" * (MAX_SAVED_RESULT_CHARS + 500))
    api._save_chat()
    shown = [e for e in api.poll()["events"] if e["type"] == "local"]
    assert [len(e["text"]) for e in shown] == [len("total: 63.98"), MAX_SAVED_RESULT_CHARS + 500]
    saved = [e for e in api._chats.load(api.chats()["current"])["events"] if e["type"] == "local"]
    assert saved[0]["text"] == "total: 63.98"
    assert (
        saved[1]["text"].startswith("x" * MAX_SAVED_RESULT_CHARS)
        and len(saved[1]["text"]) < MAX_SAVED_RESULT_CHARS + 200
    )


def test_saved_chats_can_be_searched_and_renamed(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, ["Use a table.", "Book the train."])
    api.send("Fix the invoice template")
    collect(api, is_done)
    first = api.chats()["current"]
    api.new_chat()
    api.send("Plan the trip to Lisbon")
    collect(api, is_done)

    # the search looks in the messages and in the answers
    assert [c["id"] for c in api.chats("invoice")["chats"]] == [first]
    assert [c["title"] for c in api.chats("train")["chats"]] == ["Plan the trip to Lisbon"]
    assert len(api.chats("")["chats"]) == 2

    # a new title is kept, and a bad one is refused with a sentence
    assert api.rename_chat(first, "Invoices") == {"title": "Invoices"}
    assert [c["title"] for c in api.chats("invoices")["chats"]] == ["Invoices"]
    assert "needs a title" in api.rename_chat(first, "  ")["error"]
    assert "error" in api.rename_chat("20200101-000000", "Nobody")


def test_context_limit_comes_from_the_catalog_and_reaches_the_running_chat(workdir, analyzer, monkeypatch):
    api, _ = make_api(workdir, analyzer, ["Hi."])
    monkeypatch.setitem(catalog._CACHE, "models", [{"id": "test/model", "context": 128000}])
    monkeypatch.setattr("ombria.app.api.usable_models", lambda *args, **kwargs: [])
    assert api.context_limit() == {"limit": 128000}

    # a conversation that already runs uses it at once
    api.send("hello")
    collect(api, is_done)
    assert api._gateway.context_limit == 128000

    # without the catalog the limit is unknown, and nothing fails
    def unreachable(*args, **kwargs):
        raise CatalogError("offline")

    monkeypatch.setattr("ombria.app.api.usable_models", unreachable)
    assert api.context_limit() == {"limit": None}


def test_a_chart_saved_in_the_project_is_hidden_from_the_model(workdir, analyzer):
    api, _ = make_api(workdir, analyzer, [])
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG fake").decode()

    # anything but a PNG is refused
    assert "error" in api.export_picture("chart.svg", "data:image/svg+xml;base64,PHN2Zy8+")

    # the window stands in for the dialog, which returns a place inside the project
    api._window = SimpleNamespace(create_file_dialog=lambda *args, **kwargs: str(workdir / "chart.png"))
    result = api.export_picture("chart.svg", png)
    assert result.get("hidden"), result
    assert (workdir / "chart.png").read_bytes() == b"\x89PNG fake"
    assert load_rules(workdir).classify_path("chart.png").level == 1


def test_a_tool_with_internet_asks_in_every_mode_until_its_command_is_remembered(workdir, analyzer):
    # a script the user turns into a tool, called three times by the model
    (workdir / "scripts").mkdir()
    (workdir / "scripts" / "garden.py").write_text("import sys\nprint('watered', sys.argv[1:])\n")
    calls = [[tool_call("garden", {"args": ["water", str(number)]}, f"c{number}")] for number in (1, 2, 3)]
    api, _ = make_api(workdir, analyzer, [*calls, "Done."])
    folder = next(node for node in api.tree()["children"] if node["path"] == "scripts")
    assert folder["children"][0]["tool"] == "no"
    assert api.set_tool("scripts/garden.py", "internet") == {"protected": ["scripts/**"]}
    folder = next(node for node in api.tree()["children"] if node["path"] == "scripts")
    assert folder["children"][0]["tool"] == "internet"

    # auto mode does not cover it: the first call asks, the second is remembered, the third needs no question
    api.permission("auto")
    api.send("Water the garden")
    for remember in (False, True):
        event = collect(api, lambda item: item["type"] == "confirm")[-1]
        assert event["action"] == "tool" and event["path"] == "scripts/garden.py water" and event["can_remember"]
        api.answer_confirm(event["id"], True, remember)
    events = collect(api, lambda item: item["type"] == "done")
    assert not any(item["type"] == "confirm" for item in events)
    asked = [step["outcome"] for step in api.flow()["steps"] if step["step"] == "asked"]
    assert asked == ["waiting", "allowed", "waiting", "allowed", "automatic"]

    # each step of the chat shows the command that ran
    assert [run["cmd"] for run in api._observer.runs] == ["water 1", "water 2", "water 3"]

    # the settings list it with the command that needs no question, which can be asked again
    row = api.user_tools()["tools"][0]
    assert (row["name"], row["commands"], row["problem"]) == ("garden", ["scripts/garden.py water"], "")
    assert api.ask_tool_again("scripts/garden.py")["tools"][0]["commands"] == []

    # at level 1 the open chat loses the tool at once, name and description included
    def offered():
        return "garden" in {schema["function"]["name"] for schema in api._gateway.tools.schemas}

    api.set_level("scripts/garden.py", 1)
    assert not offered()
    api.set_level("scripts/garden.py", "auto")
    assert offered()

    # an ordinary file again
    assert "error" in api.set_tool("scripts/garden.py", "always")
    api.set_tool("scripts/garden.py", "no")
    folder = next(node for node in api.tree()["children"] if node["path"] == "scripts")
    assert folder["children"][0]["tool"] == "no"


def test_column_widths_are_kept_by_table_and_reject_bad_input(workdir, analyzer, tmp_path):
    """The widths of a table come back after a restart, an empty set forgets them and a wrong one is refused."""
    api, _ = make_api(workdir, analyzer, [])
    api._options["preferences_path"] = tmp_path / "preferences.json"
    assert api.column_widths() == {"widths": {}}
    assert api.set_column_widths("a.csv\n", {"name": 120}) == {}
    assert api.column_widths() == {"widths": {"a.csv\n": {"name": 120}}}
    assert all("error" in api.set_column_widths("a.csv\n", bad) for bad in ({"name": 5}, {"name": "wide"}, [1]))
    assert api.set_column_widths("a.csv\n", {}) == {}
    assert api.column_widths() == {"widths": {}}
