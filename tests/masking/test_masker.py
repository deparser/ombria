"""Tests for the masker. All personal data in this file is fictional."""

import pytest
from presidio_analyzer import RecognizerResult

from ombria.masking.masker import Masker
from ombria.masking.session import SessionStore

IBAN = "IT60X0542811101000000123456"
TAX_CODE = "RSSMRA85T10A562S"
VAT = "01234567897"
EMAIL = "mario.rossi@example.com"


def test_names_codes_and_emails_are_masked(masker):
    """Each kind of sensitive value disappears from the text."""
    # mask a text that contains several kinds of values
    text = f"Mi chiamo Mario Rossi, IBAN {IBAN}, codice fiscale {TAX_CODE}, scrivimi a {EMAIL}."
    masked = masker.mask(text)

    # none of the original values is left
    for value in ("Mario Rossi", IBAN, TAX_CODE, EMAIL):
        assert value not in masked

    # placeholders are there instead
    for placeholder in ("<PERSON_1>", "<IBAN_1>", "<TAX_CODE_1>", "<EMAIL_1>"):
        assert placeholder in masked


def test_iban_with_spaces_is_masked(masker):
    """An IBAN written in groups is found too."""
    # mask a spaced IBAN
    masked = masker.mask("IBAN: IT60 X054 2811 1010 0000 0123 456")

    # the number is gone
    assert "0542811" not in masked.replace(" ", "")


def test_italian_phone_numbers_are_masked(masker):
    """Mobile and landline numbers are masked, with and without prefix."""
    # mask three numbers
    masked = masker.mask("Chiama +39 333 1234567 oppure 06 1234 5678 oppure 3331234567.")

    # the numbers are gone and each one has its placeholder
    for digits in ("1234567", "5678"):
        assert digits not in masked
    assert masked.count("<PHONE_") == 3


def test_vat_number_is_masked(masker):
    """An Italian VAT number is masked."""
    # mask a VAT number
    masked = masker.mask(f"Partita IVA {VAT}")

    # the number is gone
    assert VAT not in masked


def test_unmask_restores_the_original_text(masker):
    """Masking then unmasking gives back the original text."""
    # round trip
    text = f"Mario Rossi vive a Milano, IBAN {IBAN}, email {EMAIL}."
    assert masker.unmask(masker.mask(text)) == text


def test_same_value_gets_the_same_placeholder(masker):
    """A value that appears twice is replaced by the same placeholder both times."""
    # mask a text with a repeated name
    masked = masker.mask("Mario Rossi ha scritto a Anna Verdi. Poi Mario Rossi ha risposto.")

    # the repeated name uses one placeholder
    assert masked.count("<PERSON_1>") == 2
    assert masked.count("<PERSON_2>") == 1


def test_masking_is_stable_across_calls(masker):
    """The same text masked twice in a session gives the same result."""
    # mask the same text two times
    text = "Mi chiamo Mario Rossi."
    assert masker.mask(text) == masker.mask(text)


def test_placeholders_follow_reading_order(masker):
    """The first name in the text is number 1."""
    # mask two names
    masked = masker.mask("Anna Verdi scrive a Mario Rossi.")

    # numbers grow from left to right
    assert masked.index("<PERSON_1>") < masked.index("<PERSON_2>")


def test_masking_twice_changes_nothing(masker):
    """Already masked text is left alone, as happens when a conversation is sent again."""
    # mask a text and mask the result
    once = masker.mask("Mi chiamo Mario Rossi, email " + EMAIL)
    assert masker.mask(once) == once


def test_name_variants_share_a_placeholder(masker):
    """The same person written in a different order keeps one placeholder."""
    # mask two forms of the same name
    masked = masker.mask("Mario Rossi e poi Rossi Mario.")

    # one placeholder only
    assert "<PERSON_2>" not in masked


def test_iban_variants_share_a_placeholder(masker):
    """An IBAN with and without spaces is the same value."""
    # mask both forms
    masked = masker.mask(f"{IBAN} e IT60 X054 2811 1010 0000 0123 456")

    # one placeholder only
    assert masked.count("<IBAN_1>") == 2


