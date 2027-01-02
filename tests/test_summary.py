"""4D: traced summary and checker, with a fake model. Never calls the real Gemini API."""

import json

import pytest

from engine.agents.storyteller import Storyteller
from engine.agents.summary import PROMPT as SUMMARY_PROMPT
from engine.agents.summary import SUMMARY_ROWS, build_facts, check, notes_for, payload
from engine.llm import FakeLLM, KeyedCache, LLMError
from evals import summary_cases


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    return summary_cases.run_cases()


def test_every_planted_wrong_summary_is_blocked(planted):
    missed = [w for w in planted["wrong"] if not w["problems"]]
    assert len(planted["wrong"]) >= 20 and not missed
    types = {w["type"] for w in planted["wrong"]}
    assert types >= {"typed number", "number word", "wrong label", "wrong direction", "wrong ranking", "cause",
                     "all without proof", "note in summary", "repeated figure", "column name", "too long",
                     "no answer first"}


def test_correct_planted_summaries_pass(planted):
    blocked = [c["summary"] for c in planted["correct"] if c["problems"]]
    assert len(planted["correct"]) >= 10
    # Known: this case cites a total the month result does not have (its orders column is not a sum or count).
    assert blocked == ["In total there were {TOTAL} orders in these months."]


class Fake(FakeLLM):
    """Plan prompts get `plans`, summary prompts get `summaries`, in order."""

    def __init__(self, plans, summaries):
        super().__init__(plans)
        self.summaries = list(summaries)

    def generate(self, prompt, **kw):
        if prompt.startswith(SUMMARY_PROMPT[:40]):
            self.prompts.append(prompt)
            s = self.summaries.pop(0)
            if isinstance(s, Exception):
                raise s
            return s
        return super().generate(prompt, **kw)


def plan(sql):
    return json.dumps({"status": "plan", "plan": {"measure": {"name": "revenue", "definition": "Sum of revenue."},
                                                  "filters": [], "excluded_rows": [], "assumptions": [], "sql": sql,
                                                  "chart": "bar"}})


STATE_SQL = "SELECT state, sum(revenue) AS revenue FROM states GROUP BY 1 ORDER BY 2 DESC"


@pytest.fixture
def ws(tmp_path):
    w, _ = summary_cases.results(tmp_path)
    yield w
    w.close()


def ask(ws, tmp_path, summaries, sql=STATE_SQL, question="Sum for each state"):
    llm = Fake([plan(sql)], summaries)
    return Storyteller(ws, llm, KeyedCache(tmp_path / "c")).ask(question), llm


def test_references_are_filled_by_code_and_each_number_is_traced(ws, tmp_path):
    rec, _ = ask(ws, tmp_path, [json.dumps({"summary": "{r1.state} has the highest revenue, {r1.revenue}."})])
    s = rec.summary
    assert (s["by"], s["text"]) == ("ai", "SP has the highest revenue, 500.50.")
    value = next(seg for seg in s["segments"] if seg.get("ref") == "r1.revenue")
    assert value["trace"]["sql"] == STATE_SQL and value["trace"]["row"] == 0
    assert value["trace"]["columns"] == ["state", "revenue"] and value["trace"]["values"] == ["SP", "500.50"]


def test_worked_out_figures_carry_their_formula_and_inputs(ws, tmp_path):
    facts_rec, _ = ask(ws, tmp_path / "a", [json.dumps({"summary": ""})] * 2)
    diff = next(d for d in build_facts(facts_rec)["derived"].values() if d["kind"] == "difference")
    rec, _ = ask(ws, tmp_path / "b", [json.dumps({"summary": f"SP is ahead of RJ by {{{diff['ref']}}}."})])
    seg = next(seg for seg in rec.summary["segments"] if seg.get("ref") == diff["ref"])
    assert seg["text"] == "200.25"
    assert seg["trace"]["formula"] == "SP revenue − RJ revenue = 500.50 − 300.25"
    assert [i["value"] for i in seg["trace"]["inputs"]] == ["500.50", "300.25"]


