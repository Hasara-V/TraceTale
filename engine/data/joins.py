"""Suggest how loaded tables join, by matching column names and checking real value overlap.

Values are compared exactly as stored. If two columns only match after
removing leading zeros (Olist: customers "1037" vs geolocation "01037"),
the suggestion says so instead of hiding the difference.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

import duckdb

from engine.data.sources import quote_ident as q

SAMPLE_DISTINCT = 50_000
MIN_OVERLAP = 0.5
LEADING_ZERO_GAP = 0.05
STOP_TOKENS = {"olist", "dataset", "data", "table", "tbl"}


@dataclass
class JoinSuggestion:
    left_table: str
    left_column: str
    right_table: str
    right_column: str
    overlap: float  # share of the smaller side's distinct values found in the other side
    relationship: str  # one-to-one, one-to-many, many-to-one, many-to-many
    note: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", name.lower()) if t]


def _table_words(display_name: str) -> set[str]:
    words = set()
    for t in _tokens(display_name.rsplit(".", 1)[0]):
        if t not in STOP_TOKENS:
            words |= {t, t.rstrip("s")}
    return words


def _key_name(column: str, table_words: set[str]) -> str:
    """Column name without a leading table word: customer_zip_code_prefix in customers -> zip_code_prefix."""
    toks = _tokens(column)
    if len(toks) > 1 and toks[0] in table_words:
        toks = toks[1:]
    return "_".join(toks)


def _names_match(a: str, b: str, a_words: set[str], b_words: set[str]) -> bool:
    if a.lower() == b.lower():
        return True
    ka, kb = _key_name(a, a_words), _key_name(b, b_words)
    return ka == kb and len(_tokens(ka)) >= 2


def _values(table: str, col: str, normalized: bool) -> str:
    v = f"CAST({q(col)} AS VARCHAR)"
    if normalized:
        v = f"ltrim(trim({v}), '0')"
    return f"(SELECT DISTINCT {v} AS v FROM {q(table)} WHERE {q(col)} IS NOT NULL)"


def _overlap(con, lt, lc, rt, rc, normalized=False) -> float:
    """Share of the smaller side's distinct values that also appear in the other side.

    Only the smaller side is sampled; each sampled value is looked up in ALL of the
    other side's values. (Sampling both sides would make matching keys look ~50% apart.)
    """
    a, b = _values(lt, lc, normalized), _values(rt, rc, normalized)
    na, nb = con.execute(f"SELECT (SELECT count(*) FROM {a}), (SELECT count(*) FROM {b})").fetchone()
    if not na or not nb:
        return 0.0
    small, big = (a, b) if na <= nb else (b, a)
    sampled, found = con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE s.v IN (SELECT v FROM {big})) "
        f"FROM (SELECT v FROM {small} LIMIT {SAMPLE_DISTINCT}) s"
    ).fetchone()
    return found / sampled if sampled else 0.0


def _is_unique(con, table: str, col: str) -> bool:
    n, d = con.execute(f"SELECT count({q(col)}), count(DISTINCT {q(col)}) FROM {q(table)}").fetchone()
    return n == d


def suggest_joins(con: duckdb.DuckDBPyConnection, tables: dict[str, str]) -> list[JoinSuggestion]:
    """tables maps internal table name -> display name."""
    cols = {t: [r[0] for r in con.execute(f"DESCRIBE {q(t)}").fetchall()] for t in tables}
    words = {t: _table_words(d) for t, d in tables.items()}
    names = list(tables)
    out: list[JoinSuggestion] = []
    for i, lt in enumerate(names):
        for rt in names[i + 1:]:
            for lc in cols[lt]:
                for rc in cols[rt]:
                    if not _names_match(lc, rc, words[lt], words[rt]):
                        continue
                    exact = _overlap(con, lt, lc, rt, rc)
                    loose = _overlap(con, lt, lc, rt, rc, normalized=True)
                    if max(exact, loose) < MIN_OVERLAP:
                        continue
                    overlap, note = exact, None
                    if loose - exact >= LEADING_ZERO_GAP:
                        # Shown, never fixed silently: the stored values stay as they are.
                        overlap = loose
                        note = (f"Some values match only if leading zeros are ignored "
                                f"({exact:.0%} match exactly, {loose:.0%} without leading zeros).")
                    lu, ru = _is_unique(con, lt, lc), _is_unique(con, rt, rc)
                    rel = {(True, True): "one-to-one", (True, False): "one-to-many",
                           (False, True): "many-to-one", (False, False): "many-to-many"}[(lu, ru)]
                    out.append(JoinSuggestion(lt, lc, rt, rc, round(overlap, 4), rel, note))
    out.sort(key=lambda s: (s.note is not None, -s.overlap))
    return out
