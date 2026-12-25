"""
Tests for the recognizers that look at the shape only. All values are fictional.

Every value is a row of a table, and one test reads the whole table: a failure lists all the rows that went wrong. The
detector models are left out, because these recognizers do not need them and the models are slow.
"""

import pytest

from ombria.masking.masker import Masker, build_analyzer
from ombria.masking.session import SessionStore

IBAN = "IT60X0542811101000000123456"
KEY_BLOCK = "-----BEGIN RSA PRIVATE KEY-----\nMIIEabcDEF123+/==\nxyz789\n-----END RSA PRIVATE KEY-----"

# the kind of value, the text before it, the value, the text after it: only the value is masked
MASKED = [
    # fiscal codes: right, with a wrong check character, in lower case, with letters in place of digits
    ("TAX_CODE", "Il codice fiscale è ", "RSSMRA85T10A562S", "."),
    ("TAX_CODE", "Il codice fiscale è ", "FRRLCU78E12L219X", "."),
    ("TAX_CODE", "Il codice fiscale è ", "frrlcu78e12l219x", "."),
    ("TAX_CODE", "CF ", "RSSMRA85T10A56LS", ""),
    # IBANs: valid, wrong checksum, in groups, foreign, lower case, a typo after the word, no word before
    ("IBAN", "Bonifico su IBAN ", IBAN, " entro venerdì."),
    ("IBAN", "Bonifico su IBAN ", "IT60X0542811101000000123457", " entro venerdì."),
    ("IBAN", "IBAN ", "IT60 X054 2811 1010 0000 0123 457", " intestato a un cliente"),
    ("IBAN", "Bonifico su IBAN ", "DE89 3704 0044 0532 0130 00", " entro venerdì."),
    ("IBAN", "Bonifico su IBAN ", "GB29NWBK60161331926819", " entro venerdì."),
    ("IBAN", "iban ", IBAN.lower(), ""),
    ("IBAN", "IBAN: ", "ZZ12ABCD1234567890123", " per il bonifico"),
    ("IBAN", "Conto ", "MT84MALT011000012345MTLCAST001S", " aperto"),
    # VAT numbers: after a word that names them, or with the prefix of the country
    ("VAT", "partita IVA ", "01234567890", ""),
    ("VAT", "P.IVA: ", "01234567890", ""),
    ("VAT", "p. iva ", "01234567890", ""),
    ("VAT", "VAT ", "01234567890", ""),
    ("VAT", "Fattura a ", "IT01234567890", ""),
    # addresses, with the postal code and the city, or these two alone
    ("ADDRESS", "Abito in ", "via Garibaldi 45", " da anni."),
    ("ADDRESS", "Abito in ", "Via Giuseppe Garibaldi 45, 10122", " da anni."),
    ("ADDRESS", "Abito in ", "VIA TOLEDO 100, 80134", " da anni."),
    ("ADDRESS", "Abito in ", "piazza San Marco, 3", " da anni."),
    ("ADDRESS", "Abito in ", "corso Vittorio Emanuele n. 12/B", " da anni."),
    ("ADDRESS", "Abito in ", "via dell'Indipendenza 7", " da anni."),
    ("ADDRESS", "Scrivi a ", "via Roma 10, 20121 Milano", "."),
    ("ADDRESS", "Spedire a ", "10122 Torino", " subito"),
    ("ADDRESS", "Ship to ", "1661 Coplin Avenue", " today"),
    ("ADDRESS", "CAP ", "37022", ""),
    # companies: the partners go with the legal form, also in lower case, where it looks like a module path
    ("ORG", "da pagare a ", "Bellini, Corti e Damiani S.r.l.", " entro venerdì"),
    ("ORG", "intestato a ", "Orsini-Vitale s.r.l.", ", grazie"),
    ("ORG", "Invoice from ", "Harper and Sons", " today"),
    # numbers that a company or an office gives to a person
    ("CODE", "codice cliente: ", "KX-560042", "."),
    ("CODE", "la matricola ", "4471902", " è attiva"),
    ("CODE", "numero di conto ", "A58067954837", ""),
    ("CODE", "Policy number is ", "PL-277594", "."),
    ("CODE", "patient ID=", "0099812", ""),
    # secrets: tokens with a known prefix, headers, key blocks
    *[
        ("SECRET", "Usa questa chiave ", token, " subito.")
        for token in (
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
        )
    ],
    ("SECRET", "Authorization: Bearer ", "abcdefghijklmnop1234567890", ""),
    ("SECRET", "", KEY_BLOCK, "\ndopo"),
    ("SECRET", "PASSWORD=", "correcthorse", ""),
]

