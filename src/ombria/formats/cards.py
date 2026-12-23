"""What level 2 (structure only) means for every kind of file.

At level 2 the model never gets a value. It gets a card made of numbers and of names that come from the format itself
(the suffix, the columns of a table), and a script that runs on this computer does the work on the real file. This
table is the contract; ``describe_file`` and ``kind_of`` implement it, and the tests check that no content reaches a card.

Kind, by suffix and then by content, with the reader and what the model gets at level 2:

- table (csv, tsv, xlsx, xls), read by ``tables.py``: rows, columns, Table Schema (name, type, format), empty cells.
- tree (json, jsonl, ndjson), read by ``structure.py``: fields, types, how often a field is present, array lengths.
- database (sqlite, sqlite3, db), read by ``structure.py``: tables, columns, types, row counts.
- document (pdf, docx, eml), read here: pages (pdf only), words, characters, pages with no text layer.
- markdown (md, markdown, mdx), read here: lines, words, characters, and the number of headings, list items, links,
  code blocks and table rows.
- code (py, js, ts, sh, sql, yaml, toml, ...), read here: language, lines, blank lines, words, characters.
- text (any other file that is UTF-8), read here: lines, blank lines, words, characters.
- image: size in bytes; the text in it is not read. audio: size in bytes; it is not transcribed.
- binary, or a file too large to be read: size in bytes.

The README has the same table for all four levels. Never in a card: a line, a word, a title, a name of a function, a metadata field, a header of an email. Their numbers
are enough to plan a script, and a name can be a personal datum. What else the model can do with a level 2 file:
``ls`` shows the one-line summary of the card, ``grep`` and ``write``/``edit`` skip or refuse the file, and ``bash`` and
``python`` read it only when the call says ``data=true`` (see ``agent/tools.py``).
"""

import re
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ombria.formats.audio import AUDIO_EXTENSIONS
from ombria.formats.extract import IMAGE_EXTENSIONS, ExtractionError, extract_text

# Files larger than this are only measured, never read, to describe them.
MAX_DESCRIBED_BYTES = 25 * 1024 * 1024

# The suffixes of each kind that this module describes.
DOCUMENT_SUFFIXES = (".pdf", ".docx", ".eml")
MARKDOWN_SUFFIXES = (".md", ".markdown", ".mdx")
CODE_LANGUAGES = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".jsx": "javascript",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".sql": "sql",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "c++",
    ".hpp": "c++",
    ".cs": "c#",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".r": "r",
    ".html": "html",
    ".css": "css",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".ini": "ini",
    ".cfg": "ini",
    ".xml": "xml",
}

# The shapes that are counted in a Markdown file.
HEADING = re.compile(r"^ {0,3}#{1,6}\s", re.MULTILINE)
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s", re.MULTILINE)
LINK = re.compile(r"\[[^\]\n]*\]\([^)\n]*\)")
FENCE = re.compile(r"^\s*(?:```|~~~)", re.MULTILINE)
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)


def kind_of(file: Path) -> str:
    """
    Name the kind of a file from its suffix; plain text and binaries are told apart by ``describe_file``.

    :param file: the file
    :return: ``document``, ``markdown``, ``code``, ``image``, ``audio`` or ``other``
    """
    # the suffix decides, because it is what the user chose when naming the file
    suffix = file.suffix.lower()
    if suffix in DOCUMENT_SUFFIXES:
        return "document"
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in CODE_LANGUAGES:
        return "code"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    return "other"


def describe_file(file: Path) -> list[str]:
    """
    Describe a file that is neither a table nor a tree nor a database: numbers only, never a piece of its content.

    :param file: the file
    :return: the lines of the card
    """
    # a file that is too big is only measured
    kind = kind_of(file)
    size = file.stat().st_size
    lines = [f"kind: {'text' if kind == 'other' else kind}", f"size: {size} bytes"]
    if kind in ("image", "audio"):
        return lines + [f"the {'text in it is not read' if kind == 'image' else 'speech in it is not transcribed'}"]
    if size > MAX_DESCRIBED_BYTES:
        return lines + ["too large to be described"]

    # documents go through their own readers
    if kind == "document":
        return lines + _document_lines(file)

    # everything else is text when it decodes, and a binary when it does not
    data = file.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ["kind: binary", f"size: {size} bytes"]
    if b"\0" in data:
        return ["kind: binary", f"size: {size} bytes"]
    return lines + _text_lines(text, kind, file.suffix.lower())


def _text_lines(text: str, kind: str, suffix: str) -> list[str]:
    """
    Count what a text is made of.

    :param text: the text
    :param kind: ``markdown``, ``code`` or ``other``
    :param suffix: the suffix of the file, in lower case
    :return: the lines of the card; counters only
    """
    # the counts every text has
    rows = text.splitlines()
    lines = [
        f"lines: {len(rows)}",
        f"blank lines: {sum(1 for row in rows if not row.strip())}",
        f"words: {len(text.split())}",
        f"characters: {len(text)}",
    ]

    # a language is named only for the formats that have one by their suffix
    if kind == "code":
        lines.insert(0, f"language: {CODE_LANGUAGES[suffix]}")

    # Markdown has a shape that is worth counting; the titles themselves stay out
    if kind == "markdown":
        lines += [
            f"headings: {len(HEADING.findall(text))}",
            f"list items: {len(LIST_ITEM.findall(text))}",
            f"links: {len(LINK.findall(text))}",
            f"code blocks: {len(FENCE.findall(text)) // 2}",
            f"table rows: {len(TABLE_ROW.findall(text))}",
        ]
    return lines


def _document_lines(file: Path) -> list[str]:
    """
    Count the pages and the words of a document.

    :param file: a pdf, docx or eml file
    :return: the lines of the card; counters only, and no metadata field
    """
    # a PDF is counted page by page, so a scan with no text layer is visible
    suffix = file.suffix.lower()
    lines: list[str] = []
    try:
        if suffix == ".pdf":
            reader = PdfReader(file)
            if reader.is_encrypted:
                return ["the document is encrypted"]
            pages = [(page.extract_text() or "").strip() for page in reader.pages]
            lines.append(f"pages: {len(pages)}")
            lines.append(f"pages with no text (scanned?): {sum(1 for page in pages if not page)}")
            text = "\n".join(pages)
        else:
            text = extract_text(file).text
    except (PyPdfError, ExtractionError, OSError, ValueError):
        return ["the document cannot be read"]
    return lines + [f"words: {len(text.split())}", f"characters: {len(text)}"]


def summarize_file(file: Path) -> str:
    """
    Say in a few words what a level 2 file is, for a listing.

    :param file: the file
    :return: for example ``(markdown: 120 lines)``; an empty text for a file that has no summary
    """
    # the first numbers of the card are enough for a listing
    try:
        card = dict(line.split(": ", 1) for line in describe_file(file) if ": " in line)
    except OSError:
        return ""
    kind = card.get("kind", "")
    if "lines" in card:
        return f"({kind}: {card['lines']} lines)"
    if "pages" in card:
        return f"(document: {card['pages']} pages)"
    if "words" in card:
        return f"({kind}: {card['words']} words)"
    return f"({kind}: {card['size']})" if kind else ""
