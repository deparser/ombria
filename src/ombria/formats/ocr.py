"""Read the text of an image on this computer, with the macOS Vision framework. Nothing leaves the machine."""

import sys
from dataclasses import dataclass
from pathlib import Path

# the languages tried, in order of preference; Vision ignores the ones the system does not know
OCR_LANGUAGES = ["it-IT", "en-US"]

# the most characters a line of the page is wide: small print on a wide photo does not push the columns further apart
MAX_COLUMNS = 160

# how many times a picture is tried before saying that it cannot be read
OCR_ATTEMPTS = 2

# a piece that starts this few characters from the left edge starts at the edge: photos are never perfectly straight
EDGE_COLUMNS = 3


class OcrUnavailableError(Exception):
    """Raised when this computer cannot run OCR; the message never contains file contents."""


@dataclass(frozen=True)
class TextBox:
    """
    A piece of text with its place, as fractions of the image from its top left corner.

    :ivar text: the text, never more than one line
    :ivar left: where it starts
    :ivar width: how wide it is
    :ivar top: where its upper edge is
    :ivar height: how tall it is
    """

    text: str
    left: float
    width: float
    top: float
    height: float


def arrange(boxes: list[TextBox]) -> str:
    """
    Write the pieces of text of an image the way they stand in it: a row on one line, a column under its title.

    Without this the cells of a table or of a form come one under the other, and nobody can tell what they belong to.

    :param boxes: the pieces of text, in any order
    :return: the lines, with spaces that keep the columns
    """
    # a piece is on the row of the one before when at least half of the smaller of the two is at the same height
    rows: list[list[TextBox]] = []
    for box in sorted(boxes, key=lambda box: box.top + box.height / 2):
        first = rows[-1][0] if rows else None
        if first is not None:
            shared = min(first.top + first.height, box.top + box.height) - max(first.top, box.top)
            if shared >= min(first.height, box.height) / 2:
                rows[-1].append(box)
                continue
        rows.append([box])
    if not rows:
        return ""

    # the page is as many characters wide as its densest piece needs, so a piece fits in its place
    columns = min(MAX_COLUMNS, max(len(box.text) / box.width for box in boxes if box.width > 0))
    edge = min(box.left for box in boxes)

    # each piece starts at its place, or two spaces after the one before when that is too long
    lines = []
    for row in rows:
        line = ""
        for box in sorted(row, key=lambda box: box.left):
            place = round((box.left - edge) * columns)
            if line:
                place = max(place, len(line) + 2)
            elif place <= EDGE_COLUMNS:
                place = 0
            line = line.ljust(place) + box.text
        lines.append(line)
    return "\n".join(lines)


def ocr_image(path: Path) -> str:
    """
    Recognize the text of an image.

    :param path: the image file
    :return: the text as it stands in the image, see ``arrange``, empty when the image has no text
    :raises OcrUnavailableError: if the Vision framework is missing or the image cannot be opened
    """
    # the framework exists only on macOS, and is imported here so other systems can still import this module
    if sys.platform != "darwin":
        raise OcrUnavailableError("OCR needs macOS")
    try:
        import Vision
        from Foundation import NSURL
    except ImportError as error:
        raise OcrUnavailableError("OCR needs the pyobjc Vision package") from error

    # accurate mode with language correction; the request runs on the file, with no network
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    request.setRecognitionLanguages_(OCR_LANGUAGES)
    try:
        # the system prepares its reader at the first use, and that can fail once when two programs ask together
        for _ in range(OCR_ATTEMPTS):
            handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(path)), None)
            done, _error = handler.performRequests_error_([request], None)
            if done:
                break
    except Exception as error:
        raise OcrUnavailableError("cannot open the image") from error
    if not done:
        raise OcrUnavailableError("cannot open the image")

    # keep the best reading of each piece; the framework measures from the bottom of the image
    boxes = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if candidates:
            box = observation.boundingBox()
            top = 1 - box.origin.y - box.size.height
            boxes.append(TextBox(str(candidates[0].string()), box.origin.x, box.size.width, top, box.size.height))
    return arrange(boxes)
