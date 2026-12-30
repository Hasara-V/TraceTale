"""The Cleaner's fixes: built only from findings the user ticked, checked, and shown before anything is kept.

Flow:
  1. The profile stores a proposed new value for every cell it can fix (__fixes).
  2. build_candidate() copies the table and applies the fixes of the ticked
     findings. Cells flagged by a "Worth checking" finding the user did not
     tick are protected: they are never changed.
  3. verify() compares the copy with the original cell by cell, by the hidden
     row number, and refuses it if anything changed that was not approved.
  4. The window shows before and after. Only Save keeps the copy (workspace.py).
The original file is never written to.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import duckdb
import pyarrow as pa

from engine.data.profile import GROUPS, WORTH_CHECKING, TableProfile
from engine.data.sources import ROW_ID
from engine.data.sources import quote_ident as q
from engine.data.text import plural, share_text, verb

R = q(ROW_ID)
# A ticked fix of this kind is not blocked by an unticked finding of the paired kind on the same cell:
# both describe the same problem, and "Unusual format" has no fix of its own, so it could never be unlocked.
SAME_PROBLEM = {("wrong_type", "pattern")}
# When two ticked findings want to change the same cell, the first in this list wins.
PRIORITY = ["placeholder_missing", "wrong_type", "near_match", "inconsistent_spelling", "dependency"]
ROW_DROP_WARNING = 0.2
EXAMPLE_CHANGES = 20
EXAMPLE_DELETED = 10


class CleanerError(Exception):
    """A cleaning problem with a message that is safe to show the user."""


@dataclass
class FindingResult:
    id: str
    kind: str
    column: str | None
    changed: int = 0  # cells changed (or rows deleted, for duplicate rows)
    protected: int = 0  # cells left alone because an unticked "Worth checking" finding covers them
    disagree: int = 0  # cells left alone because the proposed fixes disagree
    taken: int = 0  # cells changed by a higher-priority ticked finding instead
    examples: list[dict] = field(default_factory=list)  # {row, column, before, after}


@dataclass
class CleanResult:
    table: str
    candidate: str  # cleaned copy inside the session database
    chosen: list[str]
    rows_before: int
    rows_after: int
    columns_before: int
    columns_after: int
    cells_changed: int
    empty_before: int
    empty_after: int
    rows_deleted: int
    changed_by_column: dict[str, int]
    findings: list[FindingResult]
    deleted_examples: list[dict]  # {row, values}
    warnings: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def candidate_name(table: str) -> str:
    return f"{table}__candidate"


class Work:
    """The Cleaner's working tables for one table. Real session tables, so every cursor sees them."""

    NAMES = ("protected", "proposed", "disagree", "usable", "edits", "deletes", "diff")

    def __init__(self, table: str) -> None:
        for n in self.NAMES:
            setattr(self, n, q(f"{table}__clean_{n}"))

    def drop(self, con: duckdb.DuckDBPyConnection) -> None:
        for n in self.NAMES:
            con.execute(f"DROP TABLE IF EXISTS {getattr(self, n)}")


def _blocks(fix_kind: str, protect_kind: str) -> str:
    """SQL: true when a protecting finding blocks a fix. All pairs block except SAME_PROBLEM."""
    pairs = " OR ".join(f"({fix_kind} = '{a}' AND {protect_kind} = '{b}')" for a, b in SAME_PROBLEM)
    return f"NOT ({pairs})"


def _register(con: duckdb.DuckDBPyConnection, name: str, rows: list[tuple], schema: list[tuple[str, pa.DataType]]) -> None:
    cols = list(zip(*rows)) if rows else [[] for _ in schema]
    con.register(name, pa.table({n: pa.array(list(c), t) for (n, t), c in zip(schema, cols)}))


def _user_columns(con: duckdb.DuckDBPyConnection, table: str) -> list[tuple[str, str]]:
    return [(r[0], r[1]) for r in con.execute(f"DESCRIBE {q(table)}").fetchall() if r[0] != ROW_ID]


