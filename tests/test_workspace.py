"""Loading files exactly as they are, profiling, joins and sandbox data checks."""

import csv
import hashlib
import sqlite3
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from engine.data.sandbox_output import SandboxOutputError, compare_columns, read_output
from engine.data.workspace import Workspace, WorkspaceError

REPO = Path(__file__).resolve().parent.parent
OLIST = REPO / "data" / "olist"
needs_olist = pytest.mark.skipif(not (OLIST / "olist_orders_dataset.csv").exists(), reason="Olist not downloaded")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def raw_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


@pytest.fixture
def ws(tmp_path):
    w = Workspace(tmp_path / "sessions")
    yield w
    w.close()


@pytest.fixture
def tricky_csv(tmp_path):
    p = tmp_path / "tricky values.csv"  # space in the name on purpose
    p.write_bytes(  # bytes, so Windows does not turn \n into \r\n inside the file
        b'code,city,qty,note\n'
        b'01037,"  Sao Paulo ",5,"a, b"\n'
        b'00123,sao paulo,,ok\n'
        b'9790,Rio,07,"line\nbreak"\n'
    )
    return p


# ------------------------------------------------------------------ exact text


def test_csv_values_are_kept_exactly(ws, tricky_csv):
    [t] = ws.add_file(str(tricky_csv))
    rows = ws.preview(t.id)["rows"]
    assert rows[0] == ["01037", "  Sao Paulo ", "5", "a, b"]
    assert rows[1] == ["00123", "sao paulo", None, "ok"]  # empty field is an empty cell
    assert rows[2] == ["9790", "Rio", "07", "line\nbreak"]
    assert t.rows == 3


def test_types_are_inferred_without_changing_values(ws, tricky_csv):
    [t] = ws.add_file(str(tricky_csv))
    prof = ws.profile(t.id)
    types = {c.name: c.inferred_type for c in prof.columns}
    assert types["code"] == "code"  # leading zeros -> identifier, never a number
    assert ws.preview(t.id)["rows"][0][0] == "01037"  # still the original text after profiling


@needs_olist
@pytest.mark.parametrize(
    "file, column",
    [
        ("olist_customers_dataset.csv", "customer_zip_code_prefix"),
        ("olist_sellers_dataset.csv", "seller_zip_code_prefix"),
        ("olist_geolocation_dataset.csv", "geolocation_zip_code_prefix"),
    ],
)
def test_real_olist_zip_columns_match_the_file_exactly(ws, file, column):
    path = OLIST / file
    raw = raw_csv(path)
    idx = raw[0].index(column)
    expected = [r[idx] for r in raw[1:]]
    [t] = ws.add_file(str(path))
    got = [r[0] for r in ws.cursor().execute(f'SELECT "{column}" FROM "{t.id}" ORDER BY rowid').fetchall()]
    assert got == expected  # every value, same text, same order
    if file.startswith("olist_geolocation"):
        assert sum(v.startswith("0") for v in got) > 0  # this file really has leading zeros ("01037")
    prof = ws.profile(t.id)
    assert {c.name: c.inferred_type for c in prof.columns}[column] == "code"


def test_excel_cells_are_read_as_text(ws, tmp_path):
    import xlsxwriter

    p = tmp_path / "book.xlsx"
    wb = xlsxwriter.Workbook(str(p))
    sh = wb.add_worksheet("Orders")
    sh.write_row(0, 0, ["zip", "qty", "city"])
    sh.write_string(1, 0, "01037")
    sh.write_number(1, 1, 5)
    sh.write_string(1, 2, " Sao Paulo")
    wb.add_worksheet("Empty")
    wb.close()
    before = sha(p)
    tables = ws.add_file(str(p))
    assert [t.display_name for t in tables] == ["book.xlsx › Orders"]
    row = ws.preview(tables[0].id)["rows"][0]
    assert row[0] == "01037" and row[2] == " Sao Paulo"
    assert row[1] in ("5", "5.0")  # a number cell, shown as text
    assert sha(p) == before


def test_parquet_keeps_its_types_and_text(ws, tmp_path):
    p = tmp_path / "t.parquet"
    pq.write_table(pa.table({"zip": ["01037", "00123"], "qty": [5, 7]}), p)
    [t] = ws.add_file(str(p))
    prev = ws.preview(t.id)
    assert prev["rows"][0] == ["01037", "5"]
    assert prev["stored_types"] == ["VARCHAR", "BIGINT"]


