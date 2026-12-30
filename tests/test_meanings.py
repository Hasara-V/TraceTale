"""Fix 1: unclear business words are found by code, and only meanings the data supports are offered."""

from engine.agents.meanings import options_for, question_for, unclear_words
from evals import unclear_words as cases


def test_unclear_and_clear_questions():
    out = cases.run()
    assert len(out["unclear"]) >= 10 and len(out["clear"]) >= 10
    assert [r["question"] for r in out["unclear"] + out["clear"] if not r["ok"]] == []


def test_one_question_per_family_in_question_order():
    assert unclear_words("Which top sellers had the best sales?") == [("rank", "top"), ("money", "sales")]


CARD = {"tables": [
    {"name": "items", "columns": [{"name": "order_id", "kind": "id"}, {"name": "price", "kind": "number"},
                                  {"name": "freight_value", "kind": "number"}]},
    {"name": "reviews", "columns": [{"name": "review_score", "kind": "number"}]},
]}


def test_options_come_from_the_columns_and_say_whether_freight_is_included():
    assert options_for("money", CARD) == [
        "Revenue from item prices, without freight (sum of items.price)",
        "Revenue from item prices plus freight (sum of items.price + items.freight_value)",
        "Number of items sold (count of rows in items)"]
    assert options_for("rank", CARD)[-1] == "By average review score (reviews.review_score)"
    assert options_for("active", CARD) == ["Placed at least one order at any time"]  # no date column
    empty = question_for("money", "Sales", {"tables": []})
    assert empty.options == [] and "type what you mean" in empty.question and empty.word == "sales"