def test_whitelist_keeps_chosen_values(analyzer):
    """A whitelisted value is never masked."""
    # create a masker that allows "Roma"
    masker = Masker(analyzer, SessionStore("test"), whitelist=["Roma"])

    # Roma stays, the name does not
    masked = masker.mask("Mi chiamo Mario Rossi e vivo a Roma.")
    assert "Roma" in masked
    assert "Mario Rossi" not in masked


def test_disabled_masker_changes_nothing(analyzer):
    """A disabled masker returns the text as it is, in both directions."""
    # create a disabled masker
    masker = Masker(analyzer, SessionStore("test"), enabled=False)

    # nothing changes
    text = f"Mario Rossi, {IBAN}"
    assert masker.mask(text) == text
    assert masker.unmask("<PERSON_1>") == "<PERSON_1>"


def test_only_chosen_entities_are_masked(analyzer):
    """With a narrower entity list the other values stay visible."""
    # mask only emails
    masker = Masker(analyzer, SessionStore("test"), entities=["EMAIL_ADDRESS"])
    masked = masker.mask(f"Mario Rossi, {EMAIL}")

    # the name stays, the email goes
    assert "Mario Rossi" in masked
    assert EMAIL not in masked


def test_unknown_entity_is_rejected(analyzer):
    """An entity without a placeholder label is refused."""
    # building the masker must fail
    with pytest.raises(ValueError):
        Masker(analyzer, SessionStore("test"), entities=["NOT_AN_ENTITY"])


def test_unmask_tolerates_case_and_spaces(masker):
    """A model may write a placeholder in a slightly different way."""
    # register a name
    masker.mask("Mi chiamo Mario Rossi.")

    # variants of the placeholder are restored
    assert masker.unmask("Ciao <person_1>") == "Ciao Mario Rossi"
    assert masker.unmask("Ciao < PERSON_1 >") == "Ciao Mario Rossi"


def test_unknown_placeholders_are_reported_not_replaced(masker):
    """A placeholder invented by the model is left in place and reported."""
    # register one name
    masker.mask("Mi chiamo Mario Rossi.")

    # the invented placeholder is not touched, and it is listed
    text = "<PERSON_1> e <PERSON_7> e <PERSON_7>"
    assert masker.unmask(text) == "Mario Rossi e <PERSON_7> e <PERSON_7>"
    assert masker.find_unknown_placeholders(text) == ["<PERSON_7>"]


def test_session_mapping_survives_a_new_masker(analyzer, tmp_path):
    """A masker built on a saved session restores placeholders from before."""
    # mask in a first masker, which saves the session
    first = Masker(analyzer, SessionStore("chat", tmp_path))
    masked = first.mask("Mi chiamo Mario Rossi.")

    # a second masker on the same session restores the text
    second = Masker(analyzer, SessionStore("chat", tmp_path))
    assert second.unmask(masked) == "Mi chiamo Mario Rossi."


def test_text_without_sensitive_data_is_unchanged(masker):
    """Plain text passes through untouched."""
    # nothing to mask
    text = "Quanto fa due più due?"
    assert masker.mask(text) == text


def test_empty_text_is_unchanged(masker):
    """Empty text is returned as it is."""
    # nothing to do
    assert masker.mask("") == ""
    assert masker.unmask("") == ""


def test_known_value_is_masked_even_where_the_model_misses_it(masker):
    """After a name is found once, it is masked everywhere, whatever the sentence around it."""
    # register the name in a sentence where it is recognized
    masker.mask("Mi chiamo Mario Rossi.")

    # in a short sentence the name finder alone misses it, but the session remembers it
    assert masker.mask("Ciao Mario Rossi!") == "Ciao <PERSON_1>!"
    assert masker.mask("grazie, mario rossi") == "grazie, <PERSON_1>"


