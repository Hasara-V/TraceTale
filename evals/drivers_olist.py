"""4E on Olist: the late delivery rate of March 2018 against January and February 2018, split by customer state.

  .venv\\Scripts\\python -m evals.drivers_olist

Code only, no AI call. For each pair of months and for both ways of comparing
dates (whole days, exact times), it runs the driver analysis as the app does,
then checks it with SEPARATE SQL written here by hand (a direct join of orders
and customers, no shared code), and with the parts worked out again here from
that SQL's per-state counts. Saves evals/results/drivers_olist.json.

Definition (the same in both): an order is late when order_delivered_customer_date
is after order_estimated_delivery_date. The rate is late orders / orders that
have both dates. Orders missing either date are left out. The month is set by
order_purchase_timestamp. Order status is not used.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from engine.agents.storyteller import schema_card
from engine.data.drivers import options, run
from evals.ask_score import load_workspace

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "evals" / "results" / "drivers_olist.json"

CHECK_SQL = """
SELECT strftime(o.order_purchase_timestamp, '%Y-%m') AS month, c.customer_state AS state, count(*) AS orders,
       count(*) FILTER (WHERE o.order_delivered_customer_date IS NOT NULL
                          AND o.order_estimated_delivery_date IS NOT NULL) AS measured,
       count(*) FILTER (WHERE {late}) AS late
FROM olist_orders_dataset o JOIN olist_customers_dataset c ON o.customer_id = c.customer_id
WHERE strftime(o.order_purchase_timestamp, '%Y-%m') IN ('{a}', '{b}')
GROUP BY 1, 2 ORDER BY 1, 2
"""
LATE = {"days": "CAST(o.order_delivered_customer_date AS DATE) > CAST(o.order_estimated_delivery_date AS DATE)",
        "times": "o.order_delivered_customer_date > o.order_estimated_delivery_date"}


def recompute(rows, a, b):
    """Rates and parts from the check SQL's counts, worked out again here."""
    per = {a: {}, b: {}}
    for month, state, orders, measured, late in rows:
        per[month][state] = (orders, measured, late)
    tot = {m: (sum(v[1] for v in per[m].values()), sum(v[2] for v in per[m].values())) for m in per}
    ra, rb = tot[a][1] / tot[a][0], tot[b][1] / tot[b][0]
    mean = (ra + rb) / 2
    parts = {}
    for s in set(per[a]) | set(per[b]):
        x, y = per[a].get(s), per[b].get(s)
        wa = x[1] / tot[a][0] if x else 0.0
        wb = y[1] / tot[b][0] if y else 0.0
        sa = x[2] / x[1] if x and x[1] else None
        sb = y[2] / y[1] if y and y[1] else None
        if sa is not None and sb is not None:
            parts[s] = ((sb - sa) * (wa + wb) / 2, (wb - wa) * ((sa + sb) / 2 - mean))
        else:
            r = sb if sa is None else sa
            parts[s] = (0.0, (wb - wa) * (r - mean) if r is not None else 0.0)
    return {"rate_a": ra, "rate_b": rb, "measured_a": tot[a][0], "measured_b": tot[b][0],
            "orders_a": sum(v[0] for v in per[a].values()), "orders_b": sum(v[0] for v in per[b].values()),
            "parts": parts}


