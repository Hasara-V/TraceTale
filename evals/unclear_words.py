"""Fix 1 check: does code ask about unclear business words, and only when it should? No AI call.

  .venv\\Scripts\\python -m evals.unclear_words          prints how many were handled correctly
  .venv\\Scripts\\python -m evals.unclear_words --olist  also prints the options offered on the Olist data

The questions and what should happen were written before the check was run on them.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from engine.agents.meanings import options_for, unclear_words

# (question, the family code must ask about first)
UNCLEAR = [
    ("What were total sales in 2017?", "money"),
    ("Show revenue by month.", "money"),
    ("Which is the best product category?", "rank"),
    ("Who are our top sellers?", "rank"),
    ("How did each state perform last year?", "rank"),
    ("How many active customers do we have?", "active"),
    ("What are the most popular categories?", "rank"),
    ("Which month had the highest sales?", "money"),
    ("Show sales per seller state.", "money"),
    ("Which sellers performed worst?", "rank"),
    ("What was revenue per order in 2018?", "money"),
    ("Which region has the best customers?", "rank"),
]

CLEAR = [
    "Top 5 categories by items sold",
    "How many orders were placed in 2017?",
    "What is the average review score?",
    "Total item prices without freight in 2018",
    "What were total sales in 2017, counted as item prices without freight?",
    "Which seller state has the most sellers?",
    "Revenue including freight per month",
    "Which category is best by average review score?",
    "How many customers placed at least one order in 2018?",
    "How many active customers placed at least one order in the last 90 days?",
    "Which 3 states have the most orders?",
    "Top 10 products by number of items sold",
    "What share of payments use a credit card?",
    "Which state sold the most items?",
]


def run() -> dict:
    unclear = []
    for q, family in UNCLEAR:
        found = unclear_words(q)
        unclear.append({"question": q, "expected": family, "found": found,
                        "ok": bool(found) and found[0][0] == family})
    clear = [{"question": q, "found": unclear_words(q), "ok": not unclear_words(q)} for q in CLEAR]
    return {"unclear": unclear, "clear": clear}


def main() -> int:
    out = run()
    u_ok = sum(r["ok"] for r in out["unclear"])
    c_ok = sum(r["ok"] for r in out["clear"])
    print(f"unclear questions asked about first: {u_ok} of {len(out['unclear'])}")
    for r in out["unclear"]:
        print(f"  [{'ok' if r['ok'] else 'WRONG'}] {r['question']}  -> {r['found'] or 'not asked'}")
    print(f"clear questions not asked about: {c_ok} of {len(out['clear'])}")
    for r in out["clear"]:
        print(f"  [{'ok' if r['ok'] else 'WRONG'}] {r['question']}  -> {r['found'] or 'not asked'}")
    if "--olist" in sys.argv:
        from engine.agents.storyteller import schema_card
        from evals.ask_score import load_workspace

        with tempfile.TemporaryDirectory() as tmp:
            ws = load_workspace(Path(tmp) / "s")
            try:
                card = schema_card(ws)
                for family in ("money", "rank", "active"):
                    print(f"options for {family} on Olist:")
                    for o in options_for(family, card):
                        print(f"  - {o}")
            finally:
                ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
