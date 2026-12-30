"""Unclear business words, decided by code before any AI call.

A short, general list of words that have more than one reasonable meaning in
a business question: sales, revenue, best, top, performance, active and so
on. If a question uses one without saying what it means, TraceTale always asks
first, and offers only meanings the workspace's columns can support, in plain
words. "Top 5 categories by items sold" already says what "top" means, so it
is not asked about.

Words are grouped in families that share one choice: "sales" and "revenue"
are both money; "best", "top" and "performance" are all rankings. A choice can
be kept for the workspace (Workspace.meanings) and is shown with every answer
that uses it, with a way to change it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

FAMILIES: dict[str, re.Pattern] = {
    "money": re.compile(r"\b(sales|sale|revenue|revenues|turnover)\b", re.IGNORECASE),
    "rank": re.compile(r"\b(best|worst|top|performance|perform|performs|performed|performing|popular|popularity)\b",
                       re.IGNORECASE),
    "active": re.compile(r"\b(active|inactive)\b", re.IGNORECASE),
}

# Words that say what a money word means: what is added up, and whether freight is in it.
MONEY_DEFINED = re.compile(
    r"\b(freight|shipping|item prices?|prices?|payments?|payment values?|paid|items? sold|units? sold|"
    r"number of (items|orders|units))\b", re.IGNORECASE)
MEASURE = (r"(revenue|sales|items?|units?|orders?|reviews?|review scores?|scores?|ratings?|payments?|prices?|"
           r"freight|customers?|sellers?|products?|deliveries|delivery times?|late deliver(y|ies)|value)")
SEGMENT = r"(month|months|year|years|week|day|state|states|city|cities|category|categories|seller|region|country)"
# "by items sold", "in terms of revenue", "with the most orders", "highest average score"...
RANK_DEFINED = re.compile(
    rf"\b(by|in terms of|based on|measured by|ranked by|according to)\s+(the\s+)?(total\s+|average\s+|mean\s+|"
    rf"number of\s+|count of\s+|sum of\s+)?(?!{SEGMENT}\b){MEASURE}\b|"
    rf"\b(most|fewest|least|highest|lowest|largest|smallest|biggest)\s+(average\s+|total\s+|number of\s+)?{MEASURE}\b|"
    r"\b(best|worst|top)[- ]rated\b|\b(rated|rating)\b", re.IGNORECASE)
ACTIVE_DEFINED = re.compile(
    r"\b(at least|in the last|within|who (placed|made|bought|ordered)|with (an |one |at least one )?orders?|"
    r"(placed|made) (an |one )?orders?|since)\b", re.IGNORECASE)

DEFINED = {"money": MONEY_DEFINED, "rank": RANK_DEFINED, "active": ACTIVE_DEFINED}

PRICE = re.compile(r"(^|_)(price|unit_price|amount|sales|revenue)(_|$)", re.IGNORECASE)
FREIGHT = re.compile(r"freight|shipping", re.IGNORECASE)
PAYMENT = re.compile(r"(^|_)(payment_value|paid|payment_amount|amount_paid)(_|$)", re.IGNORECASE)
SCORE = re.compile(r"(^|_)(score|rating|stars)(_|$)", re.IGNORECASE)
ORDER_ID = re.compile(r"(^|_)order_id$", re.IGNORECASE)


@dataclass
class Unclear:
    family: str
    word: str  # the word as the question wrote it
    question: str
    options: list[str]


def unclear_words(question: str) -> list[tuple[str, str]]:
    """(family, word) for each unclear word the question uses without saying what it means, in order."""
    found: list[tuple[int, str, str]] = []
    for family, pattern in FAMILIES.items():
        m = pattern.search(question)
        if m and not DEFINED[family].search(question):
            found.append((m.start(), family, m.group(0)))
    return [(f, w) for _, f, w in sorted(found)]


def _cols(card: dict, kind: str, pattern: re.Pattern) -> list[tuple[str, str]]:
    return [(t["name"], c["name"]) for t in card["tables"] for c in t["columns"]
            if c.get("kind") == kind and pattern.search(c["name"])]


def options_for(family: str, card: dict) -> list[str]:
    """Meanings the workspace's columns can support, in plain words (at most 4)."""
    prices = _cols(card, "number", PRICE)
    freight = _cols(card, "number", FREIGHT)
    payments = _cols(card, "number", PAYMENT)
    scores = _cols(card, "number", SCORE)
    line_tables = {t for t, _ in prices}
    order_ids = [(t["name"], c["name"]) for t in card["tables"] for c in t["columns"]
                 if t["name"] in line_tables and ORDER_ID.search(c["name"])]
    out: list[str] = []
    if family == "money":
        for t, c in prices[:1]:
            same = [f for ft, f in freight if ft == t]
            out.append(f"Revenue from item prices, without freight (sum of {t}.{c})")
            if same:
                out.append(f"Revenue from item prices plus freight (sum of {t}.{c} + {t}.{same[0]})")
        for t, c in payments[:1]:
            out.append(f"Amount customers paid (sum of {t}.{c}); it may include freight")
        for t in sorted(line_tables)[:1]:
            out.append(f"Number of items sold (count of rows in {t})")
    elif family == "rank":
        for t, c in prices[:1]:
            out.append(f"By revenue from item prices, without freight (sum of {t}.{c})")
        for t in sorted(line_tables)[:1]:
            out.append(f"By number of items sold (count of rows in {t})")
        for t, c in order_ids[:1]:
            out.append(f"By number of orders (distinct {t}.{c})")
        for t, c in scores[:1]:
            out.append(f"By average review score ({t}.{c})")
    elif family == "active":
        dated = any(c.get("kind") == "date" for t in card["tables"] for c in t["columns"])
        if dated:
            out += ["Placed at least one order in the last 3 months of the data",
                    "Placed at least one order in the last 12 months of the data"]
        out.append("Placed at least one order at any time")
    return out[:4]


def question_for(family: str, word: str, card: dict) -> Unclear:
    w = word.lower()
    text = {
        "money": f"What should “{w}” mean here?",
        "rank": f"What should “{w}” be measured by?",
        "active": f"What should “{w}” mean here?",
    }[family]
    opts = options_for(family, card)
    if not opts:
        text += " TraceTale found no column for this, so type what you mean."
    return Unclear(family, w, text, opts)
