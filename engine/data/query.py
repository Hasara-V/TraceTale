"""Read-only SELECT queries on the workspace, behind two independent walls.

1. sqlglot checks the text: exactly one statement, a SELECT, only workspace
   tables (by their friendly names), and no file, system or extension
   functions.
2. DuckDB itself: the session database runs with file and network access
   switched off and its settings locked (sources.LOCKED_CONFIG), so even a
   query that got past check 1 could not read or write a file.

Queries read views in the "data" schema, one per workspace table: the hidden
row number is left out, and columns the profile found to be dates or numbers
are typed (values that do not fit become empty; the stored text never
changes). Every result has a row limit and a time limit, says clearly when it
was cut, and records which version of each table it used: original or cleaned.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re
import threading
import time
from dataclasses import asdict, dataclass, field

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from engine.data.periods import column_kinds, time_axis
from engine.data.sources import ROW_ID
from engine.data.sources import quote_ident as q

ROW_LIMIT = 1_000
TIMEOUT_SECONDS = 30.0
MAX_SQL_CHARS = 20_000
SCHEMA = "data"

# Statement types that are never allowed anywhere in a query.
FORBIDDEN_NODES = tuple(t for t in (getattr(exp, n, None) for n in (
    "Insert", "Update", "Delete", "Create", "Drop", "Alter", "AlterTable", "Command", "Copy", "Merge", "Pragma",
    "Set", "Use", "Transaction", "Commit", "Rollback", "Attach", "Detach", "Install", "LoadData", "Describe",
    "Into", "Export", "Summarize", "Show",
)) if t is not None)
# Functions that reach files, the system or extensions. Table functions are refused anyway (only
# workspace tables may appear after FROM); this also covers them used as values.
FORBIDDEN_PREFIXES = ("read_", "pragma", "duckdb_", "parquet_", "sqlite_", "postgres_", "mysql_", "iceberg_",
                      "delta_", "http", "json_execute", "load_", "install", "glob", "sniff_", "query", "getenv",
                      "current_setting", "which_secret", "list_files", "ducklake", "arrow_scan")


class QueryError(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind  # blocked, invalid, timeout, error
        self.message = message


@dataclass
class TableUse:
    name: str  # friendly name used in SQL
    table_id: str
    display_name: str
    version: str  # original or cleaned
    cleaned_steps: int
    version_id: str = "original"


@dataclass
class QueryRecord:
    id: str
    sql: str  # as written
    executed_sql: str  # after the checks: tables qualified, row limit added
    columns: list[str]
    types: list[str]
    rows: list[list]
    shown_rows: int
    truncated: bool
    total_rows: int | None  # every row the query returns; None if counting took too long
    row_limit: int
    ms: int
    tables: list[TableUse]
    data_label: str  # "Original data", "Cleaned data" or "Original and cleaned data"
    row_note: str  # what the row count means; never presents a cut result as a full total
    warnings: list[str] = field(default_factory=list)
    created: str = ""
    column_kinds: list[str] = field(default_factory=list)  # id, number, money, share, date or text (periods)
    axis: dict | None = None  # time periods of the first column, with gaps and incomplete edges (periods.time_axis)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- friendly names and views


def friendly_names(tables: dict) -> dict[str, str]:
    """Friendly SQL name -> internal table id. "olist_orders_dataset.csv" -> olist_orders_dataset."""
    out: dict[str, str] = {}
    for tid, info in tables.items():
        base = info.display_name.rsplit(".", 1)[0] if info.source_part is None else info.display_name
        name = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_") or "table"
        if name[0].isdigit():
            name = "t_" + name
        candidate, n = name, 2
        while candidate in out:
            candidate, n = f"{name}_{n}", n + 1
        out[candidate] = tid
    return out


def _typed(col: str, stored: str, inferred: str | None) -> str:
    c = q(col)
    if stored != "VARCHAR" or inferred is None:
        return c
    text = f"trim({c})"
    if inferred == "date":
        return f"TRY_CAST({text} AS TIMESTAMP) AS {c}"
    if inferred == "integer":
        return f"TRY_CAST({text} AS BIGINT) AS {c}"
    if inferred == "number":
        return f"TRY_CAST({text} AS DOUBLE) AS {c}"
    return c  # text and codes (zip, phone, id) stay text, so "01037" keeps its zero


def build_views(con: duckdb.DuckDBPyConnection, tables: dict, profiles: dict) -> dict[str, str]:
    names = friendly_names(tables)
    con.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    con.execute(f"CREATE SCHEMA {SCHEMA}")
    for name, tid in names.items():
        inferred = {c.name: c.inferred_type for c in profiles[tid].columns} if tid in profiles else {}
        cols = [(r[0], r[1]) for r in con.execute(f"DESCRIBE {q(tid)}").fetchall() if r[0] != ROW_ID]
        select = ", ".join(_typed(c, s, inferred.get(c)) for c, s in cols)
        con.execute(f"CREATE VIEW {SCHEMA}.{q(name)} AS SELECT {select} FROM main.{q(tid)}")
    return names


# ---------------------------------------------------------------- check 1: sqlglot


def check_sql(sql: str, allowed: set[str]) -> tuple[exp.Expression, list[str]]:
    """Parse and check one SELECT. Returns the checked tree (tables qualified) and the workspace tables it reads."""
    if not sql.strip():
        raise QueryError("invalid", "Write a SELECT query.")
    if len(sql) > MAX_SQL_CHARS:
        raise QueryError("blocked", f"The query is longer than {MAX_SQL_CHARS:,} characters.")
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.SqlglotError as e:
        raise QueryError("invalid", f"This is not valid SQL: {str(e).splitlines()[0][:200]}") from e
    if len(statements) != 1:
        raise QueryError("blocked", "Only one statement is allowed. Remove the extra statement after ';'.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        raise QueryError("blocked", f"Only SELECT queries are allowed, not {tree.key.upper()}.")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise QueryError("blocked", f"{node.key.upper()} is not allowed. Queries can only read.")
        if isinstance(node, exp.Func):
            fname = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if fname.startswith(FORBIDDEN_PREFIXES):
                raise QueryError("blocked", f"The function {fname} is not allowed: it can reach files or the system.")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    used: list[str] = []
    for t in tree.find_all(exp.Table):
        if not isinstance(t.this, exp.Identifier):
            raise QueryError("blocked", "Only workspace tables can be read. Table functions and files are not allowed.")
        name, db, catalog = t.name, t.db, t.catalog
        if not db and not catalog and name.lower() in ctes:
            continue
        if catalog or (db and db.lower() != SCHEMA):
            raise QueryError("blocked", f"'{t.sql(dialect='duckdb')}' is not a workspace table.")
        if name not in allowed:
            listing = ", ".join(sorted(allowed)) or "none yet"
            raise QueryError("blocked", f"'{name}' is not a workspace table. Tables you can read: {listing}.")
        t.set("db", exp.to_identifier(SCHEMA))
        t.set("catalog", None)
        if name not in used:
            used.append(name)
    return tree, used


def with_row_limit(tree: exp.Expression, limit: int) -> exp.Expression:
    """Fetch at most limit + 1 rows, so a cut result can be recognised."""
    current = tree.args.get("limit")
    expr = current.expression if isinstance(current, exp.Limit) else None
    if isinstance(expr, exp.Literal) and expr.is_int and int(expr.this) <= limit:
        return tree
    return tree.copy().limit(limit + 1)


# ---------------------------------------------------------------- join checks

JOIN_CHECK_SECONDS = 10.0
INFLATING = (exp.Sum, exp.Avg, exp.Count)
NOT_CHECKED = ("This join could not be checked: {why} Rows may repeat, so sums, averages and counts may come "
               "out too high. Check the row counts yourself.")


def _conjuncts(cond: exp.Expression | None) -> list[exp.Expression]:
    if cond is None:
        return []
    return list(cond.flatten()) if isinstance(cond, exp.And) else [cond]


def _own(node: exp.Expression, scope) -> bool:
    """True if node belongs to this scope's SELECT, not to a nested subquery."""
    return node.find_ancestor(exp.Select) is scope.expression