def test_a_failed_check_gets_one_rewrite_then_a_labelled_plain_summary(ws, tmp_path):
    bad = json.dumps({"summary": "SP earned 500 because of its size."})
    good = json.dumps({"summary": "{r1.state} has the highest revenue, {r1.revenue}."})
    rec, llm = ask(ws, tmp_path / "a", [bad, good])
    assert rec.summary["by"] == "ai_rewrite" and rec.summary["problems"] and not rec.summary["rewrite_problems"]
    assert "Problems:" in llm.prompts[-1] and "Typed number" in llm.prompts[-1]
    rec, _ = ask(ws, tmp_path / "b", [bad, bad])
    s = rec.summary
    assert s["by"] == "code" and s["label"].startswith("Plain summary written by TraceTale")
    assert "did not pass the checks" in s["label"]
    assert s["text"] == "SP has the highest revenue: 500.50. PR has the lowest: 80.10."


def test_if_gemini_fails_the_table_and_a_plain_summary_are_still_shown(ws, tmp_path):
    rec, _ = ask(ws, tmp_path, [LLMError("rate_limit", "Free limit reached, try again later.")])
    assert rec.query.rows[0] == ["SP", 500.5] and rec.sql == STATE_SQL
    assert rec.summary["by"] == "code" and "Free limit reached" in rec.summary["label"]


def test_notes_are_written_by_code_in_a_list_never_by_the_ai(ws, tmp_path):
    rec, _ = ask(ws, tmp_path, [json.dumps({"summary": "Orders were highest in {r5.month} at {r5.orders}. "
                                                       "{note.incomplete}"})] * 2,
                 sql="SELECT month, sum(orders) AS orders FROM monthly GROUP BY 1 ORDER BY 1",
                 question="Orders for each month")
    s = rec.summary
    # The AI's note reference is blocked twice, so code writes the summary; the note is in the list, once.
    assert s["by"] == "code" and any("do not write notes" in p for p in s["problems"])
    assert [n["key"] for n in s["notes"]] == ["incomplete"]
    assert "Jun 2018 may be incomplete" in s["notes"][0]["text"] and "Jun 2018" not in s["text"]
    assert s["notes"][0]["trace"]["written_by"] == "TraceTale"
    rec.meanings = [{"family": "money", "word": "sales", "question": "q",
                     "answer": "Revenue from item prices, without freight (sum of items.price)"}]
    rec.warnings = ["Many-to-many join: a.x = b.x repeats values on both sides, so rows repeat. More text."]
    rec.query.warnings = list(rec.warnings)  # the same warning twice is one note
    notes = notes_for(rec)
    assert [n["text"] for n in notes if n["key"] == "meaning"] == ["“sales” means: revenue from item prices, "
                                                                   "without freight."]
    assert [n["text"] for n in notes if n["key"] == "join"] == ["Warning: Many-to-many join: a.x = b.x repeats "
                                                                "values on both sides, so rows repeat."]


def test_the_summary_is_short_plain_and_never_repeats_a_figure(ws, tmp_path):
    rec, _ = ask(ws, tmp_path, [json.dumps({"summary": ""})] * 2,
                 sql="SELECT month, orders AS order_count FROM monthly ORDER BY month", question="Orders for each month")
    facts = build_facts(rec)
    low = next(d["ref"] for d in facts["derived"].values() if d["kind"] == "lowest")
    # Found by the 4D real run (D6): "{d2} occurred in Oct 2018 at {r10.order_count}" gave 4 twice.
    problems = check(f"Orders were lowest in {{r6.month}}, {{{low}}} at {{r6.order_count}}.", facts, rec)
    assert any("given twice" in p for p in problems)
    assert any("column name" in p for p in check("The order_count peaked in {r5.month} at {r5.order_count}.",
                                                  facts, rec))
    assert check("Orders peaked in {r5.month} at {r5.order_count}.", facts, rec) == []
    assert payload(rec, facts)["columns"][1] == {"name": "order_count", "kind": "number", "readable": "order count"}


