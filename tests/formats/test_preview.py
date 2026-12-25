"""Tests for the previews of pictures and PDF files, drawn from files made here with invented content."""

import base64
import struct
import sys
import zlib

import pytest

from ombria.formats.preview import MAX_PREVIEW_PIXELS, PreviewError, preview_kind, render_preview

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the preview needs macOS")


def make_png(width, height):
    """
    Write a red picture as a PNG, without any library.

    :param width: the width in pixels
    :param height: the height in pixels
    :return: the bytes of the file
    """

    # each chunk has its length, its name, its content and a checksum
    def chunk(name, content):
        return struct.pack(">I", len(content)) + name + content + struct.pack(">I", zlib.crc32(name + content))

    rows = (b"\0" + b"\xff\0\0" * width) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def make_pdf(path, sizes, password=""):
    """
    Write a PDF with empty pages.

    :param path: the file to write
    :param sizes: width, height and rotation of each page
    :param password: the password, or an empty text for none
    :return: nothing
    """
    # one page for each size
    from pypdf import PdfWriter

    writer = PdfWriter()
    for width, height, rotation in sizes:
        writer.add_blank_page(width, height).rotate(rotation)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    writer.write(path)


def test_kinds_come_from_the_extension(tmp_path):
    """Pictures and PDF files have a preview, whatever the case of the extension, and other files have none."""
    # no file is read
    names = {"a.PNG": "image", "b.heic": "image", "c.pdf": "pdf", "d.docx": "", "e": "", "f.svg": ""}
    assert {name: preview_kind(tmp_path / name) for name in names} == names


def test_a_picture_is_drawn_and_a_large_one_is_reduced(tmp_path):
    """A small picture keeps its size, a large one is reduced with its shape."""
    # an opaque picture becomes a JPEG
    small, large = tmp_path / "small.png", tmp_path / "large.png"
    small.write_bytes(make_png(40, 20))
    large.write_bytes(make_png(4800, 1200))
    drawn = render_preview(small)
    assert (drawn["width"], drawn["height"], drawn["pages"]) == (40, 20, 1)
    kind, content = drawn["image"].split(",")
    assert kind == "data:image/jpeg;base64" and base64.b64decode(content).startswith(b"\xff\xd8")
    drawn = render_preview(large)
    assert (drawn["width"], drawn["height"]) == (MAX_PREVIEW_PIXELS, MAX_PREVIEW_PIXELS // 4)


def test_pages_of_a_pdf_keep_their_shape_and_rotation(tmp_path):
    """Each page is drawn by its number, and a turned page is drawn on its side."""
    # an upright page and the same page turned
    file = tmp_path / "scan.pdf"
    make_pdf(file, [(300, 600, 0), (300, 600, 90)])
    first, second = render_preview(file, 0), render_preview(file, 1)
    assert first["pages"] == 2 and first["image"].startswith("data:image/png;base64,")
    assert first["height"] == 2 * first["width"] and second["width"] == 2 * second["height"]
    with pytest.raises(PreviewError, match="does not exist"):
        render_preview(file, 2)


def test_what_cannot_be_drawn_says_why(tmp_path):
    """A broken file, a password and a format with no preview raise, with no content in the message."""
    # each has its own message
    (tmp_path / "a.png").write_bytes(b"walnut")
    (tmp_path / "a.pdf").write_bytes(b"walnut")
    (tmp_path / "a.txt").write_text("walnut")
    make_pdf(tmp_path / "locked.pdf", [(300, 600, 0)], password="invented")
    for name, reason in {"a.png": "read", "a.pdf": "read", "locked.pdf": "password", "a.txt": "no preview"}.items():
        with pytest.raises(PreviewError, match=reason) as caught:
            render_preview(tmp_path / name)
        assert "walnut" not in str(caught.value)