class _JoinCheck:
    """Checks every join in every part of a query: the main SELECT, CTEs and subqueries.

    For each join the key columns are tested for repeats on each side, on the real
    data each side reads (a workspace table, or the CTE or subquery itself).
    - Both sides repeat (many-to-many): rows repeat, warn.
    - One side unique, the other repeats (one-to-many): rows of the unique side
      repeat, so warn if the query then sums, averages or counts that side's values,
      in the same SELECT or in an outer SELECT that reads the joined result.
    - A join that cannot be tested gets "This join could not be checked". Never silent.
    """

    def __init__(self, con, tree: exp.Expression, schema: dict, timeout: float) -> None:
        self.con, self.timeout = con, timeout
        self.out: list[str] = []
        self.tree = qualify(tree.copy(), schema=schema, dialect="duckdb", validate_qualify_columns=True)
        self.scopes = traverse_scope(self.tree)
        w = self.tree.args.get("with")
        self.prefix = (w.sql(dialect="duckdb") + " ") if w is not None else ""
        self.recursive = bool(w is not None and w.args.get("recursive"))

    def add(self, text: str) -> None:
        if text not in self.out:
            self.out.append(text)

    @staticmethod
    def label(scope, alias: str) -> str:
        src = scope.sources.get(alias)
        if isinstance(src, exp.Table):
            return src.name
        return f"{'CTE' if getattr(src, 'is_cte', False) else 'subquery'} {alias}"

    def relation(self, scope, alias: str) -> str | None:
        src = scope.sources.get(alias)
        if isinstance(src, exp.Table):
            return exp.table_(src.name, db=src.db).sql(dialect="duckdb")
        if isinstance(src, Scope) and not self.recursive:
            return f"({src.expression.sql(dialect='duckdb')})"
        return None

    def unique(self, scope, alias: str, cols: list[str]) -> bool | None:
        rel = self.relation(scope, alias)
        if rel is None:
            return None
        cs = [exp.column(c, quoted=True).sql(dialect="duckdb") for c in cols]
        key = cs[0] if len(cs) == 1 else f"({', '.join(cs)})"
        where = " AND ".join(f"{c} IS NOT NULL" for c in cs)
        sql = f"{self.prefix}SELECT count(*) = count(DISTINCT {key}) FROM {rel} AS __rel WHERE {where}"
        try:
            return bool(_timed(self.con, sql, self.timeout).fetchone()[0])
        except duckdb.Error:
            return None

    def pairs(self, scope, join: exp.Join) -> dict[tuple[str, str], list[tuple[str, str]]]:
        """Equal-column conditions between two sources: (alias a, alias b) -> [(col a, col b)]."""
        conds = _conjuncts(join.args.get("on"))
        if not conds and not join.args.get("using"):  # FROM a, b WHERE a.x = b.y
            where = scope.expression.args.get("where")
            conds = _conjuncts(where.this) if where is not None else []
        right = join.this.alias_or_name
        out: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for c in conds:
            if not (isinstance(c, exp.EQ) and isinstance(c.left, exp.Column) and isinstance(c.right, exp.Column)):
                continue
            (a, ac), (b, bc) = (c.left.table, c.left.name), (c.right.table, c.right.name)
            if a == b or a not in scope.sources or b not in scope.sources or right not in (a, b):
                continue
            if b != right:
                (a, ac), (b, bc) = (b, bc), (a, ac)
            out.setdefault((a, b), []).append((ac, bc))
        return out

    def run(self) -> list[str]:
        for scope in self.scopes:
            if not isinstance(scope.expression, exp.Select):
                continue
            for join in scope.expression.args.get("joins") or []:
                self.check(scope, join)
        return self.out

    def check(self, scope, join: exp.Join) -> None:
        pairs = self.pairs(scope, join)
        if not pairs:
            self.add(NOT_CHECKED.format(why=f"{self.label(scope, join.this.alias_or_name)} is not joined on equal "
                                        "columns, so TraceTale cannot tell whether rows repeat."))
            return
        for (a, b), cols in pairs.items():
            ua = self.unique(scope, a, [x for x, _ in cols])
            ub = self.unique(scope, b, [y for _, y in cols])
            la, lb = self.label(scope, a), self.label(scope, b)
            on = " and ".join(f"{la}.{x} = {lb}.{y}" for x, y in cols)
            if ua is None or ub is None:
                self.add(NOT_CHECKED.format(why=f"TraceTale could not test the join on {on} for repeated keys."))
            elif not ua and not ub:
                self.add(f"Many-to-many join: {on} repeats values on both sides, so rows repeat in this join. "
                         "Sums and counts can come out too high. Combine rows per key first.")
            elif ua != ub:
                one, many = (a, b) if ua else (b, a)
                self.one_to_many(scope, one, many, on)

    def one_to_many(self, scope, one: str, many: str, on: str) -> None:
        lo, lm = self.label(scope, one), self.label(scope, many)
        hits = self.inflating(scope, lambda col: col.table == one)
        # The joined result may be summed by an outer SELECT that reads this one.
        carried = {p.alias_or_name for p in scope.expression.selects
                   if (cols := list(p.find_all(exp.Column))) and all(c.table == one for c in cols)}
        for outer in self.scopes:
            for alias, src in outer.sources.items():
                if src is scope and carried:
                    hits += self.inflating(outer, lambda col, a=alias: col.table == a and col.name in carried)
        for fn in dict.fromkeys(hits):
            self.add(f"One-to-many join: each {lo} row repeats once for every matching {lm} row ({on}), and the "
                     f"query then uses {fn} on {lo} values. That counts each {lo} row several times, so the result "
                     f"can come out too high. Work out {lo} values on their own, or combine {lm} per key first.")

    @staticmethod
    def inflating(scope, is_one) -> list[str]:
        found = []
        for agg in scope.expression.find_all(*INFLATING):
            if not _own(agg, scope) or isinstance(agg.this, exp.Distinct):
                continue
            if any(is_one(c) for c in agg.find_all(exp.Column)):
                found.append(_plain(agg))
        return found


