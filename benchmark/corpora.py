"""
The texts of the benchmark: invented ones of this repository, and public datasets downloaded at a fixed revision.

The public datasets are not part of this repository. Each file is fetched once from Hugging Face in ``benchmark/data``
and refused when its checksum is not the expected one, so everybody measures on the same texts.
"""

import hashlib
import json
import re
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from benchmark.texts import DEVELOPMENT_TEXTS, HELD_OUT_TEXTS

DATA_DIR = Path(__file__).parent / "data"
MARKUP = re.compile(r"\[\[([A-Z]+)\|(.+?)\]\]", re.DOTALL)

# the public files: address at a fixed revision, and SHA-256 of the content
NYM = (
    "https://huggingface.co/datasets/Wismut/nym-pii-multilingual-data/resolve/abe23bf08c305f5824b1643dc4f079f06ccb2ad1/"
)
REDACTION_BENCH = (
    "https://huggingface.co/datasets/RedactionBench/RedactionBench/resolve/77684d7ea74207e6086ae3a05f46ddc69ca753d2/"
)
FILES = {
    "nym_test.jsonl": (NYM + "test.jsonl", "7b07818ec2767c0ac81b91ed3701771d5f23038da1b71ba4705f02fa5fe85ff9"),
    "documents.ndjson": (
        REDACTION_BENCH + "data/documents.ndjson",
        "0656c4cd644cf323751b61f49c4587934ea5c0e1df0f8aa9a71eefe31138610f",
    ),
    "score.py": (REDACTION_BENCH + "score.py", "08321b3e94c4b3c242dba789e9615509254563ccf857ec28859a3155028f9015"),
    "rscore_v2.py": (
        REDACTION_BENCH + "rscore_v2.py",
        "4c49a0e59f6df422cf871f7148e0385ebb83489b80831c1a46fe7533b49e06ad",
    ),
    "rscore_v2_product.py": (
        REDACTION_BENCH + "rscore_v2_product.py",
        "4851b835e1526dec98eb4692746353e2482642f58f5b14618cd730cabc9c62ac",
    ),
}

# The labels of NYM that Ombria says it masks. The others (dates, times, countries, user names, customer numbers and
# so on) are not in its scope: they count only in the figure on every labeled value.
NYM_SCOPE = {
    "GIVEN_NAME": "PERSON",
    "SURNAME": "PERSON",
    "COMPANY_NAME": "ORG",
    "CITY": "LOCATION",
    "STATE": "LOCATION",
    "STREET_ADDRESS": "ADDRESS",
    "STREET_NAME": "ADDRESS",
    "BUILDING_NUMBER": "ADDRESS",
    "SECONDARY_ADDRESS": "ADDRESS",
    "ZIP_CODE": "ADDRESS",
    "PHONE": "PHONE",
    "FAX_NUMBER": "PHONE",
    "EMAIL": "EMAIL",
    "DATE_OF_BIRTH": "BIRTH_DATE",
    "IBAN": "IBAN",
    "CREDIT_DEBIT_CARD": "CARD",
    "TAX_ID": "ID",
    "SSN": "ID",
    "GOVERNMENT_ID": "ID",
    "PASSPORT": "ID",
    "DRIVERS_LICENSE": "ID",
    "LICENSE_PLATE": "PLATE",
    "PASSWORD": "SECRET",
    "API_KEY": "SECRET",
    "IPV4": "IP",
    "IPV6": "IP",
}

# NYM does not say the language of a text: it is the one whose common words, listed here, are clearly the most frequent
COMMON_WORDS = {
    "it": "il lo gli della del dello nella nel alla al è sono che per di con una non ho dal",
    "en": "the and of to is for with was has this that your you from on are my we",
    "es": "el los las del que para con una por su está se y en al mi",
    "pt": "o os as do da dos em um uma para não com que é seu ao no na",
    "fr": "le les des du est pour dans une et que sur votre au vous avec pas",
    "de": "der die das und ist mit für von den ein eine nicht zu auf im",
    "nl": "het een en van de is voor met op niet dat zijn te aan",
    "ro": "și de la cu pentru în este din pe care nu un o al",
}
MIN_COMMON_WORDS = 4
TEXTS_PER_LANGUAGE = 500