def test_known_value_is_not_masked_inside_other_words(masker):
    """A remembered value matches whole words only."""
    # register a name, then use a longer word that contains it
    masker.mask("Mi chiamo Mario Rossi.")

    # the placeholder of the name is not put inside the longer word (the detector may still tag the word itself)
    assert "<PERSON_1>" not in masker.mask("Rossiniana")


def test_known_value_respects_entity_selection(analyzer):
    """A remembered value of a category that is switched off is not masked."""
    # a masker for emails only, with a name remembered by hand
    store = SessionStore("test")
    store.add("PERSON|mario rossi", "<PERSON_1>", "Mario Rossi")
    store.add_alias("Mario Rossi", "<PERSON_1>")
    masker = Masker(analyzer, store, entities=["EMAIL_ADDRESS"])

    # the name stays visible
    assert masker.mask("Ciao Mario Rossi!") == "Ciao Mario Rossi!"


def test_name_parts_are_masked_in_the_same_text(masker):
    """Surname and first name written in the other order share the placeholder of the full name."""
    # the full name is found, the inverted one is not found by the model alone
    masked = masker.mask("Il cliente Luca Ferrari ha pagato. Il conto è intestato a Ferrari Luca.")

    # both forms are masked with the same placeholder, and nothing of the name is left
    assert "Ferrari" not in masked and "Luca" not in masked
    assert masked.count("<PERSON_1>") == 2


def test_name_parts_are_remembered_across_calls(masker):
    """A single name part found in a person name is masked alone in a later sentence."""
    # register the full name
    masker.mask("Mi chiamo Mario Rossi.")

    # the surname alone is masked later, and gets the placeholder of the person
    assert masker.mask("Ha scritto Rossi") == "Ha scritto <PERSON_1>"


def test_name_part_inside_a_longer_organization_is_kept_with_it(masker):
    """A known surname inside a longer company name does not split the company."""
    # a person and a company that starts with the same word
    masked = masker.mask("Il sig. Luca Ferrari lavora per la Ferrari Impianti S.r.l. di Torino.")

    # the company is masked as a whole, not as a person plus leftovers
    assert "Impianti" not in masked


def test_titles_are_not_remembered_as_name_parts(masker):
    """Titles are not name parts, so they stay readable after a person is found."""
    # register a person written with a title
    masker.mask("Scrive la Dott.ssa Giulia Bianchi.")

    # the title is not masked in a later sentence
    assert masker.mask("La dott.ssa è in ferie") == "La dott.ssa è in ferie"


def test_particle_between_name_parts_is_merged(masker):
    """A name with a particle is masked as one person."""
    # register the surname, then use the full name with a particle
    masked = masker.mask("L'avvocato Marco De Santis ha risposto.")

    # the particle does not leak
    assert "De" not in masked.replace("Desc", "")
    assert "Santis" not in masked


def test_all_caps_names_and_places_are_masked(masker):
    """Names and places written in capitals, as in forms, are masked."""
    # a typical form header
    masked = masker.mask("COGNOME E NOME: ROSSI MARIO\nNATO A: NAPOLI")

    # the values are gone and the labels stay
    assert "ROSSI" not in masked and "MARIO" not in masked and "NAPOLI" not in masked
    assert "COGNOME E NOME" in masked


@pytest.mark.parametrize(
    "text", ["Cordiali saluti", "Cordiali Saluti e Buon Lavoro.", "Buongiorno a tutti, grazie e cordiali saluti."]
)
def test_greetings_and_closings_are_not_masked(masker, text):
    """Greetings, closings and similar common words are not mistaken for names."""
    # nothing is replaced
    assert masker.mask(text) == text


def test_whitelist_still_works_with_common_words(analyzer):
    """The user whitelist keeps working next to the built-in common words."""
    # a whitelisted city stays in clear
    masker = Masker(analyzer, SessionStore("test"), whitelist=["Milano"])
    assert "Milano" in masker.mask("Abito a Milano.")