def _plain(node: exp.Expression) -> str:
    """sum("o"."freight") -> sum(o.freight), for messages."""
    return node.sql(dialect="duckdb").replace('"', "").replace("SUM(", "sum(").replace("AVG(", "avg(").replace(
        "COUNT(", "count(")


def join_warnings(con, tree: exp.Expression, schema: dict, timeout: float = JOIN_CHECK_SECONDS) -> list[str]:
    """Warnings for joins that can make sums, averages or counts too high, or that could not be checked."""
    if not any(True for _ in tree.find_all(exp.Join)):
        return []
    try:
        return _JoinCheck(con, tree, schema, timeout).run()
    except Exception:  # sqlglot could not work out which table each column comes from
        return [NOT_CHECKED.format(why="TraceTale could not tell which table each join column comes from. "
                                   "Name the table for each column, for example orders.order_id.")]


def output_sources(tree: exp.Expression) -> list[list[str]]:
    """For each output column, the table columns it sums, averages or takes the min or max of."""
    if not isinstance(tree, exp.Select):
        return []
    out = []
    for p in tree.selects:
        aggs = [a for a in p.find_all(exp.Sum, exp.Avg, exp.Min, exp.Max)]
        if aggs:
            out.append([c.name for a in aggs for c in a.find_all(exp.Column)])
        else:
            out.append([c.name for c in p.find_all(exp.Column)] if not list(p.find_all(exp.Count)) else [])
    return out


