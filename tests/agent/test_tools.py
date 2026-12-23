"""Tests for the read-only tools and for their use through the gateway."""

import email.message

import openpyxl
import pytest
from docx import Document

from ombria.agent.tools import MAX_GREP_MATCHES, MAX_LS_ENTRIES, MAX_READ_CHARS, ToolBox
from ombria.policy.rules import load_rules, merge_layers
from tests.agent.test_gateway import sent_text
from tests.conftest import build_pdf, like, tool_call

IBAN = "IT60X0542811101000000123456"


@pytest.fixture
def box(tmp_path):
    """
    Create a tool box on a folder with a few fictional files.

    :param tmp_path: the temporary folder
    :return: the tool box
    """
    # a text file with a private value, a folder, and a binary file
    (tmp_path / "notes.txt").write_text(f"Client: Mario Rossi\nIBAN: {IBAN}\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "todo.txt").write_text("call Mario Rossi\nnothing\n")
    (tmp_path / "image.bin").write_bytes(b"\x00\x01\x02")
    return ToolBox(tmp_path)


def test_ls_lists_folders_first(box):
    """Folders come first, with a trailing slash."""
    # list the root
    assert box.execute("ls", {}).splitlines() == ["sub/", "image.bin", "notes.txt"]


def test_read_returns_the_text(box):
    """A text file is returned whole."""
    # read the file
    assert "Mario Rossi" in box.execute("read", {"path": "notes.txt"})


def test_read_truncates_long_files(box, tmp_path):
    """Output beyond the limit is cut and says so."""
    # a file longer than the limit
    (tmp_path / "big.txt").write_text("a" * (MAX_READ_CHARS + 50))
    output = box.execute("read", {"path": "big.txt"})

    # the text is cut and the cut is declared
    assert output.startswith("a" * MAX_READ_CHARS) and "truncated" in output


def test_read_refuses_binary_files(box):
    """A non text file gives a clear error."""
    # read the binary file
    assert box.execute("read", {"path": "image.bin"}) == "error: not a text file: image.bin"


def test_grep_finds_lines_in_subfolders(box):
    """Matches show file, line number and text."""
    # search a name everywhere
    lines = box.execute("grep", {"pattern": "Mario"}).splitlines()

    # both files match and the binary file is skipped
    assert lines == ["notes.txt:1: Client: Mario Rossi", "sub/todo.txt:1: call Mario Rossi"]


def test_grep_reports_no_matches_and_bad_patterns(box):
    """Empty results and invalid patterns are explained."""
    # nothing found, and a broken regular expression
    assert box.execute("grep", {"pattern": "zzz"}) == "no matches"
    assert box.execute("grep", {"pattern": "("}).startswith("error: invalid pattern")


def test_grep_and_ls_are_limited(box, tmp_path):
    """Long results are cut."""
    # many files and many matching lines
    for number in range(MAX_LS_ENTRIES + 5):
        (tmp_path / f"f{number:04}.dat").write_text("x")
    (tmp_path / "many.txt").write_text("hit\n" * (MAX_GREP_MATCHES + 10))

    # both outputs say that they were truncated
    assert "more entries not shown" in box.execute("ls", {})
    assert "truncated" in box.execute("grep", {"pattern": "hit"})


def test_paths_cannot_leave_the_root(box, tmp_path):
    """Dots, absolute paths and symlinks pointing outside are refused."""
    # a secret next to the working folder and a link to it inside
    root = tmp_path / "work"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("outside")
    (root / "link.txt").symlink_to(tmp_path / "secret.txt")
    confined = ToolBox(root)

    # every way out is refused
    for path in ["../secret.txt", str(tmp_path / "secret.txt"), "link.txt"]:
        assert confined.execute("read", {"path": path}).startswith("error: path outside")
    assert confined.execute("grep", {"pattern": "outside"}) == "no matches"


def test_bad_calls_return_errors(box):
    """Unknown tools, missing arguments and missing files do not raise."""
    # each problem becomes a message
    assert box.execute("rm", {}).startswith("error: unknown tool")
    assert box.execute("read", {}).startswith("error: invalid arguments")
    assert box.execute("read", {"path": "nope.txt"}).startswith("error: no such file")


def test_tool_results_are_masked_before_sending(make_gateway, box):
    """File contents reach the model as placeholders, and the answer is restored."""
    # the model reads the file, then answers with a placeholder
    gateway, client = make_gateway([[tool_call("read", {"path": "notes.txt"})], "Il cliente è <PERSON_1>."], tools=box)
    answer = gateway.send("Leggi notes.txt")

    # the second request carries the result, without any original value
    sent = sent_text(client, 1)
    assert "Mario Rossi" not in sent and IBAN not in sent
    assert "<PERSON_1>" in sent and "<IBAN_1>" in sent
    assert client.requests[1]["messages"][-1]["role"] == "tool"
    assert answer == "Il cliente è Mario Rossi."
    assert client.requests[0]["tools"] == box.schemas


def test_placeholders_in_arguments_are_unmasked_to_run_the_tool(make_gateway, tmp_path):
    """A path with a placeholder is executed with the real name, which is a project path and goes back in clear."""
    # a file whose name contains a fictional name, mentioned by the user in a sentence
    (tmp_path / "Mario Rossi.txt").write_text("hello")
    gateway, client = make_gateway([[tool_call("read", {"path": "<PERSON_1>.txt"})], "ok"], tools=ToolBox(tmp_path))
    gateway.send("Leggi il file di Mario Rossi")

    # the tool ran on the real file and the history is in clear text
    assert gateway.history[2]["content"] == "hello"
    assert "Mario Rossi.txt" in gateway.history[1]["tool_calls"][0]["function"]["arguments"]

    # the name in the sentence of the user stays masked; the file name in the call is a path, so it is clear
    assert "di Mario Rossi" not in sent_text(client, 1)
    assert "Mario Rossi.txt" in client.requests[1]["messages"][2]["tool_calls"][0]["function"]["arguments"]


def test_file_names_in_listings_are_not_masked(make_gateway, tmp_path):
    """Names of files the model may see are sent as they are, so it can work with them."""
    # a listing that contains a fictional name
    (tmp_path / "Mario Rossi.txt").write_text("x")
    gateway, client = make_gateway([[tool_call("ls", {})], "ok"], tools=ToolBox(tmp_path))
    gateway.send("Elenca i file")

    # the file name leaves the computer as it is
    assert "Mario Rossi.txt" in sent_text(client, 1)


def test_tool_loop_is_capped(make_gateway, box):
    """After the maximum number of rounds the model is called without tools."""
    # the model keeps asking for tools, then is forced to answer
    calls = [[tool_call("ls", {}, f"c{number}")] for number in range(2)]
    gateway, client = make_gateway([*calls, "done"], tools=box, max_tool_iterations=2)

    # the last request does not offer any tool
    assert gateway.send("Elenca") == "done"
    assert "tools" in client.requests[1] and "tools" not in client.requests[2]


def test_failed_tool_turn_leaves_history_unchanged(make_gateway, box):
    """If a later call fails the whole turn is removed, tool messages included."""
    # the model asks for a tool, then the network fails
    gateway, _ = make_gateway([[tool_call("ls", {})], RuntimeError("down")], tools=box)
    with pytest.raises(RuntimeError):
        gateway.send("Elenca")

    # nothing of the turn remains
    assert gateway.history == []


def build_level_box(tmp_path, level, extra=None):
    """
    Create a folder with a secret, a table, a note and a level 4 note, and tools for a chosen level.

    :param tmp_path: the temporary folder
    :param level: the chosen level
    :param extra: extra configuration layer, or None
    :return: the tool box
    """
    # fictional files
    from ombria.policy.rules import merge_layers

    (tmp_path / ".env").write_text("TOKEN=zzz-secret-value\n")
    (tmp_path / "people.csv").write_text("name,age,joined\nAnna Bianchi,31,2020-01-05\nLuca Verdi,,2021-02-06\n")
    (tmp_path / "note.txt").write_text("Anna Bianchi lives here\n")
    (tmp_path / "open.txt").write_text("Anna Bianchi wrote this\n")
    layers = [like(level, paths={"level4": ["open.txt"]}), extra or {}]
    return ToolBox(tmp_path, merge_layers(layers))


@pytest.mark.parametrize("level", [1, 2, 3])
def test_secret_files_are_invisible_at_every_level(tmp_path, level):
    """Level 1 files are not listed, not read and not searched, whatever the chosen level."""
    # use the tools on a folder with a credentials file
    box = build_level_box(tmp_path, level)

    # the file is hidden everywhere
    assert ".env" not in box.execute("ls", {})
    assert box.execute("read", {"path": ".env"}).startswith("error: no such file")
    assert "zzz-secret-value" not in box.execute("grep", {"pattern": "zzz|TOKEN"})
    assert box.execute("grep", {"pattern": "TOKEN", "path": ".env"}).startswith("error")


def test_tables_are_text_below_level_three(tmp_path):
    """At level 2 a table is read as text, to be masked by the gateway."""
    # read and search the table
    box = build_level_box(tmp_path, 2)
    assert "Anna Bianchi,31" in box.execute("read", {"path": "people.csv"})
    assert "people.csv" in box.execute("grep", {"pattern": "Anna"})


def test_tables_are_a_card_at_level_three(tmp_path):
    """At level 3 read returns the structure only and grep skips the table."""
    # read the table
    box = build_level_box(tmp_path, 3)
    card = box.execute("read", {"path": "people.csv"})

    # columns, types, counts: no value at all
    assert "rows: 2" in card and "columns: 3" in card
    assert '{"name":"name","type":"string"}' in card and '{"name":"age","type":"integer"}' in card
    assert (
        '{"name":"joined","type":"date","format":"%Y-%m-%d"}' in card and "empty cells: name 0, age 1, joined 0" in card
    )
    for value in ("Anna", "Bianchi", "Verdi", "31", "2020"):
        assert value not in card

    # grep does not look inside it, but still finds the other files
    found = box.execute("grep", {"pattern": "Anna|Luca"})
    assert "people.csv" not in found and "note.txt" in found


def test_a_yaml_file_at_level_2_gets_its_counts_and_no_content(tmp_path):
    """A file marked as structure only that is not a table is described by its counts."""
    # a yaml file marked as structure only
    (tmp_path / "book.yaml").write_text("name: Anna Bianchi\nage: 31\n")
    rules = merge_layers([{"paths": {"level2": ["book.yaml"]}}])
    card = ToolBox(tmp_path, rules).execute("read", {"path": "book.yaml"})
    assert (
        "language: yaml" in card and "lines: 2" in card and "Anna" not in card and "31" not in card.replace("size", "")
    )


def test_broken_workbook_gives_an_error_without_values(tmp_path):
    """A file that is not a valid xlsx is refused, and its bytes are not shown."""
    # not a real workbook
    (tmp_path / "book.xlsx").write_bytes(b"PK\x03\x04 Anna Bianchi")
    card = ToolBox(tmp_path, merge_layers([like(3)])).execute("read", {"path": "book.xlsx"})
    assert card.startswith("error: not a valid table") and "Anna" not in card


def test_level_four_files_are_marked_for_secrets_only(tmp_path):
    """A level 4 read or grep tells the gateway to mask secrets only; anything mixed is masked fully."""
    # read the level 4 note and a level 2 note
    box = build_level_box(tmp_path, 2)
    box.execute("read", {"path": "open.txt"})
    assert box.last_secrets_only
    box.execute("read", {"path": "note.txt"})
    assert not box.last_secrets_only

    # a search over mixed files is masked fully, a search in one level 4 file is not
    box.execute("grep", {"pattern": "Anna"})
    assert not box.last_secrets_only
    box.execute("grep", {"pattern": "Anna", "path": "open.txt"})
    assert box.last_secrets_only


def test_level_four_text_reaches_the_model_without_names_but_without_secrets(make_gateway, tmp_path):
    """Through the gateway, a level 4 file keeps its names while a token inside it is masked."""
    # a level 4 file with a name and a token, and a model that reads it
    (tmp_path / "open.txt").write_text("Mario Rossi, token: ghp_abcdefghijklmnopqrstuvwxyz0123456789\n")
    from ombria.policy.rules import merge_layers

    box = ToolBox(tmp_path, merge_layers([{"paths": {"level4": ["open.txt"]}}]))
    gateway, client = make_gateway([[tool_call("read", {"path": "open.txt"})], "ok"], tools=box)
    gateway.send("leggi")

    # the second request carries the name in clear and the token masked
    sent = sent_text(client, 1)
    assert "Mario Rossi" in sent and "ghp_" not in sent
    assert "secrets_only" not in json_dump(client.requests[1]["messages"])


def json_dump(value):
    """
    Serialize a value to text.

    :param value: any JSON value
    :return: the JSON text
    """
    # serialize for substring checks
    import json

    return json.dumps(value)


def test_withheld_counts_are_kept(tmp_path):
    """The tools count hidden and described files, never their names or values."""
    # touch a secret and a structure-only table
    box = build_level_box(tmp_path, 3)
    box.execute("ls", {})
    box.execute("read", {"path": "people.csv"})

    # one hidden entry and one described table
    assert box.withheld[1] == 1 and box.withheld[2] == 1


def build_format_box(tmp_path, level=2):
    """
    Create a folder with a docx, a pdf, an eml, an xlsx and an image, all fictional, and tools for a level.

    :param tmp_path: the temporary folder
    :param level: the chosen level
    :return: the tool box
    """
    # a docx with a name
    word = Document()
    word.add_paragraph("Il cliente è Mario Rossi")
    word.save(tmp_path / "contract.docx")

    # a two-page pdf whose second page has no text
    (tmp_path / "scan.pdf").write_bytes(build_pdf(["Invoice Anna Bianchi", ""]))

    # an email with a noise header
    message = email.message.EmailMessage()
    message["From"] = "mario.rossi@example.com"
    message["Subject"] = "Invoice"
    message["Received"] = "from mx.example.com by relay.example.com"
    message.set_content("Hello Anna, see attached.")
    (tmp_path / "mail.eml").write_bytes(bytes(message))

    # a workbook and an image
    workbook = openpyxl.Workbook()
    workbook.active.title = "People"
    workbook.active.append(["name", "age"])
    workbook.active.append(["Luca Verdi", 42])
    workbook.save(tmp_path / "people.xlsx")
    (tmp_path / "photo.png").write_bytes(b"\x89PNG not really")
    return ToolBox(tmp_path, merge_layers([like(level)]), confirm=lambda *_: True)


def test_docx_is_masked_by_the_gateway(make_gateway, tmp_path):
    """A docx read at level 2 reaches the model with a placeholder instead of the name."""
    # a model that reads the document
    box = build_format_box(tmp_path)
    gateway, client = make_gateway([[tool_call("read", {"path": "contract.docx"})], "ok"], tools=box)
    gateway.send("read it")

    # the name is gone from the second request, the text is there
    sent = sent_text(client, 1)
    assert "Mario Rossi" not in sent and "<PERSON_" in sent and "Il cliente" in sent


def test_pdf_has_a_header_with_warnings(tmp_path):
    """A pdf read starts with its format and the warning about the page without text."""
    # read the pdf
    text = build_format_box(tmp_path).execute("read", {"path": "scan.pdf"})

    # header first, then the page text
    assert text.startswith("[pdf; no text on pages [2]")
    assert "Invoice Anna Bianchi" in text


def test_eml_keeps_useful_headers_only(tmp_path):
    """An email read keeps From and Subject and drops routing headers."""
    # read the email
    text = build_format_box(tmp_path).execute("read", {"path": "mail.eml"})
    assert text.startswith("[eml]") and "Subject: Invoice" in text and "Received" not in text


def test_workbook_is_text_below_level_three_and_a_card_at_three(tmp_path):
    """A workbook is read as csv per sheet at level 2 and as a card without values at level 3."""
    # level 2 shows the rows
    text = build_format_box(tmp_path, 2).execute("read", {"path": "people.xlsx"})
    assert "## sheet: People" in text and "Luca Verdi,42" in text

    # level 3 shows the structure only
    card = build_format_box(tmp_path, 3).execute("read", {"path": "people.xlsx"})
    assert "rows: 1" in card and "Luca" not in card and "42" not in card


def test_image_and_broken_documents_give_messages(tmp_path):
    """An unreadable image is described and a corrupt document gives an error without its bytes."""
    # the image has no content
    box = build_format_box(tmp_path)
    assert "image" in box.execute("read", {"path": "photo.png"})

    # a corrupt docx is refused with no bytes
    (tmp_path / "bad.docx").write_bytes(b"SECRET-MARKER not a zip")
    result = box.execute("read", {"path": "bad.docx"})
    assert result.startswith("error: cannot read") and "SECRET-MARKER" not in result


def test_grep_searches_documents_but_not_images(tmp_path):
    """Grep finds text inside a docx and a pdf, and skips images."""
    # search for the names
    box = build_format_box(tmp_path)
    found = box.execute("grep", {"pattern": "Mario Rossi|Anna Bianchi"})
    assert "contract.docx:1: Il cliente è Mario Rossi" in found and "scan.pdf" in found
    assert "photo.png" not in box.execute("grep", {"pattern": "PNG"})


def test_binary_formats_cannot_be_written(tmp_path):
    """Write and edit refuse pdf, docx and xlsx files, and the file is left as it was."""
    # try to overwrite and edit
    box = build_format_box(tmp_path)
    before = (tmp_path / "contract.docx").read_bytes()
    assert box.execute("write", {"path": "contract.docx", "content": "x"}).startswith("error: binary format")
    assert box.execute("edit", {"path": "scan.pdf", "old_text": "a", "new_text": "b"}).startswith("error: binary")
    assert (tmp_path / "contract.docx").read_bytes() == before


def test_summary_counts_distinct_people_across_message_and_tool_results(tmp_path, make_gateway):
    """The count is one per placeholder: alias forms of a name count once, names read from files count too."""
    # a note that mentions two other people, which the model reads in a tool call
    (tmp_path / "nota.md").write_text("Riunione con Giulia Bianchi: preparare il preventivo per Luca Ferrari.\n")
    box = ToolBox(tmp_path, merge_layers([like(2)]))
    gateway, client = make_gateway(
        [[tool_call("read", {"path": "nota.md"})], "Ciao Mario, ho letto la nota. Rossi, ecco il resto."], tools=box
    )
    gateway.send("Mi chiamo Mario Rossi. Leggi nota.md.")

    # the user's name and its short forms are one entity; the two people of the note are two more
    assert gateway.masker.counts() == {"PERSON": 3}

    # no name of the conversation left the computer
    sent = str([request["messages"] for request in client.requests])
    for name in ("Mario", "Rossi", "Giulia", "Bianchi", "Luca", "Ferrari"):
        assert name not in sent


def test_grep_says_when_it_skipped_protected_files(tmp_path):
    # a hidden file next to a readable one: "no matches" alone would look like a final answer
    (tmp_path / "note.md").write_text("nothing here\n")
    (tmp_path / "secret.txt").write_text("needle\n")
    (tmp_path / ".ombria.toml").write_text('[paths]\nlevel1 = ["secret.txt"]\n')
    tools = ToolBox(tmp_path, load_rules(tmp_path))
    result = tools.execute("grep", {"pattern": "needle", "path": "."})
    assert "needle" not in result and "not searched" in result and "do not search them again" in result


def test_gateway_tells_a_stuck_model_that_a_result_repeats(tmp_path, masker, make_gateway):
    # the model asks for the same listing three times, then answers
    (tmp_path / "a.txt").write_text("x\n")
    call = tool_call("ls", {"path": "."})
    gateway, _ = make_gateway([[call], [call], [call], "Done."], tools=ToolBox(tmp_path))
    assert gateway.send("list") == "Done."
    tool_messages = [m["content"] for m in gateway.history if m["role"] == "tool"]
    assert "same result as before" not in tool_messages[0] and "same result as before" in tool_messages[1]


def test_gateway_asks_again_after_an_empty_answer(make_gateway):
    # the model first sends nothing, then answers; the nudge does not stay in the history
    gateway, client = make_gateway(["", "Here it is."])
    assert gateway.send("question") == "Here it is."
    assert len(client.requests) == 2
    assert [m["role"] for m in gateway.history] == ["user", "assistant"]
    assert gateway.history[-1]["content"] == "Here it is."


def test_gateway_asks_to_continue_when_the_tool_rounds_run_out(tmp_path, masker, make_gateway):
    # two rounds are allowed; the model wants a third and a fourth, and the user allows one more batch only once
    (tmp_path / "a.txt").write_text("x\n")
    calls = [tool_call("ls", {"path": "."}, f"c{number}") for number in range(5)]
    asked = []

    def ask(rounds):
        asked.append(rounds)
        return len(asked) == 1

    gateway, client = make_gateway(
        [[calls[0]], [calls[1]], [calls[2]], [calls[3]], "Here is what I found."],
        tools=ToolBox(tmp_path),
        max_tool_iterations=2,
        ask_continue=ask,
    )
    assert gateway.send("list it") == "Here is what I found."

    # asked at the end of the first batch (2 rounds) and of the second (4), the last call has no tools
    assert asked == [2, 4]
    assert "tools" in client.requests[2] and "tools" not in client.requests[-1]


def test_gateway_does_not_ask_when_the_model_answers_in_time(tmp_path, make_gateway):
    # the model answers at once, so nobody is asked
    gateway, _ = make_gateway(["Done."], tools=ToolBox(tmp_path), ask_continue=lambda rounds: pytest.fail("asked"))
    assert gateway.send("hi") == "Done."


def test_gateway_summarizes_old_turns_and_keeps_the_last_ones(masker, make_gateway):
    # three turns in the history, a small limit, and a fourth message that triggers the summary
    gateway, client = make_gateway(
        ["Turn one.", "Turn two.", "Turn three.", "Summary: the user asked three things.", "Fourth answer."],
        compact_at=1,
    )
    gateway.compact_at = None
    for text in ("first question", "second question", "third question"):
        gateway.send(text)
    gateway.compact_at = 1
    notes = []
    gateway.on_compact = notes.append
    assert gateway.send("fourth question") == "Fourth answer."

    # the summary request had the first turn as text; the history now starts with the summary and the last turns
    request = client.requests[3]["messages"][-1]["content"]
    assert "first question" in request and "Summarize" in request and "third question" not in request
    contents = [m["content"] for m in gateway.history]
    assert contents[0].startswith("Summary of the earlier") and "Summary: the user asked three things." in contents[0]
    assert contents[2:] == [
        "second question",
        "Turn two.",
        "third question",
        "Turn three.",
        "fourth question",
        "Fourth answer.",
    ]
    assert notes == [2]


def test_compaction_failure_does_not_break_the_turn(make_gateway):
    # the summary call fails: the conversation goes on with the full history
    gateway, _ = make_gateway(["A.", "B.", "C.", RuntimeError("boom"), "D."], compact_at=None)
    for text in ("one", "two", "three"):
        gateway.send(text)
    gateway.compact_at = 1
    assert gateway.send("four") == "D."
    assert len(gateway.history) == 8


def test_the_key_and_the_files_of_ombria_are_hidden_inside_an_open_folder(tmp_path, monkeypatch):
    """A folder that contains the user folder of Ombria, or the key file, never shows them to the model."""
    # the open folder holds a fake user folder of Ombria and a fake key file named by API_KEY_PATH
    home = tmp_path / ".ombria"
    home.mkdir()
    (home / "secrets").write_text("sk-or-v1-" + "0a1b2c3d" * 4 + "\n")
    (tmp_path / "keys.py").write_text('OPENROUTER_API_KEY = "fictional"\n')
    (tmp_path / "notes.txt").write_text("nothing private\n")
    monkeypatch.setattr("ombria.config.files.CONFIG_DIR", home)
    monkeypatch.setenv("API_KEY_PATH", str(tmp_path / "keys.py"))
    box = ToolBox(tmp_path, confirm=lambda *args: True)

    # not listed, not readable, not searchable, not among the visible names, and denied to commands
    assert box.execute("ls", {}).splitlines() == ["notes.txt"]
    for path in (".ombria/secrets", "keys.py"):
        assert "no such file" in box.execute("read", {"path": path})
    assert "fictional" not in box.execute("grep", {"pattern": "fictional", "path": "keys.py"})
    assert box.visible_paths() == ["notes.txt"]
    assert {home.resolve(), (tmp_path / "keys.py").resolve()} <= set(box._secret_paths())
