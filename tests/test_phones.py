import pytest

from ttbill.phones import (
    find_detail_phone,
    find_tunisian_phone,
    format_tunisian_phone,
    is_phone_label,
    normalize_tunisian_phone,
)
from ttbill.parser import _line_amount


@pytest.mark.parametrize(("value", "expected"), [
    ("99123456", "99123456"),
    ("+21699123456", "99123456"),
    ("+216 99 123 456", "99123456"),
    ("+ 216 99 123 456", "99123456"),
    ("21699123456", "99123456"),
    ("0021699123456", "99123456"),
    ("00216 99 123 456", "99123456"),
    ("00 216 99 123 456", "99123456"),
    ("55123456", "55123456"),
    ("21612345", "21612345"),
])
def test_normalize_tunisian_phone_formats(value, expected):
    assert normalize_tunisian_phone(value) == expected


@pytest.mark.parametrize(("value", "expected"), [
    ("N° Téléphonique: +216 99 123 456", "99123456"),
    ("N° Téléphonique: + 216 99 123 456", "99123456"),
    ("N° Téléphonique: 21699123456", "99123456"),
    ("N° Téléphonique: 00216 99 123 456", "99123456"),
    ("N° Téléphonique: 00 216 99 123 456", "99123456"),
    ("99123456", "99123456"),
    ("55123456", "55123456"),
    ("21612345", "21612345"),
])
def test_find_tunisian_phone_in_invoice_text(value, expected):
    assert find_tunisian_phone(value) == expected


def test_phone_search_skips_date_time_match_and_continues_scanning():
    text = "31/10/26 23:23:48 N° Téléphonique: 21699123456"
    assert find_tunisian_phone("31/10/26 23:23:48") is None
    assert find_tunisian_phone(text) == "99123456"


@pytest.mark.parametrize("value", [
    "N° Téléphonique :",
    "N� T�l�phonique :",
])
def test_phone_label_survives_pdf_accent_mapping(value):
    assert is_phone_label(value)


@pytest.mark.parametrize("page_marker", ["2314/3083Page:", "Page: 2314/3083"])
def test_detail_phone_ignores_pdf_page_marker(page_marker):
    text = f"Vos r�f�rences\n{page_marker}\n98789449\nM.BAD BAD"
    assert find_tunisian_phone(text) == "23143083"
    assert find_detail_phone(text) == "98789449"


def test_format_tunisian_phone_displays_standard_country_code():
    assert format_tunisian_phone("0021699123456") == "+216 99 123 456"


def test_rejects_phone_without_eight_national_digits():
    with pytest.raises(ValueError, match="8 digits"):
        normalize_tunisian_phone("+216 99 12")


def test_line_amount_fallback_reads_full_visual_line():
    assert _line_amount({"amount": None, "text": "Montant Total 1 234,567"}) == 1234.567
