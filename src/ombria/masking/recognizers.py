"""Recognizers that find values by their shape and the words next to them; a wrong check digit does not hide a value."""

import re
from collections.abc import Callable, Mapping, Sequence

from presidio_analyzer import EntityRecognizer, RecognizerResult

LANGUAGE = "it"
SHAPE_SCORE = 0.9

# Italian fiscal code: 6 letters, 2 digits, letter, 2 digits, letter, 3 digits, letter. Digits may be replaced by the
# letters LMNPQRSTUV when two people share the same code (omocodia).
_DIGIT = "[0-9LMNPQRSTUV]"
FISCAL_CODE_PATTERNS = [
    re.compile(rf"\b[A-Z]{{6}}{_DIGIT}{{2}}[A-Z]{_DIGIT}{{2}}[A-Z]{_DIGIT}{{3}}[A-Z]\b", re.IGNORECASE),
]

# IBAN of any country. Grouped form ("IT60 X054 2811 ...") must be uppercase, because with lowercase it would swallow
# the words that follow. The compact form has no spaces and looks like any long code, so base64 or hash strings would
# be reported as IBANs: it must pass the mod-97 checksum, or have the exact length of the country it starts with. A
# value written right after the word "IBAN" is reported whatever its checksum. A grouped form is so specific that it
# is always reported, so a typo in a real IBAN cannot hide it.
_IBAN_GROUPED = r"[A-Z]{2}\d{2}(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,3})?"
_IBAN_COMPACT = r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}"
IBAN_PATTERNS = [re.compile(rf"\b{_IBAN_GROUPED}\b")]
IBAN_COMPACT_PATTERNS = [re.compile(rf"\b{_IBAN_COMPACT}\b", re.IGNORECASE)]
IBAN_CONTEXT_PATTERNS = [
    re.compile(rf"(?i:\biban\b)\W{{0,4}}(?P<value>{_IBAN_GROUPED})\b"),
    re.compile(rf"(?i:\biban\b)\W{{0,4}}(?P<value>{_IBAN_COMPACT})\b", re.IGNORECASE),
]

# Length of the IBAN of the most common countries.
IBAN_LENGTHS = {
    "IT": 27,
    "SM": 27,
    "FR": 27,
    "MC": 27,
    "DE": 22,
    "GB": 22,
    "IE": 22,
    "VA": 22,
    "ES": 24,
    "CH": 21,
    "LI": 21,
    "NL": 18,
    "BE": 16,
    "AT": 20,
    "LU": 20,
    "PT": 25,
    "GR": 27,
    "PL": 28,
    "RO": 24,
    "SE": 24,
    "DK": 18,
    "NO": 15,
}


def is_plausible_iban(value: str) -> bool:
    """
    Tell whether a compact IBAN-shaped value is an IBAN: valid mod-97 checksum, or the length of its country.

    :param value: the IBAN, with or without spaces
    :return: True when the value is an IBAN, or an IBAN with a typo
    """
    # a country that is known must have the right length, even when the checksum is wrong
    compact = re.sub(r"\s", "", value).upper()
    if IBAN_LENGTHS.get(compact[:2]) == len(compact):
        return True

    # otherwise move the first four characters to the end and turn letters into numbers (A=10 ... Z=35)
    rearranged = compact[4:] + compact[:4]
    number = "".join(str(int(char, 36)) for char in rearranged)

    # a valid IBAN leaves a remainder of 1
    return int(number) % 97 == 1


# Italian VAT number: 11 digits. Alone they are too common, so they need the words "partita IVA" or "VAT" just
# before, or the "IT" prefix used in the EU format.
VAT_PATTERNS = [
    re.compile(
        r"(?:partita\s+iva|p\.?\s?iva|\bvat(?:\s+(?:number|no\.?))?)\W{0,5}(?:IT)?(?P<value>\d{11})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bIT\d{11}\b"),
]

