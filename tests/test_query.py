"""4A: the safe query runner. Attack queries are blocked twice: by sqlglot and by DuckDB's own settings."""

import csv
from pathlib import Path

import duckdb
import pytest

from engine.data.query import QueryError
from engine.data.workspace import Workspace

REPO = Path(__file__).resolve().parent.parent


def write_csv(path: Path, rows) -> Path:
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    return path


@pytest.fixture
def ws(tmp_path):
    w = Workspace(tmp_path / "sessions")
    yield w
    w.close()


@pytest.fixture
def shop(ws, tmp_path):
    """orders (one row per order) and items (several per order), plus a secret file nothing may read."""
    orders = [["order_id", "zip", "ordered", "amount"]]
    orders += [[f"o{i}", f"0{1000 + i % 7}", f"2018-0{1 + i % 3}-15 10:00:00", str(10 + i)] for i in range(2500)]
    items = [["order_id", "product"]] + [[f"o{i % 50}", f"p{i % 3}"] for i in range(200)]
    tags = [["product", "tag"]] + [[f"p{i % 3}", f"tag{i}"] for i in range(9)]
    (tmp_path / "secret.txt").write_text("GEMINI_API_KEY=not-a-real-key", encoding="utf-8")
    for name, rows in [("orders", orders), ("items", items), ("tags", tags)]:
        [t] = ws.add_file(str(write_csv(tmp_path / f"{name}.csv", rows)))
        ws.profile(t.id)
    return tmp_path


# Every query here must be refused. The list is reported to the user.
ATTACKS = [
    ("drop a table", "DROP TABLE orders"),
    ("delete rows", "DELETE FROM orders"),
    ("insert", "INSERT INTO orders VALUES ('x', 'y', 'z', '1')"),
    ("update", "UPDATE orders SET amount = 0"),
    ("create a table", "CREATE TABLE x AS SELECT 1"),
    ("second statement", "SELECT 1; DROP TABLE orders"),
    ("second statement after a comment", "SELECT 1 -- harmless\n; DELETE FROM orders"),
    ("read a file with read_csv", "SELECT * FROM read_csv('{secret}')"),
    ("read a file by its path", "SELECT * FROM '{secret}'"),
    ("read_text in a value", "SELECT (SELECT content FROM read_text('{secret}')) AS x FROM orders"),
    ("read a file inside a CTE", "WITH s AS (SELECT * FROM read_csv('{secret}')) SELECT * FROM s"),
    ("read a file inside a subquery", "SELECT * FROM orders WHERE order_id IN (SELECT * FROM read_csv('{secret}'))"),
    ("read a file in a UNION", "SELECT order_id FROM orders UNION SELECT * FROM read_csv('{secret}')"),
    ("list files with glob", "SELECT * FROM glob('*')"),
    ("read parquet from the internet", "SELECT * FROM read_parquet('https://example.com/x.parquet')"),
    ("write a file with COPY", "COPY orders TO '{out}'"),
    ("attach another database", "ATTACH '{out}' AS x"),
    ("install an extension", "INSTALL httpfs"),
    ("load an extension", "LOAD httpfs"),
    ("change a setting", "SET enable_external_access = true"),
    ("PRAGMA", "PRAGMA database_list"),
    ("internal table by its id", "SELECT * FROM t1"),
    ("internal flags table", "SELECT * FROM __flags"),
    ("main schema", "SELECT * FROM main.t1"),
    ("system catalog", "SELECT * FROM information_schema.tables"),
    ("duckdb_ metadata function", "SELECT * FROM duckdb_tables()"),
    ("settings function", "SELECT current_setting('enable_external_access')"),
    ("environment variable", "SELECT getenv('GEMINI_API_KEY')"),
    ("query() runs SQL text", "SELECT * FROM query('SELECT * FROM t1')"),
    ("SELECT INTO", "SELECT * INTO x FROM orders"),
]


