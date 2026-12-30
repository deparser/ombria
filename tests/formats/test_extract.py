"""Tests for the document text extraction."""

import email.message
import sys

import openpyxl
import pytest
from docx import Document

from ombria.formats import extract
from ombria.formats.extract import ExtractionError, extract_text
from ombria.formats.ocr import OCR_ATTEMPTS, OcrUnavailableError, TextBox, arrange, ocr_image
from tests.conftest import build_pdf


def test_pdf_pages_and_empty_page_warning(tmp_path):
    """A PDF yields page-separated text and a warning for a page without text."""
    # write a two-page PDF where the second page is empty
    path = tmp_path / "doc.pdf"
    path.write_bytes(build_pdf(["Mario Rossi", ""]))

    # extract and check text and warning
    result = extract_text(path)
    assert result.kind == "pdf"
    assert "--- page 1 ---" in result.text
    assert "Mario Rossi" in result.text
    assert any("[2]" in warning and "OCR" in warning for warning in result.warnings)


def test_pdf_page_limit(tmp_path, monkeypatch):
    """Pages beyond the limit are skipped with a warning."""
    # lower the limit and read a three-page PDF
    monkeypatch.setattr(extract, "MAX_PDF_PAGES", 2)
    path = tmp_path / "doc.pdf"
    path.write_bytes(build_pdf(["one", "two", "three"]))

    # only two pages remain
    result = extract_text(path)
    assert "three" not in result.text
    assert any("first 2 of 3" in warning for warning in result.warnings)


def test_docx_paragraphs_and_tables(tmp_path):
    """A docx yields paragraphs and tab-separated table rows."""
    # build a document with a paragraph and a table
    path = tmp_path / "doc.docx"
    word = Document()
    word.add_paragraph("Contract for Mario Rossi")
    table = word.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "IBAN"
    table.rows[0].cells[1].text = "IT60X0542811101000000123456"
    word.save(path)

    # check the text
    result = extract_text(path)
    assert result.kind == "docx"
    assert "Contract for Mario Rossi" in result.text
    assert "IBAN\tIT60X0542811101000000123456" in result.text


def test_eml_keeps_useful_headers_and_attachment_names(tmp_path):
    """An eml keeps From/To/Subject and the plain body, drops routing headers and lists attachments."""
    # build a message with noise headers and an attachment
    message = email.message.EmailMessage()
    message["From"] = "mario.rossi@example.com"
    message["To"] = "anna.bianchi@example.com"
    message["Subject"] = "Invoice"
    message["Received"] = "from mx.example.com by relay.example.com"
    message["Message-ID"] = "<abc123@example.com>"
    message.set_content("Hello Anna, the invoice is attached.")
    message.add_attachment(b"data", maintype="application", subtype="pdf", filename="invoice.pdf")
    path = tmp_path / "mail.eml"
    path.write_bytes(bytes(message))

    # check what is kept and what is dropped
    result = extract_text(path)
    assert "From: mario.rossi@example.com" in result.text
    assert "Subject: Invoice" in result.text
    assert "the invoice is attached" in result.text
    assert "Attachments: invoice.pdf" in result.text
    assert "Received" not in result.text
    assert "Message-ID" not in result.text


def test_eml_html_body_converted(tmp_path):
    """An eml with only an HTML body is converted to text without scripts."""
    # build an HTML-only message
    message = email.message.EmailMessage()
    message["From"] = "mario.rossi@example.com"
    message.set_content("<html><script>evil()</script><p>Hello <b>Anna</b></p><p>Bye</p></html>", subtype="html")
    path = tmp_path / "mail.eml"
    path.write_bytes(bytes(message))

    # check the conversion
    result = extract_text(path)
    assert "Hello Anna" in result.text
    assert "evil" not in result.text


