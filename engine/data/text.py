"""Number formatting shared by every message the engine writes."""

from __future__ import annotations


def plural(n: int, word: str, many: str | None = None) -> str:
    """'1 row', '2 rows', '1,000 rows'."""
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def verb(n: int, one: str, many: str) -> str:
    """The verb form that agrees with a count: verb(1, 'is', 'are') -> 'is'."""
    return one if n == 1 else many


def words(name: str) -> str:
    """A column or table name as plain words: order_purchase_timestamp -> order purchase timestamp."""
    return " ".join(w for w in name.replace("-", "_").split("_") if w)


def table_words(name: str, all_names: list[str] | None = None) -> str:
    """A table name as plain words, without a prefix most tables share or a "dataset" ending:
    olist_order_items_dataset -> order items."""
    parts = [w for w in name.lower().split("_") if w]
    names = list(all_names or [])
    sharing = sum(1 for n in names if n.lower().split("_")[0] == parts[0]) if parts else 0
    if len(parts) > 1 and sharing >= 2 and sharing * 2 > len(names):
        parts = parts[1:]
    while len(parts) > 1 and parts[-1] in ("dataset", "data", "table", "csv"):
        parts = parts[:-1]
    return " ".join(parts)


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
