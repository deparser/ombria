"""Detectors that find names, places and organizations: replaceable parts of the analyzer.

A detector is a function from a text to spans ``(entity, start, end, score)``. ``ModelRecognizer`` plugs one into
Presidio. The models run on this computer and are never downloaded by the analyzer: the user fetches them once with
``ombria-models --download``.
"""

import functools
import json
import logging
import re
import sys
import warnings
from collections.abc import Callable, Sequence
from pathlib import Path

from presidio_analyzer import EntityRecognizer, RecognizerResult

LANGUAGE = "it"

# A span found by a detector: the Presidio entity, the offsets in the text and the confidence.
Span = tuple[str, int, int, float]
Detector = Callable[[str], list[Span]]

# the mark of a piece of the tokenizer vocabulary that starts a word
WORD_START = "\u2581"

# the models read a limited number of tokens, so a long text is cut in pieces of about this many characters
CHUNK_CHARS = 1000

# the models (public, with their licenses and credits in the README) and what each tag means for the masker
BASTION_MODEL = "Project-Bastion/multilingual-pii-detector"
GLINER_MODEL = "urchade/gliner_multi_pii-v1"
MODELS = (BASTION_MODEL, GLINER_MODEL)

BASTION_ENTITIES = {
    "NAME": "PERSON",
    "ADDRESS": "ADDRESS",
    "EMAIL": "EMAIL_ADDRESS",
    "PHONE": "PHONE_NUMBER",
    "DOB": "BIRTH_DATE",
    "SSN": "IT_FISCAL_CODE",
    "ACCOUNT": "IBAN_CODE",
    "CARD": "CREDIT_CARD",
    "IP": "IP_ADDRESS",
    "PASSWORD": "SECRET",
    "SECRET": "SECRET",
    "ID_NUM": "IT_IDENTITY_CARD",
    "DRIVER": "IT_DRIVER_LICENSE",
}

GLINER_ENTITIES = {
    "person": "PERSON",
    "organization": "ORGANIZATION",
    "address": "ADDRESS",
    "phone number": "PHONE_NUMBER",
    "email": "EMAIL_ADDRESS",
    "iban": "IBAN_CODE",
    "tax identification number": "IT_FISCAL_CODE",
    "national id number": "IT_IDENTITY_CARD",
    "date of birth": "BIRTH_DATE",
    "city": "LOCATION",
}
GLINER_THRESHOLD = 0.5

log = logging.getLogger(__name__)


class DetectorUnavailableError(Exception):
    """Raised when a detector cannot be built here; the message says what to install and never has file contents."""


def split_chunks(text: str, size: int = CHUNK_CHARS) -> list[tuple[int, str]]:
    """
    Cut a text in pieces a model can read, at line ends or spaces when possible.

    :param text: the text
    :param size: the most characters of a piece
    :return: ``(offset, piece)`` pairs that cover the whole text, in order
    """
    # prefer the end of a line, then a space, and only then cut a word
    pieces = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            cut = max(text.rfind("\n", start, end), text.rfind(" ", start, end))
            end = cut + 1 if cut > start else end
        pieces.append((start, text[start:end]))
        start = end
    return pieces


# the words as GLiNER counts them: a punctuation mark is a word too, so a table has many in few characters
GLINER_WORD_PATTERN = re.compile(r"\w+(?:[-_]\w+)*|\S")


