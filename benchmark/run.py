"""
Measure the masking on the texts of ``benchmark/corpora.py``.

Usage, from the root of the repository:

    uv run python -m benchmark.run                      # every set, with the rules and the models
    uv run python -m benchmark.run --sets held-out --problems
    uv run python -m benchmark.run --rules-only

Each set writes its figures in ``benchmark/results``. Everything runs on this computer: only the public datasets are
downloaded, and nothing is sent.
"""

import argparse
import json
import random
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from benchmark.corpora import CORPORA, DATA_DIR, Span, Text, fetch
from ombria.masking.masker import Masker, build_analyzer
from ombria.masking.session import SessionStore

RESULTS_DIR = Path(__file__).parent / "results"
RESAMPLES = 1000

# from a text to what the masker replaces in it
Detector = Callable[[str], list[Span]]


def build_detector(rules_only: bool = False) -> Detector:
    """
    Build the masker exactly as the app does.

    :param rules_only: true to leave out the models
    :return: a function from a text to the spans that would be replaced
    :raises RuntimeError: if a model is not installed, because the figures would be wrong
    """
    # building the analyzer is slow, so it is shared by all the texts
    analyzer = build_analyzer(() if rules_only else None)
    if analyzer.missing_detectors:
        raise RuntimeError(f"models not available: {analyzer.missing_detectors}. Run: uv run ombria-models --download")

    def detect(text: str) -> list[Span]:
        """
        Find what the masker replaces in a text, with a new session so nothing is remembered from the text before.

        :param text: the text
        :return: the replaced spans
        """
        # the same segments that the app shows and replaces
        masker = Masker(analyzer, SessionStore("benchmark"))
        return [Span(item["label"], item["start"], item["end"]) for item in masker.mask_segments(text)]

    return detect


def compare(text: Text, masked: Iterable[Span]) -> dict[str, Any]:
    """
    Compare what was masked in a text with its sensitive values. Only letters and digits count, so a space or a dot
    left out of a mask is not an error.

    :param text: the text with its sensitive values
    :param masked: the spans that were replaced
    :return: ``values``, one ``(span, characters, leaked characters)`` per sensitive value, and ``extra``, the masked
        spans that touch no sensitive value
    """
    # mark every character that is masked
    masked = list(masked)
    hidden = {position for span in masked for position in range(span.start, span.end)}

    # count the characters of each value that stay in clear
    values = []
    for span in text.spans:
        characters = [position for position in range(span.start, span.end) if text.content[position].isalnum()]
        values.append((span, len(characters), sum(position not in hidden for position in characters)))

    # what is masked far from any labeled value is masked in excess
    extra = [span for span in masked if not any(span.start < gold.end and gold.start < span.end for gold in text.spans)]
    return {"values": values, "extra": extra}


def leaked_share(comparisons: list[dict[str, Any]], every_label: bool = False) -> float:
    """
    Compute the share of sensitive characters left in clear.

    :param comparisons: the output of ``compare`` for each text
    :param every_label: true to count also the types of value that Ombria does not say it masks
    :return: a number between 0 and 1
    """
    # a long value weighs more than a short one
    counted = [value for item in comparisons for value in item["values"] if value[0].in_scope or every_label]
    return sum(leaked for _, _, leaked in counted) / max(1, sum(characters for _, characters, _ in counted))


def interval(comparisons: list[dict[str, Any]]) -> list[float]:
    """
    Estimate how much the leaked share depends on the texts that were picked (95% bootstrap interval).

    :param comparisons: the output of ``compare`` for each text
    :return: the lower and the upper bound
    """
    # draw the texts again many times, always in the same way
    generator = random.Random(0)
    shares = sorted(leaked_share(generator.choices(comparisons, k=len(comparisons))) for _ in range(RESAMPLES))
    return [round(shares[int(RESAMPLES * 0.025)], 4), round(shares[int(RESAMPLES * 0.975)], 4)]


