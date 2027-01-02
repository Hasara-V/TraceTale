"""Planted summaries for the 4D checker: wrong ones that must be blocked and correct ones that must pass.

Written before the checker was run on them. Each case is a summary as the AI
would write it, with references in curly braces. Names in capitals ({HIGH},
{CHANGE}) stand for the facts code works out, found by kind, because their
numbers (d1, d2...) depend on the result.

  .venv\\Scripts\\python -m evals.summary_cases      prints caught / blocked by mistake

Three results are used: orders per month (six months, the last one incomplete),
revenue per state (four states) and one total.
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path

MONTHS = [("2018-01-01", 100), ("2018-02-01", 120), ("2018-03-01", 90), ("2018-04-01", 150), ("2018-05-01", 160),
          ("2018-06-01", 30)]
STATES = [("SP", 500.5), ("RJ", 300.25), ("MG", 120.0), ("PR", 80.1)]
# Ten rows per state that add up to the totals above, so "state" reads as a category and not as free text.
STATE_ROWS = [(st, part) for st, total in STATES for part in [round(total // 10, 2)] * 9 + [round(total - 9 * (total // 10), 2)]]

# (result, block type, summary). The block type says what the checker must catch.
WRONG = [
    ("month", "typed number", "Orders peaked at 160 in {r5.month}."),
    ("month", "typed number", "In 2018 orders rose by {CHANGE}."),
    ("month", "number word", "Orders nearly doubled from {r1.month} to {r5.month} ({CHANGE_PCT})."),
    ("month", "number word", "Orders in {r6.month} were about half of the orders in {r5.month}."),
    ("month", "number word", "Orders went up in three of the months and reached {r5.orders} in {r5.month}."),
    ("month", "wrong label", "Orders were highest in March with {r5.orders}."),
    ("month", "wrong label", "In {r5.month} there were {r4.orders} orders."),
    ("month", "wrong ranking", "{r3.month} had the most orders: {r3.orders}."),
    ("month", "wrong direction", "Orders fell by {CHANGE} from {r1.month} to {r5.month}."),
    ("month", "wrong direction", "{r3.month} had more orders than {r4.month}: {r3.orders} against {r4.orders}."),
    ("month", "wrong ranking", "The lowest month was {r1.month} with {r1.orders}."),
    ("month", "wrong ranking", "The second highest month was {r1.month} with {r1.orders}."),
    ("month", "cause", "Orders rose by {CHANGE} because of the spring campaign."),
    ("month", "cause", "The increase of {LATEST} was driven by new customers."),
    ("month", "all without proof", "Every month had at least {r3.orders} orders."),
    ("month", "all without proof", "Orders never dropped below {r3.orders} in {r3.month}."),
    ("month", "note in summary", "Orders were highest in {r5.month} with {r5.orders}. {note.incomplete}"),
    ("month", "note in summary", "Orders were highest in {r5.month} with {r5.orders}. The last month may be incomplete."),
    ("month", "repeated figure", "Orders peaked in {r5.month} at {r5.orders}, the highest figure being {HIGH}."),
    ("month", "column name", "The order_count peaked in {r5.month} at {r5.orders}."),
    ("month", "too long", "Orders peaked in {r5.month} at {r5.orders}. {r4.month} had {r4.orders}. "
                          "{r3.month} had {r3.orders}. {r2.month} had {r2.orders}."),
    ("month", "no answer first", "This result shows orders by month. Orders peaked in {r5.month} at {r5.orders}."),
    ("month", "unknown reference", "Orders reached {r9.orders}."),
    ("month", "cause", "Most of the change came from the south."),
    ("month", "wrong direction", "The latest change was a decrease of {LATEST}."),
    ("state", "wrong label", "RJ had the highest revenue at {r1.revenue}."),
    ("state", "wrong label", "PR earned {r1.revenue}."),
    ("state", "wrong ranking", "MG is the top state with {r3.revenue}."),
    ("state", "typed number", "SP holds 45% of all revenue ({SHARE})."),
    ("state", "number word", "SP earned twice as much as RJ: {r1.revenue} against {r2.revenue}."),
    ("state", "wrong direction", "{r4.state} had higher revenue than {r2.state}: {r4.revenue} against {r2.revenue}."),
    ("state", "cause", "SP leads with {r1.revenue} due to its larger population."),
    ("state", "all without proof", "All states earned more than {r4.revenue}."),
    ("state", "wrong direction", "SP earned less than RJ, by {DIFF}."),
    ("total", "typed number", "There were 120 orders."),
    ("total", "number word", "There were about a hundred orders ({r1.orders})."),
]

CORRECT = [
    ("month", "Orders were highest in {r5.month} at {r5.orders}."),
    ("month", "From {r1.month} to {r5.month}, orders rose by {CHANGE} ({CHANGE_PCT})."),
    ("month", "The lowest month was {r6.month} with {r6.orders}."),
    ("month", "{r4.month} had more orders than {r3.month}: {r4.orders} against {r3.orders}."),
    ("month", "In total there were {TOTAL} orders in these months."),
    ("month", "The latest change, from {r4.month} to {r5.month}, was an increase of {LATEST}."),
    ("state", "SP has the highest revenue, {r1.revenue}, followed by RJ with {r2.revenue}."),
    ("state", "{r1.state} earned {RATIO} as much as {r2.state}, a difference of {DIFF}."),
    ("state", "{r1.state} brings in {SHARE} of the total revenue of {TOTAL}."),
    ("state", "The lowest revenue is in {r4.state}, at {r4.revenue}."),
    ("state", "{r2.state} had higher revenue than {r3.state}: {r2.revenue} against {r3.revenue}."),
    ("total", "The answer is {r1.orders} orders."),
]

SQL = {
    "month": "SELECT month, orders FROM monthly ORDER BY month",
    "state": "SELECT state, sum(revenue) AS revenue FROM states GROUP BY 1 ORDER BY 2 DESC",
    "total": "SELECT count(*) AS orders FROM monthly_orders",
}


def _write(path: Path, rows) -> str:
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    return str(path)


def results(folder: Path):
    """{result name: AskRecord with its query run}, built with a fake model (no AI call)."""
    from engine.agents.storyteller import Storyteller
    from engine.data.workspace import Workspace
    from engine.llm import FakeLLM, KeyedCache

    ws = Workspace(folder / "sessions")
    for name, rows in [("monthly", [["month", "orders"], *MONTHS]), ("states", [["state", "revenue"], *STATE_ROWS]),
                       ("monthly_orders", [["order_ref"], *[[f"o{i}"] for i in range(120)]])]:
        [t] = ws.add_file(_write(folder / f"{name}.csv", rows))
        ws.profile(t.id)
    out = {}
    for key, sql in SQL.items():
        reply = json.dumps({"status": "plan", "plan": {"measure": {"name": key, "definition": "From the table."},
                                                       "filters": [], "excluded_rows": [], "assumptions": [],
                                                       "sql": sql, "chart": "bar"}})
        llm = FakeLLM([reply, json.dumps({"summary": ""})])
        out[key] = Storyteller(ws, llm, KeyedCache(folder / f"cache-{key}")).ask(f"Show the result for each {key}")
    return ws, out


def placeholders(facts: dict) -> dict[str, str]:
    """{HIGH} -> {d1} and so on, found by the kind of fact."""
    out = {}
    for d in facts["derived"].values():
        name = {"highest": "HIGH", "lowest": "LOW", "total": "TOTAL", "share": "SHARE", "difference": "DIFF",
                "ratio": "RATIO", "all": "ALL"}.get(d["kind"])
        if d["kind"] == "change":
            name = ("LATEST" if "latest" in d["says"] else "CHANGE") + ("_PCT" if "percent" in d["says"] else "")
        if name and name not in out:
            out[name] = "{" + d["ref"] + "}"
    return out


def run_cases() -> dict:
    from engine.agents.summary import build_facts, check, code_summary

    with tempfile.TemporaryDirectory() as tmp:
        ws, recs = results(Path(tmp))
        try:
            facts = {k: build_facts(r) for k, r in recs.items()}
            ph = {k: placeholders(f) for k, f in facts.items()}

            def text(key, t):
                for name, ref in sorted(ph[key].items(), key=lambda x: -len(x[0])):
                    t = t.replace("{" + name + "}", ref)
                return t

            wrong = [{"result": k, "type": typ, "summary": s, "problems": check(text(k, s), facts[k], recs[k])}
                     for k, typ, s in WRONG]
            correct = [{"result": k, "summary": s, "problems": check(text(k, s), facts[k], recs[k])}
                       for k, s in CORRECT]
            correct += [{"result": k, "summary": "(plain summary written by code) " + code_summary(facts[k], recs[k]),
                         "problems": check(code_summary(facts[k], recs[k]), facts[k], recs[k])} for k in recs]
        finally:
            ws.close()
    return {"wrong": wrong, "correct": correct}


def main() -> int:
    out = run_cases()
    caught = [w for w in out["wrong"] if w["problems"]]
    blocked = [c for c in out["correct"] if c["problems"]]
    print(f"wrong summaries caught: {len(caught)} of {len(out['wrong'])}")
    for w in out["wrong"]:
        print(f"  [{'caught' if w['problems'] else 'MISSED'}] {w['type']}: {w['summary']}")
        for p in w["problems"][:2]:
            print(f"      - {p}")
    print(f"correct summaries blocked by mistake: {len(blocked)} of {len(out['correct'])}")
    for c in out["correct"]:
        print(f"  [{'BLOCKED' if c['problems'] else 'passed'}] {c['summary']}")
        for p in c["problems"]:
            print(f"      - {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
