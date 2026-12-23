"""Tests for the replaceable detectors of names, places and organizations (no model is needed)."""

from ombria.masking.detectors import (
    DEFAULT_DETECTORS,
    GLINER_WORD_PATTERN,
    ModelRecognizer,
    entities_of,
    fit_chunks,
    main,
    split_chunks,
)
from ombria.masking.masker import Masker, build_analyzer, missing_detectors_message
from ombria.masking.session import SessionStore


def test_chunks_cover_the_text_and_cut_at_line_ends():
    text = "uno due tre\nquattro cinque\n" * 5
    pieces = split_chunks(text, size=30)
    assert "".join(piece for _, piece in pieces) == text
    assert all(text[offset : offset + len(piece)] == piece for offset, piece in pieces)
    assert all(len(piece) <= 30 and piece.endswith(("\n", " ")) for _, piece in pieces[:-1])
    assert split_chunks("") == [] and split_chunks("x" * 70, size=30) == [(0, "x" * 30), (30, "x" * 30), (60, "x" * 10)]


def test_long_pieces_are_cut_again_until_the_model_reads_them_whole():
    """A table has many words in few characters: its pieces are halved until each fits the model."""
    # a fictional table of 1,600 characters and 1,400 words, read 300 words at a time
    table = "a,b,c,d\n" * 200
    pieces = fit_chunks(split_chunks(table), lambda piece: len(GLINER_WORD_PATTERN.findall(piece)), 300)

    # the pieces cover the text in order, and each is within the limit
    assert "".join(piece for _, piece in pieces) == table
    assert all(table[offset : offset + len(piece)] == piece for offset, piece in pieces)
    assert max(len(GLINER_WORD_PATTERN.findall(piece)) for _, piece in pieces) <= 300


def test_a_detector_plugs_into_the_masker_and_only_the_asked_entities_come_back(analyzer):
    # a fake detector that knows one name and one place, with the offsets in the text
    def detect(text):
        found = []
        for word, entity in (("Mario Rossi", "PERSON"), ("Torino", "LOCATION")):
            if word in text:
                found.append((entity, text.index(word), text.index(word) + len(word), 0.9))
        return found

    recognizer = ModelRecognizer("fake", detect, ["PERSON", "LOCATION"])
    assert [r.entity_type for r in recognizer.analyze("Mario Rossi vive a Torino", ["PERSON"])] == ["PERSON"]

    # in an analyzer made of the shape recognizers only, the fake one finds the names
    plain = build_analyzer(())
    plain.registry.add_recognizer(recognizer)
    masker = Masker(plain, SessionStore("t"))
    masked = masker.mask("Mario Rossi vive a Torino, IBAN IT60X0542811101000000123456")
    assert "Mario" not in masked and "Torino" not in masked and "IT60X05" not in masked
    assert masker.unmask(masked) == "Mario Rossi vive a Torino, IBAN IT60X0542811101000000123456"


def test_without_detectors_only_the_shapes_are_found_and_the_gap_is_reported():
    plain = build_analyzer(())
    assert plain.active_detectors == ["rules"] and plain.missing_detectors == []
    masker = Masker(plain, SessionStore("t"))
    assert "Mario" in masker.mask("Mario Rossi, tel 347 1234567") and "347" not in masker.mask("tel 347 1234567")

    # a detector that is unknown or not installed is skipped and named, with what to do
    broken = build_analyzer(("nonsense",))
    assert [name for name, _ in broken.missing_detectors] == ["nonsense"]
    assert "NOT detected" in missing_detectors_message(broken)
    assert missing_detectors_message(plain) == ""


def test_defaults_are_the_two_permissive_models_and_their_tags_map_to_masker_entities():
    assert DEFAULT_DETECTORS == ("bastion", "gliner")
    assert {"PERSON", "ADDRESS"} <= set(entities_of("bastion")) and {"PERSON", "ORGANIZATION", "LOCATION"} <= set(
        entities_of("gliner")
    )


def test_models_command_answers_help_and_refuses_no_action(capsys):
    # help is not an error; without --download nothing is fetched and the usage is printed
    assert main(["--help"]) == 0
    assert main([]) == 2
    assert "--download" in capsys.readouterr().out
