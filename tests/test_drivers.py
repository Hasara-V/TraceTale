"""4E: driver analysis on made-up data with answers worked out by hand. Code only: no AI call at all.

Each dataset is orders (purchase date, delivered date, estimated date) and customers (state). An order is
late when it was delivered on a later day than the estimated day. The expected parts are written out below,
with the arithmetic, before the analysis was run on them.
"""

import csv
from pathlib import Path

import pytest

from engine.agents.summary import CAUSE
from engine.data.drivers import DriverError, decompose, options, run
from engine.data.workspace import Workspace

JAN, MAR = "2018-01", "2018-03"


def write_csv(path: Path, rows) -> Path:
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    return path


def shop(tmp_path: Path, spec: dict, extra_tables=()) -> Workspace:
    """spec: {month: {state: (delivered orders, late among them, not delivered)}}. State "" is empty."""
    orders = [["order_id", "customer_id", "order_purchase_timestamp", "order_delivered_customer_date",
               "order_estimated_delivery_date"]]
    customers = [["customer_id", "customer_state"]]
    n = 0
    for month, states in spec.items():
        for state, (delivered, late, undelivered) in states.items():
            for i in range(delivered + undelivered):
                n += 1
                day = 1 + i % 31
                when = f"{month}-{day:02d}"
                got = "" if i >= delivered else f"{month}-{25 if i < late else 15:02d}"
                orders.append([f"o{n:05d}", f"c{n:05d}", when, got, f"{month}-20"])
                customers.append([f"c{n:05d}", state])
    ws = Workspace(tmp_path / "sessions")
    for name, rows in [("orders", orders), ("customers", customers), *extra_tables]:
        [t] = ws.add_file(str(write_csv(tmp_path / f"{name}.csv", rows)))
        ws.profile(t.id)
    return ws


def late_by_state(ws, a=JAN, b=MAR, compare="days"):
    split = next(s for s in options(_card(ws))["tables"][0]["splits"] if s["column"] == "customer_state")
    return run(ws, {"table": "orders",
                    "measure": {"kind": "rate_after", "late": "order_delivered_customer_date",
                                "due": "order_estimated_delivery_date", "compare": compare},
                    "date": {"table": "orders", "column": "order_purchase_timestamp", "path": []},
                    "split": split, "period_a": a, "period_b": b})


def _card(ws):
    from engine.agents.storyteller import schema_card
    return schema_card(ws)


def parts(result) -> dict:
    return {r["segment"]: (round(r["rate_part"]["value"], 12), round(r["mix_part"]["value"], 12))
            for r in result["segments"]}


def story(result) -> str:
    return "".join(s["text"] for s in result["story"])


def assert_adds_up(result):
    c = result["check"]
    assert c["ok"] and abs(c["sum_of_parts"]["value"] - c["total_change"]["value"]) < 1e-12
    assert abs(sum(r["part"]["value"] for r in result["segments"]) - result["total"]["change"]["value"]) < 1e-12
    assert not CAUSE.search(story(result)) and "caused" not in story(result)


# ---------------------------------------------------------------- the 8 known-answer datasets


def test_1_only_rates_change(tmp_path):
    # Jan: A 10/100, B 20/100 -> 30/200 = 15%. Mar: A 30/100, B 20/100 -> 50/200 = 25%. Change +10 points.
    # Shares stay 50% / 50%, so both mix parts are 0. A's own rate part = (30% - 10%) x 50% = +10 points.
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0), "B": (100, 20, 0)}, MAR: {"A": (100, 30, 0), "B": (100, 20, 0)}})
    r = late_by_state(ws)
    assert round(r["total"]["change"]["value"], 12) == 0.1
    assert parts(r) == {"A": (0.1, 0.0), "B": (0.0, 0.0)}
    assert_adds_up(r)
    assert "Most of the change came from A (+10.00 points)" in story(r)
    assert "+10.00 points came from the segments' own rates changing and +0.00 points from the mix" in story(r)
    ws.close()


