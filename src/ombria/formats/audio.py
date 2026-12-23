"""Turn speech into text on this computer, with faster-whisper (MIT). The audio never leaves the machine."""

import sys
from pathlib import Path

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".mp4", ".webm"}

# the size of the model: small is a good balance for Italian on a laptop
WHISPER_MODEL = "small"

# the language of the speech; None lets the model detect it
WHISPER_LANGUAGE: str | None = "it"


class TranscriptionUnavailableError(Exception):
    """Raised when audio cannot be transcribed here; the message never contains file contents."""


def transcribe(path: Path) -> str:
    """
    Transcribe an audio file.

    The model is never downloaded here: the user does it once with ``python -m ombria.formats.audio --download``.

    :param path: the audio file
    :return: the text, one segment per line, empty when there is no speech
    :raises TranscriptionUnavailableError: if the package or the model is missing, or the audio cannot be decoded
    """
    # the package is optional, because it is big
    try:
        from faster_whisper import WhisperModel
    except ImportError as error:
        raise TranscriptionUnavailableError("transcription needs the 'audio' extra: uv sync --extra audio") from error

    # use only a model that is already on disk
    try:
        model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", local_files_only=True)
    except Exception as error:
        raise TranscriptionUnavailableError(
            "the speech model is not installed: run python -m ombria.formats.audio --download"
        ) from error

    # decode and transcribe; messages of the decoder are not shown, they may quote the file
    try:
        segments, _ = model.transcribe(str(path), language=WHISPER_LANGUAGE, vad_filter=True)
        return "\n".join(segment.text.strip() for segment in segments if segment.text.strip())
    except Exception as error:  # noqa: BLE001
        raise TranscriptionUnavailableError(f"cannot transcribe the audio ({type(error).__name__})") from None


def download_model() -> None:
    """
    Download the speech model once, when the user asks for it.

    :return: nothing
    """
    # without local_files_only the library fetches the model from its public source
    from faster_whisper import WhisperModel

    WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")


if __name__ == "__main__":
    if "--download" in sys.argv:
        download_model()
        print("model ready")
    else:
        print("usage: python -m ombria.formats.audio --download")
