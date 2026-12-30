"""Number formatting shared by every message the engine writes."""

from __future__ import annotations


def plural(n: int, word: str, many: str | None = None) -> str:
    """'1 row', '2 rows', '1,000 rows'."""
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def verb(n: int, one: str, many: str) -> str:
    """The verb form that agrees with a count: verb(1, 'is', 'are') -> 'is'."""
    return one if n == 1 else many


def share_text(part: int, total: int, digits: int = 1) -> str:
    """part/total as a percentage that never hides exceptions.

    Rounding can turn 99,999 of 100,000 into "100.0%" and 1 of 100,000 into
    "0.0%". Those read as "all" and "none", so they become ">99.9%" and "<0.1%".
    """
    if total <= 0:
        return "0%"
    if part >= total:
        return "100%"
    if part <= 0:
        return "0%"
    step = 10 ** -digits
    value = round(part / total * 100, digits)
    if value >= 100:
        return f">{100 - step:.{digits}f}%"
    if value <= 0:
        return f"<{step:.{digits}f}%"
    return f"{value:.{digits}f}%"