def test_2_only_mix_changes(tmp_path):
    # Rates stay A 10%, B 30%. Jan: A 150, B 50 -> 30/200 = 15%. Mar: A 50, B 150 -> 50/200 = 25%.
    # Average overall rate (15% + 25%) / 2 = 20%. Mix A = (25% - 75%) x (10% - 20%) = +5 points;
    # mix B = (75% - 25%) x (30% - 20%) = +5 points. Own rate parts 0.
    ws = shop(tmp_path, {JAN: {"A": (150, 15, 0), "B": (50, 15, 0)}, MAR: {"A": (50, 5, 0), "B": (150, 45, 0)}})
    r = late_by_state(ws)
    assert parts(r) == {"A": (0.0, 0.05), "B": (0.0, 0.05)}
    assert_adds_up(r)
    assert "+0.00 points came from the segments' own rates changing and +10.00 points from the mix" in story(r)
    ws.close()


def test_3_rates_and_mix_both_change(tmp_path):
    # Jan: A 10/100 (10%), B 30/100 (30%) -> 20%. Mar: A 10/50 (20%), B 60/150 (40%) -> 70/200 = 35%.
    # Average overall 27.5%. A: rate (20-10) x (50+25)/2 % = 3.75 pts; mix (25-50)% x (15-27.5)% = +3.125 pts.
    # B: rate (40-30) x (50+75)/2 % = 6.25 pts; mix (75-50)% x (35-27.5)% = +1.875 pts. Sum 15 pts.
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0), "B": (100, 30, 0)}, MAR: {"A": (50, 10, 0), "B": (150, 60, 0)}})
    r = late_by_state(ws)
    assert parts(r) == {"A": (0.0375, 0.03125), "B": (0.0625, 0.01875)}
    assert round(r["total"]["change"]["value"], 12) == 0.15
    assert_adds_up(r)
    # B (+8.13) alone is more than half of +15: most of the change came from B.
    assert "Most of the change came from B (+8.13 points)." in story(r)
    ws.close()


def test_4_a_new_segment(tmp_path):
    # Jan: A 10/100 = 10%. Mar: A 10/100, C 30/100 -> 40/200 = 20%. Average overall 15%.
    # A: rate 0; mix (50% - 100%) x (10% - 15%) = +2.5 pts. C, only in March: all mix, 50% x (30% - 15%) = +7.5 pts.
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0)}, MAR: {"A": (100, 10, 0), "C": (100, 30, 0)}})
    r = late_by_state(ws)
    assert parts(r) == {"A": (0.0, 0.025), "C": (0.0, 0.075)}
    c = next(x for x in r["segments"] if x["segment"] == "C")
    assert c["flags"] == ["only in Mar 2018"] and c["rate_a"]["text"] == "–"
    assert_adds_up(r)
    ws.close()


def test_5_a_missing_segment(tmp_path):
    # Jan: A 10/100, C 30/100 -> 20%. Mar: A 10/100 -> 10%. Average overall 15%.
    # A: mix (100% - 50%) x (10% - 15%) = -2.5 pts. C, only in January: mix (0 - 50%) x (30% - 15%) = -7.5 pts.
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0), "C": (100, 30, 0)}, MAR: {"A": (100, 10, 0)}})
    r = late_by_state(ws)
    assert parts(r) == {"A": (0.0, -0.025), "C": (0.0, -0.075)}
    assert next(x for x in r["segments"] if x["segment"] == "C")["flags"] == ["only in Jan 2018"]
    assert "Most of the change came from C (-7.50 points)." in story(r)
    assert_adds_up(r)
    ws.close()


