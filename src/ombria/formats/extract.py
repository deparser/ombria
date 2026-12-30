"""Extract plain text or tables from documents (PDF, docx, eml, xlsx, xls) before masking."""

import email
import email.policy
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import ClassVar

import openpyxl
import xlrd
from docx import Document
from pypdf import PdfReader

from ombria.formats.audio import AUDIO_EXTENSIONS, TranscriptionUnavailableError, transcribe
from ombria.formats.ocr import OcrUnavailableError, ocr_image

# limits that keep a single file from flooding memory or the model context
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_PDF_PAGES = 200
MAX_TEXT_CHARS = 1_000_000
MAX_SHEET_ROWS = 100_000

# the line before the text of each page
PDF_PAGE_MARK = "--- page {} ---"

# headers worth keeping in an email: everything else is routing noise
EMAIL_HEADERS = ("From", "To", "Cc", "Date", "Subject")

# extensions grouped by how they are handled
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif"}


class ExtractionError(Exception):
    """Raised when a document cannot be read; the message never contains file contents."""


@dataclass
class ExtractedDocument:
    """
    The result of extracting a document.

    :param kind: the detected format, such as "pdf", "docx", "eml", "xlsx", "xls" or "image"
    :param text: the extracted plain text (empty for tabular or unsupported documents)
    :param tables: rows of cells per sheet name, for tabular (database) documents
    :param warnings: human-readable notes about truncation or missing content
    """

    kind: str
    text: str = ""
    tables: dict[str, list[list[str]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class _HtmlToText(HTMLParser):
    """Collect the visible text of an HTML fragment, ignoring scripts and styles."""

    BLOCK_TAGS: ClassVar[set[str]] = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table"}

    def __init__(self) -> None:
        """
        Create an empty converter.

        :return: nothing
        """
        super().__init__()
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        """
        Start a new line on block tags and skip script and style content.

        :param tag: the tag name
        :param attrs: the tag attributes, unused
        :return: nothing
        """
        # track hidden content and break lines at block boundaries
        if tag in ("script", "style"):
            self._skip_depth += 1
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        """
        Leave hidden content and close block tags.

        :param tag: the tag name
        :return: nothing
        """
        # leave hidden content or break the line
        if tag in ("script", "style"):
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        """
        Keep visible text only.

        :param data: a text node
        :return: nothing
        """
        # store text that is not inside script or style
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    """
    Convert an HTML string to plain text.

    :param html: the HTML source
    :return: the visible text, with one line per block
    """
    # run the parser and drop empty lines
    parser = _HtmlToText()
    parser.feed(html)
    lines = [line.strip() for line in "".join(parser.parts).splitlines()]

    # return the non-empty lines
    return "\n".join(line for line in lines if line)


def _truncate(text: str, warnings: list[str]) -> str:
    """
    Cut a text to the maximum length and record a warning when it was cut.

    :param text: the extracted text
    :param warnings: the warning list to append to
    :return: the possibly shortened text
    """
    # keep the text as is when it fits
    if len(text) <= MAX_TEXT_CHARS:
        return text

    # cut and warn
    warnings.append(f"text truncated to {MAX_TEXT_CHARS} characters")
    return text[:MAX_TEXT_CHARS]


def _extract_pdf(path: Path) -> ExtractedDocument:
    """
    Extract the text of a PDF, one block per page.

    :param path: the PDF file
    :return: the document, with a warning for pages without text
    """
    # open the file and limit the number of pages
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise ExtractionError("the PDF is encrypted")
    document = ExtractedDocument(kind="pdf")
    pages = list(reader.pages)
    if len(pages) > MAX_PDF_PAGES:
        document.warnings.append(f"only the first {MAX_PDF_PAGES} of {len(pages)} pages were read")
        pages = pages[:MAX_PDF_PAGES]

    # read each page and remember the ones with no text layer
    blocks = []
    empty_pages = []
    for number, page in enumerate(pages, start=1):
        page_text = (page.extract_text() or "").strip()
        if not page_text:
            empty_pages.append(number)
        blocks.append(f"{PDF_PAGE_MARK.format(number)}\n{page_text}")
    if empty_pages:
        document.warnings.append(f"no text on pages {empty_pages}: probably scanned, OCR not available yet")

    # join the pages and apply the length limit
    document.text = _truncate("\n\n".join(blocks), document.warnings)
    return document


def _extract_docx(path: Path) -> ExtractedDocument:
    """
    Extract paragraphs and tables of a Word document.

    :param path: the docx file
    :return: the document, with tables rendered as tab-separated lines
    """
    # read paragraphs first
    word = Document(str(path))
    lines = [paragraph.text for paragraph in word.paragraphs if paragraph.text.strip()]

    # append every table as tab-separated rows
    for table in word.tables:
        for row in table.rows:
            lines.append("\t".join(cell.text.strip() for cell in row.cells))

    # join and apply the length limit
    document = ExtractedDocument(kind="docx")
    document.text = _truncate("\n".join(lines), document.warnings)
    return document


def _email_body(message: email.message.EmailMessage) -> str:
    """
    Pick the body of an email, preferring plain text over HTML.

    :param message: the parsed message
    :return: the body as plain text, or an empty string
    """
    # prefer the plain part, fall back to the HTML part
    plain = message.get_body(preferencelist=("plain",))
    if plain is not None:
        return plain.get_content().strip()
    html = message.get_body(preferencelist=("html",))
    if html is not None:
        return html_to_text(html.get_content())

    # no readable body
    return ""


def _extract_eml(path: Path) -> ExtractedDocument:
    """
    Extract the useful headers, the body and the attachment names of an email.

    :param path: the eml file
    :return: the document
    """
    # parse the message with the modern policy
    with path.open("rb") as handle:
        message = email.message_from_binary_file(handle, policy=email.policy.default)

    # keep only the useful headers
    lines = [f"{name}: {message[name]}" for name in EMAIL_HEADERS if message[name]]

    # add the body and the attachment names only
    body = _email_body(message)
    lines.extend(["", body])
    names = [part.get_filename() or "unnamed" for part in message.iter_attachments()]
    if names:
        lines.extend(["", "Attachments: " + ", ".join(names)])

    # join and apply the length limit
    document = ExtractedDocument(kind="eml")
    document.text = _truncate("\n".join(lines).strip(), document.warnings)
    return document


def cell_text(value: object) -> str:
    """
    Convert a spreadsheet cell to a string.

    :param value: the raw cell value
    :return: an empty string for None, otherwise the string form
    """
    # return the string form
    return "" if value is None else str(value)


def _extract_xlsx(path: Path) -> ExtractedDocument:
    """
    Extract every sheet of a workbook as rows of strings.

    :param path: the xlsx file
    :return: the document, with one table per sheet
    """
    # open read-only and with cached values, so formulas are not evaluated
    document = ExtractedDocument(kind="xlsx")
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)

    # read each sheet up to the row limit
    try:
        for sheet in workbook.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                if len(rows) >= MAX_SHEET_ROWS:
                    document.warnings.append(f"sheet '{sheet.title}' truncated to {MAX_SHEET_ROWS} rows")
                    break
                rows.append([cell_text(value) for value in row])
            document.tables[sheet.title] = rows
    finally:
        workbook.close()

    # return the tables
    return document


def _extract_xls(path: Path) -> ExtractedDocument:
    """
    Extract every sheet of a legacy Excel workbook as rows of strings.

    :param path: the xls file
    :return: the document, with one table per sheet
    """
    # open the workbook without loading macros or external data
    document = ExtractedDocument(kind="xls")
    workbook = xlrd.open_workbook(path)

    # read each sheet up to the row limit
    for sheet in workbook.sheets():
        row_count = min(sheet.nrows, MAX_SHEET_ROWS)
        if sheet.nrows > MAX_SHEET_ROWS:
            document.warnings.append(f"sheet '{sheet.name}' truncated to {MAX_SHEET_ROWS} rows")
        document.tables[sheet.name] = [
            [cell_text(value) for value in sheet.row_values(index)] for index in range(row_count)
        ]

    # return the tables
    return document


def _extract_image(path: Path) -> ExtractedDocument:
    """
    Read the text of an image with the local OCR.

    :param path: the image
    :return: the document; when OCR is not available the text is empty and a warning says why
    """
    # a missing OCR is not an error: the file is simply not readable yet
    try:
        text = ocr_image(path)
    except OcrUnavailableError as error:
        return ExtractedDocument(kind="image", warnings=[f"OCR not available: {error}"])
    warnings = [] if text else ["no text found in the image"]
    return ExtractedDocument(kind="image", text=text, warnings=warnings)


def _extract_audio(path: Path) -> ExtractedDocument:
    """
    Transcribe an audio file with the local speech model.

    :param path: the audio file
    :return: the document; when transcription is not available the text is empty and a warning says why
    """
    # a missing model is reported with the way to install it
    try:
        text = transcribe(path)
    except TranscriptionUnavailableError as error:
        return ExtractedDocument(kind="audio", warnings=[str(error)])
    return ExtractedDocument(kind="audio", text=text, warnings=[] if text else ["no speech found"])


# extractors by lowercase extension
_EXTRACTORS = {
    ".pdf": _extract_pdf,
    ".docx": _extract_docx,
    ".eml": _extract_eml,
    ".xlsx": _extract_xlsx,
    ".xls": _extract_xls,
}


def extract_text(path: str | Path) -> ExtractedDocument:
    """
    Extract the content of a document, choosing the reader from the file extension.

    :param path: the file to read
    :return: the extracted document; unsupported formats come back empty with a warning
    :raises ExtractionError: when the file is missing, too large or cannot be parsed
    """
    # check that the file exists and is not too large
    file_path = Path(path)
    if not file_path.is_file():
        raise ExtractionError("file not found")
    if file_path.stat().st_size > MAX_FILE_BYTES:
        raise ExtractionError(f"file larger than {MAX_FILE_BYTES} bytes")

    # images and unknown formats are reported, not read
    extension = file_path.suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        return _extract_image(file_path)
    if extension in AUDIO_EXTENSIONS:
        return _extract_audio(file_path)
    extractor = _EXTRACTORS.get(extension)
    if extractor is None:
        return ExtractedDocument(kind="unknown", warnings=[f"unsupported format '{extension}'"])

    # run the extractor and hide parser messages, which may quote file contents
    try:
        return extractor(file_path)
    except ExtractionError:
        raise
    except Exception as error:  # noqa: BLE001 - any parser failure becomes ExtractionError
        raise ExtractionError(f"cannot read the {extension[1:]} file ({type(error).__name__})") from None