def test_sqlite_is_opened_read_only_and_values_kept(ws, tmp_path):
    p = tmp_path / "shop db.sqlite"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE customers (zip TEXT, qty INTEGER, price REAL, pic BLOB)")
    con.execute("INSERT INTO customers VALUES ('01037', 5, 1.5, x'00ff')")
    con.execute("CREATE TABLE empty_one (a TEXT)")
    con.commit()
    con.close()
    before, mtime = sha(p), p.stat().st_mtime_ns
    tables = ws.add_file(str(p))
    by_name = {t.source_part: t for t in tables}
    assert ws.preview(by_name["customers"].id)["rows"][0] == ["01037", "5", "1.5", "x'00FF'"]
    assert by_name["empty_one"].rows == 0
    assert sha(p) == before and p.stat().st_mtime_ns == mtime
    assert not Path(str(p) + "-journal").exists() and not Path(str(p) + "-wal").exists()


def test_originals_never_change(ws, tmp_path, tricky_csv):
    pq_path = tmp_path / "x.parquet"
    pq.write_table(pa.table({"a": ["1", "2"]}), pq_path)
    files = [tricky_csv, pq_path]
    before = {f: (sha(f), f.stat().st_mtime_ns) for f in files}
    for f in files:
        for t in ws.add_file(str(f)):
            ws.profile(t.id)
            ws.export_arrow(t.id)
    ws.joins()
    assert {f: (sha(f), f.stat().st_mtime_ns) for f in files} == before


@pytest.mark.parametrize(
    "name, content, message",
    [
        ("notes.pdf", b"%PDF", "unsupported file type"),
        ("empty.csv", b"", "is empty"),
        ("broken.sqlite", b"not a database at all", "not a readable SQLite database"),
    ],
)
def test_bad_files_give_plain_messages(ws, tmp_path, name, content, message):
    p = tmp_path / name
    p.write_bytes(content)
    with pytest.raises(WorkspaceError, match=message):
        ws.add_file(str(p))


def test_missing_file_and_duplicate_add(ws, tmp_path, tricky_csv):
    with pytest.raises(WorkspaceError, match="File not found"):
        ws.add_file(str(tmp_path / "nope.csv"))
    ws.add_file(str(tricky_csv))
    with pytest.raises(WorkspaceError, match="already in the workspace"):
        ws.add_file(str(tricky_csv))


def test_latin1_csv_loads_without_losing_bytes(ws, tmp_path):
    p = tmp_path / "latin.csv"
    p.write_bytes("city\nS\xe3o Paulo\n".encode("latin-1"))
    [t] = ws.add_file(str(p))
    assert ws.preview(t.id)["rows"][0] == ["São Paulo"]


# ------------------------------------------------------------------ profile


@pytest.fixture
def planted(tmp_path):
    """A table with known problems, so each check has an exact expected count."""
    rows = [["id", "city", "zip", "amount", "ordered", "delivered", "state"]]
    states = ["IL", "IN", "OH", "MI", "WI"]
    for i in range(200):
        z = i % 20  # 20 zip codes, each always in the same state
        rows.append([str(i), "Springfield", str(12300 + z), str(10 + i % 7), "2024-01-01", "2024-01-05", states[z % 5]])
    rows[1][3] = "100000"          # outlier
    rows[2][3] = "-3"              # negative in a positive column
    rows[3][3] = "abc"             # wrong type in a number column
    rows[4][1] = "springfield "    # spelling variant (case + space)
    rows[5][1] = ""                # missing
    rows[6][1] = "N/A"             # placeholder missing
    rows[7][2] = "1234x"           # broken zip format
    rows[8][5] = "2023-12-01"      # delivered before ordered
    rows[9][6] = "WI"              # zip 12308 is otherwise always OH
    rows.append(list(rows[50]))    # identical in every column to row 50: a duplicate row, not a repeated ID
    rows.append(["7", "Springfield", "12300", "11", "2024-02-01", "2024-02-03", "IL"])  # same ID 7, other values
    p = tmp_path / "planted.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    return p


def test_profile_finds_each_planted_problem(ws, planted):
    [t] = ws.add_file(str(planted))
    prof = ws.profile(t.id)
    found = {(i.kind, i.column): i for i in prof.issues}
    assert found[("outlier", "amount")].count >= 1
    assert "100000" in found[("outlier", "amount")].examples
    assert found[("negative", "amount")].count == 1
    assert found[("wrong_type", "amount")].examples == ["abc"]
    assert found[("inconsistent_spelling", "city")].examples == ["springfield "]
    assert found[("missing", "city")].count == 1
    assert found[("placeholder_missing", "city")].examples == ["N/A"]
    assert ["1234x"] in (found.get(("pattern", "zip"), None) and found[("pattern", "zip")].examples,
                         found.get(("wrong_type", "zip"), None) and found[("wrong_type", "zip")].examples)
    assert found[("date_order", "delivered")].count == 1
    assert found[("dependency", "state")].examples == ["WI"]
    assert found[("duplicate_rows", None)].count == 1
    assert found[("duplicate_key", "id")].count == 1  # only the row with ID 7 and different values
    assert found[("duplicate_key", "id")].examples == ["7"]