# Italian street address: a street type, one to five words of name, a house number, then optionally the postal code
# (CAP) and the city. The keyword is case-insensitive, the city must be capitalized or in capitals.
_STREET_TYPES = "via|viale|piazza|piazzale|corso|largo|vicolo|vico|strada|lungomare|lungotevere|contrada|borgo"
# "via" is also "by means of": what follows it is then not a street
_NOT_STREET = r"(?i:(?:e-?mail|mail|pec|fax|sms|web|whatsapp|telefono|phone|app)\b)"
_NAME_WORD = r"[^\W\d_]+['\u2019]?"
_CITY = r"[A-Z\u00C0-\u00DD][^\W\d_]+(?:['\u2019-][A-Za-z\u00C0-\u00FF]+)*"
ADDRESS_PATTERNS = [
    re.compile(
        rf"(?<!\w)(?i:{_STREET_TYPES})\s+(?!{_NOT_STREET})(?:{_NAME_WORD}\s*){{1,5}}?,?\s*"
        rf"(?:(?i:n\.?|civico)\s*)?\d{{1,3}}(?:/?[A-Za-z])?"
        rf"(?:\s*,?\s*\d{{5}}(?:\s+{_CITY})?)?(?!\d)"
    ),
    re.compile(rf"(?<![\w.])\d{{5}}\s+{_CITY}"),
    # an English address, with the number first: "1661 Coplin Avenue"
    re.compile(
        r"(?<![\w.,/-])\d{1,5}[A-Z]?\s+(?:[A-Z][\w'\u2019]*\s+){1,3}"
        r"(?i:street|st|avenue|ave|road|rd|lane|ln|drive|dr|boulevard|blvd|court|ct|terrace|highway|hwy)\b\.?"
    ),
    # a postal code alone, after the words that announce it
    re.compile(
        r"(?:\bCAP|(?i:\b(?:codice\s+postale|zip(?:\s?code)?|post\s?code|postal\s+code)))\W{1,5}"
        r"(?P<value>\d{5}(?:-\d{4})?|[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2})(?!\w)"
    ),
]

# Company: capitalized words followed by a legal form. The words can be a list of partners ("Bellini, Corti e Damiani
# S.r.l."), which the models take for people, leaving the rest of the name in clear. The legal form leaves no doubt, so
# a company wins over the people inside it.
COMPANY_SCORE = 1.0
_COMPANY_WORD = r"[A-Z\u00C0-\u00DD][\w'\u2019]*"
_COMPANY_FORM = (
    r"(?:(?i:s\.\s?r\.\s?l\.?(?:\s?s\.?)?|s\.\s?p\.\s?a\.?|s\.\s?n\.\s?c\.?|s\.\s?a\.\s?s\.?|srls?)"
    r"|SPA|SNC|SAS|(?:&|e|and) (?:[Ff]igli|[Ss]ons|[Aa]ssociati|[Pp]artners?|Co)\b\.?"
    r"|Ltd\b\.?|Limited|LLC|LLP|PLC|Inc\b\.?|Corp\b\.?|GmbH)"
)
COMPANY_PATTERNS = [
    re.compile(
        rf"(?<!\w){_COMPANY_WORD}(?:(?:, ?| e | ed | and | & |[ -]){_COMPANY_WORD}){{0,4}},? {_COMPANY_FORM}(?!\w)"
    ),
]

# Birth date: only the date written after "nato/nata ... il" is reported, as numbers or with the month name.
_MONTHS = "gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre"
BIRTH_DATE_PATTERNS = [
    re.compile(
        rf"\bnat[oa]\b[^\n\d]{{0,40}}?\bil\s+"
        rf"(?P<value>\d{{1,2}}(?:[/.\-]\d{{1,2}}[/.\-]|\s+(?:{_MONTHS})\s+)\d{{2,4}})",
        re.IGNORECASE,
    ),
]


# Italian phone number. Mobile numbers start with 3, landlines with 0, international numbers with + or 00. A number
# must not touch other digits, dots, colons, dashes or slashes, so times, dates, measures and ids are left alone. Any
# other number needs a context word just before it.
_PHONE_BORDER_START = r"(?<![\w.:/+-])"
_PHONE_BORDER_END = r"(?![\w]|[.:/-]\d)"
_PHONE_PREFIX = r"(?:\(?(?:\+|00)\d{1,3}\)?[ .-]?)?"
PHONE_PATTERNS = [
    re.compile(
        rf"{_PHONE_BORDER_START}{_PHONE_PREFIX}3\d{{2}}(?:[ .-]?\d{{3}}[ .-]?\d{{3,4}}|[ .-]\d{{2}}[ .-]\d{{2}}[ .-]\d{{2,3}}){_PHONE_BORDER_END}"
    ),
    re.compile(
        rf"{_PHONE_BORDER_START}(?:\(?(?:\+|00)39\)?[ .-]?)?0\d{{1,3}}(?:[ .-]?\d{{2,4}}){{2,3}}{_PHONE_BORDER_END}"
    ),
    re.compile(rf"{_PHONE_BORDER_START}(?:\+|00)(?!39)\d{{1,3}}(?:[ .-]?\d{{2,4}}){{2,4}}{_PHONE_BORDER_END}"),
    re.compile(
        r"\b(?:tel|telefono|cell|cellulare|phone|mobile|whatsapp|fax)\b\.?\W{0,5}"
        r"(?P<value>\+?\d[\d ./-]{6,16}\d)(?![\w])",
        re.IGNORECASE,
    ),
]

