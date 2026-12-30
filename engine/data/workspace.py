"""The session workspace: loaded tables, previews, profiles, joins, cleaning and sandbox exports.

Tables live in a DuckDB database file for this engine session (deleted when
the engine stops). Original files are only read, never written: a cleaned
table is saved as a new file, and the original stays in the session so the
cleaning can be undone.
"""

from __future__ import annotations

import itertools
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import duckdb
import pyarrow as pa

from engine.data.cleaner import CleanerError, CleanResult, Work, all_changes, build_candidate, candidate_name
from engine.data.cleaning_script import make_script
from engine.data.joins import suggest_joins
from engine.data.profile import TableProfile, profile_table
from engine.data.query import QueryError, QueryRecord, build_views, run_query
from engine.data.sources import LOCKED_CONFIG, ROW_ID, LoadedTable, SourceError, load_file, sniff_delimiter, write_csv
from engine.data.sources import quote_ident as q

PREVIEW_ROWS = 100
SANDBOX_MAX_BYTES = 200 * 1024 * 1024


class WorkspaceError(Exception):
    """A workspace problem with a message that is safe to show the user."""


@dataclass
class TableInfo:
    id: str
    display_name: str
    source_path: str
    source_part: str | None
    rows: int
    columns: list[str]
    encoding: str | None = None
    cleaned: int = 0  # saved cleaning steps; the workspace uses the cleaned table
    saved_path: str | None = None  # where the last cleaned copy was saved
    version_id: str = "original"  # never reused: a new cleaning gets a new id, undo brings the old one back

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Candidate:
    """A cleaned copy waiting for Save or Discard."""
    result: CleanResult
    changes: list[list]  # [row, column, before, after]
    deleted: list[int]
    findings: list[str] = field(default_factory=list)


