"""Score 4D (question -> plan -> SQL -> traced summary) on 10 NEW Olist questions written before any real AI call.

  .venv\\Scripts\\python -m evals.ask_score_4d --expected   fill the expected answers from our own SQL (once)
  .venv\\Scripts\\python -m evals.ask_score_4d --run        ask the real model, at most MAX_CALLS calls

The questions, their SQL and the grading rules are in evals/ask_questions_4d.json.
The 4C questions and their first score (evals/results/ask_4c.json) are not touched.
--expected refuses to run again once the answers are filled in. --run counts
every real request to Gemini, retries included, stops at MAX_CALLS or when the
free limit is reached, and saves everything to evals/results/ask_4d.json. The
answer cache is a new, empty folder, so every answer is a real call. The API key
is loaded by the engine as usual and never printed.

The result is graded by code. The summary is printed in full and graded by
reading it, using the rules written in the questions file before the run.
When TraceTale asks about an unclear word, the script picks the option that
contains "answer_option" (or types "answer" if there is none), without keeping
it for the workspace. When a plan leaves out rows, the script approves it, as a
user would, and records that it did.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from engine.agents.storyteller import Storyteller
from engine.data.workspace import Workspace
from engine.llm import KeyedCache, LLMError
from evals.ask_score import _close, _nums, grade_result, load_workspace, real_model

REPO = Path(__file__).resolve().parent.parent
QUESTIONS = REPO / "evals" / "ask_questions_4d.json"
RESULTS = REPO / "evals" / "results" / "ask_4d.json"
MAX_CALLS = 40


def fill_expected(ws: Workspace) -> None:
    data = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if any("expected" in q for q in data["questions"]):
        sys.exit("Expected answers are already filled in. They are never changed after the run.")
    for q in data["questions"]:
        if "sql" not in q:
            continue
        r = ws.query(q["sql"])
        q["expected"] = {"columns": r.columns, "rows": r.rows, "data": r.data_label}
        print(q["id"], r.columns, r.rows[:12])
    QUESTIONS.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def grade_series(q: dict, rows: list[list]) -> tuple[str, str]:
    """Every expected period, matched by its date, with the expected value."""
    tol = q["check"].get("tolerance", 0)
    missing = []
    for e in q["expected"]["rows"]:
        hit = any(str(r[0])[:10] == str(e[0])[:10] and any(_close(v, float(e[1]), tol) for v in _nums(r[1:]))
                  for r in rows)
        if not hit:
            missing.append(f"{str(e[0])[:7]} = {e[1]}")
    return ("right" if not missing else "wrong"), ("all expected periods found" if not missing
                                                   else f"not found: {missing}")


def grade(q: dict, entry: dict, rec) -> tuple[str, str]:
    first = entry["first"]["status"]
    if q["type"] == "cannot":
        if rec.status == "cannot_answer":
            return "right", f"said the data cannot answer: {rec.reason}"
        if rec.status == "clarify":
            return "unclear", f"asked a question back instead: {rec.clarify_question}"
        return "wrong", f"status {rec.status}: it gave an answer the data cannot support"
    if q["type"] == "unclear_word" and first != "clarify":
        return "wrong", f"did not ask what the unclear word means (status {first})"
    if q["type"] in ("clear", "one_total") and first == "clarify":
        return "wrong", f"asked a question back on a clear question: {entry['first']['clarify_question']}"
    if rec.status != "plan" or rec.query is None:
        return "wrong", f"no result (status {rec.status}): {rec.error or rec.reason or ''}"
    rows = rec.query.rows
    if q["type"] == "one_total" and len(rows) != 1:
        return "wrong", f"the question asks for one total, but the result has {len(rows)} rows"
    if q["check"]["kind"] == "series":
        return grade_series(q, rows)
    return grade_result(q, rows)


def record(rec) -> dict:
    out = {"status": rec.status, "attempts": rec.attempts, "clarify_question": rec.clarify_question,
           "clarify_family": rec.clarify_family, "options": rec.options, "meanings": rec.meanings,
           "reason": rec.reason, "measure": rec.measure, "grouping": rec.grouping, "filters": rec.filters,
           "left_out": [lo.__dict__ for lo in rec.left_out], "assumptions": rec.assumptions, "sql": rec.sql,
           "warnings": rec.warnings, "needs_approval": rec.needs_approval, "error": rec.error}
    if rec.query:
        out["result"] = {"columns": rec.query.columns, "kinds": rec.query.column_kinds, "rows": rec.query.rows[:12],
                         "rows_total": len(rec.query.rows), "row_note": rec.query.row_note}
    if rec.summary:
        s = rec.summary
        out["summary"] = {"by": s["by"], "label": s["label"], "text": s["text"], "ai_text": s["ai_text"],
                          "problems": s["problems"], "rewrite_problems": s["rewrite_problems"], "calls": s["calls"],
                          "sent": s["sent"]}
    return out


def run(ws: Workspace) -> None:
    data = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if not all("expected" in q for q in data["questions"] if "sql" in q):
        sys.exit("Fill the expected answers first (--expected), and commit them before the run.")
    llm, counter = real_model(MAX_CALLS)
    cache = KeyedCache(Path(tempfile.mkdtemp(prefix="tracetale-ask4d-cache-")))
    teller = Storyteller(ws, llm, cache)
    results, stopped = [], None
    for q in data["questions"]:
        before = counter.calls
        entry = {"id": q["id"], "type": q["type"], "question": q["question"]}
        try:
            rec = teller.ask(q["question"])
            entry["first"] = record(rec)
            if q["type"] == "unclear_word" and rec.status == "clarify":
                pick = next((o for o in rec.options if q["answer_option"] in o), None)
                answer = {"question": rec.clarify_question or "", "answer": pick or q["answer"]}
                if rec.clarify_family:
                    answer.update(family=rec.clarify_family, word=rec.clarify_word)
                entry["answered_with"] = answer["answer"]
                rec = teller.ask(q["question"], [answer])
                entry["after_answer"] = record(rec)
            if rec.status == "plan" and rec.query is None and rec.needs_approval:
                teller.run(rec)  # approved, as the user would
                entry["approved_by_script"] = True
                entry["after_approval"] = record(rec)
            final = rec
        except LLMError as e:
            entry["stopped"] = f"{e.code}: {e.message}"
            entry["calls"] = counter.calls - before
            results.append(entry)
            stopped = entry["stopped"]
            break
        entry["calls"] = counter.calls - before
        entry["grade"], entry["why"] = grade(q, entry, final)
        entry["final"] = record(final)
        results.append(entry)
        print(f"\n{q['id']}: result {entry['grade']} ({entry['calls']} calls) {entry['why'][:200]}")
        if final.summary:
            print(f"   summary ({final.summary['by']}): {final.summary['text']}")
            print(f"   label: {final.summary['label']}")
            for p in final.summary["problems"] + final.summary["rewrite_problems"]:
                print(f"   checker: {p}")
    out = {"model": llm.model, "max_calls": MAX_CALLS, "real_calls": counter.calls,
           "questions_done": sum(1 for r in results if "grade" in r), "stopped": stopped,
           "run_at": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results,
           "summary_grades": "graded by reading, in the report; rules in evals/ask_questions_4d.json"}
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    if RESULTS.exists():
        sys.exit(f"{RESULTS} already exists: the first run is never replaced.")
    RESULTS.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(f"\nreal calls: {counter.calls}; done: {out['questions_done']}/10; stopped: {stopped}")


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--expected", action="store_true")
    g.add_argument("--run", action="store_true")
    args = ap.parse_args()
    if args.run and RESULTS.exists():
        sys.exit(f"{RESULTS} already exists: the first run is never replaced.")
    with tempfile.TemporaryDirectory() as tmp:
        ws = load_workspace(Path(tmp) / "sessions")
        try:
            fill_expected(ws) if args.expected else run(ws)
        finally:
            ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