# A date such as "02.03.2024" has the shape of a landline number: it is not a phone.
DATE_SHAPE_PATTERN = re.compile(r"\d{1,2}[ .-]\d{1,2}[ .-]\d{2,4}")


def is_plausible_phone(value: str) -> bool:
    """
    Tell whether a phone-shaped value has a plausible length and is not a date.

    :param value: the matched text
    :return: True when the value can be a phone number
    """
    # a phone has between 8 and 14 digits (country code included) and is not written like a date
    digits = re.sub(r"\D", "", value)
    return 8 <= len(digits) <= 14 and not DATE_SHAPE_PATTERN.fullmatch(value.strip())


# Secrets are the most important values to hide: they win over every other finding they overlap, such as an email.
SECRET_SCORE = 1.0

# Secrets: well-known token formats, bearer tokens, private keys and values assigned to a key such as "password".
_SECRET_WORDS = (
    r"api[_-]?key|apikey|access[_-]?key|secret|token|passwd|password|pwd|passphrase|private[_-]?key|client[_-]?secret"
)
# The word "pass" is a key only on its own or at the end of a name (db_pass), so "bypass" or "passenger" are not.
_SECRET_KEY = rf"(?:[\w.-]*(?:{_SECRET_WORDS})(?!s\b)[\w.-]*|(?:[\w.-]*[_.-])?pass)"
_SECRET_QUERY_WORDS = rf"[\w-]*(?:{_SECRET_WORDS})|pass"
_SECRET_QUERY_SHORT_WORDS = "key|auth|sig"
SECRET_TOKEN_PATTERNS = [
    re.compile(r"(?<![\w-])sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![\w-])gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"(?<![\w-])github_pat_[A-Za-z0-9_]{22,}"),
    re.compile(r"(?<![\w-])AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"(?<![\w-])(?:AKIA|ASIA)[A-Z0-9]{16}(?!\w)"),
    re.compile(r"(?<![\w-])xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?<![\w-])glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![\w:])\d{8,10}:[A-Za-z0-9_-]{35}(?![\w-])"),
    re.compile(r"(?<![\w-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(r"\bBearer\s+(?P<value>[A-Za-z0-9._~+/=-]{16,})"),
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:.*?-----END [A-Z ]*PRIVATE KEY-----|[A-Za-z0-9+/=\s]*)", re.DOTALL
    ),
    re.compile(r"\b[a-z][a-z0-9+.-]*://(?P<value>[^\s/:@]+:[^\s/@]+@[^\s/:?#]+)", re.IGNORECASE),
    re.compile(rf"(?<=[?&])(?:{_SECRET_QUERY_WORDS})=(?P<value>[^\s&#\"'<>]+)", re.IGNORECASE),
    re.compile(rf"(?<=[?&])(?:{_SECRET_QUERY_SHORT_WORDS})=(?P<value>[^\s&#\"'<>]{{6,}})", re.IGNORECASE),
]

# A value assigned to a secret key, quoted ("password": "x") or not (PASSWORD=x, token: x). Any non-empty value is
# reported, even a short word of lowercase letters: only placeholders and references to variables are skipped. After a
# colon, a plain word followed by another word is prose ("the token: serve per entrare"), not a value.
SECRET_QUOTED_PATTERN = re.compile(
    rf"\b{_SECRET_KEY}[\"']?[ \t]*[:=][ \t]*(?P<quote>[\"'])(?P<value>[^\"'\n]{{1,200}})(?P=quote)",
    re.IGNORECASE,
)
SECRET_PLAIN_PATTERN = re.compile(
    rf"\b{_SECRET_KEY}[ \t]*(?:=|:(?![ \t]*[^\W\d_]+[ \t]+[^\W\d_]))[ \t]*"
    rf"(?P<value>[^\s\"'<>{{}}()\[\]$,;&#`|*]{{1,200}}+)(?![(\[\w.])",
    re.IGNORECASE,
)

# A value assigned to an UPPERCASE key written without spaces, as in a ".env" file: PASSWORD=value.
SECRET_ENV_PATTERN = re.compile(
    rf"(?m)^[ \t]*(?:export[ \t]+)?(?:[A-Z0-9_]*(?:{_SECRET_WORDS.upper()})[A-Z0-9_]*|(?:[A-Z0-9_]*_)?PASS)="
    rf"(?P<value>[^\s\"'<>{{}}()\[\]$`|*]{{1,200}}+)"
)

# Words that are placeholders, type names or the name of the key itself ("password = password"), not secrets.
_NOT_SECRET_WORDS = frozenset(
    (
        "none",
        "null",
        "true",
        "false",
        "nil",
        "undefined",
        "example",
        "str",
        "string",
        "int",
        "integer",
        "bytes",
        "bool",
        "boolean",
        "optional",
        "required",
        "any",
        "secret",
        "token",
        "password",
        "passwd",
        "pwd",
        "pass",
        "passphrase",
        "apikey",
        "api_key",
        "access_key",
        "private_key",
        "client_secret",
    )
)

# Values made of one repeated filler character: "xxx", "***", "...", "---".
_FILLER_VALUE = re.compile(r"x+|\*+|\.+|-+|_+|\?+", re.IGNORECASE)


def is_placeholder_value(value: str) -> bool:
    """
    Tell whether a value assigned to a secret key is a placeholder or a reference to another variable.

    :param value: the text after the equal sign or the colon
    :return: True for "none", "<token>", "${TOKEN}", "xxx" and similar
    """
    # markers of an empty value and references to other variables are not secrets
    if value.casefold() in _NOT_SECRET_WORDS or _FILLER_VALUE.fullmatch(value):
        return True
    return value.startswith(("<", "${", "$", "%", "{{"))


def is_plausible_plain_secret(value: str) -> bool:
    """
    Tell whether an unquoted value assigned to a secret key looks like a secret and not like a variable.

    Any word is kept, even in lowercase letters, because short passwords are often plain words. Skipped are
    placeholders, small numbers and decimals (counts and sizes), and lowercase names with dots or underscores, which
    are variables such as ``self.password`` or ``new_value``.

    :param value: the text after the equal sign or the colon
    :return: True when the value must be masked
    """
    # placeholders are not secrets
    if is_placeholder_value(value):
        return False

    # lowercase names with dots or underscores are variables, and small numbers or decimals are counts or sizes
    if re.fullmatch(r"[a-z_][a-z_.]*", value) and re.search(r"[._]", value):
        return False
    return not re.fullmatch(r"[0-9]{1,5}|[0-9]*[.,][0-9.,]*", value)


# A number that a company or an office gives to a person: customer, employee, patient, policy, account, case. It has no
# shape of its own, so it is reported only right after the words that say what it is.
_OWNERS = (
    r"cliente|dipendente|paziente|assistito|socio|studente|pratica|polizza|sinistro|conto(?:\s+corrente)?|"
    r"cartella(?:\s+(?:clinica|sanitaria))?|tessera(?:\s+sanitaria)?"
)
_OWNERS_ENGLISH = (
    r"customer|client|employee|emp|staff|patient|member(?:ship)?|student|policy|account|acct|case|claim|"
    r"(?:medical|health)\s+record|insurance"
)
_REFERENCE_CONTEXT = (
    rf"\b(?:(?:codice|numero|id|n\.|nr\.?)\s+(?:identificativo\s+)?(?:(?:di|della|del)\s+)?(?:{_OWNERS})"
    rf"|(?:matricola|{_OWNERS})\s+(?:n\.|nr\.?|n\u00b0|numero)|matricola"
    rf"|(?:{_OWNERS_ENGLISH})[\s_-]*(?:id|no\.?|number|num|code|ref(?:erence)?)|mrn)"
)
REFERENCE_PATTERNS = [
    re.compile(
        rf"(?i:{_REFERENCE_CONTEXT})(?!\w)[^\w\n]{{0,4}}(?i:(?:is|\u00e8|number|numero)\s+)?"
        r"(?P<value>[A-Z0-9](?:[A-Z0-9]|[-/](?=[A-Z0-9])){3,29})(?![\w-])"
    ),
]
REFERENCE_MIN_DIGITS = 4
_YEAR_OR_DATE = re.compile(r"(?:19|20)\d{2}|\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}")


def is_plausible_reference(value: str) -> bool:
    """
    Tell whether what follows words such as "customer number" is a code, and not a date or a word in capitals.

    :param value: the matched text
    :return: True when the value has enough digits and is not a year or a date
    """
    # a year or a date after "case no." says when, not who
    return sum(char.isdigit() for char in value) >= REFERENCE_MIN_DIGITS and not _YEAR_OR_DATE.fullmatch(value)


# Italian license plate: two letters, three digits, two letters, without the letters I, O, Q and U. The shape alone
# is too common (product codes, ids), so a context word must be within 30 characters, before or after it. Next to a
# context word, lowercase and a space or dash inside are accepted too. After a word that can only mean a plate, any
# short code in capitals with letters and digits is one: foreign plates have many shapes, and a letter may be wrong.
_PLATE_LETTER = "[A-HJ-NPR-TV-Z]"
_PLATE_CONTEXT = (
    r"(?i:\b(?:targa|targat[oaei]|plate|auto|autovettura|veicolo|vettura|immatricolazione|license\s+plate)\b)"
)
_PLATE_VALUE = rf"(?<![\w-])(?P<value>{_PLATE_LETTER}{{2}}[ -]?\d{{3}}[ -]?{_PLATE_LETTER}{{2}})(?![\w-])"
PLATE_PATTERNS = [
    re.compile(rf"{_PLATE_CONTEXT}[^\n]{{0,30}}?{_PLATE_VALUE}", re.IGNORECASE),
    re.compile(
        rf"(?<![\w-])(?P<value>{_PLATE_LETTER}{{2}}\d{{3}}{_PLATE_LETTER}{{2}})(?![\w-])"
        rf"(?=[^\n]{{0,30}}{_PLATE_CONTEXT})"
    ),
    # the British shape, near a word about vehicles
    re.compile(
        r"(?i:\b(?:car|van|vehicle|driver|reg|registration)\b)[^\n]{0,30}?"
        r"(?<![\w-])(?P<value>[A-Z]{2}\d{2} ?[A-Z]{3})(?![\w-])"
    ),
    re.compile(
        r"(?i:(?<![^\W_])(?:targa|targat[oaei]|plate|vehicle\s+registration)(?![^\W_]))"
        r"[^\n]{0,30}?(?<![\w-])(?P<value>(?=[A-Z -]{0,5}\d)(?=[\d -]{0,5}[A-Z])"
        r"(?:[A-Z0-9]{5,8}|[A-Z0-9]{2,4}[ -][A-Z0-9]{2,4}))(?![\w-])"
    ),
]

# Vehicle identification number: 17 characters without I, O and Q. Without a context word ("telaio", "VIN",
# "chassis") the check digit of the ISO 3779 standard must be valid.
_VIN_CHARS = "[A-HJ-NPR-Za-hj-npr-z0-9]"
VIN_CHECKED_PATTERNS = [re.compile(r"(?<![\w-])[A-HJ-NPR-Z0-9]{17}(?![\w-])")]
VIN_CONTEXT_PATTERNS = [
    re.compile(rf"\b(?:telaio|vin|chassis)\b\W{{0,6}}(?P<value>{_VIN_CHARS}{{17}})(?![\w-])", re.IGNORECASE),
]
_VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)