# the kind of value, the text, and what must not be left of it: how much goes with the value may change
MASKED_SOMEWHERE = [
    ("BIRTH_DATE", "Mario è nato a Roma il 12/05/1978.", "1978"),
    ("BIRTH_DATE", "nata il 3 marzo 1985", "1985"),
    ("BIRTH_DATE", "NATO A: NAPOLI IL 03/04/1990", "1990"),
    ("PHONE", "Chiamami al 333 123 4567", "4567"),
    ("PHONE", "Tel. 06 1234 5678", "5678"),
    ("PHONE", "numero +39 333 1234567", "1234567"),
    ("PHONE", "WhatsApp: 0039 347 9876543", "9876543"),
    ("PHONE", "Cell (+39) 333-7654321", "7654321"),
    ("PHONE", "scrivi a +44 20 7946 0958", "0958"),
    ("PHONE", "tel: 1234 56789", "56789"),
    ("PLATE", "Targa AB123CD", "AB123CD"),
    ("PLATE", "targa: ab 123 cd", "ab 123 cd"),
    ("PLATE", "la AB123CD è l'auto di mia zia", "AB123CD"),
    ("PLATE", "veicolo grigio, AB-123-CD", "AB-123-CD"),
    ("PLATE", "license plate AB123CD", "AB123CD"),
    ("PLATE", "la targa della tua auto FQ070QQ", "FQ070QQ"),
    ("PLATE", "LICENSE_PLATE = 107-DHY", "107-DHY"),
    ("PLATE", "the van, reg VS38 BTL, is late", "VS38 BTL"),
    ("VIN", "Telaio: WVWZZZ1JZXW000001", "WVWZZZ1JZXW000001"),
    ("VIN", "VIN 1HGCM82633A004352", "1HGCM82633A004352"),
    ("VIN", "il numero 1HGCM82633A004352", "1HGCM82633A004352"),
    ("SECRET", "export PASSWORD=correcthorse", "correcthorse"),
    ("SECRET", "API_KEY=abc123def456", "abc123def456"),
    ("SECRET", "db_password: 'my pass phrase'", "my pass phrase"),
    ("SECRET", '{"token": "abcd1234efgh"}', "abcd1234efgh"),
    ("SECRET", 'client_secret = "s3cr3t-value"', "s3cr3t-value"),
    ("SECRET", "password: Tr0ub4dor", "Tr0ub4dor"),
    ("SECRET", "https://example.org/cb?user=1&pwd=abc12345&token=zzzz9999", "abc12345"),
    ("SECRET", "https://example.org/cb?user=1&pwd=abc12345&token=zzzz9999", "zzzz9999"),
    ("SECRET", "postgres://admin:hunter22@db.example.org/app", "hunter22"),
    ("SECRET", "password: correcthorse", "correcthorse"),
    ("SECRET", "pwd = abcdef", "abcdef"),
    ("SECRET", '{"secret": "hunter"}', "hunter"),
    ("SECRET", "PASS=abc", "abc"),
    ("SECRET", "db_pass: lemonade", "lemonade"),
    ("SECRET", "password = changeme", "changeme"),
    ("SECRET", "login?user=1&pass=ab", "pass=ab"),
    ("SECRET", "TOKEN: abc", "abc"),
]

