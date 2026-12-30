"""Load user files into the session database without changing them.

Original files are only ever opened for reading. CSV, Excel and SQLite values
are stored as their exact text (VARCHAR), so codes like "01037" keep their
leading zeros and nothing is silently converted. Parquet keeps its own types.
Types are inferred later, for analysis only (see profile.py).

Every loaded table gets a hidden row number (ROW_ID: 1 = first data row), so
each finding and each change can be traced to an exact row. It is never shown
in previews and never written to exports.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pyarrow as pa

ALLOWED_EXTENSIONS = {".csv", ".tsv", ".txt", ".xlsx", ".xlsm", ".xls", ".parquet", ".sqlite", ".sqlite3", ".db"}
SQLITE_BATCH_ROWS = 50_000
ROW_ID = "__tt_row"


class SourceError(Exception):
    """A file problem with a message that is safe to show the user."""


@dataclass
class LoadedTable:
    table: str  # name inside the session database
    source_path: str
    source_part: str | None  # sheet or SQLite table name
    display_name: str
    rows: int
    columns: list[str]
    encoding: str | None = None  # CSV text encoding, for the saved cleaning script


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def check_path(path: str) -> Path:
    p = Path(path)
    if not p.is_file():
        raise SourceError(f"File not found: {p}")
    if p.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise SourceError(f"{p.name}: unsupported file type. Use CSV, Excel, Parquet or SQLite.")
    if p.stat().st_size == 0:
        raise SourceError(f"{p.name} is empty.")
    return p


def _columns(con: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    """The user's columns, without the hidden row number."""
    return [r[0] for r in con.execute(f"DESCRIBE {quote_ident(table)}").fetchall() if r[0] != ROW_ID]


def _add_row_numbers(con: duckdb.DuckDBPyConnection, table: str, file_name: str) -> None:
    """Add the hidden row number. rowid follows the order rows were read, so row 1 is the first data row."""
    t = quote_ident(table)
    names = [r[0] for r in con.execute(f"DESCRIBE {t}").fetchall()]
    if ROW_ID in names:
        raise SourceError(f"{file_name} has a column named {ROW_ID}, which TraceTale uses itself. Rename it first.")
    tmp = quote_ident(table + "__numbered")
    con.execute(f"CREATE TABLE {tmp} AS SELECT CAST(rowid + 1 AS BIGINT) AS {ROW_ID}, * FROM {t} ORDER BY rowid")
    con.execute(f"DROP TABLE {t}")
    con.execute(f"ALTER TABLE {tmp} RENAME TO {t}")


def _count(con: duckdb.DuckDBPyConnection, table: str) -> int:
    return con.execute(f"SELECT count(*) FROM {quote_ident(table)}").fetchone()[0]


def _load_csv(con, path: Path, table: str) -> str:
    """Load a CSV and return the encoding it was read with."""
    delim = "\t" if path.suffix.lower() == ".tsv" else None
    opts = "all_varchar=true, header=true" + (", delim='\\t'" if delim else "")
    try:
        con.execute(f"CREATE TABLE {quote_ident(table)} AS SELECT * FROM read_csv(?, {opts})", [str(path)])
        return "utf-8"
    except duckdb.InvalidInputException as e:
        if "unicode" not in str(e).lower() and "utf" not in str(e).lower():
            raise SourceError(f"{path.name} could not be read as CSV: {str(e).splitlines()[0]}") from e
        # Not UTF-8: Latin-1 maps every byte to a character, so no byte is lost.
        con.execute(
            f"CREATE TABLE {quote_ident(table)} AS SELECT * FROM read_csv(?, {opts}, encoding='latin-1')",
            [str(path)],
        )
        return "latin-1"


def _load_parquet(con, path: Path, table: str) -> None:
    con.execute(f"CREATE TABLE {quote_ident(table)} AS SELECT * FROM read_parquet(?)", [str(path)])