def fit_chunks(pieces: list[tuple[int, str]], count: Callable[[str], int], limit: int) -> list[tuple[int, str]]:
    """
    Cut again the pieces that are longer than a model reads, so no part of the text is left unread.

    :param pieces: ``(offset, piece)`` pairs, as ``split_chunks`` returns them
    :param count: how long a piece is for the model, in its own words or tokens
    :param limit: the most a model reads, in the same unit
    :return: ``(offset, piece)`` pairs that cover the same text, each within the limit
    """
    # a piece within the limit stays, a longer one is halved until it fits; a piece of one character is never cut
    fitted = []
    for offset, piece in pieces:
        if len(piece) <= 1 or count(piece) <= limit:
            fitted.append((offset, piece))
            continue
        halves = split_chunks(piece, (len(piece) + 1) // 2)
        fitted.extend(fit_chunks([(offset + start, part) for start, part in halves], count, limit))
    return fitted


# how many pieces of text a model reads at once
BATCH_SIZE = 8


# where the models run: always the CPU. On a Mac the GPU (mps) was slower for these models (30 files of a project:
# 139 s on the GPU, 97 s on the CPU) and, kept busy for minutes by the analysis of a project, it froze the window,
# which draws with the same GPU
DEVICE = "cpu"


def build_bastion() -> Detector:
    """
    Build the detector based on Project-Bastion (Apache-2.0): names, addresses, contacts and identifiers.

    :return: a detector
    :raises DetectorUnavailableError: if the packages or the model are not installed
    """
    # the packages and the files of the model must be here already: nothing is fetched
    try:
        from transformers import AutoModelForTokenClassification, AutoTokenizer, pipeline

        tokenizer = AutoTokenizer.from_pretrained(BASTION_MODEL, local_files_only=True)
        model = AutoModelForTokenClassification.from_pretrained(BASTION_MODEL, local_files_only=True)
        classifier = pipeline(
            "token-classification", model=model, tokenizer=tokenizer, aggregation_strategy="simple", device=DEVICE
        )
    except ImportError as error:
        raise DetectorUnavailableError("needs the 'models' extra: uv sync --extra models") from error
    except Exception as error:
        raise DetectorUnavailableError("model not installed: run ombria-models --download") from error

    # the model reads a limited number of tokens, counted with its special tokens
    token_limit = tokenizer.model_max_length

    def count_tokens(piece: str) -> int:
        """
        Count the tokens of a piece as the model reads them.

        :param piece: a piece of text
        :return: the number of tokens
        """
        # the tokenizer of the model, with the special tokens it adds
        return len(tokenizer(piece)["input_ids"])

    def detect(text: str) -> list[Span]:
        """
        Find the spans of one text.

        :param text: the text
        :return: the spans the model tagged, with the entity of the masker
        """
        # the pieces, each short enough for the model, go through it together, which is faster than one call each
        found = []
        pieces = fit_chunks(split_chunks(text), count_tokens, token_limit)
        if not pieces:
            return found
        results = classifier([piece for _, piece in pieces], batch_size=BATCH_SIZE)
        for (offset, _), items in zip(pieces, results, strict=True):
            for item in items:
                entity = BASTION_ENTITIES.get(item["entity_group"])
                if entity:
                    found.append((entity, offset + item["start"], offset + item["end"], float(item["score"])))
        return found

    return detect


def build_gliner() -> Detector:
    """
    Build the detector based on GLiNER multi PII (Apache-2.0): people, organizations, places and addresses.

    :return: a detector
    :raises DetectorUnavailableError: if the packages or the model are not installed
    """
    # the packages and the files of the model must be here already: nothing is fetched; the libraries warn about their
    # own deprecated arguments and a tokenizer check that does not apply to this model, which only confuses the user
    try:
        from gliner import GLiNER
        from transformers.utils import logging as transformers_logging

        verbosity = transformers_logging.get_verbosity()
        transformers_logging.set_verbosity_error()
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message=".*resume_download.*")
                model = GLiNER.from_pretrained(GLINER_MODEL, local_files_only=True, map_location=DEVICE)
        finally:
            transformers_logging.set_verbosity(verbosity)
    except ImportError as error:
        raise DetectorUnavailableError("needs the 'models' extra: uv sync --extra models") from error
    except Exception as error:
        raise DetectorUnavailableError("model not installed: run ombria-models --download") from error
    labels = list(GLINER_ENTITIES)

    def count_words(piece: str) -> int:
        """
        Count the words of a piece as GLiNER counts them.

        :param piece: a piece of text
        :return: the number of words
        """
        # the same split as the model
        return len(GLINER_WORD_PATTERN.findall(piece))

    def detect(text: str) -> list[Span]:
        """
        Find the spans of one text.

        :param text: the text
        :return: the spans found for the labels, with the entity of the masker
        """
        # the pieces, each short enough for the model, go through it together, which is faster than one call each
        found = []
        pieces = fit_chunks(split_chunks(text), count_words, model.config.max_len)
        if not pieces:
            return found
        results = model.inference(
            [piece for _, piece in pieces], labels, threshold=GLINER_THRESHOLD, batch_size=BATCH_SIZE
        )
        for (offset, _), items in zip(pieces, results, strict=True):
            for item in items:
                found.append(
                    (GLINER_ENTITIES[item["label"]], offset + item["start"], offset + item["end"], float(item["score"]))
                )
        return found

    return detect


