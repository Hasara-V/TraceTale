"""Suggest how loaded tables join, by matching column names and checking real value overlap.

Values are compared exactly as stored, and the exact match is the main
number. If more values match after removing leading zeros (Olist: customers
"1037" vs geolocation "01037"), that is only a note: values are never changed.

The joined row count comes from per-key counts (sum of left count x right
count over matching keys), so the size of a join is known before it is run.
Many-to-many joins get a warning: rows repeat, so totals can come out too high.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

import duckdb

from engine.data.sources import ROW_ID
from engine.data.sources import quote_ident as q
from engine.data.text import plural, share_text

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
    overlap: float  # EXACT match: share of the smaller side's distinct values found in the other side
    overlap_text: str
    relationship: str  # one-to-one, one-to-many, many-to-one, many-to-many
    left_rows: int
    right_rows: int
    joined_rows: int  # rows an inner join on exact values would return, from per-key counts
    overlap_without_leading_zeros: float | None = None
    note: str | None = None
    warning: str | None = None
    biggest_key: str | None = None  # the key value that repeats the most rows (many-to-many only)
    biggest_key_rows: int = 0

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


def _overlap(con, lt, lc, rt, rc, normalized=False) -> tuple[int, int]:
    """(found, checked): how many of the smaller side's distinct values also appear in the other side.

    Only the smaller side is sampled; each sampled value is looked up in ALL of the
    other side's values. (Sampling both sides would make matching keys look ~50% apart.)
    """
    a, b = _values(lt, lc, normalized), _values(rt, rc, normalized)
    na, nb = con.execute(f"SELECT (SELECT count(*) FROM {a}), (SELECT count(*) FROM {b})").fetchone()
    if not na or not nb:
        return 0, 0
    small, big = (a, b) if na <= nb else (b, a)
    sampled, found = con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE s.v IN (SELECT v FROM {big})) "
        f"FROM (SELECT v FROM {small} LIMIT {SAMPLE_DISTINCT}) s"
    ).fetchone()
    return found, sampled


def _key_counts(table: str, col: str) -> str:
    return (f"(SELECT CAST({q(col)} AS VARCHAR) AS k, count(*) AS n FROM {q(table)} "
            f"WHERE {q(col)} IS NOT NULL GROUP BY 1)")


def join_size(con, lt, lc, rt, rc) -> tuple[int, int, int, str | None, int]:
    """(left rows, right rows, joined rows, key repeating the most rows, its joined rows), from per-key counts.

    The join itself is never run: for each exact key value, joined rows = left count x right count.
    """
    left_rows, right_rows = con.execute(
        f"SELECT (SELECT count(*) FROM {q(lt)}), (SELECT count(*) FROM {q(rt)})").fetchone()
    joined, key, key_rows = con.execute(
        f"""SELECT coalesce(sum(a.n * b.n), 0), arg_max(a.k, a.n * b.n), coalesce(max(a.n * b.n), 0)
            FROM {_key_counts(lt, lc)} a JOIN {_key_counts(rt, rc)} b ON a.k = b.k"""
    ).fetchone()
    return left_rows, right_rows, int(joined), key, int(key_rows)


def _is_unique(con, table: str, col: str) -> bool:
    n, d = con.execute(f"SELECT count({q(col)}), count(DISTINCT {q(col)}) FROM {q(table)}").fetchone()
    return n == d


def suggest_joins(con: duckdb.DuckDBPyConnection, tables: dict[str, str]) -> list[JoinSuggestion]:
    """tables maps internal table name -> display name."""
    cols = {t: [r[0] for r in con.execute(f"DESCRIBE {q(t)}").fetchall() if r[0] != ROW_ID] for t in tables}
    words = {t: _table_words(d) for t, d in tables.items()}
    names = list(tables)
    out: list[JoinSuggestion] = []
    for i, lt in enumerate(names):
        for rt in names[i + 1:]:
            for lc in cols[lt]:
                for rc in cols[rt]:
                    if not _names_match(lc, rc, words[lt], words[rt]):
                        continue
                    found, checked = _overlap(con, lt, lc, rt, rc)
                    loose_found, loose_checked = _overlap(con, lt, lc, rt, rc, normalized=True)
                    exact = found / checked if checked else 0.0
                    loose = loose_found / loose_checked if loose_checked else 0.0
                    # Kept if either way matches, so a leading-zero problem is shown rather than hidden.
                    if max(exact, loose) < MIN_OVERLAP:
                        continue
                    lu, ru = _is_unique(con, lt, lc), _is_unique(con, rt, rc)
                    rel = {(True, True): "one-to-one", (True, False): "one-to-many",
                           (False, True): "many-to-one", (False, False): "many-to-many"}[(lu, ru)]
                    left_rows, right_rows, joined, key, key_rows = join_size(con, lt, lc, rt, rc)
                    s = JoinSuggestion(lt, lc, rt, rc, round(exact, 4), share_text(found, checked), rel,
                                       left_rows, right_rows, joined)
                    if loose - exact >= LEADING_ZERO_GAP:
                        # A note only: the stored values stay as they are.
                        s.overlap_without_leading_zeros = round(loose, 4)
                        s.note = (f"Note: {share_text(loose_found, loose_checked)} would match if leading zeros "
                                  "were ignored. TraceTale does not change the stored values.")
                    if rel == "many-to-many":
                        s.biggest_key, s.biggest_key_rows = key, key_rows
                        s.warning = (f"Many-to-many: values repeat on both sides, so joined rows repeat. "
                                     f"Joining gives {plural(joined, 'row')} from {left_rows:,} and "
                                     f"{plural(right_rows, 'row')}. "
                                     "Totals and counts can come out too high. Combine rows per key first.")
                    out.append(s)
    out.sort(key=lambda s: -s.overlap)
    return out