def is_valid_vin(value: str) -> bool:
    """
    Check the ISO 3779 check digit (ninth character) of a vehicle identification number.

    :param value: the 17 characters of the VIN
    :return: True when the check digit is valid and the value mixes letters and digits
    """
    # transliterate letters to numbers: A-H = 1-8, J-N = 1-5, P = 7, R = 9, S-Z = 2-9
    letters = "ABCDEFGHJKLMNPRSTUVWXYZ"
    values = (1, 2, 3, 4, 5, 6, 7, 8, 1, 2, 3, 4, 5, 7, 9, 2, 3, 4, 5, 6, 7, 8, 9)
    table = dict(zip(letters, values))
    numbers = [int(char) if char.isdigit() else table[char] for char in value.upper()]

    # a VIN made of letters or digits only is not a vehicle
    if value.isalpha() or value.isdigit():
        return False

    # the weighted sum modulo 11 must equal the check digit, where 10 is written X
    remainder = sum(number * weight for number, weight in zip(numbers, _VIN_WEIGHTS)) % 11
    return value[8].upper() == ("X" if remainder == 10 else str(remainder))


class ShapeRecognizer(EntityRecognizer):
    """
    Find one kind of value with regular expressions, with a fixed score and no validation.

    If a pattern has a group named ``value``, only that group is reported, so context words stay out of the match.

    A pattern listed in ``validators`` reports a match only when the validator accepts the reported text.

    :ivar patterns: the compiled regular expressions
    :ivar score: the confidence given to every match
    :ivar validators: for some patterns, a function that accepts or rejects the matched text
    """

    def __init__(
        self,
        entity: str,
        patterns: Sequence[re.Pattern[str]],
        score: float = SHAPE_SCORE,
        validators: Mapping[re.Pattern[str], Callable[[str], bool]] | None = None,
    ) -> None:
        """
        Create a recognizer for one entity.

        :param entity: the Presidio entity name reported for every match
        :param patterns: the regular expressions that describe the value
        :param score: the confidence given to every match
        :param validators: functions that must accept the matched text of the pattern they are keyed by
        :return: nothing
        """
        # register the entity and the language with Presidio
        super().__init__(supported_entities=[entity], supported_language=LANGUAGE, name=f"Shape{entity}Recognizer")
        self.entity = entity
        self.patterns = list(patterns)
        self.score = score
        self.validators = dict(validators or {})

    def load(self) -> None:
        """
        Do nothing: there is no model to load.

        :return: nothing
        """

    def analyze(self, text: str, entities: list[str], nlp_artifacts=None) -> list[RecognizerResult]:
        """
        Find every match of the patterns in a text.

        :param text: the text to search
        :param entities: the entities requested by the caller
        :param nlp_artifacts: not used
        :return: one result per match
        """
        # skip the work when this entity was not requested
        if self.entity not in entities:
            return []

        # report the whole match, or the group named "value" when the pattern has one
        results: list[RecognizerResult] = []
        for pattern in self.patterns:
            group = "value" if "value" in pattern.groupindex else 0
            validator = self.validators.get(pattern)
            for match in pattern.finditer(text):
                if validator is not None and not validator(match.group(group)):
                    continue
                results.append(RecognizerResult(self.entity, match.start(group), match.end(group), self.score))
        return results


