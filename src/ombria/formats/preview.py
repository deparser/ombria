"""Draw a picture or a page of a PDF for the window of the app, with the frameworks of macOS. Nothing leaves the machine."""

import base64
import sys
from pathlib import Path
from typing import Any

from ombria.formats.extract import IMAGE_EXTENSIONS

# the pictures the system can draw; the formats of a phone are only shown, no other part of the program reads them
PICTURE_SUFFIXES = frozenset({*IMAGE_EXTENSIONS, ".heic", ".heif"})
PDF_SUFFIX = ".pdf"

# the longest side of a picture and of a page, in pixels: sharp on a dense screen, and quick to send to the window
MAX_PREVIEW_PIXELS = 2400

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
    if suffix in PICTURE_SUFFIXES:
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
    # the frameworks exist only on macOS, and are imported here so other systems can still import this module
    if sys.platform != "darwin":
        raise PreviewError("the preview needs macOS")
    try:
        import objc
        import Quartz
        from Foundation import NSURL
    except ImportError as error:
        raise PreviewError("the preview needs the pyobjc Quartz package") from error

    # the objects of the system are released at once, not when the thread ends
    kind = preview_kind(path)
    if not kind:
        raise PreviewError("there is no preview for this format")
    with objc.autorelease_pool():
        url = NSURL.fileURLWithPath_(str(path))
        if kind == "pdf":
            drawn, pages = _draw_page(Quartz, url, page)
        else:
            drawn, pages = _draw_picture(Quartz, url), 1
        size = {"width": Quartz.CGImageGetWidth(drawn), "height": Quartz.CGImageGetHeight(drawn), "pages": pages}

        # an animation keeps its own bytes, everything else is encoded again
        if path.suffix.lower() == ANIMATED_SUFFIX and path.stat().st_size <= MAX_ANIMATED_BYTES:
            return {"image": _data_url("image/gif", path.read_bytes()), **size}
        return {"image": _encode(Quartz, drawn, lossless=kind == "pdf"), **size}


def _draw_picture(quartz: Any, url: Any) -> Any:
    """
    Read a picture, turned as the camera held it and no larger than ``MAX_PREVIEW_PIXELS``.

    :param quartz: the Quartz module
    :param url: the file
    :return: the drawn picture
    :raises PreviewError: if the file is not a picture the system can read
    """
    # the system reduces a huge picture while it decodes it, so its full size is never in memory
    source = quartz.CGImageSourceCreateWithURL(url, None)
    options = {
        quartz.kCGImageSourceCreateThumbnailFromImageAlways: True,
        quartz.kCGImageSourceCreateThumbnailWithTransform: True,
        quartz.kCGImageSourceThumbnailMaxPixelSize: MAX_PREVIEW_PIXELS,
    }
    drawn = quartz.CGImageSourceCreateThumbnailAtIndex(source, 0, options) if source else None
    if drawn is None:
        raise PreviewError("this picture cannot be read")
    return drawn


def _draw_page(quartz: Any, url: Any, page: int) -> tuple[Any, int]:
    """
    Draw one page of a PDF on white, with its notes and filled forms.

    :param quartz: the Quartz module
    :param url: the file
    :param page: the page, counted from 0
    :return: the drawn page and the number of pages
    :raises PreviewError: if the file cannot be read, has a password or has no such page
    """
    # a file with a password has no page to show
    document = quartz.PDFDocument.alloc().initWithURL_(url)
    if document is None:
        raise PreviewError("this PDF cannot be read")
    if document.isLocked():
        raise PreviewError("this PDF is protected by a password")
    pages = document.pageCount()
    if not 0 <= page < pages:
        raise PreviewError("this page does not exist")

    # the size of the page as it is read, which is on its side when the page is turned
    sheet = document.pageAtIndex_(page)
    box = sheet.boundsForBox_(quartz.kPDFDisplayBoxCropBox)
    width, height = box.size.width, box.size.height
    if sheet.rotation() % 180:
        width, height = height, width
    if width <= 0 or height <= 0:
        raise PreviewError("this page cannot be drawn")

    # draw it on a white sheet, scaled to the size of the preview
    scale = MAX_PREVIEW_PIXELS / max(width, height)
    size = max(1, round(width * scale)), max(1, round(height * scale))
    space = quartz.CGColorSpaceCreateDeviceRGB()
    context = quartz.CGBitmapContextCreate(None, *size, 8, 0, space, quartz.kCGImageAlphaPremultipliedLast)
    if context is None:
        raise PreviewError("this page cannot be drawn")
    quartz.CGContextSetRGBFillColor(context, 1, 1, 1, 1)
    quartz.CGContextFillRect(context, quartz.CGRectMake(0, 0, *size))
    quartz.CGContextScaleCTM(context, scale, scale)
    sheet.drawWithBox_toContext_(quartz.kPDFDisplayBoxCropBox, context)
    return quartz.CGBitmapContextCreateImage(context), pages


def _encode(quartz: Any, drawn: Any, lossless: bool) -> str:
    """
    Encode a drawn picture for the window.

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
