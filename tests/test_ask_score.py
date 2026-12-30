"""The 4C test harness: the grading rules and the real-call counter. No real AI calls."""

import json

import pytest

from evals.ask_score import QUESTIONS, CallCounter, grade_result
from engine.llm import LLMError


def question(qid):
    return next(q for q in json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"] if q["id"] == qid)


def test_the_ten_questions_are_fixed_with_their_expected_answers():
    qs = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
    assert [q["type"] for q in qs].count("unclear_word") == 2 and [q["type"] for q in qs].count("cannot") == 1
    assert len(qs) == 10 and all("expected" in q for q in qs if "sql" in q)
    assert question("C1")["expected"]["rows"] == [[45101]]


def test_numbers_and_shares_are_graded_within_the_tolerance():
    assert grade_result(question("C1"), [[45101]])[0] == "right"
    assert grade_result(question("C1"), [[45100]])[0] == "wrong"
    c6 = question("C6")
    assert grade_result(c6, [[8.11]])[0] == "right"  # percent
    assert grade_result(c6, [[0.0677]])[0] == "right"  # whole days, as a share
    assert grade_result(c6, [[0.075]])[0] == "wrong"


def test_rankings_need_the_label_and_the_value_in_the_top_rows():
    c3 = question("C3")
    rows = [[r[1], r[2]] for r in c3["expected"]["rows"]]  # English names are fine
    assert grade_result(c3, rows)[0] == "right"
    assert grade_result(c3, rows[:4])[0] == "wrong"
    assert grade_result(question("C7"), [["SP", 1849]])[0] == "right"
    assert grade_result(question("C7"), [["SP", 1848]])[0] == "wrong"


def test_the_counter_refuses_calls_over_the_cap():
    class Client:
        class models:
            @staticmethod
            def generate_content(**kw):
                return "reply"

    c = CallCounter(Client(), cap=2)
    assert c.generate_content(model="m") == "reply" and c.generate_content(model="m") == "reply"
    with pytest.raises(LLMError, match="limit of 2"):
        c.generate_content(model="m")
    assert c.calls == 2