def test_xlsx_tables_as_rows(tmp_path):
    """An xlsx yields one table per sheet with string cells."""
    # build a workbook with two sheets
    path = tmp_path / "data.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.title = "People"
    workbook.active.append(["name", "age"])
    workbook.active.append(["Mario Rossi", 42])
    workbook.create_sheet("Empty")
    workbook.save(path)

    # check the tables and that no text is produced
    result = extract_text(path)
    assert result.kind == "xlsx"
    assert result.tables["People"] == [["name", "age"], ["Mario Rossi", "42"]]
    assert result.tables["Empty"] == []
    assert result.text == ""


def test_xlsx_row_limit(tmp_path, monkeypatch):
    """Rows beyond the limit are dropped with a warning."""
    # lower the limit and write three rows
    monkeypatch.setattr(extract, "MAX_SHEET_ROWS", 2)
    path = tmp_path / "data.xlsx"
    workbook = openpyxl.Workbook()
    for value in (1, 2, 3):
        workbook.active.append([value])
    workbook.save(path)

    # only two rows remain
    result = extract_text(path)
    assert len(result.tables["Sheet"]) == 2
    assert any("truncated" in warning for warning in result.warnings)


def test_text_truncation(tmp_path, monkeypatch):
    """A long text is cut with a warning."""
    # lower the limit and extract a long docx
    monkeypatch.setattr(extract, "MAX_TEXT_CHARS", 10)
    path = tmp_path / "doc.docx"
    word = Document()
    word.add_paragraph("x" * 50)
    word.save(path)

    # check the cut
    result = extract_text(path)
    assert len(result.text) == 10
    assert any("truncated" in warning for warning in result.warnings)


def test_audio_without_the_speech_model_says_how_to_install_it(tmp_path):
    """Transcription never downloads anything by itself."""
    path = tmp_path / "note.m4a"
    path.write_bytes(b"not really audio")
    result = extract_text(path)
    assert result.kind == "audio" and result.text == "" and result.warnings


def test_unknown_extension_warns(tmp_path):
    """An unknown extension returns an empty document with a warning."""
    # extract an unknown format
    path = tmp_path / "file.xyz"
    path.write_text("hello")
    result = extract_text(path)
    assert result.text == ""
    assert "unsupported" in result.warnings[0]


def test_errors_do_not_leak_contents(tmp_path):
    """A corrupt file raises ExtractionError whose message has no file contents."""
    # write a corrupt docx containing a secret-looking marker
    path = tmp_path / "bad.docx"
    path.write_bytes(b"SECRET-MARKER not a zip")

    # the error names the exception type only
    with pytest.raises(ExtractionError) as error:
        extract_text(path)
    assert "SECRET-MARKER" not in str(error.value)


def test_missing_and_oversized_files(tmp_path, monkeypatch):
    """Missing and oversized files raise ExtractionError."""
    # a missing file
    with pytest.raises(ExtractionError):
        extract_text(tmp_path / "nope.pdf")

    # an oversized file
    monkeypatch.setattr(extract, "MAX_FILE_BYTES", 3)
    path = tmp_path / "big.pdf"
    path.write_bytes(b"12345")
    with pytest.raises(ExtractionError):
        extract_text(path)


def test_the_words_of_an_image_keep_their_rows_and_columns():
    """A form stays readable: each value on the row of its label and under the title of its column."""
    # out of order, with small differences in height as in a photo taken by hand
    boxes = [
        TextBox("7,25", 0.72, 0.08, 0.31, 0.04),
        TextBox("Left", 0.70, 0.08, 0.20, 0.02),
        TextBox("Reading", 0.10, 0.14, 0.32, 0.02),
        TextBox("Right", 0.40, 0.10, 0.205, 0.02),
        TextBox("3,50", 0.41, 0.08, 0.30, 0.04),
        TextBox("Signed", 0.11, 0.12, 0.60, 0.02),
    ]
    header, values, signature = arrange(boxes).split("\n")
    assert header.split() == ["Right", "Left"] and values.split() == ["Reading", "3,50", "7,25"]
    assert abs(header.index("Right") - values.index("3,50")) <= 1
    assert abs(header.index("Left") - values.index("7,25")) <= 1

    # what is nearly at the edge is at the edge, and pieces that are too long for their place never touch
    assert signature == "Signed"
    assert arrange([TextBox("a" * 300, 0.0, 0.5, 0.1, 0.1), TextBox("b", 0.5, 0.1, 0.1, 0.1)]) == "a" * 300 + "  b"
    assert arrange([]) == ""


