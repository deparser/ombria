"""
Draw a picture or a page of a PDF with the frameworks of macOS, for the window of the app or for the model.

Nothing leaves the machine from here: whether a picture may go to the model is decided by the level of the file.
"""

import base64
import email
import email.policy
import sys
import zipfile
from pathlib import Path
from typing import Any

from ombria.formats.extract import IMAGE_EXTENSIONS, MAX_FILE_BYTES

PDF_SUFFIX = ".pdf"

# files that can hold pictures: the Office ones are zip archives that keep them in a folder of this name
OFFICE_SUFFIXES = (".docx", ".xlsx")
OFFICE_PICTURES = "/media/"
EMAIL_SUFFIX = ".eml"

# a picture that can have pages, like the ones a scanner writes
PAGED_SUFFIXES = (".tif", ".tiff")

# the longest side of a picture and of a page, in pixels: sharp on a dense screen, and quick to send to the window
MAX_PREVIEW_PIXELS = 2400

# the longest side of a picture for the model: small writing stays readable, and every service takes this size
MAX_MODEL_PIXELS = 2000

# a page needs less than a photo to be readable, and there can be many: how large, and how many at a time
MAX_PAGE_PIXELS = 1600
MAX_MODEL_PAGES = 10

# an animated picture is passed as it is, because drawing it would keep only its first frame
ANIMATED_SUFFIX = ".gif"
MAX_ANIMATED_BYTES = 10_000_000


class PreviewError(Exception):
    """A preview could not be drawn. The message never contains file contents."""


def preview_kind(path: Path) -> str:
    """
    Tell how a file can be shown, from its extension only.

    :param path: the file
    :return: ``image``, ``pdf``, or an empty text when there is no preview for this format
    """
    # the content is not read here
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    return "pdf" if suffix == PDF_SUFFIX else ""


def render_preview(path: Path, page: int = 0) -> dict[str, Any]:
    """
    Draw a picture, or one page of a PDF.

    :param path: the file
    :param page: the page of a PDF, counted from 0; a picture has only page 0
    :return: ``image`` (a ``data:`` URL), ``width`` and ``height`` in pixels, and ``pages``
    :raises PreviewError: if the format has no preview, the file cannot be read or the page does not exist
    """
    # the objects of the system are released at once, not when the thread ends
    objc, Quartz, NSURL = _frameworks()
    kind = preview_kind(path)
    if not kind:
        raise PreviewError("there is no preview for this format")
    with objc.autorelease_pool():
        url = NSURL.fileURLWithPath_(str(path))
        if kind == "pdf":
            document = _open_pdf(Quartz, url)
            drawn, pages = _draw_page(Quartz, document, page), document.pageCount()
        else:
            drawn, pages = _draw_picture(Quartz, Quartz.CGImageSourceCreateWithURL(url, None)), 1
        size = {"width": Quartz.CGImageGetWidth(drawn), "height": Quartz.CGImageGetHeight(drawn), "pages": pages}

        # an animation keeps its own bytes, everything else is encoded again
        if path.suffix.lower() == ANIMATED_SUFFIX and path.stat().st_size <= MAX_ANIMATED_BYTES:
            return {"image": _data_url("image/gif", path.read_bytes()), **size}
        return {"image": _encode(Quartz, drawn, lossless=kind == "pdf"), **size}


