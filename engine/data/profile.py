"""Data profile, calculated entirely by DuckDB queries.

Each check stores the rows it flags (by the hidden row number, 1 = first data
row) in the __flags table, so every count in the profile can be traced back
to exact rows and cells. Types are inferred for analysis only; stored values
are never changed.

Findings come in two groups:
  likely_error    clear problems, such as a value of the wrong type.
  worth_checking  things that may be fine, such as a repeat customer's ID.
Where a safe fix exists, the check also stores the proposed new value of each
flagged cell in __fixes. Nothing is applied here: see cleaner.py.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import duckdb

from engine.data.sources import ROW_ID
from engine.data.sources import quote_ident as q
from engine.data.text import plural, share_text, verb

MISSING_TOKENS = ("na", "n/a", "null", "none", "nan", "-", "?", "missing")
TYPE_SHARE = 0.95  # share of values that must parse for a type to be inferred
EXAMPLES = 5
FD_MAX_ROWS = 100_000  # functional-dependency checks use the first rows of big tables
FD_MAX_COLUMNS = 30
NEAR_MATCH_TOP = 300
NEAR_MATCH_SIMILARITY = 0.93
PATTERN_SHARE = 0.9
PATTERN_MIN_DISTINCT = 20
PATTERN_SHARE_DIGITS = 0.95  # whole-number columns vary in length more naturally
CODE_NAME = re.compile(r"(zip|postal|postcode|cep|phone|fax|code|_id$|^id$|number|_no$)", re.IGNORECASE)
R = q(ROW_ID)

LIKELY_ERROR, WORTH_CHECKING = "likely_error", "worth_checking"
# Fixed by code, never by the AI. "Likely error" holds only clear problems.
GROUPS = {
    "duplicate_rows": LIKELY_ERROR,  # identical in every column
    "wrong_type": LIKELY_ERROR,
    "inconsistent_spelling": LIKELY_ERROR,  # differs only by capitals or spaces
    "placeholder_missing": LIKELY_ERROR,
    "missing": WORTH_CHECKING,  # an order not delivered yet has no delivery date
    "outlier": WORTH_CHECKING,  # a real large order
    "negative": WORTH_CHECKING,  # a refund
    "near_match": WORTH_CHECKING,  # may be a different, real name
    "pattern": WORTH_CHECKING,  # unusual code formats can be valid
    "duplicate_key": WORTH_CHECKING,  # same ID, different values: a repeat customer
    "dependency": WORTH_CHECKING,  # the same city name in two states
    "date_order": WORTH_CHECKING,  # a late shipment
}
# What the Cleaner does if the user ticks the finding. Kinds not listed have no
# automatic fix: TraceTale does not invent values.
FIXES = {
    "duplicate_rows": "Delete the later copies. The first copy stays.",
    "wrong_type": "Make these cells empty. This removes the value.",
    "inconsistent_spelling": "Use the most common way of writing the value.",
    "placeholder_missing": "Make these cells truly empty.",
    "near_match": "Change to the common value it looks like.",
    "dependency": "Use the usual value for the same {related}.",
}


# Fixes that throw a real value away start unticked even when the finding is a likely error.
# (A placeholder such as "N/A" is not a real value, so its fix stays ticked.)
REMOVES_VALUE = {"wrong_type"}
# Free text: a text column where at least this share of the filled-in values are different, so people
# typed them rather than picking from a short list (comments, titles, names). Capitals in typed text are
# rarely a data error, so spelling fixes there start unticked. Detection does not change.
FREE_TEXT_DISTINCT_SHARE = 0.3
FIX_EXAMPLES = 5


def group_of(kind: str) -> str:
    if kind not in GROUPS:
        raise KeyError(f"No group for finding kind {kind!r}")
    return GROUPS[kind]


def finding_id(kind: str, column: str | None) -> str:
    return f"{kind}:{column or ''}"


@dataclass
class Issue:
    kind: str  # a key of GROUPS
    column: str | None
    count: int
    share: float
    detail: str
    examples: list[Any] = field(default_factory=list)
    related_column: str | None = None
    id: str = ""
    group: str = ""
    fix: str | None = None  # what "Let the Cleaner fix this" would do; None = no automatic fix
    fix_rows: int = 0  # rows the fix would change or delete
    default_on: bool = False  # whether "Let the Cleaner fix this" starts ticked
    fix_examples: list[dict] = field(default_factory=list)  # proposed changes: {before, after, rows}
    fix_pairs: int = 0  # distinct (before, after) pairs in the proposed fix

    def __post_init__(self) -> None:
        self.id = finding_id(self.kind, self.column)
        self.group = group_of(self.kind)


@dataclass
class ColumnProfile:
    name: str
    stored_type: str
    inferred_type: str  # number, integer, code, date, boolean, text, empty
    rows: int
    missing: int
    distinct: int
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class TableProfile:
    table: str
    rows: int
    columns: list[ColumnProfile]
    issues: list[Issue]
    notes: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def _missing_expr(col: str) -> str:
    v = f"CAST({q(col)} AS VARCHAR)"
    tokens = ", ".join(f"'{t}'" for t in MISSING_TOKENS)
    return f"({q(col)} IS NULL OR trim({v}) = '' OR lower(trim({v})) IN ({tokens}))"


def _text(col: str) -> str:
    return f"CAST({q(col)} AS VARCHAR)"


class Profiler:
    def __init__(self, con: duckdb.DuckDBPyConnection, table: str, check_cancel=lambda: None) -> None:
        self.con = con
        self.table = table
        self.t = q(table)
        self.check_cancel = check_cancel
        self.issues: list[Issue] = []
        self.notes: list[str] = []
        self.rows = con.execute(f"SELECT count(*) FROM {self.t}").fetchone()[0]
        con.execute(
            "CREATE TABLE IF NOT EXISTS __flags (tbl VARCHAR, kind VARCHAR, col VARCHAR, rid BIGINT)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS __fixes "
            "(tbl VARCHAR, kind VARCHAR, col VARCHAR, rid BIGINT, new_value VARCHAR, is_delete BOOLEAN)"
        )
        con.execute("DELETE FROM __flags WHERE tbl = ?", [table])
        con.execute("DELETE FROM __fixes WHERE tbl = ?", [table])

    # ------------------------------------------------------------ helpers

    def _one(self, sql: str, params=None):
        return self.con.execute(sql, params or []).fetchone()

    def _flag(self, kind: str, col: str | None, where: str, params: list | None = None) -> int:
        """Store flagged rows and return how many were flagged."""
        self.con.execute(
            f"INSERT INTO __flags SELECT ?, ?, ?, {R} FROM {self.t} WHERE {where}",
            [self.table, kind, col, *(params or [])],
        )
        return self._one(
            "SELECT count(*) FROM __flags WHERE tbl=? AND kind=? AND col IS NOT DISTINCT FROM ?",
            [self.table, kind, col],
        )[0]

    def _examples(self, col: str, kind: str) -> list[Any]:
        rows = self.con.execute(
            f"SELECT DISTINCT {_text(col)} FROM {self.t} WHERE {R} IN "
            f"(SELECT rid FROM __flags WHERE tbl=? AND kind=? AND col=?) LIMIT {EXAMPLES}",
            [self.table, kind, col],
        ).fetchall()
        return [r[0] for r in rows]

    def _issue(self, kind, col, count, detail, examples=None, related=None) -> None:
        if count > 0:
            self.issues.append(Issue(kind, col, count, round(count / max(self.rows, 1), 6), detail,
                                     examples if examples is not None else (self._examples(col, kind) if col else []),
                                     related))

    def _fix_flagged(self, kind: str, col: str | None, *, delete: bool = False) -> None:
        """Propose a fix for every flagged cell: make it empty, or (delete=True) delete the row."""
        self.con.execute(
            "INSERT INTO __fixes SELECT tbl, kind, col, rid, NULL, ? FROM __flags "
            "WHERE tbl=? AND kind=? AND col IS NOT DISTINCT FROM ?",
            [delete, self.table, kind, col],
        )

    def _fix_values(self, kind: str, col: str, select_rid_new: str) -> None:
        """Propose new values. select_rid_new returns (rid, new_value); only flagged rows are kept."""
        self.con.execute(
            f"INSERT INTO __fixes SELECT ?, ?, ?, s.rid, s.new_value, false FROM ({select_rid_new}) s "
            "WHERE s.rid IN (SELECT rid FROM __flags WHERE tbl=? AND kind=? AND col=?)",
            [self.table, kind, col, self.table, kind, col],
        )

    def _fixed_length_digits(self, col: str, present: int) -> bool:
        """Digits that almost always have the same length (5 or more), like phone numbers: a code, not an amount."""
        r = self._one(
            f"""SELECT length(trim({_text(col)})) AS l, count(*) AS c FROM {self.t}
                WHERE regexp_full_match(trim({_text(col)}), '[0-9]+') GROUP BY l ORDER BY c DESC LIMIT 1"""
        )
        return bool(r) and r[0] >= 5 and r[1] / present >= TYPE_SHARE

    # ------------------------------------------------------------ per column

    def infer(self, col: str, stored_type: str) -> ColumnProfile:
        v = f"trim({_text(col)})"
        miss = _missing_expr(col)
        row = self._one(
            f"""SELECT
                count(*) FILTER (WHERE {miss}),
                count(DISTINCT {q(col)}),
                count(*) FILTER (WHERE NOT {miss}),
                count(*) FILTER (WHERE NOT {miss} AND TRY_CAST({v} AS DOUBLE) IS NOT NULL),
                count(*) FILTER (WHERE NOT {miss} AND regexp_full_match({v}, '[-+]?[0-9]+')),
                count(*) FILTER (WHERE NOT {miss} AND regexp_full_match({v}, '0[0-9]+')),
                count(*) FILTER (WHERE NOT {miss} AND TRY_CAST({v} AS TIMESTAMP) IS NOT NULL
                                 AND TRY_CAST({v} AS DOUBLE) IS NULL),
                count(*) FILTER (WHERE NOT {miss} AND lower({v}) IN ('true','false','yes','no'))
            FROM {self.t}"""
        )
        missing, distinct, present, n_num, n_int, n_lead0, n_date, n_bool = row
        if present == 0:
            inferred = "empty"
        elif stored_type not in ("VARCHAR",) and stored_type.startswith(("BIGINT", "INTEGER", "DOUBLE", "FLOAT", "DECIMAL", "SMALLINT", "TINYINT", "HUGEINT", "UBIGINT")):
            inferred = "number"
        elif stored_type.startswith(("DATE", "TIMESTAMP")):
            inferred = "date"
        elif n_int / present >= TYPE_SHARE and (n_lead0 > 0 or CODE_NAME.search(col) or self._fixed_length_digits(col, present)):
            inferred = "code"  # an identifier made of digits (zip, phone, id): never treated as an amount
        elif n_int / present >= TYPE_SHARE:
            inferred = "integer"
        elif n_num / present >= TYPE_SHARE:
            inferred = "number"
        elif n_date / present >= TYPE_SHARE:
            inferred = "date"
        elif n_bool / present >= TYPE_SHARE:
            inferred = "boolean"
        else:
            inferred = "text"
        cp = ColumnProfile(col, stored_type, inferred, self.rows, missing, distinct)
        cp.stats["parse_share"] = {
            "number": round(n_num / present, 4) if present else 0,
            "date": round(n_date / present, 4) if present else 0,
        }
        return cp

    def check_missing(self, cp: ColumnProfile) -> None:
        col = cp.name
        n_null = self._flag("missing", col, f"{q(col)} IS NULL OR trim({_text(col)}) = ''")
        self._issue("missing", col, n_null, plural(n_null, "empty cell"), examples=[])
        tokens = ", ".join(f"'{t}'" for t in MISSING_TOKENS)
        n_tok = self._flag("placeholder_missing", col, f"lower(trim({_text(col)})) IN ({tokens})")
        self._issue("placeholder_missing", col, n_tok, f"{plural(n_tok, 'cell')} {verb(n_tok, 'holds', 'hold')} a placeholder such as 'NA' or '-'")
        self._fix_flagged("placeholder_missing", col)

    def check_wrong_type(self, cp: ColumnProfile) -> None:
        col, v = cp.name, f"trim({_text(cp.name)})"
        if cp.stored_type != "VARCHAR":
            return
        miss = _missing_expr(col)
        if cp.inferred_type in ("integer", "number", "code"):
            cond = f"NOT {miss} AND TRY_CAST({v} AS DOUBLE) IS NULL"
            label = "numbers"
        elif cp.inferred_type == "date":
            cond = f"NOT {miss} AND TRY_CAST({v} AS TIMESTAMP) IS NULL"
            label = "dates"
        else:
            return
        n = self._flag("wrong_type", col, cond)
        self._issue("wrong_type", col, n, f"{plural(n, 'value')} {verb(n, 'is', 'are')} not {label}, unlike the rest of the column")
        self._fix_flagged("wrong_type", col)

    def check_numeric(self, cp: ColumnProfile) -> None:
        if cp.inferred_type not in ("integer", "number"):
            return
        col = cp.name
        x = f"TRY_CAST(trim({_text(col)}) AS DOUBLE)"
        r = self._one(
            f"""SELECT min({x}), max({x}), avg({x}), quantile_cont({x}, 0.25), median({x}),
                       quantile_cont({x}, 0.75), count(*) FILTER (WHERE {x} < 0), count({x})
                FROM {self.t}"""
        )
        mn, mx, mean, q1, med, q3, n_neg, n = r
        if n == 0:
            return
        mad = self._one(f"SELECT median(abs({x} - ?)) FROM {self.t}", [med])[0] or 0
        cp.stats.update({"min": mn, "max": mx, "mean": mean, "q1": q1, "median": med, "q3": q3, "mad": mad})
        iqr = q3 - q1
        if iqr > 0:
            lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            k = self._flag("outlier", col, f"{x} < {lo!r} OR {x} > {hi!r}")
            cp.stats["outliers_iqr"] = k
            self._issue("outlier", col, k, f"{plural(k, 'value')} {verb(k, 'falls', 'fall')} outside {lo:,.4g} to {hi:,.4g} (1.5 × IQR rule)")
        if mad > 0:
            cp.stats["outliers_mad"] = self._one(
                f"SELECT count(*) FROM {self.t} WHERE abs({x} - ?) / (1.4826 * ?) > 3.5", [med, mad]
            )[0]
        if 0 < n_neg <= 0.02 * n:
            k = self._flag("negative", col, f"{x} < 0")
            self._issue("negative", col, k, f"{plural(k, 'negative value')} in a column that is otherwise positive")

    def check_spelling(self, cp: ColumnProfile) -> None:
        if cp.inferred_type not in ("text", "code", "boolean") or cp.distinct > 50_000 or cp.distinct < 2:
            return
        col, v = cp.name, _text(cp.name)
        norm = f"lower(regexp_replace(trim({v}), '\\s+', ' ', 'g'))"
        # Same value written with different capitals or spaces: flag rows that differ from the most common form.
        self.con.execute(
            f"""CREATE OR REPLACE TEMP TABLE __variants AS
                SELECT {norm} AS k, {v} AS raw, count(*) AS c FROM {self.t}
                WHERE {q(col)} IS NOT NULL AND trim({v}) <> '' GROUP BY 1, 2"""
        )
        self.con.execute(
            """CREATE OR REPLACE TEMP TABLE __canon AS
               SELECT k, arg_max(raw, c) AS canon FROM __variants GROUP BY k HAVING count(*) > 1"""
        )
        n = self._flag(
            "inconsistent_spelling", col,
            f"{norm} IN (SELECT k FROM __canon) AND {v} NOT IN (SELECT canon FROM __canon)",
        )
        self._issue("inconsistent_spelling", col, n, f"{plural(n, 'value')} {verb(n, 'differs', 'differ')} from a more common form only by capitals or spaces")
        self._fix_values(
            "inconsistent_spelling", col,
            f"""SELECT x.rid, c.canon AS new_value
                FROM (SELECT {R} AS rid, {norm} AS nk FROM {self.t}) x JOIN __canon c ON x.nk = c.k""",
        )

        # Near matches among frequent values (for example "Sao Paulo" vs "Sao Paolo").
        self.con.execute(
            f"""CREATE OR REPLACE TEMP TABLE __top AS
                SELECT k, sum(c) AS c FROM __variants WHERE length(k) >= 4
                GROUP BY k ORDER BY c DESC LIMIT {NEAR_MATCH_TOP}"""
        )
        self.con.execute(
            f"""CREATE OR REPLACE TEMP TABLE __near AS
                SELECT b.k AS rare, arg_max(a.k, jaro_winkler_similarity(a.k, b.k)) AS common
                FROM __top a JOIN __top b
                  ON a.k <> b.k AND a.c >= 10 * b.c
                 AND jaro_winkler_similarity(a.k, b.k) >= {NEAR_MATCH_SIMILARITY}
                 AND NOT regexp_matches(a.k, '[0-9]') AND NOT regexp_matches(b.k, '[0-9]')
                GROUP BY b.k"""
        )
        n = self._flag("near_match", col, f"{norm} IN (SELECT rare FROM __near)")
        self._issue("near_match", col, n, f"{plural(n, 'rare value')} {verb(n, 'looks like a misspelling', 'look like misspellings')} of a common value")
        # The fix uses the way the common value is most often written.
        self._fix_values(
            "near_match", col,
            f"""SELECT x.rid, w.raw AS new_value
                FROM (SELECT {R} AS rid, {norm} AS nk FROM {self.t}) x
                JOIN __near n ON x.nk = n.rare
                JOIN (SELECT k, arg_max(raw, c) AS raw FROM __variants GROUP BY k) w ON w.k = n.common""",
        )

    def check_pattern(self, cp: ColumnProfile) -> None:
        # Short category lists (order status, state) are covered by the spelling checks instead.
        if cp.inferred_type not in ("text", "code", "integer") or cp.distinct <= PATTERN_MIN_DISTINCT:
            return
        col, v = cp.name, _text(cp.name)
        shape = (f"regexp_replace(regexp_replace(regexp_replace(trim({v}), '[0-9]', '9', 'g'), "
                 f"'[a-z]', 'a', 'g'), '[A-Z]', 'A', 'g')")
        miss = _missing_expr(col)
        r = self._one(
            f"""SELECT s, c, total FROM (
                  SELECT {shape} AS s, count(*) AS c, sum(count(*)) OVER () AS total
                  FROM {self.t} WHERE NOT {miss} GROUP BY 1) ORDER BY c DESC LIMIT 1"""
        )
        if not r or r[2] < 20:
            return
        top, c, total = r
        needed = PATTERN_SHARE_DIGITS if set(top) <= set("9-+") else PATTERN_SHARE
        if c / total >= needed and c < total and len(top) <= 40:
            n = self._flag("pattern", col, f"NOT {miss} AND {shape} <> ?", [top])
            self._issue("pattern", col, n,
                        f"{plural(n, 'value')} {verb(n, 'does', 'do')} not match the usual format '{top}' ({share_text(c, total)} of values)")
            cp.stats["usual_format"] = top

    # ------------------------------------------------------------ table level

    def check_duplicates(self, cols: list[ColumnProfile]) -> None:
        names = ", ".join(q(c.name) for c in cols)
        self.con.execute(
            f"""CREATE OR REPLACE TEMP TABLE __dup AS
                SELECT rid FROM (
                  SELECT {R} AS rid, row_number() OVER (PARTITION BY {names} ORDER BY {R}) AS n FROM {self.t})
                WHERE n > 1"""
        )
        n = self._flag("duplicate_rows", None, f"{R} IN (SELECT rid FROM __dup)")
        self._issue("duplicate_rows", None, n, f"{plural(n, 'row')} {verb(n, 'is', 'are')} identical in every column to an earlier row", examples=[])
        self._fix_flagged("duplicate_rows", None, delete=True)
        for cp in cols:
            idlike = cp.name.lower() == "id" or cp.name.lower().endswith(("_id", " id")) or (
                cp.inferred_type in ("code", "text", "integer") and cp.distinct >= 0.98 * (cp.rows - cp.missing) > 0
            )
            present = cp.rows - cp.missing
            if not idlike or present == 0 or cp.distinct == present:
                continue
            col = cp.name
            # Rows that are complete copies are counted under duplicate_rows instead.
            self.con.execute(
                f"""CREATE OR REPLACE TEMP TABLE __dupk AS
                    SELECT rid FROM (
                      SELECT {R} AS rid, row_number() OVER (PARTITION BY {q(col)} ORDER BY {R}) AS n
                      FROM {self.t} WHERE NOT {_missing_expr(col)})
                    WHERE n > 1 AND rid NOT IN (SELECT rid FROM __dup)"""
            )
            k = self._flag("duplicate_key", col, f"{R} IN (SELECT rid FROM __dupk)")
            self._issue("duplicate_key", col, k,
                        f"{plural(k, 'row')} {verb(k, 'repeats', 'repeat')} an ID used by an earlier row, with other values different")

    def check_dependencies(self, cols: list[ColumnProfile]) -> None:
        """A column that (almost always) decides another, such as zip code -> city."""
        cands = [c for c in cols if c.inferred_type in ("text", "code", "boolean") and 1 < c.distinct < 0.9 * c.rows][:FD_MAX_COLUMNS]
        if len(cands) < 2:
            return
        if self.rows > FD_MAX_ROWS:
            self.notes.append(f"Dependency checks used the first {FD_MAX_ROWS:,} rows.")
        deciders: dict[str, list[str]] = {}
        for a in cands:
            for b in cands:
                if a is b:
                    continue
                self.check_cancel()
                A, B = q(a.name), q(b.name)
                base = (f"(SELECT {R} AS rid, {A} AS a, {B} AS b FROM {self.t} "
                        f"WHERE {R} <= {FD_MAX_ROWS} AND {A} IS NOT NULL AND {B} IS NOT NULL)")
                r = self._one(
                    f"""SELECT count(*) FILTER (WHERE nb = 1), count(*) FILTER (WHERE nb > 1)
                        FROM (SELECT a, count(DISTINCT b) AS nb, count(*) AS n FROM {base} GROUP BY a HAVING n >= 2)"""
                )
                clean_groups, bad_groups = r
                total = clean_groups + bad_groups
                if total < 10 or bad_groups == 0 or clean_groups / total < 0.9:
                    continue
                self.con.execute(
                    f"""CREATE OR REPLACE TEMP TABLE __fd AS
                        WITH g AS (SELECT a, b, count(*) AS c FROM {base} GROUP BY a, b),
                             m AS (SELECT a, arg_max(b, c) AS mode_b FROM g GROUP BY a HAVING count(*) > 1)
                        SELECT s.rid, CAST(m.mode_b AS VARCHAR) AS new_value FROM {base} s JOIN m USING (a)
                        WHERE s.b <> m.mode_b"""
                )
                self.con.execute(
                    "INSERT INTO __flags SELECT ?, 'dependency', ?, rid FROM __fd WHERE rid NOT IN "
                    "(SELECT rid FROM __flags WHERE tbl=? AND kind='dependency' AND col=?)",
                    [self.table, b.name, self.table, b.name],
                )
                # Every deciding column proposes its usual value. If two disagree, the Cleaner skips the cell.
                self.con.execute(
                    "INSERT INTO __fixes SELECT ?, 'dependency', ?, rid, new_value, false FROM __fd",
                    [self.table, b.name],
                )
                if self._one("SELECT count(*) FROM __fd")[0]:
                    deciders.setdefault(b.name, []).append(a.name)
        for col, by in deciders.items():
            n = self._one(
                "SELECT count(*) FROM __flags WHERE tbl=? AND kind='dependency' AND col=?", [self.table, col]
            )[0]
            self._issue("dependency", col, n,
                        f"{plural(n, 'row')} {verb(n, 'has', 'have')} a {col} that differs from the usual one for the same {', '.join(by)}",
                        related=", ".join(by))

    def check_date_order(self, cols: list[ColumnProfile]) -> None:
        dates = [c for c in cols if c.inferred_type == "date"]
        for a in dates:
            for b in dates:
                if a is b:
                    continue
                A = f"TRY_CAST(trim({_text(a.name)}) AS TIMESTAMP)"
                B = f"TRY_CAST(trim({_text(b.name)}) AS TIMESTAMP)"
                ok, bad = self._one(
                    f"SELECT count(*) FILTER (WHERE {A} <= {B}), count(*) FILTER (WHERE {A} > {B}) FROM {self.t}"
                )
                if ok + bad >= 20 and bad > 0 and ok / (ok + bad) >= 0.95:
                    n = self._flag("date_order", b.name, f"{A} > {B}")
                    self._issue("date_order", b.name, n,
                                f"{plural(n, 'row')} {verb(n, 'has', 'have')} {b.name} before {a.name}, unlike {share_text(ok, ok + bad)} of rows",
                                related=a.name)

    @staticmethod
    def is_free_text(cp: ColumnProfile) -> bool:
        present = cp.rows - cp.missing
        return cp.inferred_type == "text" and present > 0 and cp.distinct >= FREE_TEXT_DISTINCT_SHARE * present

    def describe_fixes(self, cols: list[ColumnProfile]) -> None:
        free_text = {c.name for c in cols if self.is_free_text(c)}
        for c in cols:
            if c.name in free_text:
                c.stats["free_text"] = True
        counts = {
            (kind, col): n for kind, col, n in self.con.execute(
                "SELECT kind, col, count(DISTINCT rid) FROM __fixes WHERE tbl=? GROUP BY kind, col", [self.table]
            ).fetchall()
        }
        for i in self.issues:
            i.fix_rows = counts.get((i.kind, i.column), 0)
            if i.kind in FIXES and i.fix_rows:
                i.fix = FIXES[i.kind].format(related=i.related_column or "row")
                i.default_on = i.group == LIKELY_ERROR and i.kind not in REMOVES_VALUE
                if i.kind == "inconsistent_spelling" and i.column in free_text:
                    i.default_on = False
                    i.fix += " Free-text column, so this starts unticked."
                if i.column is not None:
                    self._fix_examples(i)

    def _fix_examples(self, i: Issue) -> None:
        """The most common proposed changes, so the user sees "old -> new" before approving."""
        pairs = self.con.execute(
            f"""SELECT CAST(t.{q(i.column)} AS VARCHAR) AS before, f.new_value AS after, count(*) AS n
                FROM __fixes f JOIN {self.t} t ON t.{R} = f.rid
                WHERE f.tbl = ? AND f.kind = ? AND f.col = ? AND NOT f.is_delete
                GROUP BY 1, 2 ORDER BY n DESC, before""",
            [self.table, i.kind, i.column],
        ).fetchall()
        i.fix_pairs = len(pairs)
        i.fix_examples = [{"before": b, "after": a, "rows": n} for b, a, n in pairs[:FIX_EXAMPLES]]

    def run(self) -> TableProfile:
        described = [d for d in self.con.execute(f"DESCRIBE {self.t}").fetchall() if d[0] != ROW_ID]
        cols: list[ColumnProfile] = []
        for name, stored, *_ in described:
            self.check_cancel()
            cp = self.infer(name, stored)
            cols.append(cp)
            self.check_missing(cp)
            self.check_wrong_type(cp)
            self.check_numeric(cp)
            self.check_spelling(cp)
            self.check_pattern(cp)
        self.check_cancel()
        self.check_duplicates(cols)
        self.check_date_order(cols)
        self.check_dependencies(cols)
        self.describe_fixes(cols)
        return TableProfile(self.table, self.rows, cols, self.issues, self.notes)


def profile_table(con: duckdb.DuckDBPyConnection, table: str, check_cancel=lambda: None) -> TableProfile:
    return Profiler(con, table, check_cancel).run()


def flagged_cells(con: duckdb.DuckDBPyConnection, table: str, kinds: set[str] | None = None) -> set[tuple[int, str]]:
    """(row number, column) pairs flagged by the last profile of a table. Used by the Raha scorer."""
    rows = con.execute("SELECT kind, col, rid FROM __flags WHERE tbl = ? AND col IS NOT NULL", [table]).fetchall()
    return {(rid, col) for kind, col, rid in rows if kind in GROUPS and (kinds is None or kind in kinds)}
