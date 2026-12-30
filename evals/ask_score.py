"""Score 4C (question -> plan -> SQL) on 10 Olist questions written before any real AI call.

  .venv\\Scripts\\python -m evals.ask_score --expected   fill the expected answers from our own SQL (once)
  .venv\\Scripts\\python -m evals.ask_score --run        ask the real model, at most MAX_CALLS calls

The questions, their SQL and the grading rules are in evals/ask_questions.json.
--expected refuses to run again once the answers are filled in, so they cannot
be changed after the model has been tried. --run counts every real request to
Gemini, retries included, stops at MAX_CALLS or when the free limit is reached,
and saves everything to evals/results/ask_4c.json. The answer cache is a new,
empty folder, so every answer is a real call. The API key is loaded by the
engine as usual and never printed.

When TraceTale's plan leaves out rows, the script approves it, as a user would,
and records that it did.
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

REPO = Path(__file__).resolve().parent.parent
QUESTIONS = REPO / "evals" / "ask_questions.json"
RESULTS = REPO / "evals" / "results" / "ask_4c.json"
OLIST = REPO / "data" / "olist"
MAX_CALLS = 25


def load_workspace(folder: Path) -> Workspace:
    ws = Workspace(folder)
    for f in sorted(OLIST.glob("*.csv")):
        for t in ws.add_file(str(f)):
            ws.profile(t.id)
    return ws


# ---------------------------------------------------------------- expected answers


def fill_expected(ws: Workspace) -> None:
    data = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if any("expected" in q for q in data["questions"]):
        sys.exit("Expected answers are already filled in. They are never changed after the run.")
    for q in data["questions"]:
        if "sql" not in q:
            continue
        r = ws.query(q["sql"])
        q["expected"] = {"columns": r.columns, "rows": r.rows, "data": r.data_label}
        print(q["id"], r.columns, r.rows[:5])
    QUESTIONS.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- grading


def _nums(row) -> list[float]:
    return [float(v) for v in row if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _close(v: float, e: float, tol: float) -> bool:
    return abs(v - e) <= tol + 1e-9


def grade_result(q: dict, rows: list[list]) -> tuple[str, str]:
    check, exp = q["check"], q["expected"]
    cols = exp["columns"]
    tol = check.get("tolerance", 0)
    if check["kind"] == "number":
        e = float(exp["rows"][0][0])
        found = [v for r in rows[:5] for v in _nums(r)]
        ok = any(_close(v, e, tol) for v in found)
        return ("right" if ok else "wrong"), f"expected {e:,.2f}; numbers in the result: {found[:6]}"
    if check["kind"] == "share":
        es = [float(v) for v in exp["rows"][0]]
        found = [v for r in rows[:5] for v in _nums(r)]
        ok = any(_close(v, e, tol) or _close(v / 100, e, tol) for v in found for e in es)
        return ("right" if ok else "wrong"), f"expected one of {es}; numbers in the result: {found[:6]}"
    if check["kind"] == "top":
        label_idx = [cols.index(c) for c in check["labels"]]
        value_idx = cols.index(check["value"])
        top = rows[:check["rows"]]
        missing = []
        for er in exp["rows"][:check["rows"]]:
            labels = {str(er[i]).lower() for i in label_idx if er[i] is not None}
            hit = any({str(v).lower() for v in r if isinstance(v, str)} & labels
                      and any(_close(v, float(er[value_idx]), tol) for v in _nums(r)) for r in top)
            if not hit:
                missing.append(f"{'/'.join(sorted(labels))} = {er[value_idx]}")
        return ("right" if not missing else "wrong"), ("all expected rows found" if not missing
                                                       else f"not found in the top rows: {missing}")
    raise ValueError(check["kind"])


# ---------------------------------------------------------------- the real run


class CallCounter:
    """Wraps the Gemini client and counts every real request, retries included. Refuses after the cap."""

    def __init__(self, client, cap: int) -> None:
        self.calls, self.cap, self._client = 0, cap, client
        self.models = self

    def generate_content(self, **kw):
        if self.calls >= self.cap:
            raise LLMError("call_cap", f"The test limit of {self.cap} real calls was reached.")
        self.calls += 1
        return self._client.models.generate_content(**kw)


def real_model(cap: int):
    from google import genai

    from engine.config import load_settings
    from engine.llm import GeminiLLM

    settings = load_settings()
    holder: dict = {}

    def factory(key):
        holder["counter"] = CallCounter(genai.Client(api_key=key), cap)
        return holder["counter"]

    return GeminiLLM(settings.gemini_api_key, settings.gemini_model, client_factory=factory), holder["counter"]


def summary_of(rec) -> dict:
    out = {"status": rec.status, "calls_counted_by_storyteller": rec.calls, "attempts": rec.attempts,
           "clarify_question": rec.clarify_question, "options": rec.options, "reason": rec.reason,
           "measure": rec.measure, "filters": rec.filters, "left_out": [lo.__dict__ for lo in rec.left_out],
           "assumptions": rec.assumptions, "sql": rec.sql, "warnings": rec.warnings,
           "needs_approval": rec.needs_approval, "error": rec.error}
    if rec.query:
        out["result"] = {"columns": rec.query.columns, "rows": rec.query.rows[:10],
                         "row_note": rec.query.row_note, "warnings": rec.query.warnings}
    return out


def run(ws: Workspace) -> None:
    data = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if not all("expected" in q for q in data["questions"] if "sql" in q):
        sys.exit("Fill the expected answers first (--expected), and commit them before the run.")
    llm, counter = real_model(MAX_CALLS)
    cache = KeyedCache(Path(tempfile.mkdtemp(prefix="tracetale-ask-cache-")))
    teller = Storyteller(ws, llm, cache)
    results, stopped = [], None
    for q in data["questions"]:
        before = counter.calls
        entry = {"id": q["id"], "type": q["type"], "question": q["question"]}
        try:
            rec = teller.ask(q["question"])
            entry["first"] = summary_of(rec)
            if q["type"] == "unclear_word" and rec.status == "clarify":
                entry["answered_with"] = q["answer"]
                rec = teller.ask(q["question"], {"question": rec.clarify_question or "", "answer": q["answer"]})
                entry["after_answer"] = summary_of(rec)
            if rec.status == "plan" and rec.query is None and rec.needs_approval:
                teller.run(rec)  # approved, as the user would
                entry["approved_by_script"] = True
                entry["final_result"] = summary_of(rec).get("result")
            final = rec
        except LLMError as e:
            entry["stopped"] = f"{e.code}: {e.message}"
            entry["calls"] = counter.calls - before
            results.append(entry)
            stopped = entry["stopped"]
            break
        entry["calls"] = counter.calls - before
        entry["grade"], entry["why"] = grade(q, entry, final)
        results.append(entry)
        print(f"{q['id']}: {entry['grade']} ({entry['calls']} calls) {entry['why'][:150]}")
    out = {"model": llm.model, "max_calls": MAX_CALLS, "real_calls": counter.calls,
           "questions_done": sum(1 for r in results if "grade" in r), "stopped": stopped,
           "run_at": time.strftime("%Y-%m-%d %H:%M:%S"), "results": results}
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(f"real calls: {counter.calls}; done: {out['questions_done']}/10; stopped: {stopped}")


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
    if q["type"] == "clear" and first == "clarify":
        return "wrong", f"asked a question back on a clear question: {entry['first']['clarify_question']}"
    if rec.status != "plan" or rec.query is None:
        return "wrong", f"no result (status {rec.status}): {rec.error or rec.reason or ''}"
    return grade_result(q, rec.query.rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--expected", action="store_true")
    g.add_argument("--run", action="store_true")
    args = ap.parse_args()
    if args.run and RESULTS.exists():  # the first score (8 of 10) is kept, never replaced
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