def pictures_for_model(path: Path, start: int = 1) -> tuple[list[str], int]:
    """
    Draw what can be seen in a file, to send it to the model: a picture, the pages of a PDF, or the pictures inside a
    document or an email. Only what can be seen is kept: the place, the time and the device that a camera writes in a
    picture are not in the new one.

    :param path: the file
    :param start: the first page or picture to draw, counted from 1
    :return: at most ``MAX_MODEL_PAGES`` pictures as ``data:`` URLs, and how many the file has; none for other formats
    :raises PreviewError: if the file cannot be read or has no such page
    """
    # an animated picture is sent as its first frame
    objc, quartz, url_class = _frameworks()
    with objc.autorelease_pool():
        url = url_class.fileURLWithPath_(str(path))
        kind = preview_kind(path)
        if kind == "pdf":
            document = _open_pdf(quartz, url)
            total = document.pageCount()
        else:
            whole = [quartz.CGImageSourceCreateWithURL(url, None)] if kind else _pictures_inside(quartz, path)
            paged = path.suffix.lower() in PAGED_SUFFIXES
            frames = [
                (source, index)
                for source in whole
                for index in range(quartz.CGImageSourceGetCount(source) if source and paged else 1)
            ]
            total = len(frames)

        # one after the other, from the one that was asked
        if total and not 1 <= start <= total:
            raise PreviewError(f"it has only {total} pages")
        pictures = []
        for index in range(start - 1, min(start - 1 + MAX_MODEL_PAGES, total)):
            if kind == "pdf":
                drawn = _draw_page(quartz, document, index, MAX_PAGE_PIXELS)
            else:
                drawn = _draw_picture(quartz, *frames[index], MAX_MODEL_PIXELS)
            pictures.append(_encode(quartz, drawn, lossless=False))
        return pictures, total


def _pictures_inside(quartz: Any, path: Path) -> list[Any]:
    """
    Find the pictures inside a document or an email.

    :param quartz: the Quartz module
    :param path: the file
    :return: the pictures the system can read, in the order of the file; none for other formats
    :raises PreviewError: if the file cannot be opened
    """
    # the bytes of each picture; nothing is written on the disk
    suffix = path.suffix.lower()
    found: list[bytes] = []
    try:
        if suffix in OFFICE_SUFFIXES:
            with zipfile.ZipFile(path) as archive:
                items = [item for item in archive.infolist() if OFFICE_PICTURES in item.filename]
                found = [archive.read(item) for item in items if item.file_size <= MAX_FILE_BYTES]
        elif suffix == EMAIL_SUFFIX:
            message = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
            parts = [part for part in message.walk() if part.get_content_maintype() == "image"]
            found = [part.get_payload(decode=True) or b"" for part in parts]
    except (OSError, zipfile.BadZipFile, ValueError) as error:
        raise PreviewError("this file cannot be opened") from error

    # a drawing the system does not know, like a Windows one, is left out
    from Foundation import NSData

    sources = [
        quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(content, len(content)), None)
        for content in found
    ]
    return [source for source in sources if source and quartz.CGImageSourceGetCount(source)]


def _frameworks() -> tuple[Any, Any, Any]:
    """
    Load the frameworks of the system.

    :return: the ``objc`` and ``Quartz`` modules, and the ``NSURL`` class
    :raises PreviewError: if this computer does not have them
    """
    # they exist only on macOS, and are imported here so other systems can still import this module
    if sys.platform != "darwin":
        raise PreviewError("the preview needs macOS")
    try:
        import objc
        import Quartz
        from Foundation import NSURL
    except ImportError as error:
        raise PreviewError("the preview needs the pyobjc Quartz package") from error
    return objc, Quartz, NSURL


def _draw_picture(quartz: Any, source: Any, index: int = 0, max_pixels: int = MAX_PREVIEW_PIXELS) -> Any:
    """
    Read a picture, turned as the camera held it.

    :param quartz: the Quartz module
    :param source: the opened picture, or None when it could not be opened
    :param index: which one to read, in a file with many
    :param max_pixels: the longest side it may have
    :return: the drawn picture
    :raises PreviewError: if the file is not a picture the system can read
    """
    # the system reduces a huge picture while it decodes it, so its full size is never in memory
    options = {
        quartz.kCGImageSourceCreateThumbnailFromImageAlways: True,
        quartz.kCGImageSourceCreateThumbnailWithTransform: True,
        quartz.kCGImageSourceThumbnailMaxPixelSize: max_pixels,
    }
    drawn = quartz.CGImageSourceCreateThumbnailAtIndex(source, index, options) if source else None
    if drawn is None:
        raise PreviewError("this picture cannot be read")
    return drawn