# the kind of value, and a text that only looks like it holds one
LEFT_ALONE = [
    ("", "La internazionalizzazione costa 1234,56 euro. Il codice progetto è AB-1234 e la riunione è alle 10:30."),
    ("", "Il corso di laurea dura tre anni."),
    ("", "Mandami la mail via email."),
    ("", "Rispondi via email entro 2 giorni."),
    ("", "Il numero di pratica del 2026 e il conto 2026-12-20. Case number 2026, account number required."),
    ("", "Il gruppo Alfa e Beta. Sales and Support. Section 12 Main Points."),
    ("", "Codice 12345 ok"),
    ("", "La riunione è il 12/05/2025."),
    ("VAT", "Ordine numero 12345678901 spedito ieri"),
    ("IBAN", "hash GB12ABCDEF1234567890ABCDEFGH12 e AB12CDEFGHIJKLMNOPQRSTUV"),
    ("PHONE", "La riunione è alle 12:34 di oggi"),
    ("PHONE", "Aggiornato il 02.03.2024 alle 10.30"),
    ("PHONE", "Il timestamp 1718000000 e la versione 3.5.1"),
    ("PHONE", "Misura 12.5 x 7.25 cm, peso 1234567"),
    ("PHONE", "Costa 1.234.567 euro"),
    ("PLATE", "codice prodotto AB123CD"),
    ("PLATE", "ordine AB123CD spedito"),
    ("PLATE", "AB123CD"),
    ("PLATE", "targa " + "x" * 40 + " AB123CD"),
    ("PLATE", "codice AB123OU"),
    ("VIN", "id ABCDEFGH1JKLMNPR2"),
    ("SECRET", "password = get_password()"),
    ("SECRET", "self.token = token"),
    ("SECRET", "max_tokens: 100000"),
    ("SECRET", "token = os.environ['TOKEN']"),
    ("SECRET", "password: None"),
    ("SECRET", "TOKEN=${TOKEN}"),
    ("SECRET", "La password è sicura. Il token: serve per entrare."),
    ("SECRET", "password = 'x'"),
    ("SECRET", "the password is required"),
    ("SECRET", "password: required"),
    ("SECRET", "password = password"),
    ("SECRET", "password: ***"),
    ("SECRET", "password = 'xxx'"),
    ("SECRET", 'password = os.environ["X"]'),
    ("SECRET", "password: <your password>"),
    ("SECRET", "password = self.password"),
    ("SECRET", "bypass: lemonade"),
    ("SECRET", "pass: 3"),
]


@pytest.fixture(scope="module")
def new_masker():
    """
    Build the analyzer without the detector models.

    :return: a function that creates a masker with an empty session
    """
    # the analyzer is shared, the sessions are not: a value of one row is never known in the next
    analyzer = build_analyzer(())
    return lambda: Masker(analyzer, SessionStore("test"))


@pytest.fixture(scope="module")
def shapes(new_masker):
    """
    Mask one text in a session of its own.

    :param new_masker: creates the maskers
    :return: a function from a text to its masked form
    """
    # one session per text
    return lambda text: new_masker().mask(text)


def test_only_the_value_is_masked_and_the_words_around_it_stay(shapes):
    """Codes, addresses and secrets are replaced whole, with the right label, and nothing else changes."""
    results = [(shapes(before + value + after), f"{before}<{kind}_1>{after}") for kind, before, value, after in MASKED]
    assert [pair for pair in results if pair[0] != pair[1]] == []


def test_values_are_masked_in_every_way_they_are_written(shapes):
    """Dates of birth, phones, plates, frame numbers and assigned secrets do not leak, and have the right label."""
    results = [(kind, text, secret, shapes(text)) for kind, text, secret in MASKED_SOMEWHERE]
    assert [row for row in results if f"<{row[0]}_" not in row[3] or row[2] in row[3]] == []


def test_what_only_looks_like_a_value_is_left_alone(shapes):
    """Ordinary text is not changed, and lookalikes are not taken for that kind of value."""
    results = [(kind, text, shapes(text)) for kind, text in LEFT_ALONE]
    assert [row for row in results if (f"<{row[0]}" in row[2] if row[0] else row[2] != row[1])] == []


def test_same_secret_gets_the_same_placeholder_and_keeps_its_case(new_masker):
    """A secret is restored exactly, even when two secrets differ only by case."""
    # two secrets that differ by case, one repeated
    masker = new_masker()
    original = "PASSWORD=abcdef1\nTOKEN=ABCDEF1\nPASSWORD=abcdef1"
    masked = masker.mask(original)

    # the repeated one shares a placeholder and everything is restored
    assert masked.count("<SECRET_1>") == 2 and "<SECRET_2>" in masked
    assert masker.unmask(masked) == original