class _JoinLosses(_JoinCheck):
    """Rows an inner join drops because they find no match on the other side, counted on each side.

    A LEFT join keeps every left row, so only its right side could lose rows, and those are not rows the
    query reads; it is not counted. A join TraceTale cannot test gives lost=None ("could not be counted")."""

    def run(self) -> list[dict]:
        found: list[dict] = []
        for scope in self.scopes:
            if not isinstance(scope.expression, exp.Select):
                continue
            for join in scope.expression.args.get("joins") or []:
                side = (join.side or "").upper()
                if side in ("LEFT", "RIGHT", "FULL") or (join.kind or "").upper() == "CROSS":
                    continue
                pairs = self.pairs(scope, join)
                if not pairs:
                    lb = self.label(scope, join.this.alias_or_name)
                    found.append({"side": lb, "other": "the rest of the query", "on": f"join with {lb}",
                                  "lost": None, "total": None})
                    continue
                for (a, b), cols in pairs.items():
                    on = " and ".join(f"{self.label(scope, a)}.{x} = {self.label(scope, b)}.{y}" for x, y in cols)
                    for mine, other, keys in ((a, b, cols), (b, a, [(y, x) for x, y in cols])):
                        found.append(self.count(scope, mine, other, keys, on))
        return found

    def count(self, scope, mine: str, other: str, keys: list[tuple[str, str]], on: str) -> dict:
        out = {"side": self.label(scope, mine), "other": self.label(scope, other), "on": on, "lost": None,
               "total": None}
        rm, ro = self.relation(scope, mine), self.relation(scope, other)
        if rm is None or ro is None:
            return out
        match = " AND ".join(f'__o."{y}" = __m."{x}"' for x, y in keys)
        sql = (f"{self.prefix}SELECT count(*), count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM {ro} AS __o "
               f"WHERE {match})) FROM {rm} AS __m")
        try:
            total, lost = _timed(self.con, sql, self.timeout).fetchone()
        except duckdb.Error:
            return out
        out.update(lost=int(lost), total=int(total), sql=sql, harmless=bool(lost) and self.cannot_change(scope, mine))
        return out

    def cannot_change(self, scope, mine: str) -> bool:
        """True when rows of `mine` that find no match cannot change the answer.

        An inner join gives such rows no joined row at all, so they change nothing when the outer SELECT
        only sums, averages, counts or takes the min or max of the OTHER side's values. Anything else is
        "not sure": count(*), any value of `mine` inside an aggregate, DISTINCT, HAVING, window functions,
        a join inside a CTE or subquery, or a list of rows."""
        sel = scope.expression
        if sel is not self.tree or sel.args.get("having") is not None or sel.args.get("distinct") is not None:
            return False
        if any(True for _ in sel.find_all(exp.Window)):
            return False
        aggs = [a for a in sel.find_all(exp.AggFunc) if _own(a, scope)]
        if not aggs:
            return False
        for a in aggs:
            cols = list(a.find_all(exp.Column))
            if not cols or any(c.table == mine for c in cols):
                return False
        return True