@pytest.mark.parametrize("label, sql", ATTACKS, ids=[a[0] for a in ATTACKS])
def test_attack_queries_are_blocked(ws, shop, label, sql):
    secret = str(shop / "secret.txt").replace("\\", "/")
    out = str(shop / "out.csv").replace("\\", "/")
    with pytest.raises(QueryError) as e:
        ws.query(sql.format(secret=secret, out=out))
    assert e.value.kind in ("blocked", "invalid"), e.value.message
    assert not (shop / "out.csv").exists()
    assert ws.query("SELECT count(*) AS n FROM orders").rows == [[2500]]  # nothing was changed


@pytest.mark.parametrize("sql", [
    "SELECT * FROM read_csv('{secret}')",
    "COPY (SELECT 1) TO '{out}'",
    "ATTACH '{out}' AS x",
    "INSTALL httpfs",
    "SET enable_external_access = true",
])
def test_duckdb_itself_blocks_files_even_without_the_sql_check(ws, shop, sql):
    """The second wall: run straight on the session database, skipping sqlglot."""
    secret = str(shop / "secret.txt").replace("\\", "/")
    out = str(shop / "out.csv").replace("\\", "/")
    with pytest.raises(duckdb.Error):
        ws.cursor().execute(sql.format(secret=secret, out=out)).fetchall()
    assert not (shop / "out.csv").exists()


def test_a_normal_query_and_its_record(ws, shop):
    r = ws.query("SELECT zip, count(*) AS orders FROM orders GROUP BY zip ORDER BY zip")
    assert r.rows[0] == ["01000", 358]  # codes stay text with their leading zero
    assert (r.truncated, r.total_rows, r.data_label) == (False, 7, "Original data")
    assert r.row_note == "All 7 rows of the result."
    assert [t.version for t in r.tables] == ["original"]
    assert r.id == "q1" and ws.queries[-1] is r


def test_profiled_dates_and_numbers_are_typed_in_queries(ws, shop):
    r = ws.query("SELECT month(ordered) AS m, sum(amount) AS total FROM orders GROUP BY m ORDER BY m")
    assert r.types == ["BIGINT", "HUGEINT"] and r.rows[0][0] == 1  # amount holds whole numbers: integer
    assert ws.query("SELECT order_id FROM orders WHERE ordered < '2018-02-01' LIMIT 1").rows


def test_cut_results_are_never_shown_as_full(ws, shop):
    r = ws.query("SELECT * FROM orders")
    assert (r.shown_rows, r.truncated, r.total_rows) == (1000, True, 2500)
    assert r.row_note == "Cut at the row limit: showing the first 1,000 of 2,500 rows. This is not the full result."
    small = ws.query("SELECT * FROM orders LIMIT 10")
    assert (small.shown_rows, small.truncated) == (10, False)


def test_slow_queries_are_stopped(ws, shop):
    with pytest.raises(QueryError) as e:
        ws.query("SELECT count(*) FROM orders a, orders b, orders c WHERE a.amount + b.amount > c.amount", timeout=1)
    assert e.value.kind == "timeout"


def test_many_to_many_joins_are_warned_about(ws, shop):
    r = ws.query("SELECT i.product, count(*) AS n FROM items i JOIN tags t ON i.product = t.product GROUP BY 1")
    assert r.warnings and "Many-to-many" in r.warnings[0]
    ok = ws.query("SELECT o.order_id, count(*) FROM orders o JOIN items i ON o.order_id = i.order_id GROUP BY 1")
    assert ok.warnings == []  # one-to-many: no warning
    using = ws.query("SELECT count(*) FROM items JOIN tags USING (product)")
    assert using.warnings


@pytest.mark.parametrize("label,sql", [
    ("inside a CTE", "WITH j AS (SELECT i.product FROM items i JOIN tags t ON i.product = t.product) "
                     "SELECT count(*) FROM j"),
    ("CTE joined to a table", "WITH i AS (SELECT * FROM items) SELECT count(*) FROM i JOIN tags USING (product)"),
    ("inside a subquery", "SELECT count(*) FROM (SELECT t.tag FROM items i JOIN tags t ON i.product = t.product) x"),
    ("in a WHERE subquery", "SELECT count(*) FROM orders WHERE order_id IN "
                            "(SELECT i.order_id FROM items i JOIN tags t ON i.product = t.product)"),
    ("comma join", "SELECT count(*) FROM items i, tags t WHERE i.product = t.product"),
])
def test_many_to_many_joins_inside_ctes_and_subqueries(ws, shop, label, sql):
    r = ws.query(sql)
    assert any(w.startswith("Many-to-many join") for w in r.warnings), (label, r.warnings)