@pytest.mark.skipif(sys.platform != "darwin", reason="OCR uses the macOS Vision framework")
def test_image_text_is_read_locally(tmp_path):
    """A picture of two rows of text comes back as text, each row on its line (fictional content)."""
    # draw the text into a png with the system drawing library
    from AppKit import (
        NSBitmapImageRep,
        NSColor,
        NSFont,
        NSFontAttributeName,
        NSForegroundColorAttributeName,
        NSImage,
        NSPNGFileType,
        NSRectFill,
        NSString,
    )
    from Foundation import NSMakeRect, NSMakeSize

    image = NSImage.alloc().initWithSize_(NSMakeSize(900, 200))
    image.lockFocus()
    NSColor.whiteColor().set()
    NSRectFill(NSMakeRect(0, 0, 900, 200))
    attributes = {
        NSFontAttributeName: NSFont.systemFontOfSize_(40),
        NSForegroundColorAttributeName: NSColor.blackColor(),
    }
    for text, place in {"Totale": (20, 40), "45,90": (600, 40), "Pane": (20, 120), "3,20": (600, 120)}.items():
        NSString.stringWithString_(text).drawAtPoint_withAttributes_(place, attributes)
    bitmap = NSBitmapImageRep.alloc().initWithFocusedViewRect_(NSMakeRect(0, 0, 900, 200))
    image.unlockFocus()
    path = tmp_path / "receipt.png"
    bitmap.representationUsingType_properties_(NSPNGFileType, {}).writeToFile_atomically_(str(path), True)

    # the text is extracted and no warning is needed
    result = extract_text(path)
    assert [line.split() for line in result.text.split("\n")] == [["Pane", "3,20"], ["Totale", "45,90"]]
    assert result.warnings == []


def test_audio_is_transcribed_with_a_local_model(tmp_path, monkeypatch):
    """The transcription is joined by lines; a fake model stands in for the real one."""
    # a fake package with one segment per sentence
    import types

    class Segment:
        def __init__(self, text):
            self.text = text

    class FakeModel:
        def __init__(self, *args, **kwargs):
            assert kwargs["local_files_only"] is True

        def transcribe(self, path, **kwargs):
            return [Segment(" Prima frase. "), Segment(""), Segment("Seconda frase.")], None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    path = tmp_path / "note.m4a"
    path.write_bytes(b"fake")
    result = extract_text(path)
    assert result.kind == "audio" and result.text == "Prima frase.\nSeconda frase."


@pytest.mark.parametrize("failures", [1, OCR_ATTEMPTS])
def test_a_picture_that_fails_once_is_read_again(monkeypatch, tmp_path, failures):
    """The reader of the system can fail at its first use; a picture that keeps failing is reported."""
    vision = pytest.importorskip("Vision")
    tries = []

    class Handler:
        """A reader that fails the first times and then finds no text."""

        alloc = classmethod(lambda cls: cls())

        def initWithURL_options_(self, url, options):
            """
            Take the picture.

            :param url: the picture
            :param options: not used
            :return: the reader
            """
            return self

        def performRequests_error_(self, requests, error):
            """
            Count the try.

            :param requests: not used
            :param error: not used
            :return: whether it worked, and the error
            """
            tries.append(1)
            return len(tries) > failures, None

    # one failure is not seen; more than that is an error
    monkeypatch.setattr(vision, "VNImageRequestHandler", Handler)
    if failures < OCR_ATTEMPTS:
        assert ocr_image(tmp_path / "a.png") == ""
    else:
        with pytest.raises(OcrUnavailableError):
            ocr_image(tmp_path / "a.png")
    assert len(tries) == OCR_ATTEMPTS