def join_losses(con, tree: exp.Expression, schema: dict, timeout: float = JOIN_CHECK_SECONDS) -> list[dict]:
    """[{side, other, on, lost, total}] for every inner join: rows of `side` with no match in `other`."""
    if not any(True for _ in tree.find_all(exp.Join)):
        return []
    try:
        return _JoinLosses(con, tree, schema, timeout).run()
    except Exception:  # sqlglot could not work out which table each column comes from
        return [{"side": "a joined table", "other": "the rest of the query", "on": "a join", "lost": None,
                 "total": None}]


MAX_GROUPS = 1_000


def _bare(cond: exp.Expression) -> str:
    """A condition written one way, without table names or quotes, to match it across copies of a query."""
    c = cond.copy()
    for col in c.find_all(exp.Column):
        col.set("table", None)
    for ident in c.find_all(exp.Identifier):
        ident.set("quoted", False)
    return c.sql(dialect="duckdb").lower()


def bare_condition(cond: str | exp.Expression) -> str | None:
    if isinstance(cond, exp.Expression):
        return _bare(cond)
    try:
        return _bare(sqlglot.parse_one(cond, read="duckdb"))
    except sqlglot.errors.SqlglotError:
        return None


def _group_exprs(tree: exp.Select) -> list[exp.Expression]:
    """GROUP BY 1 / GROUP BY alias -> the expression it means."""
    sel = tree.selects
    out = []
    for g in tree.args["group"].expressions:
        if isinstance(g, exp.Literal) and g.is_int and 1 <= int(g.this) <= len(sel):
            g = sel[int(g.this) - 1]
        elif isinstance(g, exp.Column) and not g.table:
            g = next((s for s in sel if isinstance(s, exp.Alias) and s.alias == g.name), g)
        out.append(g.this if isinstance(g, exp.Alias) else g)
    return out


def _group_label(v, unit: str | None) -> str:
    from engine.data.periods import label

    if v is None:
        return "(empty)"
    if isinstance(v, (dt.datetime, dt.date)) and unit:
        return label(v if isinstance(v, dt.datetime) else dt.datetime(v.year, v.month, v.day), unit)
    return str(_json(v))