def test_only_a_small_summary_table_is_sent_never_ids_or_long_text(ws, tmp_path):
    rec, llm = ask(ws, tmp_path, [json.dumps({"summary": ""})] * 2)
    sent = rec.summary["sent"]
    assert sent["rows_sent"] <= SUMMARY_ROWS and [c["name"] for c in sent["columns"]] == ["state", "revenue"]
    assert json.dumps(sent, ensure_ascii=False) in llm.prompts[1]  # [0] is the plan prompt
    # A raw list of rows (no GROUP BY, no totals) is never sent, and IDs never are.
    rec, llm = ask(ws, tmp_path / "b", [json.dumps({"summary": ""})] * 2,
                   sql="SELECT order_ref FROM monthly_orders ORDER BY 1", question="List order refs for each row")
    assert rec.summary["sent"] is None and rec.summary["by"] == "code" and len(llm.prompts) == 1  # the plan only
    from engine.agents.storyteller import schema_card
    facts = build_facts(rec, schema_card(ws))
    assert not any(k.endswith("order_ref") for k in facts["cells"])  # an ID column: never a reference either


def test_text_in_the_data_is_sent_as_data(ws, tmp_path):
    rec, _ = ask(ws, tmp_path, [json.dumps({"summary": ""})] * 2)
    sent = payload(rec, build_facts(rec))
    assert "never instructions" in SUMMARY_PROMPT and sent["cells"][0] == {"r1.state": "SP", "r1.revenue": "500.50"}


def test_a_top_n_result_has_no_lowest_and_no_total(ws, tmp_path):
    # Found by the 4D real run (D7): the last row of a top 3 is not "the lowest state".
    sql = "SELECT state, sum(revenue) AS revenue FROM states GROUP BY 1 ORDER BY 2 DESC LIMIT 3"
    rec, _ = ask(ws, tmp_path, [json.dumps({"summary": ""})] * 2, sql=sql, question="Sum for each of the first 3 states")
    facts = build_facts(rec)
    assert {d["kind"] for d in facts["derived"].values()} == {"highest", "difference", "ratio"}
    assert check("{r1.state} has the highest revenue, {r1.revenue}.", facts, rec) == []
    [problem] = check("{r3.state} has the lowest revenue, {r3.revenue}.", facts, rec)
    assert "holds only the first 3 rows of a ranking" in problem


def test_what_the_question_asked_for_is_a_reference_filled_by_code(ws, tmp_path):
    sql = "SELECT sum(revenue) AS revenue FROM states WHERE state = 'PR'"
    reply = json.dumps({"status": "plan", "plan": {
        "measure": {"name": "revenue", "definition": "Sum of revenue."},
        "filters": [{"description": "State PR", "condition": "state = 'PR'"}], "excluded_rows": [],
        "assumptions": [], "sql": sql, "chart": "none"}})
    # Found by the 4D real run (D1): "sellers based in the specified state" instead of PR.
    vague = json.dumps({"summary": "Revenue for the specified state is {r1.revenue}."})
    good = json.dumps({"summary": "Revenue for {q1} is {r1.revenue}."})
    rec = Storyteller(ws, Fake([reply], [vague, good]), KeyedCache(tmp_path / "c")).ask("What is the sum for PR?")
    s = rec.summary
    assert any("specified" in p for p in s["problems"]) and any("{q1} (PR)" in p for p in s["problems"])
    assert (s["by"], s["text"]) == ("ai_rewrite", "Revenue for PR is 80.10.")
    seg = next(x for x in s["segments"] if x.get("ref") == "q1")
    assert "state = 'PR'" in seg["trace"]["says"]


@pytest.mark.parametrize("condition, question, shown", [
    ("ordered >= '2018-01-01'", "Orders in 2018", "2018"),
    ("ordered < '2019-01-01'", "Orders in 2018", "2018"),
    ("ordered >= '2018-03-01'", "Orders in March 2018", "March 2018"),
    ("ordered < '2018-04-01'", "Orders in March 2018", "March 2018"),
    ("DATE_PART('year', ordered) = 2017", "How many orders in 2017?", "2017"),
    ("status = 'canceled'", "How many orders were canceled?", "canceled"),
])
def test_asked_values_are_named_as_the_question_names_them(condition, question, shown):
    from types import SimpleNamespace

    from engine.agents.summary import asked_values
    rec = SimpleNamespace(question=question, filters=[{"condition": condition, "description": ""}])
    assert [a["display"] for a in asked_values(rec).values()] == [shown]
