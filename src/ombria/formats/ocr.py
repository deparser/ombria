"""Read the text of an image on this computer, with the macOS Vision framework. Nothing leaves the machine."""

import sys
from pathlib import Path

# the languages tried, in order of preference; Vision ignores the ones the system does not know
OCR_LANGUAGES = ["it-IT", "en-US"]


class OcrUnavailableError(Exception):
    """Raised when this computer cannot run OCR; the message never contains file contents."""


def ocr_image(path: Path) -> str:
    """
    Recognize the text of an image.

    :param path: the image file
    :return: the lines of text from top to bottom, empty when the image has no text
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
        handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(path)), None)
        done, _ = handler.performRequests_error_([request], None)
    except Exception as error:
        raise OcrUnavailableError("cannot open the image") from error
    if not done:
        raise OcrUnavailableError("cannot open the image")

    # keep the best reading of each line, sorted from the top of the image to the bottom
    lines = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if candidates:
            box = observation.boundingBox()
            lines.append((-(box.origin.y + box.size.height), box.origin.x, str(candidates[0].string())))
    return "\n".join(text for _, _, text in sorted(lines))