def test_6_empty_values(tmp_path):
    # An empty state is its own segment, "(empty)". 20 January orders of A were never delivered: they are left
    # out of the rate and said so. Jan: A 10/100, (empty) 10/50 -> 20/150. Mar: A 20/100, (empty) 10/50 -> 30/150.
    # Change 10/150. Shares stay 2/3 and 1/3: no mix. A: (20% - 10%) x 2/3 = 6.667 pts; (empty): 0.
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 20), "": (50, 10, 0)}, MAR: {"A": (100, 20, 0), "": (50, 10, 0)}})
    r = late_by_state(ws)
    assert parts(r) == {"A": (round(0.1 * 2 / 3, 12), 0.0), "(empty)": (0.0, 0.0)}
    a = next(x for x in r["segments"] if x["segment"] == "A")
    assert (a["rows_a"]["value"], a["rate_a"]["text"]) == (120, "10.00%")
    assert "100 orders have an empty customer state: they are shown as “(empty)”." in r["notes"]
    assert "Rows the measure cannot use are left out of the rate: 20 orders in Jan 2018 and 0 orders in Mar 2018." \
        in r["notes"]
    assert_adds_up(r)
    ws.close()


def test_7_opposite_changes_cancel_out(tmp_path):
    # Jan: A 10/100, B 30/100 -> 20%. Mar: A 30/100, B 10/100 -> 20%. No total change, but A +10 pts, B -10 pts.
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0), "B": (100, 30, 0)}, MAR: {"A": (100, 30, 0), "B": (100, 10, 0)}})
    r = late_by_state(ws)
    assert parts(r) == {"A": (0.1, 0.0), "B": (-0.1, 0.0)}
    assert r["total"]["change"]["value"] == 0
    assert ("The total did not change: segments moved in opposite directions and cancel out. The largest rise was "
            "A (+10.00 points) and the largest fall was B (-10.00 points).") in story(r)
    assert "Most of the change" not in story(r)
    assert_adds_up(r)
    ws.close()


def test_8_no_change(tmp_path):
    same = {"A": (100, 10, 0), "B": (100, 30, 0)}
    ws = shop(tmp_path, {JAN: same, MAR: same})
    r = late_by_state(ws)
    assert parts(r) == {"A": (0.0, 0.0), "B": (0.0, 0.0)}
    assert story(r).endswith("There was no change, and no segment changed.")
    assert_adds_up(r)
    ws.close()


# ---------------------------------------------------------------- more checks


def test_a_count_is_split_as_a_plain_difference(tmp_path):
    # Orders: Jan A 100, B 50 (150); Mar A 130, B 40 (170). Change +20: A +30, B -10.
    ws = shop(tmp_path, {JAN: {"A": (100, 0, 0), "B": (50, 0, 0)}, MAR: {"A": (130, 0, 0), "B": (40, 0, 0)}})
    split = next(s for s in options(_card(ws))["tables"][0]["splits"] if s["column"] == "customer_state")
    r = run(ws, {"table": "orders", "measure": {"kind": "count"}, "split": split, "period_a": JAN, "period_b": MAR,
                 "date": {"table": "orders", "column": "order_purchase_timestamp", "path": []}})
    assert r["kind"] == "additive"
    assert {x["segment"]: x["part"]["value"] for x in r["segments"]} == {"A": 30, "B": -10}
    assert story(r).startswith("From Jan 2018 to Mar 2018, the measure went from 150 to 170: a change of +20. "
                               "Most of the change came from A (+30).")
    assert_adds_up(r)
    ws.close()


def test_small_segments_are_marked_few_rows_and_still_shown(tmp_path):
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0), "B": (5, 1, 0)}, MAR: {"A": (100, 20, 0), "B": (6, 3, 0)}})
    r = late_by_state(ws)
    b = next(x for x in r["segments"] if x["segment"] == "B")
    assert b["flags"] == ["few rows"]
    assert any("marked “few rows”" in n for n in r["notes"])
    assert_adds_up(r)
    ws.close()


