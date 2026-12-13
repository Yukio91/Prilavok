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


def format_weight(value: float) -> str:
    """Format a demand weight with three decimals and no rounding surprises."""
    return f"{float(value):.3f}"


def format_ru_number(value: int | float) -> str:
    """Format a compact number with the Russian decimal comma."""
    return f"{float(value):g}".replace(".", ",")


def format_plural(count: int, one: str, few: str, many: str) -> str:
    """Pick the Russian noun form matching a whole count."""
    amount = abs(int(count))
    if amount % 10 == 1 and amount % 100 != 11:
        return one
    if 2 <= amount % 10 <= 4 and not 12 <= amount % 100 <= 14:
        return few
    return many

