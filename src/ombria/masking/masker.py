"""Mask sensitive values in text with stable placeholders, and restore them later."""

import hashlib
import re
import sys
import threading
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import spacy
from presidio_analyzer import AnalyzerEngine, RecognizerRegistry, RecognizerResult
from presidio_analyzer.nlp_engine import SpacyNlpEngine
from spacy.lang.en.stop_words import STOP_WORDS as ENGLISH_STOP_WORDS

from ombria.masking import detectors as detectors_module
from ombria.masking import recognizers
from ombria.masking.analysis import FindingsCache, split_paragraphs
from ombria.masking.detectors import (
    DEFAULT_DETECTORS,
    DETECTOR_BUILDERS,
    DetectorUnavailableError,
    ModelRecognizer,
    entities_of,
    word_scores,
)
from ombria.masking.recognizers import build_shape_recognizers
from ombria.masking.session import SessionStore

LANGUAGE = "it"

# Low on purpose: an unmasked value is worse than a masked one. Presidio gives phone numbers a score of 0.4.
DEFAULT_MIN_SCORE = 0.4

# Presidio entity name -> label used in the placeholder. Only these entities are ever masked.
ENTITY_LABELS: dict[str, str] = {
    "PERSON": "PERSON",
    "LOCATION": "LOCATION",
    "ORGANIZATION": "ORG",
    "IBAN_CODE": "IBAN",
    "IT_FISCAL_CODE": "TAX_CODE",
    "IT_VAT_CODE": "VAT",
    "IT_IDENTITY_CARD": "ID_CARD",
    "IT_PASSPORT": "PASSPORT",
    "IT_DRIVER_LICENSE": "DRIVER_LICENSE",
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER": "PHONE",
    "CREDIT_CARD": "CARD",
    "IP_ADDRESS": "IP",
    "URL": "URL",
    "DATE_TIME": "DATE",
    "ADDRESS": "ADDRESS",
    "BIRTH_DATE": "BIRTH_DATE",
    "SECRET": "SECRET",
    "IT_LICENSE_PLATE": "PLATE",
    "VIN": "VIN",
    "REFERENCE_CODE": "CODE",
    "CUSTOM_TERM": "TERM",
}

# Entities that no recognizer finds: they exist only through the known values given to the masker.
KNOWN_ONLY_ENTITIES: frozenset[str] = frozenset({"CUSTOM_TERM"})

# Entities masked when the caller does not choose: dates and URLs are too noisy to be on by default.
DEFAULT_ENTITIES: frozenset[str] = frozenset(ENTITY_LABELS) - {"DATE_TIME", "URL"}

# An address up to this long may replace the smaller findings inside it (a place, a street name).
MAX_CONTAINER_CHARS = 60

# A birth date found by a model is left alone when the words just before it name an event (a test, a visit, an expiry)
# and nothing says birth: "Last blood test 2026-06-02" is not a birth date. The cues are few and plain on purpose, so a
# real birth date is never dropped for want of one.
EVENT_CUE_PATTERN = re.compile(
    r"\b(?:test|check|visit|exam|appointment|valid|expir\w*|deadline|due|renewal|esame|visita|controllo|scadenz\w*|"
    r"valido|rinnovo|appuntamento|analisi)\b",
    re.IGNORECASE,
)
BIRTH_CUE_PATTERN = re.compile(r"\b(?:born|birth|dob|nat[oa]|nascit\w*|nacque)\b", re.IGNORECASE)
EVENT_CUE_CHARS = 40

# Values shorter than this are never remembered as aliases: they would match inside unrelated words.
MIN_ALIAS_LENGTH = 3

# A project path written in a text is left in clear when it looks like a path where it stands: the name ends with an
# extension, or a slash joins it to another part. A bare folder name in prose ("Mario Rossi") is still masked.
PATH_EXTENSION_PATTERN = re.compile(r"[^./]\.[A-Za-z0-9]{1,10}$")

# Codes and numbers: every value holds at least this many digits, and an email holds an "@". A finding without them is
# a label such as "IBAN" or "Phone number" in a table header or a form, or the count next to it in a structure card:
# the models tag such labels with high confidence. The type of a finding may be wrong (a driver license tagged as an
# IBAN), so the bar is the same for every code and stays low.
CODE_ENTITIES: frozenset[str] = frozenset(
    {
        "CREDIT_CARD",
        "IBAN_CODE",
        "IP_ADDRESS",
        "IT_DRIVER_LICENSE",
        "IT_FISCAL_CODE",
        "IT_IDENTITY_CARD",
        "IT_PASSPORT",
        "IT_VAT_CODE",
        "PHONE_NUMBER",
    }
)
CODE_MIN_DIGITS = 4
EMAIL_ENTITY = "EMAIL_ADDRESS"

# A finding made only of labels and a count of at most this many digits ("Date of birth 0", "Home address 2") is the
# name of a field with its count, not a value.
LABEL_MAX_DIGITS = 3

# Entities found by the language model, whose confidence depends on capitalization: they are searched again on text
# where the ALL-CAPS words are written in title case ("ROSSI MARIO" becomes "Rossi Mario").
CAPS_RETRY_ENTITIES = ("PERSON", "LOCATION", "ORGANIZATION")

# Words that are never a name by themselves: greetings, closings, titles and form labels. A finding made only of
# these words is dropped, and they are never remembered as parts of a person name.
COMMON_WORDS: frozenset[str] = frozenset(
    (
        "allego",
        "allegato",
        "buon",
        "buona",
        "buongiorno",
        "buonasera",
        "buonanotte",
        "ciao",
        "cordiali",
        "cordialmente",
        "distinti",
        "gentile",
        "gentili",
        "grazie",
        "lavoro",
        "operativo",
        "piano",
        "saluti",
        "salve",
        "spettabile",
        "egregio",
        "egregi",
        "egr",
        "spett",
        "sig",
        "sigra",
        "signor",
        "signora",
        "dott",
        "dottssa",
        "dottore",
        "dottoressa",
        "avv",
        "ing",
        "prof",
        "arch",
        "geom",
        "rag",
        "nato",
        "nata",
        "nome",
        "cognome",
        "codice",
        "fiscale",
        "residenza",
        "residente",
        "tel",
        "telefono",
        "email",
        "mail",
        "iban",
        "bank",
        "swift",
        "pec",
        "cell",
        "cellulare",
        "fax",
        "bearer",
        "authorization",
        "basic",
        "none",
        "null",
        "via",
        "viale",
        "piazza",
        "corso",
        "largo",
        "vicolo",
        "strada",
        # names of fields in table headers and forms, which the models tag as a place, a company or a person
        "address",
        "home",
        "indirizzo",
        "city",
        "città",
        "company",
        "azienda",
        "employer",
        "date",
        "birth",
        "data",
        "nascita",
        "contact",
        "contatto",
        "person",
        "persona",
        "doctor",
        "medico",
        "curante",
        # roles in contracts, forms and letters
        "assicurato",
        "assicurata",
        "contraente",
        "beneficiario",
        "beneficiaria",
        "viaggiatore",
        "passeggero",
        "ospite",
        "cliente",
        "paziente",
        "utente",
        "dipendente",
        "richiedente",
        "candidato",
        "candidata",
        "inquilino",
        "locatore",
        "conduttore",
        "bonifico",
        "polizza",
        "customer",
        "patient",
        "candidate",
        "applicant",
        "claimant",
        "policyholder",
        "tenant",
        "landlord",
        "payroll",
        "pharmacist",
        # verbs that open a request or a sentence ("Scrivi a...", "Abito in..."), which the models take for a name
        "abito",
        "vivo",
        "sono",
        "scrivi",
        "scrive",
        "scrivo",
        "leggi",
        "apri",
        "chiudi",
        "crea",
        "aggiungi",
        "rimuovi",
        "elimina",
        "cancella",
        "correggi",
        "controlla",
        "verifica",
        "mostra",
        "trova",
        "cerca",
        "calcola",
        "analizza",
        "riassumi",
        "traduci",
        "spiega",
        "invia",
        "manda",
        "chiama",
        "vedi",
        "guarda",
        "usa",
        "fai",
        "prepara",
        "aggiorna",
        "ordina",
        "confronta",
        "write",
        "open",
        "create",
        "add",
        "remove",
        "delete",
        "fix",
        "check",
        "show",
        "find",
        "search",
        "compute",
        "analyze",
        "summarize",
        "translate",
        "explain",
        "send",
        "use",
        "make",
        "update",
        "sort",
        "compare",
    )
)

