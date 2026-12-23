"""Tests for the cards of level 2: every kind of file is described by numbers, never by its content."""

import zipfile

import pytest
from pypdf import PdfWriter

from ombria.agent.tools import ToolBox
from ombria.formats.cards import describe_file, kind_of, summarize_file
from ombria.policy.rules import merge_layers

# a value that must never appear in any card
SECRET = "Zelda Quartz"


def make_docx(path):
    """Write a minimal docx whose only paragraph holds the secret."""
    import docx

    document = docx.Document()
    document.add_paragraph(f"{SECRET} lives in Turin")
    document.save(path)


def make_pdf(path):
    """Write a PDF with one blank page, like a scan without a text layer."""
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    with path.open("wb") as handle:
        writer.write(handle)


@pytest.fixture
def files(tmp_path):
    """One file of each kind, all containing the secret where a format allows text."""
    (tmp_path / "notes.md").write_text(
        f"# {SECRET}\n\nSee [home](http://example.org) and:\n\n- one\n- two\n\n```\ncode {SECRET}\n```\n\n| a | b |\n"
    )
    (tmp_path / "tool.py").write_text(f"def {SECRET.split()[0]}():\n    return '{SECRET}'\n\n")
    (tmp_path / "plain.txt").write_text(f"{SECRET} wrote this\nsecond line\n")
    (tmp_path / "photo.png").write_bytes(b"\x89PNG" + SECRET.encode())
    (tmp_path / "voice.wav").write_bytes(b"RIFF" + SECRET.encode())
    (tmp_path / "blob.bin").write_bytes(b"\0\1\2" + SECRET.encode())
    (tmp_path / "latin.txt").write_bytes(f"{SECRET} \xe9".encode("latin-1"))
    make_docx(tmp_path / "letter.docx")
    make_pdf(tmp_path / "scan.pdf")
    return tmp_path


def test_kinds_come_from_the_suffix():
    from pathlib import Path

    assert [kind_of(Path(name)) for name in ("a.md", "a.py", "a.pdf", "a.png", "a.wav", "a.txt", "a.yaml")] == [
        "markdown",
        "code",
        "document",
        "image",
        "audio",
        "other",
        "code",
    ]


def test_no_card_contains_a_piece_of_the_file(files):
    # every file of the fixture, described with the function and read through the tool at level 2
    rules = merge_layers([{"paths": {"level2": ["**"]}}])
    box = ToolBox(files, rules)
    for file in sorted(files.iterdir()):
        card = "\n".join(describe_file(file)) + "\n" + box.execute("read", {"path": file.name})
        assert "Zelda" not in card and "Quartz" not in card, file.name


def test_the_numbers_of_each_kind(files):
    markdown = describe_file(files / "notes.md")
    assert "kind: markdown" in markdown and "headings: 1" in markdown and "list items: 2" in markdown
    assert "links: 1" in markdown and "code blocks: 1" in markdown and "table rows: 1" in markdown
    assert "language: python" in describe_file(files / "tool.py")
    assert "lines: 2" in describe_file(files / "plain.txt") and "words: 6" in describe_file(files / "plain.txt")
    assert "pages: 1" in describe_file(files / "scan.pdf") and "pages with no text (scanned?): 1" in describe_file(
        files / "scan.pdf"
    )
    assert "words: 5" in describe_file(files / "letter.docx")
    assert "the text in it is not read" in describe_file(files / "photo.png")
    assert "not transcribed" in " ".join(describe_file(files / "voice.wav"))
    assert (
        describe_file(files / "blob.bin")[0] == "kind: binary"
        and describe_file(files / "latin.txt")[0] == "kind: binary"
    )


def test_a_broken_document_is_reported_without_its_bytes(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf " + SECRET.encode())
    (tmp_path / "bad.docx").write_bytes(b"PK" + SECRET.encode())
    for name in ("bad.pdf", "bad.docx"):
        assert describe_file(tmp_path / name)[-1] == "the document cannot be read"
        assert "Zelda" not in "".join(describe_file(tmp_path / name))
    zipfile.is_zipfile(tmp_path / "bad.docx")


def test_ls_names_every_level_2_file_with_a_summary(files):
    box = ToolBox(files, merge_layers([{"paths": {"level2": ["**"]}}]))
    listing = box.execute("ls", {})
    assert "notes.md  (markdown: 12 lines)" in listing and "scan.pdf  (document: 1 pages)" in listing
    assert "letter.docx  (document: 5 words)" in listing and "blob.bin  (binary: 15 bytes)" in listing
    assert summarize_file(files / "plain.txt") == "(text: 2 lines)"


def test_a_level_2_text_file_cannot_be_edited_blind(files):
    box = ToolBox(files, merge_layers([{"paths": {"level2": ["plain.txt"]}}]), lambda *args: True)
    result = box.execute("edit", {"path": "plain.txt", "old_text": "second", "new_text": "third"})
    assert "not visible at this level" in result and "Zelda" not in result