def main() -> int:
    out = []
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        ws = load_workspace(Path(tmp) / "sessions")
        try:
            opts = {t["name"]: t for t in options(schema_card(ws))["tables"]}["olist_orders_dataset"]
            split = next(s for s in opts["splits"] if s["column"] == "customer_state")
            cur = ws.cursor()
            missing_both = cur.execute(
                "SELECT count(*) FILTER (WHERE order_status <> 'delivered' AND order_delivered_customer_date IS NOT NULL) "
                "FROM data.olist_orders_dataset").fetchone()[0]
            for a in ("2018-01", "2018-02"):
                b = "2018-03"
                for compare in ("days", "times"):
                    res = run(ws, {"table": "olist_orders_dataset",
                                   "measure": {"kind": "rate_after", "late": "order_delivered_customer_date",
                                               "due": "order_estimated_delivery_date", "compare": compare},
                                   "date": {"table": "olist_orders_dataset", "column": "order_purchase_timestamp",
                                            "path": []},
                                   "split": split, "period_a": a, "period_b": b})
                    rows = ws.query(CHECK_SQL.format(late=LATE[compare], a=a, b=b)).rows
                    chk = recompute(rows, a, b)
                    mine = {r["segment"]: (r["rate_part"]["value"], r["mix_part"]["value"]) for r in res["segments"]}
                    worst = max(abs(mine[s][i] - chk["parts"][s][i]) for s in chk["parts"] for i in (0, 1))
                    same = (abs(res["total"]["a"]["value"] - chk["rate_a"]) < 1e-12
                            and abs(res["total"]["b"]["value"] - chk["rate_b"]) < 1e-12
                            and set(mine) == set(chk["parts"]) and worst < 1e-12)
                    ok &= same
                    top = res["segments"][:5]
                    entry = {"a": a, "b": b, "compare": compare, "definition": res["definition"],
                             "rate_a": res["total"]["a"]["text"], "rate_b": res["total"]["b"]["text"],
                             "change": res["total"]["change"]["text"],
                             "rate_part": res["check"]["rate_part"]["text"],
                             "mix_part": res["check"]["mix_part"]["text"],
                             "sum_of_parts": res["check"]["sum_of_parts"]["text"],
                             "story": "".join(x["text"] for x in res["story"]),
                             "top": [{"state": r["segment"], "part": r["part"]["text"], "rate_part": r["rate_part"]["text"],
                                      "mix_part": r["mix_part"]["text"], "rate_a": r["rate_a"]["text"],
                                      "rate_b": r["rate_b"]["text"], "rows_a": r["rows_a"]["value"],
                                      "rows_b": r["rows_b"]["value"], "flags": r["flags"]} for r in top],
                             "few_rows": [r["segment"] for r in res["segments"] if "few rows" in r["flags"]],
                             "notes": res["notes"], "warnings": res["warnings"],
                             "separate_sql": {"rate_a": chk["rate_a"], "rate_b": chk["rate_b"],
                                              "measured_a": chk["measured_a"], "measured_b": chk["measured_b"],
                                              "orders_a": chk["orders_a"], "orders_b": chk["orders_b"],
                                              "largest_part_difference": worst, "matches": same}}
                    out.append(entry)
                    print(f"\n{a} -> {b} ({compare}): {entry['rate_a']} -> {entry['rate_b']}, change {entry['change']} "
                          f"(own rates {entry['rate_part']}, mix {entry['mix_part']}); parts add up to "
                          f"{entry['sum_of_parts']}")
                    print(f"  separate SQL: {chk['rate_a']:.6f} -> {chk['rate_b']:.6f} "
                          f"({chk['measured_a']:,} and {chk['measured_b']:,} measured of {chk['orders_a']:,} and "
                          f"{chk['orders_b']:,} orders); largest part difference {worst:.1e}; matches: {same}")
                    print(f"  {entry['story']}")
                    for t in entry["top"]:
                        print(f"   {t['state']}: {t['part']} (own rate {t['rate_part']}, mix {t['mix_part']}; "
                              f"{t['rate_a']} -> {t['rate_b']}; {t['rows_a']:,} -> {t['rows_b']:,} orders) {t['flags']}")
                    print(f"  few rows: {entry['few_rows']}; warnings: {entry['warnings']}")
        finally:
            ws.close()
    OUT.write_text(json.dumps({"orders_with_a_delivered_date_but_status_not_delivered": missing_both,
                               "all_match_separate_sql": ok, "results": out}, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"\norders with a delivered date but a status other than delivered: {missing_both:,}")
    print(f"all match the separate SQL: {ok}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
