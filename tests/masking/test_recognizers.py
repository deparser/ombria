"""Tests for the recognizers that look at the shape only. All values are fictional."""

import pytest

VALID_IBAN = "IT60X0542811101000000123456"
BAD_IBAN = "IT60X0542811101000000123457"  # wrong checksum
VALID_TAX_CODE = "RSSMRA85T10A562S"
BAD_TAX_CODE = "FRRLCU78E12L219X"  # wrong check character


@pytest.mark.parametrize("code", [VALID_TAX_CODE, BAD_TAX_CODE, BAD_TAX_CODE.lower()])
def test_fiscal_code_is_masked_even_with_a_wrong_check_character(masker, code):
    """A fiscal code is masked whether or not its check character is right, in upper or lower case."""
    # mask a sentence with the code
    masked = masker.mask(f"Il codice fiscale è {code}.")

    # the code is gone and has the right label
    assert code not in masked
    assert "<TAX_CODE_1>" in masked


def test_fiscal_code_with_omocodia_is_masked(masker):
    """Digits replaced by letters (omocodia) do not hide the code."""
    # a code where some digits are replaced by letters
    code = "RSSMRA85T10A56LS"
    assert code not in masker.mask(f"CF {code}")


@pytest.mark.parametrize(
    "iban",
    [
        VALID_IBAN,
        BAD_IBAN,
        "IT60 X054 2811 1010 0000 0123 457",
        "DE89 3704 0044 0532 0130 00",
        "GB29NWBK60161331926819",
    ],
)
def test_iban_is_masked_whatever_the_checksum_and_country(masker, iban):
    """Valid and invalid IBANs, Italian and foreign, written compact or in groups, are masked as IBAN."""
    # mask a sentence with the IBAN
    masked = masker.mask(f"Bonifico su IBAN {iban} entro venerdì.")

    # the number is gone, the label is right, and the words around it stay
    assert iban not in masked
    assert "<IBAN_1>" in masked
    assert masked.endswith("entro venerdì.")


def test_iban_does_not_swallow_the_words_after_it(masker):
    """The grouped form stops at the end of the number."""
    # an IBAN followed by lowercase words
    masked = masker.mask("IBAN IT60 X054 2811 1010 0000 0123 457 intestato a un cliente")

    # the words are still there
    assert masked.endswith("intestato a un cliente")


def test_lowercase_compact_iban_is_masked(masker):
    """A compact IBAN typed in lowercase is masked too."""
    # mask a lowercase compact IBAN
    assert "it60x05428" not in masker.mask(f"iban {VALID_IBAN.lower()}")


@pytest.mark.parametrize(
    "text", ["partita IVA 01234567890", "P.IVA: 01234567890", "p. iva 01234567890", "VAT 01234567890"]
)
def test_vat_number_with_context_is_masked(masker, text):
    """An 11-digit number after "partita IVA" or "VAT" is masked, even with a wrong check digit."""
    # mask the sentence
    masked = masker.mask(text)

    # the number is gone, the words stay
    assert "01234567890" not in masked
    assert "<VAT_1>" in masked
    assert masked.lower().startswith(text.lower()[:3])


def test_vat_number_with_country_prefix_is_masked(masker):
    """The EU format with the IT prefix is masked without needing context."""
    # mask a prefixed number
    assert "IT01234567890" not in masker.mask("Fattura a IT01234567890")


def test_eleven_digits_without_context_are_not_a_vat_number(masker):
    """A bare 11-digit number is not treated as a VAT number."""
    # an order number
    assert "<VAT_" not in masker.mask("Ordine numero 12345678901 spedito ieri")


def test_ordinary_text_is_left_alone(masker):
    """Words and numbers that only look a little like codes are not masked."""
    # plain sentences with long words and numbers
    text = "La internazionalizzazione costa 1234,56 euro. Il codice progetto è AB-1234 e la riunione è alle 10:30."
    assert masker.mask(text) == text


@pytest.mark.parametrize(
    "address",
    [
        "via Garibaldi 45",
        "Via Giuseppe Garibaldi 45, 10122",
        "VIA TOLEDO 100, 80134",
        "piazza San Marco, 3",
        "corso Vittorio Emanuele n. 12/B",
        "via dell'Indipendenza 7",
    ],
)
def test_street_address_is_masked(masker, address):
    """Italian street addresses are masked as ADDRESS, in any case."""
    # mask a sentence with the address
    masked = masker.mask(f"Abito in {address} da anni.")

    # the street, the name and the number are gone
    assert masked == "Abito in <ADDRESS_1> da anni."


def test_address_includes_postal_code_and_city(masker):
    """The postal code and the capitalized city after the number are part of the address."""
    # an address followed by CAP and city
    assert masker.mask("Scrivi a via Roma 10, 20121 Milano.") == "Scrivi a <ADDRESS_1>."


def test_postal_code_followed_by_a_city_is_masked(masker):
    """A postal code with a capitalized city is masked even without a street."""
    # CAP and city alone
    assert masker.mask("Spedire a 10122 Torino subito") == "Spedire a <ADDRESS_1> subito"


