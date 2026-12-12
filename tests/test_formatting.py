"""Template number formatting tests."""

from app.formatting import format_money, format_signed_money


def test_money_uses_spaces_as_thousands_separators() -> None:
    assert format_money(19_929) == "19 929"
    assert format_money(1_000_000) == "1 000 000"
    assert format_money(0) == "0"


def test_signed_money_keeps_the_direction_visible() -> None:
    assert format_signed_money(1_983) == "+1 983"
    assert format_signed_money(-419) == "-419"
    assert format_signed_money(0) == "0"