def summarize(texts: list[Text], comparisons: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Put together the figures of a set of texts.

    :param texts: the texts
    :param comparisons: the output of ``compare`` for each text
    :return: the figures, ready for JSON
    """
    # count the values fully masked, by type
    kinds: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    partial = 0
    for comparison in comparisons:
        for span, characters, leaked in comparison["values"]:
            if span.in_scope:
                kinds[span.kind][0] += leaked == 0
                kinds[span.kind][1] += 1
                partial += 0 < leaked < characters

    # the words give the scale of the over-masking
    words = sum(len(text.content.split()) for text in texts)
    extra = sum(len(comparison["extra"]) for comparison in comparisons)
    return {
        "texts": len(texts),
        "values": sum(total for _, total in kinds.values()),
        "fully_masked": sum(masked for masked, _ in kinds.values()),
        "partly_masked": partial,
        "leaked_characters": round(leaked_share(comparisons), 4),
        "leaked_characters_95": interval(comparisons),
        "leaked_characters_every_label": round(leaked_share(comparisons, every_label=True), 4),
        "masked_in_excess": extra,
        "masked_in_excess_per_1000_words": round(extra / words * 1000, 1),
        "fully_masked_by_type": {kind: f"{masked}/{total}" for kind, (masked, total) in sorted(kinds.items())},
    }


def official_score(texts: list[Text], masked: list[list[Span]]) -> dict[str, Any]:
    """
    Score the documents of RedactionBench with the program of its authors.

    :param texts: the documents
    :param masked: the spans replaced in each document
    :return: the mean R-Score, the share of the mandatory values that is masked, and the R-Score of each category
    """
    # the program is part of the dataset and reads one line per document
    predictions = DATA_DIR / "predictions.ndjson"
    lines = (
        json.dumps({"document_id": text.name, "predictions": [{"start": s.start, "end": s.end} for s in spans]})
        for text, spans in zip(texts, masked, strict=True)
    )
    predictions.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # run it as it is, after checking that its files are the expected ones
    program, documents, *_ = (
        fetch(name) for name in ("score.py", "documents.ndjson", "rscore_v2.py", "rscore_v2_product.py")
    )
    command = [sys.executable, str(program), "--dataset", str(documents), "--predictions", str(predictions)]
    report = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)

    # the share of the values that must be hidden is easier to read than the score
    covered, total = (
        sum(document[key] for document in report["document_scores"])
        for key in ("mandatory_coverage_sum", "mandatory_total")
    )
    return {
        "texts": report["documents"],
        "r_score": round(report["mean_rscore"], 4),
        "mandatory_masked": round(covered / total, 4),
        "r_score_by_category": {name: round(score, 4) for name, score in report["per_category"].items()},
    }


def show_problems(texts: list[Text], comparisons: list[dict[str, Any]]) -> None:
    """
    Print every value left in clear and everything masked in excess.

    :param texts: the texts
    :param comparisons: the output of ``compare`` for each text
    :return: nothing
    """
    # one line per problem, with the text it comes from
    for text, comparison in zip(texts, comparisons, strict=True):
        for span, characters, leaked in comparison["values"]:
            if leaked and span.in_scope:
                state = "MISSED" if leaked == characters else "PARTIAL"
                print(f"  {state:8} {text.name}: {span.kind} {text.content[span.start : span.end]!r}")
        for span in comparison["extra"]:
            print(f"  EXCESS   {text.name}: {span.kind} {text.content[span.start : span.end]!r}")


def main() -> None:
    """
    Measure the chosen sets and write their figures.

    :return: nothing
    """
    # read the options
    parser = argparse.ArgumentParser(description="Measure the masking.")
    parser.add_argument("--sets", nargs="+", choices=CORPORA, default=list(CORPORA), help="the sets of texts")
    parser.add_argument("--rules-only", action="store_true", help="leave out the models")
    parser.add_argument("--problems", action="store_true", help="print each value missed or masked in excess")
    options = parser.parse_args()

    # the models and the rules alone are kept in separate files
    detect = build_detector(options.rules_only)
    suffix = "-rules-only" if options.rules_only else ""
    RESULTS_DIR.mkdir(exist_ok=True)
    for name in options.sets:
        texts = list(CORPORA[name]())
        started = time.monotonic()
        masked = []
        for number, text in enumerate(texts, 1):
            print(f"\r{name}: {number}/{len(texts)}", end="", flush=True)
            masked.append(detect(text.content))
        print(f"\r{name}: {len(texts)} texts in {time.monotonic() - started:.0f} s")

        # RedactionBench has a score of its own
        if name == "redaction-bench":
            figures = official_score(texts, masked)
        else:
            comparisons = [compare(text, spans) for text, spans in zip(texts, masked, strict=True)]
            figures = summarize(texts, comparisons)
            if options.problems:
                show_problems(texts, comparisons)

        # keep the figures in the repository, so a change shows in its history
        content = json.dumps(figures, indent=2)
        print(content)
        (RESULTS_DIR / f"{name}{suffix}.json").write_text(content + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