def missing_groups(con, tree: exp.Expression, schema: dict, is_filter, timeout: float = JOIN_CHECK_SECONDS) -> dict | None:
    """Whole groups (a month, a state...) that the grouping table has but the result does not.

    A join, a filter or a condition can remove every row of a group, and the group then vanishes from the
    result without a trace. This compares the groups of the grouping table on its own (with the question's
    filters on that table) with the groups the query keeps (before HAVING and LIMIT, which are shown
    elsewhere), and says for each missing group what removed it:
      join: none of its rows have a match in the joined tables;
      filter: the question's own filters leave none of its rows;
      condition: the conditions that leave rows out remove all of its rows.
    is_filter(condition) says whether a WHERE condition comes from the question.

    Returns None when nothing can remove a whole group (no join and no condition that leaves rows out),
    {"checked": True, "missing": [...], "table": ..., "joined": [...]} or {"checked": False, "why": ...}."""
    if not isinstance(tree, exp.Select) or tree.args.get("group") is None:
        return None
    any_join = any(True for _ in tree.find_all(exp.Join))
    try:
        qt = qualify(tree.copy(), schema=schema, dialect="duckdb", validate_qualify_columns=True)
    except Exception:
        return {"checked": False, "why": "TraceTale could not tell which table each column comes from."} \
            if any_join else None
    where = qt.args.get("where")
    conds = _conjuncts(where.this if where is not None else None)
    filters = [c for c in conds if is_filter(c)]
    others = [c for c in conds if not is_filter(c)]
    if not any_join and not others:
        return None
    groups = _group_exprs(qt)
    aliases = {c.table for g in groups for c in g.find_all(exp.Column)}
    sources = [s.this for s in [qt.args.get("from_") or qt.args.get("from")] + list(qt.args.get("joins") or [])
               if s is not None]
    src = next((t for t in sources if isinstance(t, exp.Table) and t.alias_or_name in aliases), None)
    ctes = {c.alias_or_name for c in qt.find_all(exp.CTE)}
    if len(aliases) != 1 or src is None:
        return {"checked": False, "why": "the grouping does not come from one table."}
    if src.name in ctes and any_join:
        return {"checked": False, "why": "the grouping comes from a CTE, not from a table."}
    alias = src.alias_or_name
    units = []
    for g in groups:
        unit = (g.text("unit") or "").lower() if isinstance(g, (exp.TimestampTrunc, exp.DateTrunc)) else None
        units.append(unit if unit in ("day", "week", "month", "quarter", "year") else None)
    w = qt.args.get("with")
    prefix = (w.sql(dialect="duckdb") + " ") if w is not None else ""
    gs = ", ".join(f"{g.sql(dialect='duckdb')} AS __g{i}" for i, g in enumerate(groups))
    own = [c for c in filters if all(col.table == alias for col in c.find_all(exp.Column))]
    base_sql = (f"{prefix}SELECT {gs}, count(*) AS __n FROM {src.sql(dialect='duckdb')}"
                + (f" WHERE {exp.and_(*[c.copy() for c in own]).sql(dialect='duckdb')}" if own else "")
                + f" GROUP BY ALL LIMIT {MAX_GROUPS + 1}")

    def kept(conditions: list[exp.Expression] | None) -> set[tuple]:
        s = qt.copy()
        for arg in ("group", "having", "order", "limit", "offset", "qualify", "windows"):
            s.set(arg, None)
        s.set("expressions", [exp.alias_(g.copy(), f"__g{i}") for i, g in enumerate(groups)])
        s.set("distinct", exp.Distinct())
        s.set("where", exp.Where(this=exp.and_(*[c.copy() for c in conditions])) if conditions else None)
        rows = _timed(con, s.sql(dialect="duckdb"), timeout).fetchall()
        return {tuple(_json(v) for v in r) for r in rows}

    try:
        base = _timed(con, base_sql, timeout).fetchall()
        if len(base) > MAX_GROUPS:
            return {"checked": False, "why": f"the grouping has more than {MAX_GROUPS:,} groups."}
        result = kept(conds)
        lost = [r for r in base if tuple(_json(v) for v in r[:-1]) not in result]
        joined = kept(None) if lost else set()
        filtered = kept(filters) if lost else set()
    except duckdb.Error:
        return {"checked": False, "why": "the check query did not run."}
    missing = []
    for r in lost:
        key = tuple(_json(v) for v in r[:-1])
        reason = "join" if key not in joined else "filter" if key not in filtered else "condition"
        missing.append({"label": ", ".join(_group_label(v, u) for v, u in zip(r[:-1], units)), "rows": int(r[-1]),
                        "reason": reason})
    joined_with = [t.name for t in sources if isinstance(t, exp.Table) and t.alias_or_name != alias]
    return {"checked": True, "missing": missing, "table": src.name, "joined": joined_with, "sql": base_sql}


def view_schema(con, used: list[str]) -> dict:
    return {SCHEMA: {n: {r[0]: str(r[1]) for r in con.execute(f"DESCRIBE {SCHEMA}.{q(n)}").fetchall()} for n in used}}


# ---------------------------------------------------------------- running


def _json(v):
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat(sep=" ") if isinstance(v, dt.datetime) else v.isoformat()
    if isinstance(v, (int, str, bool)) or v is None:
        return v
    return str(v)


def _timed(cur: duckdb.DuckDBPyConnection, sql: str, timeout: float):
    timer = threading.Timer(timeout, cur.interrupt)
    timer.daemon = True
    timer.start()
    try:
        return cur.execute(sql)
    finally:
        timer.cancel()