def test_ordinary_words_are_never_remembered_as_aliases(masker):
    """A common word that the model tags as a name once does not become an alias masked everywhere."""
    # a person is found, then a text full of ordinary words
    masker.mask("Scrive Mario Rossi.")
    text = "Ancora più solo del mese scorso, ma oggi è un altro giorno."

    # nothing of it is masked, and no alias was created for those words
    assert masker.mask(text) == text
    assert not {"più", "solo", "mese", "ancora", "Più", "Solo"} & set(masker.store.aliases)


@pytest.mark.parametrize("word", ["Mese", "Uso", "Zona", "Fonte", "Note"])
def test_vocabulary_words_are_not_names(masker, word):
    """Capitalized headings made of an ordinary word are not people, places or organizations."""
    # a heading in a note
    text = f"## {word}\n\nTesto di prova."

    # the heading stays readable
    assert word in masker.mask(text)


def test_vocabulary_check_separates_words_from_names(masker):
    """The vocabulary check says yes to ordinary words and no to first names."""
    # ordinary words
    assert masker._is_vocabulary_word("mese") and masker._is_vocabulary_word("Più")

    # first names and surnames
    assert not masker._is_vocabulary_word("Mario") and not masker._is_vocabulary_word("Rossi")


@pytest.mark.parametrize(
    "text",
    [
        "Chiama mask_text per Mario",
        "Vedi ombria.masking.masker.Masker per i dettagli",
        "Apri src/ombria/masker.py ora",
        "La variabile maskedTextValue contiene il testo",
        "La costante MAX_PERSON_NAME vale 3",
    ],
)
def test_code_identifiers_are_not_names(masker, text):
    """Identifiers and paths are left alone, whatever the model thinks of them."""
    # the identifier survives
    masked = masker.mask(text)
    for token in ("mask_text", "ombria.masking.masker.Masker", "masker.py", "maskedTextValue", "MAX_PERSON_NAME"):
        if token in text:
            assert token in masked


def test_names_with_internal_capitals_are_not_code(masker):
    """A surname such as De Santis written together is still a name, not a code identifier."""
    # a surname with an internal capital letter
    assert "DeSantis" not in masker.mask("Ha scritto il signor Marco DeSantis ieri.")


def test_single_lowercase_word_is_not_a_name_but_a_known_one_still_is(masker):
    """A lowercase word is not tagged as a name, but a name seen before is masked in any case."""
    # register a person from a capitalized mention
    masker.mask("Scrive Luca Ferrari.")

    # the same surname in lowercase is still masked, being a known value
    assert "ferrari" not in masker.mask("la mail di ferrari")


@pytest.mark.parametrize(
    "text", ["Uso Telegram e Google ogni giorno.", "Ho un Garmin e un account Revolut.", "Python e GitHub."]
)
def test_brands_are_not_masked(masker, text):
    """Well-known products and services stay readable."""
    # nothing is replaced
    assert masker.mask(text) == text


@pytest.mark.parametrize(
    ("text", "leaked"),
    [
        ("Ho incontrato Mario Basso ieri.", "Basso"),
        ("Poi Basso Mario ha chiamato.", "Basso"),
        ("Ho scritto a Anna Bianco oggi.", "Bianco"),
        ("Buongiorno Luca Fiore, grazie.", "Fiore"),
    ],
)
def test_surname_that_is_a_common_word_stays_with_the_first_name(masker, text, leaked):
    """A surname that is also a word ("Basso", "Bianco") is masked with the first name next to it."""
    # the whole name is one placeholder, and the surname does not leak
    masked = masker.mask(text)
    assert leaked not in masked
    assert masked.count("<PERSON_1>") == 1


def test_common_word_surname_is_not_an_alias_alone(masker):
    """The surname is remembered only together with the first name: alone it is an ordinary word."""
    # the full form is remembered, the single word is not
    masker.mask("Ho incontrato Mario Basso ieri.")
    assert "Mario Basso" in masker.store.aliases and "Basso" not in masker.store.aliases

    # the same word in prose is left alone, and the full name is masked again
    masked = masker.mask("Il tavolo è Basso. Mario Basso torna.")
    assert "Basso" in masked.split(".")[0] and "Basso" not in masked.split(".")[1]