def test_an_order_with_several_categories_is_counted_once(tmp_path):
    # Order 1 has items in two categories: it goes to "(several)", never to both. Order 3 has no items.
    spec = {JAN: {"A": (3, 0, 0)}, MAR: {"A": (2, 0, 0)}}
    items = [["order_id", "product_id"], ["o00001", "p1"], ["o00001", "p2"], ["o00002", "p1"], ["o00004", "p2"],
             ["o00005", "p2"]]
    products = [["product_id", "product_category_name"], ["p1", "toys"], ["p2", "books"]]
    ws = shop(tmp_path, spec, [("items", items), ("products", products)])
    table = next(t for t in options(_card(ws))["tables"] if t["name"] == "orders")
    split = next(s for s in table["splits"] if s["column"] == "product_category_name")
    assert [e["to_table"] for e in split["path"]] == ["items", "products"]
    r = run(ws, {"table": "orders", "measure": {"kind": "count"}, "split": split, "period_a": JAN, "period_b": MAR,
                 "date": {"table": "orders", "column": "order_purchase_timestamp", "path": []}})
    counts = {x["segment"]: (x["rows_a"]["value"], x["rows_b"]["value"]) for x in r["segments"]}
    assert counts == {"(several)": (1, 0), "toys": (1, 0), "(no match)": (1, 0), "books": (0, 2)}
    assert sum(a + b for a, b in counts.values()) == 5  # each of the 5 orders once
    assert ("1 of the 5 orders in the two months have more than one product category name. Each is counted once, "
            "in “(several)”, so no order is counted twice.") in r["notes"]
    ws.close()


def test_an_incomplete_month_is_warned_about(tmp_path):
    ws = shop(tmp_path, {JAN: {"A": (100, 10, 0)}, MAR: {"A": (10, 1, 0)}})  # March orders stop on 10 March
    r = late_by_state(ws)
    assert r["warnings"] == ["Mar 2018 may be incomplete: the data ends on 10 Mar 2018, inside this month."]
    ws.close()


def test_whole_days_or_exact_times_are_a_stated_choice(tmp_path):
    ws = shop(tmp_path, {JAN: {"A": (10, 1, 0)}, MAR: {"A": (10, 2, 0)}})
    r = late_by_state(ws)
    assert "whole days are compared, so a date on the same day counts as not after" in r["definition"]
    assert "The month is set by order purchase timestamp." in r["definition"]
    assert "exact times are compared" in late_by_state(ws, compare="times")["definition"]
    ws.close()


def test_parts_that_do_not_add_up_give_an_error_and_no_result():
    segs = {"A": {"a": (100, 10, 100), "b": (100, 30, 100)}}
    with pytest.raises(DriverError, match="counted twice or lost"):
        decompose(False, segs, {"a": (120, 10, 100), "b": (100, 30, 100)})  # 20 rows would be lost
    with pytest.raises(DriverError, match="do not add up"):
        decompose(True, segs, {"a": (100, 11, 100), "b": (100, 30, 100)})
    assert decompose(False, segs, {"a": (100, 10, 100), "b": (100, 30, 100)})["change"] == pytest.approx(0.2)


def test_only_listed_tables_columns_and_values_are_accepted(tmp_path):
    ws = shop(tmp_path, {JAN: {"A": (10, 1, 0)}, MAR: {"A": (10, 2, 0)}})
    split = next(s for s in options(_card(ws))["tables"][0]["splits"] if s["column"] == "customer_state")
    good = {"table": "orders", "measure": {"kind": "count"}, "split": split, "period_a": JAN, "period_b": MAR,
            "date": {"table": "orders", "column": "order_purchase_timestamp", "path": []}}
    for bad in [{"table": "orders; DROP TABLE x"}, {"measure": {"kind": "sum", "column": "order_id"}},
                {"measure": {"kind": "rate_equals", "column": "customer_state", "value": "' OR 1=1 --"}},
                {"split": {**split, "column": "x) FROM y --"}}, {"period_a": "2018-13"}, {"period_b": JAN}]:
        with pytest.raises(DriverError):
            run(ws, {**good, **bad})
    assert run(ws, good)["check"]["ok"]
    ws.close()
