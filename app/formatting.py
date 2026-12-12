"""Template-friendly number formatting."""

from __future__ import annotations


def format_money(value: int | float) -> str:
    """Format a whole amount with spaces as thousands separators."""
    amount = int(value)
    return f"{amount:,}".replace(",", " ")


def format_signed_money(value: int | float) -> str:
    """Format an amount with an explicit plus or minus sign."""
    amount = int(value)
    if amount > 0:
        return f"+{format_money(amount)}"
    if amount < 0:
        return f"-{format_money(-amount)}"
    return "0"
