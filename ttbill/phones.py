"""Normalize Tunisian telephone numbers for matching invoices and staff records."""
import re


PHONE_PATTERN = r"(?<!\w)(?:(?:\+\s*|00\s*)?216(?:[\s()./-]*\d){8}|(?<!\d)[2-9](?:[\s()./-]*\d){7})(?!\d)"
PHONE_RE = re.compile(PHONE_PATTERN)
PHONE_LABEL_RE = re.compile(r"\bN.{0,2}\s*T.{0,2}l.{0,2}phonique\b", re.IGNORECASE)
DATE_TIME_PHONE_RE = re.compile(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s+\d{1,2}")
PAGE_MARKER_RE = re.compile(
    r"(?:\bPage\s*:?\s*\d{1,4}\s*/\s*\d{3,4}|\b\d{1,4}\s*/\s*\d{3,4}\s*Page\s*:?)",
    re.IGNORECASE,
)


def normalize_tunisian_phone(value):
    """Return the national eight-digit number without an international prefix."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 13 and digits.startswith("00216"):
        digits = digits[5:]
    elif len(digits) == 11 and digits.startswith("216"):
        digits = digits[3:]
    if len(digits) != 8:
        raise ValueError(
            "Enter a Tunisian phone number with 8 digits, optionally prefixed by +216, 216, or 00216."
        )
    return digits


def find_tunisian_phone(value):
    """Find a Tunisian number in invoice text and return its normalized form."""
    for match in PHONE_RE.finditer(str(value or "")):
        raw_number = match.group(0)
        if DATE_TIME_PHONE_RE.fullmatch(raw_number):
            continue
        try:
            return normalize_tunisian_phone(raw_number)
        except ValueError:
            continue
    return None


def is_phone_label(value):
    """Recognize the invoice phone label despite PDF accent/font substitutions."""
    return PHONE_LABEL_RE.search(str(value or "")) is not None


def find_detail_phone(value):
    """Find a line phone without mistaking a PDF's page/total marker for one."""
    text = PAGE_MARKER_RE.sub(" ", str(value or ""))
    return find_tunisian_phone(text)


def format_tunisian_phone(value):
    """Display a normalized number with Tunisia's +216 country code."""
    try:
        digits = normalize_tunisian_phone(value)
    except ValueError:
        return str(value or "")
    return f"+216 {digits[:2]} {digits[2:5]} {digits[5:]}"
