"""Replay saved 4D answers (D1, D6, D8, D9) through the current code, with a fake model. No real AI call.

  .venv\\Scripts\\python -m evals.replay_4d

The plan of each question is rebuilt from evals/results/ask_4d.json (the SQL,
filters and exclusions Gemini wrote in the 4D run) and returned by a fake
model, so the checks, approval, notes and summary of the current code run on
exactly the same SQL. The summary step gets, in order:
  1. the summary text Gemini wrote in the 4D run (real text, saved), and
  2. if that fails the new checks, a rewrite written by hand for this replay
     (FAKE: not written by Gemini).
If both fail, the plain summary written by code is shown, as in the app.
The 4C and 4D scores are not touched. Output: evals/results/replay_4d.json.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from engine.agents.storyteller import Storyteller
from engine.agents.summary import PROMPT as SUMMARY_PROMPT
from engine.llm import FakeLLM, KeyedCache
from evals.ask_score import load_workspace

REPO = Path(__file__).resolve().parent.parent
SAVED = REPO / "evals" / "results" / "ask_4d.json"
OUT = REPO / "evals" / "results" / "replay_4d.json"

# FAKE rewrites, written by hand for this replay (not by Gemini). Used only if the saved real text fails.
FAKE_REWRITES = {
    "D1": "There are {r1.seller_count} sellers based in {q1}.",
    "D6": "Orders in {q1} were highest in {r1.order_month}, at {r1.order_count}.",
    "D8": "Total revenue in {q1} was {r1.total_revenue}.",
    "D9": "{r1.seller_state} performs best, with {r1.items_sold} items sold.",
}
FAMILIES = {"D8": ("money", "revenue"), "D9": ("rank", "performs")}


class ReplayLLM(FakeLLM):
    def __init__(self, plan: str, summaries: list[str]) -> None:
        super().__init__([plan], model="fake-replay")
        self.summaries = list(summaries)

    def generate(self, prompt, **kw):
        if prompt.startswith(SUMMARY_PROMPT[:40]):
            self.prompts.append(prompt)
            return json.dumps({"summary": self.summaries.pop(0)})
        return super().generate(prompt, **kw)


def saved_plan(final: dict) -> str:
    excluded = [{"description": lo["description"], "table": lo["table"], "keep": lo["condition"]}
                for lo in final["left_out"] if lo["kind"] in ("condition", "declared") and lo["explained"]]
    return json.dumps({"status": "plan", "plan": {
        "measure": final["measure"], "filters": final["filters"], "excluded_rows": excluded,
        "assumptions": final["assumptions"], "sql": final["sql"], "chart": "bar"}})


def main() -> int:
    saved = {r["id"]: r for r in json.loads(SAVED.read_text(encoding="utf-8"))["results"]}
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        ws = load_workspace(Path(tmp) / "sessions")
        try:
            for qid in ("D1", "D6", "D8", "D9"):
                entry = saved[qid]
                final = entry["final"]
                real_text = final["summary"]["ai_text"][-1]
                llm = ReplayLLM(saved_plan(final), [real_text, FAKE_REWRITES[qid]])
                teller = Storyteller(ws, llm, KeyedCache(Path(tmp) / f"cache-{qid}"))
                clar = None
                if qid in FAMILIES:
                    fam, word = FAMILIES[qid]
                    clar = [{"family": fam, "word": word, "question": entry["first"]["clarify_question"],
                             "answer": entry["answered_with"]}]
                rec = teller.ask(entry["question"], clar)
                approved = False
                if rec.status == "plan" and rec.query is None and rec.needs_approval:
                    teller.run(rec)
                    approved = True
                s = rec.summary
                source = {"ai": "saved Gemini text from the 4D run (real, not new)",
                          "ai_rewrite": "FAKE rewrite written by hand for this replay (not Gemini)",
                          "code": "plain summary written by TraceTale's code"}[s["by"]]
                row = {"id": qid, "question": entry["question"], "sql": rec.sql,
                       "needs_approval": rec.needs_approval, "approved_by_script": approved,
                       "result": rec.query.rows[:12] if rec.query else None,
                       "saved_4d_text": final["summary"]["text"],
                       "checks_on_saved_real_text": s["problems"], "checks_on_fake_rewrite": s["rewrite_problems"],
                       "shown_summary": s["text"], "shown_summary_source": source,
                       "notes": [n["text"] for n in s["notes"]]}
                out.append(row)
                print(f"\n=== {qid}: {entry['question']}")
                print(f"  approval needed: {rec.needs_approval}")
                print(f"  4D summary (saved): {row['saved_4d_text']}")
                for p in s["problems"]:
                    print(f"  checker on the saved real text: {p}")
                for p in s["rewrite_problems"]:
                    print(f"  checker on the FAKE rewrite: {p}")
                print(f"  SUMMARY [{source}]: {s['text']}")
                for n in row["notes"]:
                    print(f"  NOTE: {n}")
        finally:
            ws.close()
    OUT.write_text(json.dumps({"model": "fake-replay (no real calls)", "results": out}, indent=2,
                              ensure_ascii=False, default=str) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