@functools.cache
def word_scores() -> dict[str, float]:
    """
    Read how frequent each whole word is, from the vocabulary of the Bastion tokenizer (a multilingual unigram model).

    The scores keep case, so a name is about as frequent as itself ("Mario", no "mario") while an ordinary word is
    much more frequent in lowercase ("zona" against "Zona"). The file comes with the model, so nothing is downloaded.

    :return: word -> log probability, empty when the model is not on this computer
    """
    # the tokenizer file of the model, from the local cache only
    try:
        from huggingface_hub import hf_hub_download

        path = hf_hub_download(BASTION_MODEL, "tokenizer.json", local_files_only=True)
        pieces = json.loads(Path(path).read_text(encoding="utf-8"))["model"]["vocab"]
    except Exception:  # noqa: BLE001 - a missing model only disables the frequency check
        return {}

    # keep the pieces that start a word, without the marker of the word start
    return {piece[1:]: score for piece, score in pieces if piece.startswith(WORD_START) and len(piece) > 1}


# the detectors by name
DETECTOR_BUILDERS: dict[str, Callable[[], Detector]] = {"bastion": build_bastion, "gliner": build_gliner}
DEFAULT_DETECTORS = ("bastion", "gliner")


class ModelRecognizer(EntityRecognizer):
    """
    A Presidio recognizer that asks a detector for its spans.

    :ivar detector: the function that finds the spans
    """

    def __init__(self, name: str, detector: Detector, entities: Sequence[str]) -> None:
        """
        Create the recognizer.

        :param name: the name shown by Presidio
        :param detector: finds the spans of a text
        :param entities: the entities this detector can find
        :return: nothing
        """
        # keep the detector; Presidio needs the language and the entities up front
        self.detector = detector
        super().__init__(supported_entities=list(entities), name=name, supported_language=LANGUAGE)

    def load(self) -> None:
        """
        Do nothing: the model is loaded when the detector is built.

        :return: nothing
        """
        # required by Presidio

    def analyze(self, text: str, entities: list[str], nlp_artifacts: object = None) -> list[RecognizerResult]:
        """
        Find the requested entities in a text.

        :param text: the text
        :param entities: the entities Presidio asks for
        :param nlp_artifacts: unused: the detector reads the text itself
        :return: the findings
        """
        # keep what was asked for
        wanted = set(entities)
        return [
            RecognizerResult(entity, start, end, score)
            for entity, start, end, score in self.detector(text)
            if entity in wanted
        ]


def entities_of(name: str) -> list[str]:
    """
    List the entities a named detector can find.

    :param name: ``bastion`` or ``gliner``
    :return: the Presidio entity names
    """
    # the values of the label tables, without repeats and in a stable order
    table = BASTION_ENTITIES if name == "bastion" else GLINER_ENTITIES
    return sorted(set(table.values()))


def download_models() -> None:
    """
    Fetch the models from their public source, once, when the user asks for it.

    :return: nothing
    """
    # the only place that goes to the network
    from huggingface_hub import snapshot_download

    for model in MODELS:
        print(f"downloading {model} ...")
        snapshot_download(model)
    print("models ready")


def main(argv: Sequence[str] | None = None) -> int:
    """
    Command ``ombria-models``: ``--download`` fetches the detector models.

    :param argv: the arguments, or None for the command line
    :return: the exit code
    """
    # one action only; asking for help is not an error
    arguments = list(sys.argv[1:] if argv is None else argv)
    usage = "usage: ombria-models --download   (fetches the detector models, about 1.4 GB, from huggingface.co)"
    if "-h" in arguments or "--help" in arguments:
        print(usage)
        return 0
    if "--download" not in arguments:
        print(usage)
        return 2
    download_models()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