@pytest.mark.parametrize("text", ["Il corso di laurea dura tre anni.", "Mandami la mail via email.", "Codice 12345 ok"])
def test_text_without_address_is_unchanged(masker, text):
    """Words like "corso" or "via" and plain numbers are not addresses."""
    # nothing is replaced
    assert masker.mask(text) == text


@pytest.mark.parametrize(
    "text",
    ["Mario è nato a Roma il 12/05/1978.", "nata il 3 marzo 1985", "NATO A: NAPOLI IL 03/04/1990"],
)
def test_birth_date_is_masked(masker, text):
    """The date after "nato/nata ... il" is masked as BIRTH_DATE, and only that date."""
    # the date is gone
    masked = masker.mask(text)
    assert "<BIRTH_DATE_1>" in masked
    assert "1978" not in masked and "1985" not in masked and "1990" not in masked


def test_other_dates_stay_visible(masker):
    """Dates that are not birth dates are not masked by default."""
    # a meeting date
    assert masker.mask("La riunione è il 12/05/2025.") == "La riunione è il 12/05/2025."


def test_compact_code_that_is_not_an_iban_is_left_alone(masker):
    """A base64 or hash string that starts like an IBAN, with a wrong checksum and length, is not an IBAN."""
    # strings with the shape of an IBAN prefix but no valid checksum and a wrong length
    text = "hash GB12ABCDEF1234567890ABCDEFGH12 e AB12CDEFGHIJKLMNOPQRSTUV"

    # no IBAN is found
    assert "<IBAN" not in masker.mask(text)


def test_compact_iban_with_a_typo_is_masked_after_the_word_iban(masker):
    """The word IBAN just before a value is enough, whatever the checksum or the length."""
    # a value with a bad checksum and a made-up country
    masked = masker.mask("IBAN: ZZ12ABCD1234567890123 per il bonifico")

    # the value is masked
    assert "ZZ12" not in masked


def test_compact_iban_with_valid_checksum_is_masked_without_context(masker):
    """A valid foreign IBAN of a country that is not in the length table is masked anywhere."""
    # the IBAN of Malta, with a valid checksum
    assert "MT84MALT011000012345MTLCAST001S" not in masker.mask("Conto MT84MALT011000012345MTLCAST001S aperto")


@pytest.mark.parametrize(
    "text",
    [
        "Chiamami al 333 123 4567",
        "Tel. 06 1234 5678",
        "numero +39 333 1234567",
        "WhatsApp: 0039 347 9876543",
        "Cell (+39) 333-7654321",
        "scrivi a +44 20 7946 0958",
    ],
)
def test_phone_numbers_are_masked(masker, text):
    """Italian mobile and landline numbers and international numbers are masked."""
    # the digits are gone
    masked = masker.mask(text)
    assert "<PHONE_1>" in masked


@pytest.mark.parametrize(
    "text",
    [
        "La riunione è alle 12:34 di oggi",
        "Aggiornato il 02.03.2024 alle 10.30",
        "Il timestamp 1718000000 e la versione 3.5.1",
        "Misura 12.5 x 7.25 cm, peso 1234567",
        "Costa 1.234.567 euro",
    ],
)
def test_times_dates_and_measures_are_not_phones(masker, text):
    """Numbers that are not phone shaped are left alone."""
    # nothing is masked
    assert "<PHONE" not in masker.mask(text)


def test_bare_number_with_phone_context_is_masked(masker):
    """A number that is not phone shaped is masked when a context word comes before it."""
    # a short unusual number after the word "tel"
    assert "<PHONE_1>" in masker.mask("tel: 1234 56789")


@pytest.mark.parametrize(
    "secret",
    [
        "sk-or-v1-abcdefghijklmnopqrstuvwxyz0123456789",
        "sk-abcdefghijklmnopqrstuvwx",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "github_pat_11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz",
        "AIzaSyA-abcdefghijklmnopqrstuvwxyz01234",
        "AKIAABCDEFGHIJKLMNOP",
        "xoxb-123456789012-abcdefghijkl",
        "glpat-abcdefghijklmnopqrstuvwx",
        "123456789:AAFabcdefghijklmnopqrstuvwxyz012345",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijkl123",
    ],
)
def test_well_known_token_formats_are_masked(masker, secret):
    """Tokens with a known prefix are masked wherever they are written. All values are fake."""
    # mask a sentence that contains the token
    masked = masker.mask(f"Usa questa chiave {secret} subito.")

    # the token is gone and the words around it stay
    assert secret not in masked
    assert "<SECRET_1>" in masked
    assert masked.endswith("subito.")


def test_bearer_token_keeps_the_header_name(masker):
    """Only the token after the word Bearer is masked."""
    # an authorization header with a fake token
    masked = masker.mask("Authorization: Bearer abcdefghijklmnop1234567890")

    # the word stays, the token goes
    assert "abcdefghijklmnop1234567890" not in masked
    assert "Bearer" in masked