def test_mask_segments_rebuild_the_masked_text(analyzer):
    """Joining the segments with their placeholders gives ``mask``, and the originals give the text back."""
    # two fictional values in a sentence
    text = "Contact Mario Rossi, IBAN IT60X0542811101000000123456, then Mario Rossi again."
    masker = Masker(analyzer, SessionStore("segments"))
    segments = masker.mask_segments(text)

    # the segments are in reading order and carry the original and the label
    assert [item["start"] for item in segments] == sorted(item["start"] for item in segments)
    assert {item["label"] for item in segments} >= {"PERSON", "IBAN"}
    assert all(text[item["start"] : item["end"]] == item["original"] for item in segments)

    # one code path: replacing the segments is exactly what mask returns
    rebuilt = text
    for item in reversed(segments):
        rebuilt = rebuilt[: item["start"]] + item["placeholder"] + rebuilt[item["end"] :]
    assert rebuilt == masker.mask(text)
    assert masker.mask_segments(text, ("SECRET",)) == []


def test_field_labels_are_not_masked_but_values_are(masker):
    # the models tag the names of fields, and the counts next to them, as values: a label is never masked
    def ignored(text, entity):
        return masker._is_ignored(text, RecognizerResult(entity, 0, len(text), 0.99))

    labels = [
        ("Account email", "EMAIL_ADDRESS"),
        ("Counterparty IBAN 6", "IBAN_CODE"),
        ("Phone number", "PHONE_NUMBER"),
        ("Tax code", "IT_FISCAL_CODE"),
        ("0", "IT_IDENTITY_CARD"),
        ("Date of birth 0", "BIRTH_DATE"),
        ("Data di nascita", "BIRTH_DATE"),
        ("Home address 2", "ADDRESS"),
        ("Indirizzo", "ADDRESS"),
        ("Company", "ORGANIZATION"),
        ("Contact person", "PERSON"),
    ]
    assert [text for text, entity in labels if not ignored(text, entity)] == []

    # invented values, even with a wrong type, stay masked
    values = [
        ("nora.whitfield@example.com", "EMAIL_ADDRESS"),
        ("GB82 WEST 1234 5698 7654 32", "IBAN_CODE"),
        ("U1234567", "IBAN_CODE"),
        ("CA00000AA", "IT_IDENTITY_CARD"),
        ("+39 333 1234567", "PHONE_NUMBER"),
        ("8 January 1990", "BIRTH_DATE"),
        ("Via Roma 1", "ADDRESS"),
    ]
    assert [text for text, entity in values if ignored(text, entity)] == []


def test_table_names_are_masked_cell_by_cell(masker):
    """First names and surnames in separate cells are all masked, also a surname that is an ordinary word."""
    # a fictional table with a first name that is also a stop word and a surname that is also an adjective
    table = "id,nome,cognome\n1,Anna,Verdi\n2,Sara,Gallo"
    masked = masker.mask(table)

    # every name is replaced and the cells keep their separators
    assert not any(name in masked for name in ("Anna", "Verdi", "Sara", "Gallo"))
    assert masked.count(",") == table.count(",")


def test_lowercase_full_name_is_masked_around_a_known_first_name(masker):
    """A full name in lowercase is masked whole, even when its first name is already known."""
    # the first name is remembered from a capitalized mention
    masker.mask("Scrive Anna Verdi.")

    # the lowercase full name leaves nothing in clear
    masked = masker.mask("ho scritto ad anna verdi ieri")
    assert "anna" not in masked and "verdi" not in masked


def test_the_date_of_an_event_is_not_taken_for_a_birth_date(masker):
    """The date of a blood test stays clear, whatever label a model gave it; a birth date is still masked."""
    # a note with the date of a test, and a person born on another date
    clear = masker.mask("- Last blood test 2026-06-02: all values in range.")
    assert "2026-06-02" in clear and "BIRTH_DATE" not in clear

    # a birth date written as such is masked
    assert "03/04/1980" not in masker.mask("Mario Rossi è nato a Roma il 03/04/1980.")