class Workspace:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        _remove_stale_sessions(folder)
        self.path = folder / f"session-{uuid.uuid4().hex[:12]}.duckdb"
        self.con = duckdb.connect(str(self.path), config=LOCKED_CONFIG)  # no file or network access
        self.lock = threading.RLock()  # one writer at a time; reads use their own cursors
        self.tables: dict[str, TableInfo] = {}
        self.profiles: dict[str, TableProfile] = {}
        self.candidates: dict[str, Candidate] = {}
        self.history: dict[str, list[str]] = {}  # earlier versions of a cleaned table, oldest first
        self.version_ids: dict[str, list[str]] = {}  # version ids of those earlier versions
        self.asks: dict = {}  # 4C: questions asked this session (agents.storyteller.AskRecord)
        self._ask_ids = itertools.count(1)
        self.meanings: dict[str, dict] = {}  # unclear words the user defined for this workspace (agents/meanings.py)
        self._context: tuple | None = None  # (views key, schema card) for the Storyteller
        self.queries: list[QueryRecord] = []  # every query run this session, with the table versions it used
        self._views_key: tuple | None = None
        self._names: dict[str, str] = {}
        self._query_ids = itertools.count(1)
        self._ids = itertools.count(1)

    def cursor(self) -> duckdb.DuckDBPyConnection:
        return self.con.cursor()

    def close(self) -> None:
        try:
            self.con.close()
        finally:
            for p in (self.path, self.path.with_suffix(".duckdb.wal")):
                p.unlink(missing_ok=True)

    def _table(self, table_id: str) -> TableInfo:
        info = self.tables.get(table_id)
        if not info:
            raise WorkspaceError("That table is not in the workspace.")
        return info

    # ---------------------------------------------------------------- files

    def add_file(self, path: str, cur: duckdb.DuckDBPyConnection | None = None) -> list[TableInfo]:
        resolved = str(Path(path).resolve())
        if any(Path(t.source_path) == Path(resolved) for t in self.tables.values()):
            raise WorkspaceError(f"{Path(path).name} is already in the workspace.")
        with self.lock:
            cur = cur or self.cursor()
            try:
                loaded: list[LoadedTable] = load_file(cur, resolved, lambda: f"t{next(self._ids)}")
            except SourceError as e:
                raise WorkspaceError(str(e)) from e
            infos = []
            for lt in loaded:
                info = TableInfo(lt.table, lt.display_name, lt.source_path, lt.source_part, lt.rows, lt.columns,
                                 lt.encoding)
                self.tables[info.id] = info
                infos.append(info)
            return infos

    def remove(self, table_id: str) -> None:
        self._table(table_id)
        with self.lock:
            cur = self.cursor()
            for name in [table_id, candidate_name(table_id), *self.history.pop(table_id, [])]:
                cur.execute(f"DROP TABLE IF EXISTS {q(name)}")
            Work(table_id).drop(cur)
            self.tables.pop(table_id, None)
            self.profiles.pop(table_id, None)
            self.candidates.pop(table_id, None)

    # ---------------------------------------------------------------- reads

    def preview(self, table_id: str, limit: int = PREVIEW_ROWS) -> dict:
        info = self._table(table_id)
        cur = self.cursor()
        # The hidden row number is never shown.
        result = cur.execute(
            f"SELECT * EXCLUDE ({q(ROW_ID)}) FROM {q(table_id)} ORDER BY {q(ROW_ID)} LIMIT ?",
            [min(max(limit, 1), PREVIEW_ROWS)],
        )
        types = [d[1] for d in result.description]
        rows = result.fetchall()
        # Values go to the window as text exactly as stored; None stays None (empty cell).
        return {
            "id": table_id,
            "columns": info.columns,
            "stored_types": [str(t) for t in types],
            "rows": [[None if v is None else str(v) for v in r] for r in rows],
            "total_rows": info.rows,
        }

    def profile(self, table_id: str, check_cancel=lambda: None) -> TableProfile:
        self._table(table_id)
        with self.lock:
            p = profile_table(self.cursor(), table_id, check_cancel)
            self.profiles[table_id] = p
            return p

    def joins(self) -> list[dict]:
        names = {t.id: t.display_name for t in self.tables.values()}
        return [s.to_dict() for s in suggest_joins(self.cursor(), names)]

    # ---------------------------------------------------------------- queries

    def _views(self) -> dict[str, str]:
        """Rebuild the query views when tables, versions or profiles changed. Returns friendly name -> table id."""
        key = tuple(sorted((t.id, t.cleaned, t.rows, t.id in self.profiles) for t in self.tables.values()))
        with self.lock:
            if key != self._views_key:
                self._names = build_views(self.cursor(), self.tables, self.profiles)
                self._views_key = key
            return dict(self._names)

    def query_tables(self) -> list[dict]:
        names = self._views()
        cur = self.cursor()
        out = []
        for name, tid in names.items():
            cols = cur.execute(f"DESCRIBE data.{q(name)}").fetchall()
            info = self.tables[tid]
            out.append({"name": name, "table_id": tid, "display_name": info.display_name,
                        "version": "cleaned" if info.cleaned else "original",
                        "columns": [{"name": c[0], "type": str(c[1])} for c in cols]})
        return out

    def names(self) -> dict[str, str]:
        """Friendly SQL name -> table id, with the query views up to date."""
        return self._views()

    def views_key(self) -> tuple | None:
        self._views()
        return self._views_key

    def query(self, sql: str, cur: duckdb.DuckDBPyConnection | None = None, **limits) -> QueryRecord:
        """Run one checked, read-only SELECT. Raises QueryError with a message that is safe to show."""
        names = self._views()
        record = run_query(cur or self.cursor(), sql, names, self.tables, f"q{next(self._query_ids)}", **limits)
        self.queries.append(record)
        del self.queries[:-200]
        return record

    # ---------------------------------------------------------------- cleaning

    def clean(self, table_id: str, finding_ids: list[str]) -> dict:
        """Build a cleaned copy from the ticked findings. Nothing is kept until save_clean()."""
        self._table(table_id)
        profile = self.profiles.get(table_id)
        if not profile:
            raise WorkspaceError("Profile the table first.")
        with self.lock:
            cur = self.cursor()
            try:
                result = build_candidate(cur, table_id, profile, finding_ids)
            except CleanerError as e:
                self._drop_candidate(cur, table_id)
                raise WorkspaceError(str(e)) from e
            changes, deleted = all_changes(cur, table_id)
            self.candidates[table_id] = Candidate(result, changes, deleted, list(result.chosen))
            return result.to_dict()

    def discard_clean(self, table_id: str) -> None:
        self._table(table_id)
        with self.lock:
            self._drop_candidate(self.cursor(), table_id)

    def _drop_candidate(self, cur: duckdb.DuckDBPyConnection, table_id: str) -> None:
        cur.execute(f"DROP TABLE IF EXISTS {q(candidate_name(table_id))}")
        Work(table_id).drop(cur)
        self.candidates.pop(table_id, None)

    def save_clean(self, table_id: str, path: str) -> dict:
        """Write the cleaned copy to a NEW csv file (plus its cleaning script) and use it in the workspace."""
        info = self._table(table_id)
        cand = self.candidates.get(table_id)
        if not cand:
            raise WorkspaceError("There are no cleaning results to save. Run the Cleaner first.")
        out = Path(path)
        if out.suffix.lower() != ".csv":
            raise WorkspaceError("Save the cleaned table as a .csv file.")
        if not out.parent.is_dir():
            raise WorkspaceError("That folder does not exist.")
        sources = {Path(t.source_path).resolve() for t in self.tables.values()}
        if out.resolve() in sources:
            raise WorkspaceError("TraceTale never overwrites an original file. Choose a new file name.")
        script_path = _free_script_path(out)
        with self.lock:
            cur = self.cursor()
            tmp = out.with_name(f".{out.name}.{uuid.uuid4().hex[:8]}.part")
            try:
                write_csv(cur, f"SELECT * EXCLUDE ({q(ROW_ID)}) FROM {q(cand.result.candidate)} ORDER BY {q(ROW_ID)}", tmp)
                os.replace(tmp, out)
            except (duckdb.Error, OSError) as e:
                tmp.unlink(missing_ok=True)
                raise WorkspaceError(f"Could not save {out.name}: {e}") from e
            script = make_script(
                table=info.display_name, findings=cand.findings, rows=cand.result.rows_before,
                changes=cand.changes, deleted=cand.deleted,
                delimiter=self._delimiter(info), encoding=info.encoding or "utf-8",
            )
            script_path.write_text(script, encoding="utf-8", newline="\n")
            # Keep the previous version in the session, so the cleaning can be undone.
            old = f"{table_id}__v{len(self.history.get(table_id, []))}"
            cur.execute(f"ALTER TABLE {q(table_id)} RENAME TO {q(old)}")
            cur.execute(f"ALTER TABLE {q(cand.result.candidate)} RENAME TO {q(table_id)}")
            self.history.setdefault(table_id, []).append(old)
            self._drop_candidate(cur, table_id)
            self.profiles.pop(table_id, None)
            info.rows = cand.result.rows_after
            info.cleaned += 1
            info.saved_path = str(out)
            self.version_ids.setdefault(table_id, []).append(info.version_id)
            info.version_id = f"cleaned-{uuid.uuid4().hex[:10]}"
            return {"ok": True, "path": str(out), "script_path": str(script_path),
                    "script_renamed": script_path.name != out.stem + ".cleaning.py", "table": info.to_dict()}

    def undo_clean(self, table_id: str) -> dict:
        """Go back to the version before the last saved cleaning. Saved files are left where they are."""
        info = self._table(table_id)
        versions = self.history.get(table_id)
        if not versions:
            raise WorkspaceError("There is no cleaning to undo.")
        with self.lock:
            cur = self.cursor()
            self._drop_candidate(cur, table_id)
            cur.execute(f"DROP TABLE {q(table_id)}")
            cur.execute(f"ALTER TABLE {q(versions.pop())} RENAME TO {q(table_id)}")
            self.profiles.pop(table_id, None)
            info.rows = cur.execute(f"SELECT count(*) FROM {q(table_id)}").fetchone()[0]
            info.cleaned -= 1
            info.version_id = self.version_ids[table_id].pop()
            if not info.cleaned:
                info.saved_path = None
            return {"ok": True, "table": info.to_dict()}

    def _delimiter(self, info: TableInfo) -> str:
        if Path(info.source_path).suffix.lower() not in (".csv", ".tsv", ".txt"):
            return ","
        return sniff_delimiter(info.source_path) or ","

    # ---------------------------------------------------------------- sandbox

    def arrow_table(self, table_id: str) -> pa.Table:
        self._table(table_id)
        return self.cursor().sql(
            f"SELECT * EXCLUDE ({q(ROW_ID)}) FROM {q(table_id)} ORDER BY {q(ROW_ID)}").to_arrow_table()

    def export_arrow(self, table_id: str, max_bytes: int = SANDBOX_MAX_BYTES) -> bytes:
        """The whole table as an Arrow IPC stream, refused if it is too large for the sandbox."""
        info = self._table(table_id)
        table = self.arrow_table(table_id)
        if table.nbytes > max_bytes:
            raise WorkspaceError(
                f"{info.display_name} is too large for the sandbox ({table.nbytes / 1024**2:,.0f} MB, "
                f"limit {max_bytes / 1024**2:,.0f} MB). Split or filter it first."
            )
        sink = pa.BufferOutputStream()
        with pa.ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)
        return sink.getvalue().to_pybytes()


def _free_script_path(out: Path) -> Path:
    """<name>.cleaning.py, or <name>.cleaning-2.py and so on: an existing script is never replaced."""
    path, n = out.with_name(out.stem + ".cleaning.py"), 2
    while path.exists():
        path, n = out.with_name(f"{out.stem}.cleaning-{n}.py"), n + 1
    return path


def _remove_stale_sessions(folder: Path) -> None:
    """Delete session files left by an engine that was killed. Files in use cannot be deleted on Windows."""
    for f in folder.glob("session-*.duckdb*"):
        try:
            f.unlink()
        except OSError:
            pass