@dataclass(frozen=True)
class Span:
    """
    A sensitive value inside a text.

    :ivar kind: the type of the value
    :ivar start: first character
    :ivar end: end of the value, exclusive
    :ivar in_scope: whether it is a type of value that Ombria says it masks
    """

    kind: str
    start: int
    end: int
    in_scope: bool = True


@dataclass(frozen=True)
class Text:
    """
    One text of the benchmark.

    :ivar name: how the report calls it
    :ivar content: the text
    :ivar spans: its sensitive values
    """

    name: str
    content: str
    spans: tuple[Span, ...] = ()


def fetch(name: str) -> Path:
    """
    Download a public file, unless it is already there, and check its content.

    :param name: a key of ``FILES``
    :return: the local file
    :raises ValueError: if the content is not the expected one
    """
    # download it once
    url, expected = FILES[name]
    path = DATA_DIR / name
    if not path.is_file():
        print(f"downloading {url}")
        DATA_DIR.mkdir(exist_ok=True)
        with urllib.request.urlopen(url) as response:
            path.write_bytes(response.read())

    # another content would give figures that cannot be compared, and two of the files are programs
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"{path} is not the expected file: delete it and try again")
    return path


def parse_markup(name: str, annotated: str) -> Text:
    """
    Split an annotated text into the clean text and its marked values.

    :param name: the name of the text
    :param annotated: text with ``[[TYPE|value]]`` markup
    :return: the text without markup, with the spans of the marked values
    """
    # rebuild the text piece by piece, remembering where each value lands
    clean = ""
    spans = []
    last = 0
    for match in MARKUP.finditer(annotated):
        clean += annotated[last : match.start()]
        spans.append(Span(match.group(1), len(clean), len(clean) + len(match.group(2))))
        clean += match.group(2)
        last = match.end()

    # add the text after the last mark
    return Text(name, clean + annotated[last:], tuple(spans))


def language_of(text: str) -> str:
    """
    Guess the language of a text from its common words.

    :param text: the text
    :return: a key of ``COMMON_WORDS``, or an empty string when no language is clearly ahead
    """
    # count the common words of each language
    words = re.findall(r"\w+", text.lower())
    counts = {language: sum(word in common.split() for word in words) for language, common in COMMON_WORDS.items()}
    best, second = sorted(counts, key=counts.__getitem__, reverse=True)[:2]

    # close languages share many words, so a small lead says nothing
    is_clear = counts[best] >= MIN_COMMON_WORDS and counts[best] >= 1.5 * counts[second]
    return best if is_clear else ""


def nym(language: str) -> Iterator[Text]:
    """
    Read the first texts of a language from the test split of NYM.

    :param language: ``it`` or ``en``
    :return: at most ``TEXTS_PER_LANGUAGE`` texts, always the same
    """
    # keep the order of the file, so nothing is chosen by hand
    found = 0
    with fetch("nym_test.jsonl").open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            record = json.loads(line)
            if language_of(record["text"]) != language:
                continue
            spans = (
                Span(
                    NYM_SCOPE.get(item["label"], item["label"]), item["start"], item["end"], item["label"] in NYM_SCOPE
                )
                for item in record["entities"]
            )
            yield Text(f"line {number}", record["text"], tuple(spans))
            found += 1
            if found == TEXTS_PER_LANGUAGE:
                return


def redaction_bench() -> Iterator[Text]:
    """
    Read the documents of RedactionBench. Its own program gives the score, so the texts come without spans.

    :return: the documents, named by their identifier
    """
    # one document per line
    with fetch("documents.ndjson").open(encoding="utf-8") as lines:
        for line in lines:
            document = json.loads(line)
            yield Text(document["document_id"], document["text"])


# the sets of texts, by the name used on the command line
CORPORA = {
    "development": lambda: (parse_markup(*item) for item in DEVELOPMENT_TEXTS),
    "held-out": lambda: (parse_markup(*item) for item in HELD_OUT_TEXTS),
    "nym-it": lambda: nym("it"),
    "nym-en": lambda: nym("en"),
    "redaction-bench": redaction_bench,
}
