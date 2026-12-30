"""Tests for the previews of pictures and PDF files, drawn from files made here with invented content."""

import base64
import struct
import sys
import zipfile
import zlib
from email.message import EmailMessage

import pytest

from ombria.formats.preview import (
    MAX_MODEL_PAGES,
    MAX_MODEL_PIXELS,
    MAX_PAGE_PIXELS,
    MAX_PREVIEW_PIXELS,
    PreviewError,
    pictures_for_model,
    preview_kind,
    render_preview,
)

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


def test_a_picture_for_the_model_loses_what_the_camera_wrote(tmp_path):
    """The place of a photo is in the file on the disk and not in what is sent."""
    # a photo with a place, written by the system
    import Quartz
    from Foundation import NSURL, NSMutableData

    plain, photo = tmp_path / "plain.png", tmp_path / "photo.jpg"
    plain.write_bytes(make_png(4800, 1200))
    source = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(plain)), None)
    place = {Quartz.kCGImagePropertyGPSLatitude: 45.5, Quartz.kCGImagePropertyGPSLatitudeRef: "N"}
    target = Quartz.CGImageDestinationCreateWithURL(NSURL.fileURLWithPath_(str(photo)), "public.jpeg", 1, None)
    Quartz.CGImageDestinationAddImageFromSource(target, source, 0, {Quartz.kCGImagePropertyGPSDictionary: place})
    assert Quartz.CGImageDestinationFinalize(target)

    def properties(content):
        """
        Read what a picture says about itself.

        :param content: the bytes of the picture
        :return: its properties
        """
        data = NSMutableData.dataWithBytes_length_(content, len(content))
        return Quartz.CGImageSourceCopyPropertiesAtIndex(Quartz.CGImageSourceCreateWithData(data, None), 0, None)

    # the same picture, smaller and without the place
    pictures, total = pictures_for_model(photo)
    kind, content = pictures[0].split(",")
    assert total == len(pictures) == 1
    sent = properties(base64.b64decode(content))
    assert "{GPS}" in properties(photo.read_bytes()) and "{GPS}" not in sent
    assert kind == "data:image/jpeg;base64" and sent["PixelWidth"] == MAX_MODEL_PIXELS


def test_the_model_can_see_every_page_a_few_at_a_time(tmp_path):
    """A long PDF is drawn in parts, from the page that is asked."""
    file = tmp_path / "long.pdf"
    make_pdf(file, [(300, 600, 0)] * (MAX_MODEL_PAGES + 2))
    first, total = pictures_for_model(file)
    rest, _ = pictures_for_model(file, MAX_MODEL_PAGES + 1)
    assert (len(first), len(rest), total) == (MAX_MODEL_PAGES, 2, MAX_MODEL_PAGES + 2)

    # a JPEG: a scanned page as a PNG would be too heavy
    kind, content = first[0].split(",")
    (tmp_path / "page.jpg").write_bytes(base64.b64decode(content))
    assert kind == "data:image/jpeg;base64" and render_preview(tmp_path / "page.jpg")["height"] == MAX_PAGE_PIXELS
    with pytest.raises(PreviewError, match="only 12 pages"):
        pictures_for_model(file, 13)


def test_the_model_can_see_the_pictures_inside_a_file(tmp_path):
    """Word, Excel and email files give the pictures they hold; a drawing the system cannot read is left out."""
    # the same picture in each kind of file
    picture = make_png(40, 20)
    for name in ("a.docx", "a.xlsx"):
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            archive.writestr("word/document.xml", "walnut")
            archive.writestr("word/media/image1.png", picture)
            archive.writestr("word/media/image2.emf", b"walnut")
    message = EmailMessage()
    message.set_content("walnut")
    message.add_attachment(picture, maintype="image", subtype="png", filename="photo.png")
    (tmp_path / "a.eml").write_bytes(bytes(message))
    for name in ("a.docx", "a.xlsx", "a.eml"):
        pictures, total = pictures_for_model(tmp_path / name)
        assert total == 1 and pictures[0].startswith("data:image/jpeg;base64,")

    # a text has nothing to see, and a broken file says so
    (tmp_path / "a.txt").write_text("walnut")
    assert pictures_for_model(tmp_path / "a.txt") == ([], 0)
    (tmp_path / "b.docx").write_bytes(b"walnut")
    with pytest.raises(PreviewError, match="cannot be opened"):
        pictures_for_model(tmp_path / "b.docx")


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
