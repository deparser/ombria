"""Tests of the figures of the benchmark: a wrong count would make the masking look better than it is."""

from benchmark.corpora import Span, Text, parse_markup
from benchmark.run import compare, summarize


def test_the_figures_count_what_stays_in_clear():
    """A partial mask leaks its missing letters, and only a mask far from every value is in excess."""
    # "Anna Verdi" is half masked, the date is out of scope, "torta" is masked in excess
    marked = parse_markup("note", "[[PERSON|Anna Verdi]] torta 2026")
    text = Text(marked.name, marked.content, (*marked.spans, Span("DATE", 17, 21, in_scope=False)))
    assert text.content[17:21] == "2026"
    figures = summarize([text], [compare(text, [Span("PERSON", 0, 5), Span("ORG", 11, 16)])])

    # 5 letters of 9 are in clear, or 9 characters of 13 with the date
    assert (figures["values"], figures["fully_masked"], figures["partly_masked"]) == (1, 0, 1)
    assert (figures["leaked_characters"], figures["leaked_characters_every_label"]) == (0.5556, 0.6923)
    assert figures["masked_in_excess"] == 1