def build_shape_recognizers() -> list[ShapeRecognizer]:
    """
    Create the shape recognizers for Italian and English documents.

    :return: recognizers for fiscal codes, IBANs, VAT numbers, addresses, companies, reference codes, birth dates,
        phones, secrets, plates and VINs
    """
    # patterns that need a validator
    secret_validators = {
        SECRET_PLAIN_PATTERN: is_plausible_plain_secret,
        SECRET_QUOTED_PATTERN: lambda value: not is_placeholder_value(value),
        SECRET_ENV_PATTERN: lambda value: not is_placeholder_value(value),
    }
    phone_validators = {pattern: is_plausible_phone for pattern in PHONE_PATTERNS}

    # one recognizer per entity, all built from the same class
    return [
        ShapeRecognizer("IT_FISCAL_CODE", FISCAL_CODE_PATTERNS),
        ShapeRecognizer(
            "IBAN_CODE",
            IBAN_PATTERNS + IBAN_COMPACT_PATTERNS + IBAN_CONTEXT_PATTERNS,
            validators={pattern: is_plausible_iban for pattern in IBAN_COMPACT_PATTERNS},
        ),
        ShapeRecognizer("IT_VAT_CODE", VAT_PATTERNS),
        ShapeRecognizer("ADDRESS", ADDRESS_PATTERNS),
        ShapeRecognizer("ORGANIZATION", COMPANY_PATTERNS, score=COMPANY_SCORE),
        ShapeRecognizer(
            "REFERENCE_CODE",
            REFERENCE_PATTERNS,
            validators={pattern: is_plausible_reference for pattern in REFERENCE_PATTERNS},
        ),
        ShapeRecognizer("BIRTH_DATE", BIRTH_DATE_PATTERNS),
        ShapeRecognizer("PHONE_NUMBER", PHONE_PATTERNS, validators=phone_validators),
        ShapeRecognizer(
            "SECRET",
            SECRET_TOKEN_PATTERNS + [SECRET_QUOTED_PATTERN, SECRET_ENV_PATTERN, SECRET_PLAIN_PATTERN],
            score=SECRET_SCORE,
            validators=secret_validators,
        ),
        ShapeRecognizer("IT_LICENSE_PLATE", PLATE_PATTERNS),
        ShapeRecognizer(
            "VIN",
            VIN_CHECKED_PATTERNS + VIN_CONTEXT_PATTERNS,
            validators={pattern: is_valid_vin for pattern in VIN_CHECKED_PATTERNS},
        ),
    ]
