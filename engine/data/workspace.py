"""The session workspace: loaded tables, previews, profiles, joins and sandbox exports.

Tables live in a DuckDB database file for this engine session (deleted when
the engine stops). Original files are only read, never written.
"""

from __future__ import annotations

import itertools
import threading
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb
import pyarrow as pa

from engine.data.joins import suggest_joins
from engine.data.profile import TableProfile, profile_table
from engine.data.sources import LoadedTable, SourceError, load_file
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

    def to_dict(self) -> dict:
        return asdict(self)


class Workspace:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        _remove_stale_sessions(folder)
        self.path = folder / f"session-{uuid.uuid4().hex[:12]}.duckdb"
        self.con = duckdb.connect(str(self.path))
        self.lock = threading.RLock()  # one writer at a time; reads use their own cursors
        self.tables: dict[str, TableInfo] = {}
        self.profiles: dict[str, TableProfile] = {}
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
                info = TableInfo(lt.table, lt.display_name, lt.source_path, lt.source_part, lt.rows, lt.columns)
                self.tables[info.id] = info
                infos.append(info)
            return infos

    def remove(self, table_id: str) -> None:
        self._table(table_id)
        with self.lock:
            self.cursor().execute(f"DROP TABLE IF EXISTS {q(table_id)}")
            self.tables.pop(table_id, None)
            self.profiles.pop(table_id, None)

    # ---------------------------------------------------------------- reads

    def preview(self, table_id: str, limit: int = PREVIEW_ROWS) -> dict:
        info = self._table(table_id)
        cur = self.cursor()
        result = cur.execute(
            f"SELECT * FROM {q(table_id)} ORDER BY rowid LIMIT ?", [min(max(limit, 1), PREVIEW_ROWS)]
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

    # ---------------------------------------------------------------- sandbox

    def arrow_table(self, table_id: str) -> pa.Table:
        self._table(table_id)
        return self.cursor().sql(f"SELECT * FROM {q(table_id)} ORDER BY rowid").to_arrow_table()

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


def _remove_stale_sessions(folder: Path) -> None:
    """Delete session files left by an engine that was killed. Files in use cannot be deleted on Windows."""
    for f in folder.glob("session-*.duckdb*"):
        try:
            f.unlink()
        except OSError:
            pass