def _empty_cells(con: duckdb.DuckDBPyConnection, table: str, columns: list[str]) -> int:
    if not columns:
        return 0
    parts = " + ".join(
        f"count(*) FILTER (WHERE {q(c)} IS NULL OR trim(CAST({q(c)} AS VARCHAR)) = '')" for c in columns
    )
    return con.execute(f"SELECT {parts} FROM {q(table)}").fetchone()[0]


def build_candidate(con: duckdb.DuckDBPyConnection, table: str, profile: TableProfile, chosen: list[str]) -> CleanResult:
    issues = {i.id: i for i in profile.issues}
    chosen = list(dict.fromkeys(chosen))
    if not chosen:
        raise CleanerError("Tick at least one finding for the Cleaner to fix.")
    for fid in chosen:
        if fid not in issues:
            raise CleanerError("A ticked finding is not in the current profile. Profile the table again.")
        if not issues[fid].fix:
            raise CleanerError(f"There is no automatic fix for '{fid.split(':', 1)[0]}'.")
    picked = [issues[f] for f in chosen]
    unticked_worth = [i for i in profile.issues if i.group == WORTH_CHECKING and i.id not in chosen]
    w = Work(table)

    _register(con, "__chosen_v", [(i.kind, i.column, PRIORITY.index(i.kind) if i.kind in PRIORITY else 99)
                                  for i in picked],
              [("kind", pa.string()), ("col", pa.string()), ("prio", pa.int32())])
    _register(con, "__unticked_v", [(i.kind, i.column) for i in unticked_worth],
              [("kind", pa.string()), ("col", pa.string())])
    try:
        con.execute(
            f"""CREATE OR REPLACE TABLE {w.protected} AS
                SELECT DISTINCT f.rid, f.col, f.kind FROM __flags f
                JOIN __unticked_v u ON f.kind = u.kind AND f.col = u.col
                WHERE f.tbl = ?""", [table])
        con.execute(
            f"""CREATE OR REPLACE TABLE {w.proposed} AS
                SELECT DISTINCT f.rid, f.col, f.kind, f.new_value, c.prio
                FROM __fixes f JOIN __chosen_v c ON f.kind = c.kind AND f.col IS NOT DISTINCT FROM c.col
                WHERE f.tbl = ? AND NOT f.is_delete""", [table])
    finally:
        con.unregister("__chosen_v")
        con.unregister("__unticked_v")
    # One finding proposing two different values for a cell: leave the cell alone.
    con.execute(
        f"""CREATE OR REPLACE TABLE {w.disagree} AS
            SELECT rid, col, kind FROM {w.proposed} GROUP BY rid, col, kind
            HAVING count(DISTINCT new_value) + max(CASE WHEN new_value IS NULL THEN 1 ELSE 0 END) > 1""")
    con.execute(
        f"""CREATE OR REPLACE TABLE {w.usable} AS
            SELECT p.* FROM {w.proposed} p
            WHERE NOT EXISTS (SELECT 1 FROM {w.disagree} d WHERE d.rid = p.rid AND d.col = p.col AND d.kind = p.kind)
              AND NOT EXISTS (SELECT 1 FROM {w.protected} x WHERE x.rid = p.rid AND x.col = p.col
                                AND {_blocks('p.kind', 'x.kind')})""")
    con.execute(
        f"""CREATE OR REPLACE TABLE {w.edits} AS
            SELECT rid, col, arg_min_null(new_value, prio) AS new_value, arg_min(kind, prio) AS kind
            FROM {w.usable} GROUP BY rid, col""")  # arg_min_null: "make empty" (NULL) must be able to win
    dup = any(i.kind == "duplicate_rows" for i in picked)
    con.execute(
        f"CREATE OR REPLACE TABLE {w.deletes} AS SELECT DISTINCT rid FROM __fixes WHERE tbl = ? AND is_delete AND ?",
        [table, dup])

    cand = candidate_name(table)
    columns = _user_columns(con, table)
    con.execute(f"CREATE OR REPLACE TABLE {q(cand)} AS SELECT * FROM {q(table)} ORDER BY {R}")
    edited = {c for (c,) in con.execute(f"SELECT DISTINCT col FROM {w.edits}").fetchall()}
    for name, stored in columns:
        if name in edited:
            con.execute(
                f"UPDATE {q(cand)} SET {q(name)} = CAST(e.new_value AS {stored}) FROM {w.edits} e "
                f"WHERE e.rid = {q(cand)}.{R} AND e.col = ?", [name])
    con.execute(f"DELETE FROM {q(cand)} WHERE {R} IN (SELECT rid FROM {w.deletes})")

    verify(con, table, cand)
    return _summary(con, table, cand, chosen, picked, columns, w)


