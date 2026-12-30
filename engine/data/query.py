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


# ---------------------------------------------------------------- many-to-many joins


def fanout_warnings(con, tree: exp.Expression, names: dict[str, str]) -> list[str]:
    """Warn when a join matches non-unique keys on both sides of two workspace tables."""
    alias: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        if t.db == SCHEMA and t.name in names:
            alias[t.alias_or_name] = t.name
    pairs: list[tuple[str, str, str, str]] = []
    for j in tree.find_all(exp.Join):
        on = j.args.get("on")
        if on is not None:
            for eq in on.find_all(exp.EQ):
                a, b = eq.left, eq.right
                if isinstance(a, exp.Column) and isinstance(b, exp.Column) and a.table in alias and b.table in alias:
                    pairs.append((alias[a.table], a.name, alias[b.table], b.name))
        for col in j.args.get("using") or []:
            right = j.this
            left_tables = [alias[k] for k in alias if k != right.alias_or_name]
            if isinstance(right, exp.Table) and right.alias_or_name in alias and left_tables:
                pairs.append((left_tables[0], col.name, alias[right.alias_or_name], col.name))
    out = []
    for lt, lc, rt, rc in dict.fromkeys(pairs):
        if lt == rt:
            continue
        try:
            unique = [con.execute(f"SELECT count({q(c)}) = count(DISTINCT {q(c)}) FROM {SCHEMA}.{q(t)}").fetchone()[0]
                      for t, c in ((lt, lc), (rt, rc))]
        except duckdb.Error:
            continue
        if not any(unique):
            out.append(f"Many-to-many join: {lt}.{lc} and {rt}.{rc} both repeat values, so rows repeat in this join. "
                       "Sums and counts can come out too high. Combine rows per key first.")
    return out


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
                     "cleaned" if tables[names[n]].cleaned else "original", tables[names[n]].cleaned) for n in used]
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
        warnings=fanout_warnings(cur, tree, names), created=dt.datetime.now().isoformat(timespec="seconds"),
    )