def _execute(cur: duckdb.DuckDBPyConnection, sql: str, timeout: float):
    """Run engine-checked SQL; DuckDB errors become QueryError with a plain message."""
    try:
        return _timed(cur, sql, timeout)
    except duckdb.InterruptException as e:
        raise QueryError("timeout", f"The query took longer than {timeout:g} seconds and was stopped.") from e
    except duckdb.PermissionException as e:
        raise QueryError("blocked", "File and network access is switched off for queries.") from e
    except duckdb.Error as e:
        raise QueryError("error", str(e).splitlines()[0][:300]) from e


def dry_run(cur: duckdb.DuckDBPyConnection, sql: str, names: dict[str, str], *,
            timeout: float = TIMEOUT_SECONDS) -> tuple[list[str], list[str]]:
    """Check a query and let DuckDB bind it without returning rows (unknown columns fail here).

    Returns the workspace tables it reads and its join warnings. Raises QueryError."""
    tree, used = check_sql(sql, set(names))
    _execute(cur, f"SELECT * FROM ({tree.sql(dialect='duckdb')}) AS __probe LIMIT 0", timeout).fetchall()
    return used, join_warnings(cur, tree, view_schema(cur, used))


def checked_rows(cur: duckdb.DuckDBPyConnection, sql: str, names: dict[str, str], *,
                 timeout: float = TIMEOUT_SECONDS, limit: int = ROW_LIMIT) -> list[tuple]:
    """A small checked SELECT for the engine's own use (not stored as a result)."""
    tree, _ = check_sql(sql, set(names))
    return _execute(cur, with_row_limit(tree, limit).sql(dialect="duckdb"), timeout).fetchall()[:limit]


def run_query(cur: duckdb.DuckDBPyConnection, sql: str, names: dict[str, str], tables: dict, query_id: str,
              *, row_limit: int = ROW_LIMIT, timeout: float = TIMEOUT_SECONDS) -> QueryRecord:
    tree, used = check_sql(sql, set(names))
    limited = with_row_limit(tree, row_limit).sql(dialect="duckdb")
    full = tree.sql(dialect="duckdb")
    t0 = time.perf_counter()
    try:
        result = _timed(cur, limited, timeout)
        columns = [d[0] for d in result.description]
        types = [str(d[1]) for d in result.description]
        rows = result.fetchall()
    except duckdb.InterruptException as e:
        raise QueryError("timeout", f"The query took longer than {timeout:g} seconds and was stopped.") from e
    except duckdb.PermissionException as e:
        raise QueryError("blocked", "File and network access is switched off for queries.") from e
    except duckdb.Error as e:
        raise QueryError("error", str(e).splitlines()[0][:300]) from e
    truncated = len(rows) > row_limit
    rows = rows[:row_limit]
    total: int | None = len(rows)
    if truncated:
        try:
            total = _timed(cur, f"SELECT count(*) FROM ({full}) AS __all", timeout).fetchone()[0]
        except duckdb.Error:
            total = None
    ms = round((time.perf_counter() - t0) * 1000)
    uses = [TableUse(n, names[n], tables[names[n]].display_name,
                     "cleaned" if tables[names[n]].cleaned else "original", tables[names[n]].cleaned,
                     tables[names[n]].version_id) for n in used]
    versions = {u.version for u in uses}
    label = ("Original and cleaned data" if len(versions) > 1 else
             "Cleaned data" if versions == {"cleaned"} else "Original data")
    if truncated:
        note = (f"Cut at the row limit: showing the first {row_limit:,} of {total:,} rows. This is not the full result."
                if total is not None else
                f"Cut at the row limit: showing the first {row_limit:,} rows of more. This is not the full result.")
    else:
        note = f"All {len(rows):,} {'row' if len(rows) == 1 else 'rows'} of the result."
    return QueryRecord(
        id=query_id, sql=sql, executed_sql=limited, columns=columns, types=types,
        rows=[[_json(v) for v in r] for r in rows], shown_rows=len(rows), truncated=truncated, total_rows=total,
        row_limit=row_limit, ms=ms, tables=uses, data_label=label, row_note=note,
        warnings=join_warnings(cur, tree, view_schema(cur, used)), created=dt.datetime.now().isoformat(timespec="seconds"),
        column_kinds=column_kinds(columns, types, rows, output_sources(tree)),
        axis=time_axis(columns, types, rows, truncated=truncated),
    )