def verify(con: duckdb.DuckDBPyConnection, table: str, cand: str) -> None:
    """Compare the cleaned copy with the original. Refuse it if anything changed that was not approved."""
    w = Work(table)
    before, after = _user_columns(con, table), _user_columns(con, cand)
    if [c for c, _ in before] != [c for c, _ in after]:
        raise CleanerError("The cleaned table has different columns. Nothing was changed.")
    dup_ids, unknown = con.execute(
        f"""SELECT (SELECT count(*) - count(DISTINCT {R}) FROM {q(cand)}),
                   (SELECT count(*) FROM {q(cand)} WHERE {R} NOT IN (SELECT {R} FROM {q(table)}))""").fetchone()
    if dup_ids or unknown:
        raise CleanerError("The cleaned table has rows that cannot be traced to the original. Nothing was changed.")
    bad_deletes = con.execute(
        f"""SELECT count(*) FROM {q(table)} WHERE {R} NOT IN (SELECT {R} FROM {q(cand)})
            AND {R} NOT IN (SELECT rid FROM {w.deletes})""").fetchone()[0]
    if bad_deletes:
        raise CleanerError(f"{plural(bad_deletes, 'row')} would be deleted without approval. Nothing was changed.")
    con.execute(f"CREATE OR REPLACE TABLE {w.diff} (rid BIGINT, col VARCHAR, before VARCHAR, after VARCHAR)")
    for name, _ in before:
        c = q(name)
        con.execute(
            f"""INSERT INTO {w.diff} SELECT o.{R}, ?, CAST(o.{c} AS VARCHAR), CAST(n.{c} AS VARCHAR)
                FROM {q(table)} o JOIN {q(cand)} n ON o.{R} = n.{R} WHERE o.{c} IS DISTINCT FROM n.{c}""", [name])
    unapproved, protected = con.execute(
        f"""SELECT count(*) FILTER (WHERE e.rid IS NULL OR d.after IS DISTINCT FROM e.new_value),
                   count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {w.protected} x WHERE x.rid = d.rid AND x.col = d.col
                                                  AND (e.kind IS NULL OR {_blocks('e.kind', 'x.kind')})))
            FROM {w.diff} d LEFT JOIN {w.edits} e ON e.rid = d.rid AND e.col = d.col""").fetchone()
    if unapproved or protected:
        raise CleanerError(
            f"{plural(unapproved + protected, 'cell')} would change without approval "
            f"({protected:,} of them protected 'Worth checking' {verb(protected, 'cell', 'cells')}). Nothing was changed.")