# Products, services and companies that appear everywhere in technical notes: they say nothing about who the user is.
# Like ``COMMON_WORDS``, a finding made only of these words is dropped and they are never remembered as aliases.
BRAND_WORDS: frozenset[str] = frozenset(
    (
        "google",
        "gmail",
        "drive",
        "docs",
        "sheets",
        "calendar",
        "maps",
        "chrome",
        "android",
        "youtube",
        "gemini",
        "apple",
        "icloud",
        "iphone",
        "ipad",
        "macos",
        "ios",
        "safari",
        "siri",
        "microsoft",
        "windows",
        "office",
        "outlook",
        "excel",
        "word",
        "teams",
        "azure",
        "github",
        "gitlab",
        "bitbucket",
        "docker",
        "linux",
        "ubuntu",
        "debian",
        "python",
        "java",
        "javascript",
        "typescript",
        "node",
        "nodejs",
        "react",
        "django",
        "flask",
        "fastapi",
        "pytest",
        "pandas",
        "numpy",
        "spacy",
        "presidio",
        "openai",
        "anthropic",
        "claude",
        "chatgpt",
        "openrouter",
        "mistral",
        "llama",
        "ollama",
        "huggingface",
        "telegram",
        "whatsapp",
        "signal",
        "slack",
        "discord",
        "zoom",
        "skype",
        "facebook",
        "instagram",
        "twitter",
        "linkedin",
        "tiktok",
        "reddit",
        "notion",
        "obsidian",
        "dropbox",
        "amazon",
        "aws",
        "netflix",
        "spotify",
        "paypal",
        "stripe",
        "revolut",
        "wise",
        "satispay",
        "n26",
        "garmin",
        "strava",
        "fitbit",
        "polar",
        "withings",
        "samsung",
        "xiaomi",
        "huawei",
        "tesla",
        "nvidia",
        "intel",
        "amd",
        "raspberry",
        "arduino",
        "homebrew",
        "brew",
        "vscode",
        "jupyter",
        "postgres",
        "postgresql",
        "mysql",
        "sqlite",
        "redis",
        "mongodb",
        "nginx",
        "wikipedia",
        "stackoverflow",
        "cloudflare",
        "vercel",
        "netlify",
        "heroku",
        "firebase",
        "supabase",
        "zapier",
        "trello",
        "jira",
    )
)

# Lowercase form of every word that never identifies a person by itself: greetings, titles, labels and brands.
IGNORED_WORDS: frozenset[str] = COMMON_WORDS | BRAND_WORDS

# A person the model is this sure of is masked even when it is an ordinary word ("Verdi" in the column of surnames);
# the ordinary words the models take for names ("Abito", "Il corso di laurea") get much lower scores.
SURE_PERSON_SCORE = 0.9

# Stop words of spaCy that are also first names ("Sara"): they are not taken for ordinary words.
NAME_STOP_WORDS = frozenset(("sara", "otto", "mila"))

# Vocabulary check with the word frequencies of the tokenizer, which keep case. A word is ordinary vocabulary when its
# lowercase form is a word of its own and clearly more frequent than its capitalized form ("zona" against "Zona"),
# while a name is about as frequent as itself or more ("Marco" against "marco"). The margin is a log probability.
VOCABULARY_SCORE_MARGIN = 0.5

# A place of one word written in lowercase ("innsbruck" in a JSON file) is masked when the model is this sure of it.
SURE_PLACE_SCORE = 0.9

# The first word of a place such as "Trevo d'Orsa", written just before the part that was found.
PLACE_HEAD_PATTERN = re.compile(r"(?<!\w)([A-ZÀ-Þ]\w+) d['’]$")
# How far before a place its first word is looked for.
MAX_PLACE_HEAD_CHARS = 40

# Code identifiers, tested on the whole token around a finding: snake_case and UPPER_CASE, lowerCamelCase,
# PascalCase with a long first part (names such as "DeSantis" or "McGregor" are not code), dotted module names,
# file names and paths.
CODE_TOKEN_PATTERN = re.compile(r"[\w./\\~-]+")
CODE_IDENTIFIER_PATTERNS = (
    re.compile(r"_"),
    re.compile(r"^[a-z]+[A-Z]"),
    re.compile(r"^[A-Z][a-z]{3,}[A-Z][a-z]"),
    re.compile(r"^[a-z0-9]\w*(?:\.[a-z0-9]\w*)+$"),
    # a module path that ends with a class ("package.module.Class"): two lowercase parts keep "end.Mario" a name
    re.compile(r"^[a-z0-9]\w*(?:\.[a-z0-9]\w*)+\.[A-Z]\w*$"),
    re.compile(r"^(?:~|\.{0,2})[/\\]|[/\\].*[/\\]"),
)

# Metadata key that marks a finding made from a value already known in the session, not from the language model.
KNOWN_VALUE_KEY = "known_value"

# The spaCy pipeline is not safe to call from two threads at once: the window, the background analysis and the gateway
# share one analyzer, so every call to it goes through this lock.
ANALYZER_LOCK = threading.Lock()


# Person entity name: its findings can be split into name parts and merged back.
PERSON_ENTITY = "PERSON"