def _open_pdf(quartz: Any, url: Any) -> Any:
    """
    Open a PDF.

    :param quartz: the Quartz module
    :param url: the file
    :return: the document
    :raises PreviewError: if the file cannot be read or has a password
    """
    # a file with a password has no page to show
    document = quartz.PDFDocument.alloc().initWithURL_(url)
    if document is None:
        raise PreviewError("this PDF cannot be read")
    if document.isLocked():
        raise PreviewError("this PDF is protected by a password")
    return document


def _draw_page(quartz: Any, document: Any, page: int, max_pixels: int = MAX_PREVIEW_PIXELS) -> Any:
    """
    Draw one page of a PDF on white, with its notes and filled forms.

    :param quartz: the Quartz module
    :param document: the opened PDF
    :param page: the page, counted from 0
    :param max_pixels: the longest side of the drawing
    :return: the drawn page
    :raises PreviewError: if there is no such page or it cannot be drawn
    """
    if not 0 <= page < document.pageCount():
        raise PreviewError("this page does not exist")

    # the size of the page as it is read, which is on its side when the page is turned
    sheet = document.pageAtIndex_(page)
    box = sheet.boundsForBox_(quartz.kPDFDisplayBoxCropBox)
    width, height = box.size.width, box.size.height
    if sheet.rotation() % 180:
        width, height = height, width
    if width <= 0 or height <= 0:
        raise PreviewError("this page cannot be drawn")

    # draw it on a white sheet, scaled to the size that was asked
    scale = max_pixels / max(width, height)
    size = max(1, round(width * scale)), max(1, round(height * scale))
    space = quartz.CGColorSpaceCreateDeviceRGB()
    context = quartz.CGBitmapContextCreate(None, *size, 8, 0, space, quartz.kCGImageAlphaNoneSkipLast)
    if context is None:
        raise PreviewError("this page cannot be drawn")
    quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    quartz.CGContextFillRect(context, quartz.CGRectMake(0, 0, *size))
    quartz.CGContextScaleCTM(context, scale, scale)
    sheet.drawWithBox_toContext_(quartz.kPDFDisplayBoxCropBox, context)
    return quartz.CGBitmapContextCreateImage(context)


def _encode(quartz: Any, drawn: Any, lossless: bool) -> str:
    """
    Encode a drawn picture.

    :param quartz: the Quartz module
    :param drawn: the picture
    :param lossless: true for text, which must stay sharp
    :return: a ``data:`` URL, a PNG when it must be exact or has transparent parts, else a smaller JPEG
    :raises PreviewError: if the system cannot encode it
    """
    # a JPEG has no transparent parts, so a picture that has them stays a PNG
    from Foundation import NSMutableData

    opaque = (quartz.kCGImageAlphaNone, quartz.kCGImageAlphaNoneSkipFirst, quartz.kCGImageAlphaNoneSkipLast)
    exact = lossless or quartz.CGImageGetAlphaInfo(drawn) not in opaque
    data = NSMutableData.data()
    target = quartz.CGImageDestinationCreateWithData(data, "public.png" if exact else "public.jpeg", 1, None)
    quartz.CGImageDestinationAddImage(target, drawn, {quartz.kCGImageDestinationLossyCompressionQuality: 0.85})
    if not quartz.CGImageDestinationFinalize(target):
        raise PreviewError("the preview cannot be drawn")
    return _data_url("image/png" if exact else "image/jpeg", bytes(data))


def _data_url(mime: str, content: bytes) -> str:
    """
    Write bytes as an address the page can show without reading any file.

    :param mime: the type of the content
    :param content: the bytes
    :return: the ``data:`` URL
    """
    # base64, as the page expects
    return f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