def _summary(con, table: str, cand: str, chosen: list[str], picked, columns, w: Work) -> CleanResult:
    names = [c for c, _ in columns]
    rows_before = con.execute(f"SELECT count(*) FROM {q(table)}").fetchone()[0]
    rows_after = con.execute(f"SELECT count(*) FROM {q(cand)}").fetchone()[0]
    deleted = rows_before - rows_after
    findings = []
    for i in picked:
        fr = FindingResult(i.id, i.kind, i.column)
        if i.kind == "duplicate_rows":
            fr.changed = deleted
        else:
            fr.changed = con.execute(
                f"SELECT count(*) FROM {w.diff} d JOIN {w.edits} e USING (rid, col) WHERE e.kind = ? AND e.col = ?",
                [i.kind, i.column]).fetchone()[0]
            fr.protected, fr.disagree, fr.taken = con.execute(
                f"""SELECT
                      (SELECT count(DISTINCT rid) FROM {w.proposed} p WHERE p.kind = $1 AND p.col = $2
                         AND EXISTS (SELECT 1 FROM {w.protected} x WHERE x.rid = p.rid AND x.col = p.col
                                     AND {_blocks('p.kind', 'x.kind')})),
                      (SELECT count(*) FROM {w.disagree} WHERE kind = $1 AND col = $2),
                      (SELECT count(DISTINCT u.rid) FROM {w.usable} u JOIN {w.edits} e USING (rid, col)
                         WHERE u.kind = $1 AND u.col = $2 AND e.kind <> $1)""",
                [i.kind, i.column]).fetchone()
            fr.examples = [
                {"row": r, "column": c, "before": b, "after": a}
                for r, c, b, a in con.execute(
                    f"""SELECT d.rid, d.col, d.before, d.after FROM {w.diff} d JOIN {w.edits} e USING (rid, col)
                        WHERE e.kind = ? AND e.col = ? ORDER BY d.rid LIMIT {EXAMPLE_CHANGES}""",
                    [i.kind, i.column]).fetchall()
            ]
        findings.append(fr)
    select = ", ".join(f"CAST({q(c)} AS VARCHAR)" for c in names)
    deleted_examples = [
        {"row": r[0], "values": list(r[1:])}
        for r in con.execute(
            f"""SELECT {R}, {select} FROM {q(table)} WHERE {R} NOT IN (SELECT {R} FROM {q(cand)})
                ORDER BY {R} LIMIT {EXAMPLE_DELETED}""").fetchall()
    ]
    warnings = []
    if rows_before and deleted / rows_before >= ROW_DROP_WARNING:
        warnings.append(f"This deletes {deleted:,} of {plural(rows_before, 'row')} ({share_text(deleted, rows_before)}). "
                        "Check that this is what you want.")
    for fr in findings:
        if fr.protected:
            warnings.append(f"{plural(fr.protected, 'cell')} for '{fr.id}' {verb(fr.protected, 'was', 'were')} left alone "
                            f"because a 'Worth checking' finding you did not tick covers "
                            f"{verb(fr.protected, 'it', 'them')}.")
    by_col = dict(con.execute(f"SELECT col, count(*) FROM {w.diff} GROUP BY col ORDER BY col").fetchall())
    return CleanResult(
        table=table, candidate=cand, chosen=chosen,
        rows_before=rows_before, rows_after=rows_after,
        columns_before=len(names), columns_after=len(_user_columns(con, cand)),
        cells_changed=sum(by_col.values()),
        empty_before=_empty_cells(con, table, names), empty_after=_empty_cells(con, cand, names),
        rows_deleted=deleted, changed_by_column=by_col, findings=findings,
        deleted_examples=deleted_examples, warnings=warnings,
    )


def all_changes(con: duckdb.DuckDBPyConnection, table: str) -> tuple[list[list], list[int]]:
    """Every change of the last verified candidate: [row, column, before, after], and the deleted rows."""
    w = Work(table)
    changes = [list(r) for r in con.execute(f"SELECT rid, col, before, after FROM {w.diff} ORDER BY rid, col").fetchall()]
    deleted = [r for (r,) in con.execute(f"SELECT rid FROM {w.deletes} ORDER BY rid").fetchall()]
    return changes, deleted


assert set(PRIORITY) <= set(GROUPS)