# One word of a name, with optional apostrophes or hyphens inside ("D'Angelo", "Rossi-Verdi").
NAME_WORD_PATTERN = re.compile(r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*")

# What separates the cells of a table or the lines of a text: a person that spans one is never joined into one value.
CELL_SEPARATOR_PATTERN = re.compile(r"[,;|\t\r\n]")

# The word that follows a name, and the word that precedes it, compiled once because they run for every person.
FOLLOWING_WORD_PATTERN = re.compile(rf" ({NAME_WORD_PATTERN.pattern})(?!\w)")
PRECEDING_WORD_PATTERN = re.compile(rf"({NAME_WORD_PATTERN.pattern}) ")

# How far before a person the language model may have started the name that covers both ("Basso Mario").
MAX_PREVIOUS_WORD_CHARS = 80

# What may stand between two parts of the same person name: blanks, optionally with a particle ("Marco De Santis").
NAME_GAP_PATTERN = re.compile(
    r"[ \t]*(?:(?:de|di|da|del|della|dei|degli|dal|dalla|lo|la|van|von|der)[ \t]+)?", re.IGNORECASE
)

# A word written only with capital letters, at least three of them.
ALL_CAPS_WORD_PATTERN = re.compile(r"(?<!\w)[^\W\d_]{3,}(?!\w)")

# Placeholders look like <PERSON_1>. The pattern tolerates case and spaces added by a model.
PLACEHOLDER_PATTERN = re.compile(r"<\s*([A-Za-z][A-Za-z_]*?)\s*_\s*(\d+)\s*>")


def _normalize_words(value: str) -> str:
    """
    Normalize a value to lowercase words separated by single spaces.

    :param value: the original value
    :return: the normalized value
    """
    # fold case and collapse whitespace
    return " ".join(value.casefold().split())


def _normalize_name(value: str) -> str:
    """
    Normalize a person name so that word order does not matter ("Rossi Mario" equals "Mario Rossi").

    :param value: the original name
    :return: the normalized name
    """
    # sort the words so the order does not matter
    return " ".join(sorted(_normalize_words(value).replace(".", " ").split()))


def _normalize_code(value: str) -> str:
    """
    Normalize a code, ignoring spaces, dashes and case ("IT60 X054..." equals "it60x054...").

    :param value: the original code
    :return: the normalized code
    """
    # keep only letters and digits
    return re.sub(r"[^0-9a-z]", "", value.casefold())


def _title_case_caps(text: str) -> str:
    """
    Write the ALL-CAPS words of a text in title case, keeping every character at the same position.

    :param text: the original text
    :return: the text with "ROSSI MARIO" turned into "Rossi Mario", or the text unchanged if the length would change
    """
    # capitalize only the words written with capital letters only
    changed = ALL_CAPS_WORD_PATTERN.sub(lambda m: m.group(0).capitalize() if m.group(0).isupper() else m.group(0), text)

    # offsets must stay valid, so refuse any change of length
    return changed if len(changed) == len(text) else text


# Label -> normalizer. Labels not listed here use the plain word normalizer.
NORMALIZERS: dict[str, Callable[[str], str]] = {
    "PERSON": _normalize_name,
    "IBAN": _normalize_code,
    "TAX_CODE": _normalize_code,
    "VAT": _normalize_code,
    "ID_CARD": _normalize_code,
    "PASSPORT": _normalize_code,
    "DRIVER_LICENSE": _normalize_code,
    "CARD": _normalize_code,
    "PHONE": _normalize_code,
    "PLATE": _normalize_code,
    "VIN": _normalize_code,
    "CODE": _normalize_code,
    "SECRET": str.strip,
}


class BlankNlpEngine(SpacyNlpEngine):
    """The language pipeline of Presidio with no model: it only cuts the text in words, and finds nothing itself."""

    def load(self) -> None:
        """
        Create the blank Italian pipeline instead of loading a model, so nothing is installed or downloaded.

        :return: nothing
        """
        # the same shape as the engine that loads a model, so the rest of Presidio does not notice the difference
        self.nlp = {LANGUAGE: spacy.blank(LANGUAGE)}


def build_analyzer(detectors: Sequence[str] | None = None) -> AnalyzerEngine:
    """
    Build a Presidio analyzer for Italian and English text. Building it is slow, so create it once and share it.

    The recognizers of the project find codes, phones, addresses, secrets and companies with a legal form by their
    shape or the words next to them. Names, places and the other organizations come from the detectors, which can be
    replaced: a detector that is not installed is skipped and listed in ``missing_detectors`` of the analyzer, so the
    caller can tell the user.

    :param detectors: the names to use, ``bastion`` and ``gliner``; None for the defaults
    :return: the analyzer, with ``active_detectors`` and ``missing_detectors`` describing what was built
    """
    # the language pipeline is blank: the detectors find the names, so no spaCy model is needed
    names = tuple(DEFAULT_DETECTORS if detectors is None else detectors)
    missing: list[tuple[str, str]] = []
    nlp_engine = BlankNlpEngine(models=[{"lang_code": LANGUAGE, "model_name": "blank"}])
    nlp_engine.load()

    # load the recognizers for codes (IBAN, tax code, email, phone and so on)
    registry = RecognizerRegistry(supported_languages=[LANGUAGE])
    registry.load_predefined_recognizers(languages=[LANGUAGE], nlp_engine=nlp_engine)

    # drop the default phone recognizer, which matches times, measures and ids: a shape recognizer replaces it
    registry.remove_recognizer("PhoneRecognizer", language=LANGUAGE)

    # add the recognizers of the project: codes, phones, addresses, companies, secrets, plates
    for recognizer in build_shape_recognizers():
        registry.add_recognizer(recognizer)

    # add the model detectors that are installed
    active = ["rules"]
    for name in names:
        if name not in DETECTOR_BUILDERS:
            missing.append((name, "unknown detector"))
            continue
        try:
            registry.add_recognizer(ModelRecognizer(name, DETECTOR_BUILDERS[name](), entities_of(name)))
            active.append(name)
        except DetectorUnavailableError as error:
            missing.append((name, str(error)))

    # combine everything in one analyzer, and say what it is made of
    analyzer = AnalyzerEngine(nlp_engine=nlp_engine, registry=registry, supported_languages=[LANGUAGE])
    analyzer.active_detectors = active
    analyzer.missing_detectors = missing
    return analyzer


def analysis_version(analyzer: AnalyzerEngine) -> str:
    """
    Describe what decides the findings besides the text, so a stored finding is never reused after a change.

    :param analyzer: an analyzer made by ``build_analyzer``
    :return: a hash of the detectors in use and of the code that finds and selects values
    """
    # the source of the rules, the detectors and the masker: any change to them gives another version
    digest = hashlib.sha256(repr(sorted(getattr(analyzer, "active_detectors", []))).encode("utf-8"))
    for module in (recognizers, detectors_module, sys.modules[__name__]):
        digest.update(Path(module.__file__).read_bytes())
    return digest.hexdigest()


def missing_detectors_message(analyzer: AnalyzerEngine) -> str:
    """
    Say, in one line, which detectors of an analyzer could not be built and what to do.

    :param analyzer: an analyzer made by ``build_analyzer``
    :return: the message, or an empty text when every detector is active
    """
    # without these detectors names, places and most organizations are not found, only codes, phones and the like
    missing = getattr(analyzer, "missing_detectors", [])
    if not missing:
        return ""
    return "Names, places and organizations are NOT detected (" + "; ".join(f"{n}: {r}" for n, r in missing) + ")"


def _ignore_work(characters: int) -> None:
    """
    Take a count of characters and do nothing with it, for the maskers that do not feed the progress bar.

    :param characters: the characters announced or finished
    :return: nothing
    """
    # nothing to record
    return


class Masker:
    """
    Replace sensitive values with placeholders and restore them, for one session.

    The same value always gets the same placeholder inside a session, so a conversation that is sent again at
    every turn is masked identically each time.

    :ivar enabled: when False, ``mask`` and ``unmask`` return the text unchanged
    :ivar entities: Presidio entity names that are masked
    :ivar whitelist: normalized values that are never masked
    :ivar min_score: minimum confidence for a finding to be masked
    :ivar store: the session mapping
    """

    def __init__(
        self,
        analyzer: AnalyzerEngine,
        store: SessionStore,
        entities: Iterable[str] = DEFAULT_ENTITIES,
        whitelist: Iterable[str] = (),
        enabled: bool = True,
        min_score: float = DEFAULT_MIN_SCORE,
        known: Mapping[str, Iterable[str]] | None = None,
        cache: FindingsCache | None = None,
        report_work: bool = True,
    ) -> None:
        """
        Create a masker for a session.

        :param analyzer: the shared Presidio analyzer, see ``build_analyzer``
        :param store: the session mapping
        :param entities: Presidio entity names to mask, a subset of ``ENTITY_LABELS``
        :param whitelist: values that must never be masked, for example "Roma"
        :param enabled: set to False to turn masking off for the whole session
        :param min_score: minimum confidence for a finding to be masked
        :param known: values to always mask in any written form, from entity name to values (names, extra terms)
        :param cache: where the findings of the analyzer are remembered by paragraph, or None to analyze every text
            as a whole. The cache holds no placeholders: they are assigned at every call, from this session.
        :param report_work: whether the characters being analyzed are announced to the cache, which is what the
            progress bar of the window shows; the maskers that only prepare findings in the background turn it off
        :return: nothing
        :raises ValueError: if an entity is not supported
        """
        # reject entities that have no placeholder label
        unknown = set(entities) - set(ENTITY_LABELS)
        if unknown:
            raise ValueError(f"Unsupported entities: {sorted(unknown)}")

        # keep the configuration
        self.analyzer = analyzer
        self.store = store
        self.entities = frozenset(entities)
        self.whitelist = frozenset(_normalize_words(value) for value in whitelist)
        self.enabled = enabled
        self.min_score = min_score
        self.cache = cache
        self.report_work = report_work
        # the project paths the model may see, which are never masked; see ``set_paths``
        self.path_names: frozenset[str] = frozenset()

        # the word frequencies and the stop words, used to tell ordinary words from names
        language_model = analyzer.nlp_engine.nlp[LANGUAGE]
        self.word_scores = word_scores()
        self.stop_words = (frozenset(language_model.Defaults.stop_words) | ENGLISH_STOP_WORDS) - NAME_STOP_WORDS

        # load the known values into the session memory, so they are masked from the first message
        for entity, values in (known or {}).items():
            self.add_known_values(entity, values)

    def add_known_values(self, entity: str, values: Iterable[str]) -> None:
        """
        Register values that must always be masked, in every written form, whatever the context.

        :param entity: the entity name of the values, a key of ``ENTITY_LABELS``
        :param values: the values, for example the names of the user and of the family
        :return: nothing
        :raises ValueError: if the entity is not supported
        """
        # reject entities that have no placeholder label
        if entity not in ENTITY_LABELS:
            raise ValueError(f"Unsupported entities: {[entity]}")

        # give each value a placeholder and remember it as written, plus the parts of a person name
        for value in values:
            placeholder = self._placeholder_for(value, entity)
            self.store.add_alias(value, placeholder)

    def set_paths(self, paths: Iterable[str]) -> None:
        """
        Give the masker the project paths the model may see: where one is written, its name stays in clear.

        File and folder names are never masked, so the model can work with them. Level 1 paths must not be given:
        their names stay masked, and the tools never show them anyway. Secrets are masked even inside a path.

        :param paths: the visible files and folders, relative to the working folder
        :return: nothing
        """
        # each path counts in full and by its last name, which is how listings and messages write it
        names: set[str] = set()
        for path in paths:
            clean = path.strip("/")
            if clean:
                names.update((clean, clean.rsplit("/", 1)[-1]))
        self.path_names = frozenset(name for name in names if len(name) >= MIN_ALIAS_LENGTH)

    def counts(self) -> dict[str, int]:
        """
        Count the distinct values masked in this session for each placeholder label, never the values themselves.

        :return: dictionary from label, for example ``PERSON``, to the number of distinct values
        """
        # count the placeholders of the session by label
        return dict(Counter(PLACEHOLDER_PATTERN.fullmatch(item).group(1) for item in self.store.placeholders))

    def mask(self, text: str, only: Iterable[str] | None = None) -> str:
        """
        Replace every sensitive value in a text with its placeholder.

        :param text: the original text
        :param only: restrict the masking to these entities, for example text that is sent clear except secrets
        :return: the masked text, or the text unchanged when masking is disabled
        """
        # the same segments that the app shows to the user decide what is replaced
        segments = self.mask_segments(text, only)

        # replace from the end of the text so the earlier offsets stay valid
        masked = text
        for segment in reversed(segments):
            masked = masked[: segment["start"]] + segment["placeholder"] + masked[segment["end"] :]
        return masked

    def mask_segments(
        self, text: str, only: Iterable[str] | None = None, findings: list[RecognizerResult] | None = None
    ) -> list[dict[str, Any]]:
        """
        Find every sensitive value in a text and give it its placeholder, without changing the text.

        :param text: the original text
        :param only: restrict the masking to these entities, for example text that is sent clear except secrets
        :param findings: the result of ``analyze`` for this text and these entities, or None to analyze it now. The
            known values, the whitelist and the overlaps depend on the session, so they are always resolved here.
        :return: one dictionary per value, in reading order, with ``start``, ``end``, ``original``, ``placeholder``
            and ``label`` (for example ``PERSON``); empty when masking is disabled
        """
        # skip everything when masking is off
        if not self.enabled or not text:
            return []

        # use the findings of the analyzer given by the caller, or find them now
        entities = self._narrow(only)
        found = self.analyze(text, only) if findings is None else findings
        selected = self._select_findings(text, found, entities)

        # assign placeholders in reading order, so numbers grow from the start of the text
        segments = [
            {
                "start": item.start,
                "end": item.end,
                "original": text[item.start : item.end],
                "placeholder": self._placeholder_for(text[item.start : item.end], item.entity_type),
                "label": ENTITY_LABELS[item.entity_type],
            }
            for item in sorted(selected, key=lambda finding: finding.start)
        ]

        # save the mapping and return the segments
        self.store.save()
        return segments

    def analyze(self, text: str, only: Iterable[str] | None = None) -> list[RecognizerResult]:
        """
        Ask the analyzer for the findings of a text. This is the slow part of masking and depends on the text only.

        With a cache, the text is cut in paragraphs and only the ones not seen before are analyzed. The language
        model reads each paragraph alone, so a name that depends on the context across a blank line can be judged
        differently than in a whole-text analysis: this is the accepted price of a fast preview.

        :param text: the original text
        :param only: restrict the findings to these entities, or None for the configured ones
        :return: the findings of the recognizers and of the ALL-CAPS pass, with offsets in ``text``, before any
            placeholder, known value or whitelist is applied
        """
        # nothing is found when masking is off
        if not self.enabled or not text:
            return []

        # without a cache the whole text goes to the analyzer
        entities = self._narrow(only)
        if self.cache is None:
            return self._analyze_text(text, entities)

        # with a cache each paragraph is analyzed once, and its findings are moved back to their place in the text
        found: list[RecognizerResult] = []
        scope = (tuple(sorted(entities)), self.min_score)
        paragraphs = split_paragraphs(text)
        announce, finish = (
            (self.cache.add_work, self.cache.finish_work) if self.report_work else (_ignore_work, _ignore_work)
        )
        announce(sum(len(paragraph) for _, paragraph in paragraphs))
        done = 0
        try:
            for offset, paragraph in paragraphs:
                spans = self.cache.get_or_compute(
                    paragraph,
                    scope,
                    lambda chunk=paragraph: [
                        (item.start, item.end, item.entity_type, item.score)
                        for item in self._analyze_text(chunk, entities)
                    ],
                )
                found.extend(
                    RecognizerResult(entity, start + offset, end + offset, score) for start, end, entity, score in spans
                )
                done += len(paragraph)
                finish(len(paragraph))
        finally:
            # an error must not leave the bar stuck
            finish(sum(len(paragraph) for _, paragraph in paragraphs) - done)
        return found

    def unmask(self, text: str) -> str:
        """
        Replace every known placeholder with its original value. Unknown placeholders are left untouched.

        :param text: a text that may contain placeholders
        :return: the text with the original values, or the text unchanged when masking is disabled
        """
        # the same work as below, without the positions
        return self.unmask_spans(text)[0]

    def unmask_spans(self, text: str) -> tuple[str, list[tuple[int, int]]]:
        """
        Do the same as ``unmask``, and tell where the original values are in the result.

        The positions come from the placeholders, not from a search of the values: a value the model wrote by itself is
        not one that was put back.

        :param text: a text that may contain placeholders
        :return: the text with the original values, and the start and end of each one in it
        """
        # skip everything when masking is off
        if not self.enabled or not text:
            return text, []

        # copy the text between the placeholders, and restore each one that exists in the session
        pieces: list[str] = []
        spans: list[tuple[int, int]] = []
        length = last = 0
        for match in PLACEHOLDER_PATTERN.finditer(text):
            value = self.store.placeholders.get(self._canonical(match))
            if value is None:
                continue
            before = text[last : match.start()]
            start = length + len(before)
            pieces += [before, value]
            length, last = start + len(value), match.end()
            spans.append((start, length))
        return "".join([*pieces, text[last:]]), spans

    def find_unknown_placeholders(self, text: str) -> list[str]:
        """
        List the placeholders in a text that do not exist in the session, for example invented by a model.

        :param text: a text that may contain placeholders
        :return: the unknown placeholders in canonical form, without duplicates, in order of appearance
        """
        # collect the placeholders that are not in the mapping
        unknown: list[str] = []
        for match in PLACEHOLDER_PATTERN.finditer(text):
            placeholder = self._canonical(match)
            if placeholder not in self.store.placeholders and placeholder not in unknown:
                unknown.append(placeholder)

        # return them in order of appearance
        return unknown

    def swaps(self, text: str, before: str = "") -> list[dict[str, str]]:
        """
        List the placeholders of a text with the values they stand for, for the window on this computer.

        :param text: a text with placeholders, as sent or as received
        :param before: the clear text it was made from; a placeholder already in it was not put there by the masker
        :return: one ``placeholder`` and its ``value`` per known placeholder, without duplicates, in order of appearance
        """
        # an unknown placeholder has no value to show, and one repeated in the text is one swap
        found: list[dict[str, str]] = []
        for match in PLACEHOLDER_PATTERN.finditer(text):
            placeholder = self._canonical(match)
            value = self.store.placeholders.get(placeholder)
            if value is None or placeholder in before or any(item["placeholder"] == placeholder for item in found):
                continue
            found.append({"placeholder": placeholder, "value": value})
        return found

    def _narrow(self, only: Iterable[str] | None) -> frozenset[str]:
        """
        Restrict the configured entities for one call, without changing the masker.

        :param only: the entities wanted by the caller, or None for all the configured ones
        :return: the entities to mask in this call
        """
        # the configured entities, reduced to the ones the caller asked for
        return self.entities if only is None else self.entities & frozenset(only)

    def _select_findings(
        self, text: str, analyzed: list[RecognizerResult], entities: frozenset[str]
    ) -> list[RecognizerResult]:
        """
        Decide which findings are masked: add the session values, then drop what must not be masked.

        :param text: the original text
        :param analyzed: the findings of ``analyze`` for this text
        :param entities: the entities masked in this call
        :return: the findings to mask, without overlaps
        """
        # add the values already seen in this session, and the name parts of the people found in this text: the model
        # that finds names depends on the context, so a name found in one sentence may be missed in another
        results = analyzed + self._known_findings(text, analyzed, entities)

        # ignore text that is already a placeholder, so masking twice is harmless
        protected = [(match.start(), match.end()) for match in PLACEHOLDER_PATTERN.finditer(text)]
        results = [item for item in results if not self._overlaps(item.start, item.end, protected)]

        # join the name parts that stand next to each other ("Ferrari" and "Luca" become "Ferrari Luca")
        results = self._merge_adjacent_people(text, results)

        # keep a surname that is also a common word ("Basso", "Conte") when it stands next to a person
        results = self._extend_people(text, results)

        # take the whole of "Trevo d'Orsa" when only "Orsa" was found
        results = self._extend_places(text, results)

        # ignore whitelisted values, names made only of common words such as greetings, and project paths
        results = [item for item in results if not self._is_ignored(text, item) and not self._in_path(text, item)]

        # resolve overlaps keeping the most confident and the longest finding; an address of normal size that contains
        # the findings already accepted replaces them, so "221B Baker Street" does not leave ", London" in clear, and
        # so does a person written on one line that contains only people ("anna verdi" around the known "anna")
        accepted: list[RecognizerResult] = []
        for item in sorted(results, key=lambda result: (-result.score, -(result.end - result.start))):
            overlapping = [other for other in accepted if item.start < other.end and other.start < item.end]
            is_container = all(item.start <= other.start and other.end <= item.end for other in overlapping)
            is_address = item.entity_type == "ADDRESS" and item.end - item.start <= MAX_CONTAINER_CHARS
            is_person = (
                item.entity_type == PERSON_ENTITY
                and all(other.entity_type == PERSON_ENTITY for other in overlapping)
                and not CELL_SEPARATOR_PATTERN.search(text, item.start, item.end)
            )
            if not overlapping:
                accepted.append(item)
            elif is_container and (is_address or is_person):
                accepted = [other for other in accepted if other not in overlapping] + [item]

        # return the accepted findings in reading order
        return sorted(accepted, key=lambda result: result.start)

    def _analyze_text(self, text: str, entities: frozenset[str]) -> list[RecognizerResult]:
        """
        Run the recognizers on one text, and again on its ALL-CAPS words.

        :param text: the text to analyze
        :param entities: the entities to look for
        :return: the findings, with offsets in ``text``
        """
        # ask Presidio for the entities, and again for the words written in ALL CAPS
        return self._analyze(text, entities) + self._all_caps_findings(text, entities)

    def _analyze(self, text: str, entities: frozenset[str]) -> list[RecognizerResult]:
        """
        Ask Presidio for the findings of a text.

        :param text: the text to analyze
        :param entities: the entities to look for
        :return: the findings with a score of at least ``min_score``
        """
        # keep only the entities that a recognizer can find
        wanted = entities - KNOWN_ONLY_ENTITIES
        if not wanted:
            return []

        # run the analyzer, one thread at a time
        with ANALYZER_LOCK:
            return self.analyzer.analyze(
                text=text, language=LANGUAGE, entities=sorted(wanted), score_threshold=self.min_score
            )

    def _all_caps_findings(self, text: str, entities: frozenset[str]) -> list[RecognizerResult]:
        """
        Find names and places written in ALL CAPS, which the model does not recognize, by analyzing a title-case copy.

        :param text: the original text
        :param entities: the entities to look for
        :return: the findings that cover at least one ALL-CAPS word
        """
        # skip the second analysis when nothing is written in capitals
        title_case = _title_case_caps(text)
        if title_case == text:
            return []

        # only the lines that changed are analyzed again, all in one call, which keeps the second pass cheap
        wanted = entities & set(CAPS_RETRY_ENTITIES)
        joined = ""
        pieces: list[tuple[int, int, int]] = []
        offset = 0
        for original, changed in zip(text.splitlines(keepends=True), title_case.splitlines(keepends=True), strict=True):
            if original != changed:
                pieces.append((len(joined), len(joined) + len(changed), offset))
                joined += changed
            offset += len(original)

        # move each finding back to its place in the original text, dropping the ones that cross two lines
        found: list[RecognizerResult] = []
        for item in self._analyze(joined, wanted):
            for start, end, origin in pieces:
                if start <= item.start and item.end <= end:
                    found.append(
                        RecognizerResult(
                            item.entity_type, item.start - start + origin, item.end - start + origin, item.score
                        )
                    )
                    break

        # keep only the findings that cover a word that was in capitals
        return [
            item
            for item in found
            if any(word.isupper() for word in ALL_CAPS_WORD_PATTERN.findall(text[item.start : item.end]))
        ]

    def _known_findings(
        self, text: str, found: list[RecognizerResult], entities: frozenset[str]
    ) -> list[RecognizerResult]:
        """
        Find the values that were already masked in this session, and the parts of the names found in this text.

        A known value is dropped when it lies inside a longer finding of another entity that is masked, for example
        the surname "Ferrari" inside the company "Ferrari Impianti S.r.l.".

        :param text: the original text
        :param found: the findings of the analyzer, used to learn the parts of the names in this text
        :param entities: the entities masked in this call
        :return: one finding per occurrence, with full confidence
        """
        # map each label back to its entity name
        entity_of = {label: entity for entity, label in ENTITY_LABELS.items()}

        # collect every known written form: the session aliases and the parts of the people found in this text
        forms = {
            form: entity_of[PLACEHOLDER_PATTERN.fullmatch(placeholder).group(1)]
            for form, placeholder in self.store.aliases.items()
        }
        for item in found:
            if item.entity_type == PERSON_ENTITY:
                for part in self._name_parts(text[item.start : item.end]):
                    forms.setdefault(part, PERSON_ENTITY)

        # search every form as a whole word, ignoring case
        findings: list[RecognizerResult] = []
        for form, entity in forms.items():
            if entity not in entities:
                continue
            for match in re.finditer(rf"(?<!\w){re.escape(form)}(?!\w)", text, re.IGNORECASE):
                findings.append(
                    RecognizerResult(
                        entity, match.start(), match.end(), 1.0, recognition_metadata={KNOWN_VALUE_KEY: True}
                    )
                )

        # the other capitalized words of a person found here, at their place only: a surname that is also an ordinary
        # word ("Anna,Verdi" in a table) is masked with its first name, but it is neither remembered nor searched
        for item in found:
            span = text[item.start : item.end]
            parts = self._name_parts(span)
            if item.entity_type != PERSON_ENTITY or PERSON_ENTITY not in entities or not parts:
                continue
            for match in NAME_WORD_PATTERN.finditer(text, item.start, item.end):
                if match.group(0) not in parts and self._is_surname_candidate(match.group(0)):
                    findings.append(
                        RecognizerResult(
                            PERSON_ENTITY, match.start(), match.end(), 1.0, recognition_metadata={KNOWN_VALUE_KEY: True}
                        )
                    )

        # drop the known values that are only a piece of a longer finding of another kind, which is masked in their
        # place; a finding that will be ignored ("la mail di ferrari" as a lowercase company) does not hide them. A
        # finding that contains a known value starts at most as far before it as the longest one is long
        ordered = sorted((item for item in found if not self._is_ignored(text, item)), key=lambda item: item.start)
        starts = [item.start for item in ordered]
        longest = max((item.end - item.start for item in ordered), default=0)
        return [
            known
            for known in findings
            if not any(
                other.entity_type != known.entity_type
                and known.end <= other.end
                and other.end - other.start > known.end - known.start
                for other in ordered[bisect_left(starts, known.start - longest) : bisect_right(starts, known.start)]
            )
        ]

    @staticmethod
    def _merge_adjacent_people(text: str, results: list[RecognizerResult]) -> list[RecognizerResult]:
        """
        Join the person findings separated by blanks or a name particle only, so "Ferrari" and "Luca" become one.

        :param text: the original text
        :param results: the findings
        :return: the findings with the adjacent people merged
        """
        # walk the people in reading order, extending the last one when the gap is made of spaces
        merged: list[RecognizerResult] = []
        people = sorted((item for item in results if item.entity_type == PERSON_ENTITY), key=lambda item: item.start)
        for item in people:
            last = merged[-1] if merged else None
            if last is not None and item.start >= last.end and NAME_GAP_PATTERN.fullmatch(text, last.end, item.start):
                score = max(last.score, item.score)
                merged[-1] = RecognizerResult(PERSON_ENTITY, last.start, max(last.end, item.end), score)
            else:
                merged.append(item)

        # return the merged people together with the other findings
        return [item for item in results if item.entity_type != PERSON_ENTITY] + merged

    def _extend_places(self, text: str, results: list[RecognizerResult]) -> list[RecognizerResult]:
        """
        Start a place at its first word when only the part after "d'" was found, so half a name is not left in clear.

        :param text: the original text
        :param results: the findings
        :return: the findings with those places extended
        """
        # an ordinary word before "d'" ("Cena d'Orsa") is not part of the name
        extended = []
        for item in results:
            if item.entity_type == "LOCATION":
                head = PLACE_HEAD_PATTERN.search(text, max(0, item.start - MAX_PLACE_HEAD_CHARS), item.start)
                if head and not self._is_vocabulary_word(head.group(1)):
                    item = RecognizerResult(
                        item.entity_type, head.start(1), item.end, item.score, item.analysis_explanation,
                        item.recognition_metadata,
                    )
            extended.append(item)
        return extended

    def _is_surname_candidate(self, word: str) -> bool:
        """
        Tell whether a word next to a person can be a surname: capitalized, long enough, not a greeting or stop word.

        Ordinary vocabulary is allowed on purpose, because surnames such as "Basso" or "Bianco" are common words.

        :param word: one word
        :return: True when the word may be attached to the name that stands next to it
        """
        # capitalized, long enough, and neither a greeting, title, label, brand nor a stop word
        return (
            len(word) >= MIN_ALIAS_LENGTH
            and word[0].isupper()
            and word.casefold() not in IGNORED_WORDS
            and word.casefold() not in self.stop_words
        )

    def _extend_people(self, text: str, results: list[RecognizerResult]) -> list[RecognizerResult]:
        """
        Attach to a person the common word that follows it, or that the model wrote before it ("Mario Basso").

        A word after a person is attached when it is capitalized and separated by one blank. A word before a person is
        attached only when the language model itself tagged both words as one name ("Basso Mario"). The word never
        becomes an alias alone: only the whole written form is remembered.

        :param text: the original text
        :param results: the findings
        :return: the findings, with the people extended by one word where it applies
        """
        # the people that the language model found, which may cover a word that the known values left out
        model_people = [
            item
            for item in results
            if item.entity_type == PERSON_ENTITY and not (item.recognition_metadata or {}).get(KNOWN_VALUE_KEY)
        ]

        # the model findings sorted by start, so the ones just before a person are found without a full scan
        model_people.sort(key=lambda item: item.start)
        model_starts = [item.start for item in model_people]

        # extend each person with the next word, and with the previous word when a model finding covers both
        extended: list[RecognizerResult] = []
        for item in results:
            if item.entity_type != PERSON_ENTITY:
                extended.append(item)
                continue
            start, end = item.start, item.end
            following = FOLLOWING_WORD_PATTERN.match(text, end)
            if following and self._is_surname_candidate(following.group(1)):
                end = following.end()
            for model in model_people[bisect_left(model_starts, start - MAX_PREVIOUS_WORD_CHARS) :]:
                if model.start >= start:
                    break
                previous = PRECEDING_WORD_PATTERN.fullmatch(text, model.start, start)
                if model.end >= item.end and previous and self._is_surname_candidate(previous.group(1)):
                    start = model.start
                    break
            extended.append(
                RecognizerResult(
                    PERSON_ENTITY, start, end, item.score, item.analysis_explanation, item.recognition_metadata
                )
            )
        return extended

    def _is_vocabulary_word(self, word: str) -> bool:
        """
        Tell whether a word is ordinary vocabulary: a stop word, or clearly more frequent in lowercase than capitalized.

        :param word: one word
        :return: True for "mese" or "più", False for "Mario" or an unknown word
        """
        # stop words are vocabulary, and a word the tokenizer does not know in lowercase is not
        lowered = word.casefold()
        lower_score = self.word_scores.get(lowered)
        if lowered in self.stop_words:
            return True
        if lower_score is None:
            return False

        # compare the frequency of the lowercase and the capitalized form
        capital_score = self.word_scores.get(lowered.capitalize())
        return capital_score is None or capital_score < lower_score - VOCABULARY_SCORE_MARGIN

    def _name_parts(self, value: str) -> list[str]:
        """
        Split a name into the words that can identify it alone: capitalized, not common and not ordinary vocabulary.

        :param value: the name as written in the text
        :return: the parts of at least ``MIN_ALIAS_LENGTH`` letters, in order of appearance
        """
        # keep the capitalized words that are long enough and are not greetings, titles, brands or ordinary words
        words = NAME_WORD_PATTERN.findall(value)
        return [
            word
            for word in words
            if len(word) >= MIN_ALIAS_LENGTH
            and word[0].isupper()
            and word.casefold() not in IGNORED_WORDS
            and not self._is_vocabulary_word(word)
        ]

    @staticmethod
    def _is_code_identifier(text: str, start: int, end: int) -> bool:
        """
        Tell whether a finding is written inside a code identifier or a path ("mask_text", "os.path", "src/a/b.py").

        :param text: the original text
        :param start: start of the finding
        :param end: end of the finding, exclusive
        :return: True when the token at either edge of the finding looks like code
        """
        # find the tokens that touch the finding, and drop the dots and dashes of the sentence
        window = CODE_TOKEN_PATTERN.finditer(text, max(0, start - 200), end + 200)
        tokens = [match.group(0).strip(".-") for match in window if match.start() < end and start < match.end()]

        # only the tokens at the edges matter: the inside of a multi-word finding is made of blanks and names
        edges = [tokens[0], tokens[-1]] if tokens else []

        # code when any edge token has the shape of an identifier
        return any(pattern.search(token) for token in edges for pattern in CODE_IDENTIFIER_PATTERNS)

    def _is_ignored(self, text: str, finding: RecognizerResult) -> bool:
        """
        Tell whether a finding must stay in clear: whitelisted, a common word, a code identifier or not capitalized.

        :param text: the original text
        :param finding: the finding
        :return: True when the value must not be masked
        """
        # whitelisted values are never masked, except secrets: level 1 cannot be loosened
        value = text[finding.start : finding.end]
        if finding.entity_type != "SECRET" and _normalize_words(value) in self.whitelist:
            return True

        # a model can take the date of a test or a visit for a birth date: the words before it say it is not
        if finding.entity_type == "BIRTH_DATE" and not (finding.recognition_metadata or {}).get(KNOWN_VALUE_KEY):
            before = text[max(0, finding.start - EVENT_CUE_CHARS) : finding.start]
            if EVENT_CUE_PATTERN.search(before) and not BIRTH_CUE_PATTERN.search(before):
                return True

        # a code always shows its digits, and an email its "@": without them the finding is only the label of a field
        digits = sum(char.isdigit() for char in value)
        if finding.entity_type == EMAIL_ENTITY and "@" not in value:
            return True
        if finding.entity_type in CODE_ENTITIES and digits < CODE_MIN_DIGITS:
            return True

        # labels joined by stop words, with at most a count ("Date of birth 0", "Indirizzo", "2"), are the name of a
        # field, whatever the type
        words = NAME_WORD_PATTERN.findall(value)
        labels = [word for word in words if word.casefold() not in self.stop_words]
        is_label = finding.entity_type != "SECRET" and (bool(labels) or not words)
        if is_label and digits <= LABEL_MAX_DIGITS and all(word.casefold() in IGNORED_WORDS for word in labels):
            return True

        # names, places and organizations are the noisy ones: the model also tags words of code and ordinary prose
        if finding.entity_type in CAPS_RETRY_ENTITIES:
            # greetings, titles, labels, brands, stop words, ordinary vocabulary ("Uso", "Zona") and tiny words are
            # not names, unless the value is already known or the model is sure it is a person
            is_known = bool((finding.recognition_metadata or {}).get(KNOWN_VALUE_KEY))
            is_sure_person = finding.entity_type == PERSON_ENTITY and finding.score >= SURE_PERSON_SCORE
            if all(
                word.casefold() in IGNORED_WORDS
                or len(word) < MIN_ALIAS_LENGTH
                or (not is_known and not is_sure_person and self._is_vocabulary_word(word))
                for word in words
            ):
                return True

            # a lowercase value is a name only with two words or more, no stop word and one word that is not ordinary
            # vocabulary ("mario rossi", "anna verdi"), and a code identifier is never a name, unless the value is known
            is_lowercase = not any(word[0].isupper() for word in words)
            is_lowercase_name = (
                len(words) >= 2
                and not any(word.casefold() in self.stop_words for word in words)
                and not all(map(self._is_vocabulary_word, words))
            )
            is_sure_place = (
                finding.entity_type == "LOCATION"
                and finding.score >= SURE_PLACE_SCORE
                and not any(map(self._is_vocabulary_word, words))
            )
            if not is_known and is_lowercase and not is_lowercase_name and not is_sure_place:
                return True

            # a company with its legal form is sure, and "s.r.l." has the shape of a module path
            is_sure_company = finding.entity_type == "ORGANIZATION" and finding.score >= recognizers.COMPANY_SCORE
            return not is_sure_company and self._is_code_identifier(text, finding.start, finding.end)

        # everything else is masked
        return False

    def _in_path(self, text: str, finding: RecognizerResult) -> bool:
        """
        Tell whether a finding lies inside a project path written in the text, such as ``CONTEXT.md`` or
        ``people/Mario Rossi.pdf``. Secrets are never left in clear.

        :param text: the original text
        :param finding: the finding
        :return: True when the finding is part of a visible path, and so stays in clear
        """
        # only paths that contain the value can hold it
        value = text[finding.start : finding.end]
        if finding.entity_type == "SECRET" or not value:
            return False
        for name in self.path_names:
            if value not in name:
                continue

            # find each place where the name is written around the finding, and check that it reads as a path there
            start = text.find(name, max(0, finding.end - len(name)), finding.start + len(name))
            while start != -1 and start <= finding.start:
                end = start + len(name)
                if end >= finding.end and self._reads_as_path(text, start, end, name):
                    return True
                start = text.find(name, start + 1, finding.start + len(name))
        return False

    @staticmethod
    def _reads_as_path(text: str, start: int, end: int, name: str) -> bool:
        """
        Tell whether a name written in a text stands there as a path: a whole token, with an extension or a slash.

        :param text: the text
        :param start: where the name starts
        :param end: where the name ends, exclusive
        :param name: the path or file name
        :return: True for ``notes/Mario Rossi.md`` or ``Mario Rossi/``, False for ``Mario Rossi`` in a sentence
        """
        # the name must not be part of a longer word
        before = text[start - 1] if start > 0 else ""
        after = text[end] if end < len(text) else ""
        if before.isalnum() or before == "_" or after.isalnum() or after == "_":
            return False

        # an extension or a slash makes it a path; a bare word is still read as prose
        return "/" in name or before == "/" or after == "/" or bool(PATH_EXTENSION_PATTERN.search(name))

    def _placeholder_for(self, value: str, entity_type: str) -> str:
        """
        Return the placeholder of a value, creating it the first time the value is seen.

        :param value: the original value found in the text
        :param entity_type: the Presidio entity name of the value
        :return: the placeholder
        """
        # reuse the placeholder of a written form seen before, such as a surname that was part of a full name
        label = ENTITY_LABELS[entity_type]
        normalize = NORMALIZERS.get(label, _normalize_words)
        for form, known in self.store.aliases.items():
            if PLACEHOLDER_PATTERN.fullmatch(known).group(1) == label and normalize(form) == normalize(value):
                return known

        # build the key that identifies this value inside the session
        key = f"{label}|{normalize(value)}"

        # create the placeholder when the value is new
        if key not in self.store.keys:
            self.store.add(key, self.store.next_placeholder(label), value)

        # remember this written form, so it is masked again even where it is not recognized. Names, places and
        # organizations are remembered only when they contain a real name word, never for "più" or "mese"
        placeholder = self.store.keys[key]
        is_rememberable = entity_type not in CAPS_RETRY_ENTITIES or bool(self._name_parts(value))
        if len(value) >= MIN_ALIAS_LENGTH and is_rememberable:
            self.store.add_alias(value, placeholder)

        # remember the single words of a person name too, so "Luca" alone is masked in a later sentence
        if entity_type == PERSON_ENTITY:
            for part in self._name_parts(value):
                self.store.add_alias(part, placeholder)

        # return the placeholder of the value
        return placeholder

    @staticmethod
    def _canonical(match: re.Match[str]) -> str:
        """
        Rewrite a placeholder match in canonical form, fixing case and spaces added by a model.

        :param match: a match of ``PLACEHOLDER_PATTERN``
        :return: the placeholder, for example ``<PERSON_1>``
        """
        # rebuild the placeholder from its label and number
        return f"<{match.group(1).upper()}_{match.group(2)}>"

    @staticmethod
    def _overlaps(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
        """
        Tell whether a span overlaps any of the given spans.

        :param start: start of the span
        :param end: end of the span, exclusive
        :param spans: the spans to compare with, sorted and without overlaps between them
        :return: True when there is an overlap
        """
        # only the neighbours in the sorted list can overlap: the span before and the span that starts at or after
        index = bisect_left(spans, (start, start))
        before = index > 0 and spans[index - 1][1] > start
        after = index < len(spans) and spans[index][0] < end
        return before or after