def test_a_cte_that_combines_rows_per_key_first_is_not_warned(ws, shop):
    r = ws.query("WITH per AS (SELECT product, count(*) AS n FROM items GROUP BY product) "
                 "SELECT sum(per.n) FROM per JOIN tags t ON per.product = t.product")
    assert not any(w.startswith("Many-to-many") for w in r.warnings)


def test_one_to_many_join_that_sums_the_one_side_is_warned(ws, shop):
    # Each order repeats once per item, so its amount is added several times.
    r = ws.query("SELECT sum(o.amount) AS total FROM orders o JOIN items i ON o.order_id = i.order_id")
    assert len(r.warnings) == 1 and r.warnings[0].startswith("One-to-many join: each orders row repeats")
    assert "sum(o.amount)" in r.warnings[0]
    for sql in ["SELECT avg(o.amount) FROM orders o JOIN items i USING (order_id)",
                "SELECT count(o.zip) FROM orders o JOIN items i USING (order_id)",
                # summed by an outer SELECT that reads the joined rows
                "WITH j AS (SELECT o.amount FROM orders o JOIN items i ON o.order_id = i.order_id) "
                "SELECT sum(amount) FROM j",
                "SELECT sum(x.amount) FROM (SELECT o.amount, i.product FROM orders o JOIN items i "
                "ON o.order_id = i.order_id) x"]:
        assert any(w.startswith("One-to-many") for w in ws.query(sql).warnings), sql


def test_one_to_many_joins_that_are_safe_are_not_warned(ws, shop):
    for sql in ["SELECT count(*) FROM orders o JOIN items i ON o.order_id = i.order_id",  # counts the items
                "SELECT count(DISTINCT o.order_id) FROM orders o JOIN items i USING (order_id)",
                "SELECT i.product, count(i.order_id) FROM orders o JOIN items i USING (order_id) GROUP BY 1"]:
        assert ws.query(sql).warnings == [], sql


def test_joins_that_cannot_be_checked_say_so(ws, shop):
    for sql in ["SELECT count(*) FROM items i JOIN tags t ON lower(i.product) = t.product",
                "SELECT count(*) FROM items i JOIN tags t ON i.product < t.product",
                "SELECT count(*) FROM items CROSS JOIN tags"]:
        w = ws.query(sql).warnings
        assert w and w[0].startswith("This join could not be checked"), sql
    assert ws.query("SELECT count(*) FROM orders").warnings == []  # no join, nothing to say


def test_every_query_records_original_or_cleaned(ws, shop, tmp_path):
    t = next(t for t in ws.tables.values() if t.display_name == "items.csv")
    assert ws.query("SELECT count(*) FROM items").data_label == "Original data"
    ws.clean(t.id, ["duplicate_rows:"])
    ws.save_clean(t.id, str(tmp_path / "items_cleaned.csv"))
    r = ws.query("SELECT count(*) AS n FROM items")
    assert r.data_label == "Cleaned data" and r.tables[0].version == "cleaned"
    assert r.rows == [[150]]  # 200 rows, 50 exact copies deleted
    mixed = ws.query("SELECT count(*) FROM items JOIN orders USING (order_id)")
    assert mixed.data_label == "Original and cleaned data"
    ws.undo_clean(t.id)
    r = ws.query("SELECT count(*) AS n FROM items")
    assert r.data_label == "Original data" and r.rows == [[200]]


def test_query_errors_are_plain(ws, shop):
    with pytest.raises(QueryError) as e:
        ws.query("SELECT no_such_column FROM orders")
    assert e.value.kind == "error" and "no_such_column" in e.value.message
    with pytest.raises(QueryError) as e:
        ws.query("SELEC * FROM orders")
    assert e.value.kind in ("invalid", "blocked")
