from decimal import Decimal

from ttbill.db import active_during_month, active_period_overlaps
from ttbill.rules import compute_deduction


def test_staff_deduction_includes_roaming_and_private_voice():
    amount, rule, warning = compute_deduction(
        {"I": 10, "J": 5, "K": 2, "L": 1}, replied=True, declared_voice=3, is_manager=False
    )
    assert amount == 11
    assert rule == "staff: J+K+L+O"
    assert warning is None


def test_manager_roaming_voice_is_declared_not_automatically_deducted():
    amount, _, warning = compute_deduction(
        {"I": 10, "J": 5, "K": 2, "L": 1}, replied=True, declared_voice=15, is_manager=True
    )
    assert amount == 21
    assert "exceeds billed voice" in warning


def test_no_reply_does_not_add_private_voice_declaration():
    amount, rule, _ = compute_deduction(
        {"I": 10, "J": 5, "K": 2, "L": 1}, replied=False, declared_voice=8, is_manager=False
    )
    assert amount == 8
    assert rule.startswith("no reply")


def test_postgres_decimal_amounts_are_supported():
    amount, rule, warning = compute_deduction(
        {"I": Decimal("10.000"), "J": Decimal("5.000"),
         "K": Decimal("2.000"), "L": Decimal("1.000")},
        replied=True, declared_voice=Decimal("3.000"), is_manager=False,
    )
    assert amount == 11.0
    assert rule == "staff: J+K+L+O"
    assert warning is None


def test_active_dates_include_partial_months_without_proration():
    assert active_during_month(True, "2026-02-15", "2026-02-15", "2026-02")
    assert not active_during_month(False, None, "2026-01-31", "2026-02")
    assert not active_period_overlaps("2026-03-01", None, "2026-02")


def test_invalid_month_or_date_is_rejected():
    try:
        active_period_overlaps("2026-02-30", None, "2026-02")
    except ValueError as error:
        assert "YYYY-MM-DD" in str(error)
    else:
        raise AssertionError("invalid calendar dates must be rejected")


def test_inactive_day_cannot_precede_start_day():
    try:
        active_period_overlaps("2026-02-15", "2026-02-14", "2026-02")
    except ValueError as error:
        assert "cannot be before" in str(error)
    else:
        raise AssertionError("a reversed activity period must be rejected")