def test_profile_counts_match_flagged_cells(ws, planted):
    from engine.data.profile import flagged_cells

    [t] = ws.add_file(str(planted))
    prof = ws.profile(t.id)
    cells = flagged_cells(ws.cursor(), t.id)
    for issue in prof.issues:
        if issue.column:
            assert issue.count <= len({c for c in cells if c[1] == issue.column})


# ------------------------------------------------------------------ joins


@needs_olist
def test_olist_join_suggestions(ws):
    for f in ["olist_orders_dataset.csv", "olist_order_items_dataset.csv", "olist_customers_dataset.csv",
              "olist_products_dataset.csv", "olist_sellers_dataset.csv", "olist_geolocation_dataset.csv"]:
        ws.add_file(str(OLIST / f))
    names = {t.id: t.display_name for t in ws.tables.values()}
    pairs = {(names[j["left_table"]], j["left_column"], names[j["right_table"]], j["right_column"]): j for j in ws.joins()}
    keys = {(a, c) for (a, c, b, d) in pairs} | {(b, d) for (a, c, b, d) in pairs}
    for col, table in [("order_id", "olist_order_items_dataset.csv"), ("customer_id", "olist_customers_dataset.csv"),
                       ("product_id", "olist_products_dataset.csv"), ("seller_id", "olist_sellers_dataset.csv")]:
        assert (table, col) in keys, f"missing join on {col}"
    order_items = next(j for k, j in pairs.items() if k[1] == "order_id" and "olist_order_items_dataset.csv" in k)
    assert order_items["overlap"] > 0.99  # nearly every order id is in both files
    zip_join = next(j for k, j in pairs.items() if "customer_zip_code_prefix" in k and "geolocation_zip_code_prefix" in k)
    assert zip_join["note"] and "leading zeros" in zip_join["note"]


# ------------------------------------------------------------------ sandbox data


def test_export_round_trip_keeps_text(ws, tricky_csv):
    [t] = ws.add_file(str(tricky_csv))
    table = pa.ipc.open_stream(ws.export_arrow(t.id)).read_all()
    assert table.column("code").to_pylist() == ["01037", "00123", "9790"]


def test_export_refuses_tables_over_the_limit(ws, tricky_csv):
    [t] = ws.add_file(str(tricky_csv))
    with pytest.raises(WorkspaceError, match="too large for the sandbox"):
        ws.export_arrow(t.id, max_bytes=10)


def ipc(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as w:
        w.write_table(table)
    return sink.getvalue().to_pybytes()


def test_sandbox_output_must_be_a_valid_table():
    with pytest.raises(SandboxOutputError, match="not a valid table"):
        read_output(b"rm -rf / ; this is not arrow")
    with pytest.raises(SandboxOutputError, match="limit"):
        read_output(ipc(pa.table({"a": ["x" * 100] * 10})), max_bytes=100)
    dup = pa.Table.from_arrays([pa.array(["1"]), pa.array(["2"])], names=["a", "a"])
    with pytest.raises(SandboxOutputError, match="duplicate column names"):
        read_output(ipc(dup))
    assert read_output(ipc(pa.table({"a": ["1"]}))).num_rows == 1


def test_column_changes_are_reported():
    before = pa.table({"zip": ["01037", "2"], "city": ["a", "b"], "junk": ["x", "y"]})
    after = pa.table({"zip_code": ["01037", "2"], "city": ["A", "B"], "flag": ["1", "0"]})
    ch = compare_columns(before, after)
    assert ch.renamed == [("zip", "zip_code")]
    assert ch.removed == ["junk"] and ch.added == ["flag"]
    assert "Renamed column 'zip' to 'zip_code'." in ch.summary()


# ------------------------------------------------------------------ size and speed


@needs_olist
def test_all_olist_files_load_and_profile(ws, capsys):
    timings = []
    for f in sorted(OLIST.glob("*.csv")):
        t0 = time.perf_counter()
        [t] = ws.add_file(str(f))
        t1 = time.perf_counter()
        ws.profile(t.id)
        timings.append((f.name, t.rows, t1 - t0, time.perf_counter() - t1))
    with capsys.disabled():
        print()
        for name, rows, load, prof in timings:
            print(f"    {name:<42} {rows:>9,} rows  load {load:5.2f}s  profile {prof:5.2f}s")
    assert len(timings) == 9
    assert sum(t[2] + t[3] for t in timings) < 180