def test_private_key_block_is_masked(masker):
    """A PEM private key is masked as a whole, and the text after it stays."""
    # a fake key block
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEabcDEF123+/==\nxyz789\n-----END RSA PRIVATE KEY-----"
    masked = masker.mask(f"{key}\ndopo")

    # all of it is gone
    assert "MIIE" not in masked and "BEGIN" not in masked
    assert masked.endswith("dopo")


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("export PASSWORD=correcthorse", "correcthorse"),
        ("API_KEY=abc123def456", "abc123def456"),
        ("db_password: 'my pass phrase'", "my pass phrase"),
        ('{"token": "abcd1234efgh"}', "abcd1234efgh"),
        ('client_secret = "s3cr3t-value"', "s3cr3t-value"),
        ("password: Tr0ub4dor", "Tr0ub4dor"),
        ("https://example.org/cb?user=1&pwd=abc12345&token=zzzz9999", "abc12345"),
        ("https://example.org/cb?user=1&pwd=abc12345&token=zzzz9999", "zzzz9999"),
        ("postgres://admin:hunter22@db.example.org/app", "hunter22"),
        ("password: correcthorse", "correcthorse"),
        ("pwd = abcdef", "abcdef"),
        ('{"secret": "hunter"}', "hunter"),
        ("PASS=abc", "abc"),
        ("db_pass: lemonade", "lemonade"),
        ("password = changeme", "changeme"),
        ("login?user=1&pass=ab", "ab"),
        ("TOKEN: abc", "abc"),
    ],
)
def test_values_assigned_to_secret_keys_are_masked(masker, text, secret):
    """The value of password, token, key and similar assignments is masked in env files, JSON, YAML, URLs."""
    # the secret is gone, and the key stays readable
    masked = masker.mask(text)
    assert secret not in masked
    assert "<SECRET_" in masked


def test_secret_assignment_keeps_the_key_name(masker):
    """Only the value is masked, not the key."""
    # a key and a value
    assert masker.mask("PASSWORD=correcthorse") == "PASSWORD=<SECRET_1>"


@pytest.mark.parametrize(
    "text",
    [
        "password = get_password()",
        "self.token = token",
        "max_tokens: 100000",
        "token = os.environ['TOKEN']",
        "password: None",
        "TOKEN=${TOKEN}",
        "La password è sicura. Il token: serve per entrare.",
        "password = 'x'",
        "the password is required",
        "password: required",
        "password = password",
        "password: ***",
        "password = 'xxx'",
        'password = os.environ["X"]',
        "password: <your password>",
        "password = self.password",
        "bypass: lemonade",
        "pass: 3",
    ],
)
def test_code_and_prose_around_secret_words_are_left_alone(masker, text):
    """Variables, placeholders, counters and ordinary sentences are not secrets."""
    # nothing is masked as a secret
    assert "<SECRET" not in masker.mask(text)


def test_same_secret_gets_the_same_placeholder_and_keeps_its_case(masker):
    """A secret is restored exactly, even when two secrets differ only by case."""
    # two secrets that differ by case, one repeated
    original = "PASSWORD=abcdef1\nTOKEN=ABCDEF1\nPASSWORD=abcdef1"
    masked = masker.mask(original)

    # the repeated one shares a placeholder and everything is restored
    assert masked.count("<SECRET_1>") == 2 and "<SECRET_2>" in masked
    assert masker.unmask(masked) == original


@pytest.mark.parametrize(
    "text",
    [
        "Targa AB123CD",
        "targa: ab 123 cd",
        "la AB123CD è l'auto di mia zia",
        "veicolo grigio, AB-123-CD",
        "license plate AB123CD",
    ],
)
def test_license_plate_is_masked_with_a_context_word(masker, text):
    """An Italian plate is masked when a word such as targa or auto is near it, before or after."""
    # the plate is gone
    masked = masker.mask(text)
    assert "<PLATE_1>" in masked


@pytest.mark.parametrize(
    "text", ["codice prodotto AB123CD", "ordine AB123CD spedito", "AB123CD", "targa " + "x" * 40 + " AB123CD"]
)
def test_plate_shape_without_context_is_left_alone(masker, text):
    """A plate-shaped code with no context word nearby is not masked, to avoid false positives."""
    # nothing is reported as a plate
    assert "<PLATE" not in masker.mask(text)


def test_plate_with_forbidden_letters_is_left_alone(masker):
    """Plates never use the letters I, O, Q and U."""
    # a value with a forbidden letter
    assert "<PLATE" not in masker.mask("codice AB123OU")


@pytest.mark.parametrize("text", ["Telaio: WVWZZZ1JZXW000001", "VIN 1HGCM82633A004352", "il numero 1HGCM82633A004352"])
def test_vin_is_masked_with_context_or_valid_check_digit(masker, text):
    """A VIN is masked after a context word, or alone when its check digit is right."""
    # the VIN is gone
    assert "<VIN_1>" in masker.mask(text)


def test_seventeen_character_code_without_check_digit_is_left_alone(masker):
    """A 17-character identifier without context and with a wrong check digit is not a VIN."""
    # an identifier with a wrong check digit
    assert "<VIN" not in masker.mask("id ABCDEFGH1JKLMNPR2")