def _excel_sheets(path: Path) -> list[tuple[str, pa.Table]]:
    import fastexcel

    try:
        reader = fastexcel.read_excel(str(path))
    except Exception as e:
        raise SourceError(f"{path.name} could not be opened as Excel: {e}") from e
    sheets = []
    for name in reader.sheet_names:
        sheet = reader.load_sheet(name, dtypes="string")  # every cell as text, nothing converted
        table = sheet.to_arrow()
        if table.num_columns:
            sheets.append((name, table))
    return sheets


def _sqlite_tables(path: Path) -> list[str]:
    con = _sqlite_ro(path)
    try:
        return [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
    finally:
        con.close()


def _sqlite_ro(path: Path) -> sqlite3.Connection:
    # Read-only URI; as_uri() also handles spaces in the path.
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _load_sqlite_table(con, path: Path, src_table: str, table: str) -> None:
    sq = _sqlite_ro(path)
    try:
        cols = [r[1] for r in sq.execute(f"PRAGMA table_info({quote_ident(src_table)})")]
        # Values as their SQLite text form; blobs as hex so no bytes are lost.
        select = ", ".join(
            f"CASE WHEN typeof({quote_ident(c)})='blob' THEN 'x''' || hex({quote_ident(c)}) || '''' "
            f"ELSE CAST({quote_ident(c)} AS TEXT) END" for c in cols
        )
        cur = sq.execute(f"SELECT {select} FROM {quote_ident(src_table)}")
        schema = pa.schema([(c, pa.string()) for c in cols])
        created = False
        while True:
            rows = cur.fetchmany(SQLITE_BATCH_ROWS)
            if not rows and created:
                break
            batch = pa.Table.from_arrays(
                [pa.array([r[i] for r in rows], pa.string()) for i in range(len(cols))], schema=schema
            )
            con.register("__batch", batch)
            if not created:
                con.execute(f"CREATE TABLE {quote_ident(table)} AS SELECT * FROM __batch")
                created = True
            else:
                con.execute(f"INSERT INTO {quote_ident(table)} SELECT * FROM __batch")
            con.unregister("__batch")
            if not rows:
                break
    finally:
        sq.close()


def load_file(con: duckdb.DuckDBPyConnection, path: str, new_table_name) -> list[LoadedTable]:
    """Load every table in a file. new_table_name() returns a fresh internal table name."""
    p = check_path(path)
    ext = p.suffix.lower()
    loaded: list[LoadedTable] = []

    def done(table: str, part: str | None, display: str, encoding: str | None = None) -> None:
        _add_row_numbers(con, table, p.name)
        loaded.append(LoadedTable(table, str(p), part, display, _count(con, table), _columns(con, table), encoding))

    try:
        if ext in (".csv", ".tsv", ".txt"):
            t = new_table_name()
            done(t, None, p.name, _load_csv(con, p, t))
        elif ext == ".parquet":
            t = new_table_name()
            _load_parquet(con, p, t)
            done(t, None, p.name)
        elif ext in (".xlsx", ".xlsm", ".xls"):
            for sheet, arrow in _excel_sheets(p):
                t = new_table_name()
                con.register("__sheet", arrow)
                con.execute(f"CREATE TABLE {quote_ident(t)} AS SELECT * FROM __sheet")
                con.unregister("__sheet")
                done(t, sheet, f"{p.name} › {sheet}")
        else:
            try:
                names = _sqlite_tables(p)
            except sqlite3.DatabaseError as e:
                raise SourceError(f"{p.name} is not a readable SQLite database: {e}") from e
            for name in names:
                t = new_table_name()
                _load_sqlite_table(con, p, name, t)
                done(t, name, f"{p.name} › {name}")
    except duckdb.Error as e:
        raise SourceError(f"{p.name} could not be read: {str(e).splitlines()[0]}") from e
    if not loaded:
        raise SourceError(f"{p.name} has no tables or sheets with data.")
    return loaded
