"""Chart reading rules: ID columns, period labels, gaps and incomplete edge periods."""

import datetime as dt

from engine.data.periods import column_kinds, label, show, time_axis, unit_of

M = lambda y, m: dt.datetime(y, m, 1)  # noqa: E731

# Olist orders per purchase month, as the 4B query returns them: 25 rows, November 2016 has none.
OLIST = [(M(2016, 9), 4), (M(2016, 10), 324), (M(2016, 12), 1)] + [
    (M(2017, m), n) for m, n in zip(range(1, 13), [800, 1780, 2682, 2404, 3700, 3245, 4026, 4331, 4285, 4631, 7544, 5673])
] + [(M(2018, m), n) for m, n in zip(range(1, 11), [7269, 6728, 7211, 6939, 6873, 6167, 6292, 6512, 16, 4])]


def test_ids_and_codes_never_count_as_amounts():
    cols = ["order_id", "zip_code_prefix", "year", "orders", "price", "month", "state", "day"]
    types = ["BIGINT", "BIGINT", "BIGINT", "BIGINT", "DOUBLE", "TIMESTAMP", "VARCHAR", "DATE"]
    assert column_kinds(cols, types) == ["id", "id", "id", "number", "money", "date", "text", "date"]


def test_shares_show_as_percentages_and_money_with_two_decimals():
    cols = ["late_share", "revenue", "total", "n", "rate_of_growth", "payment_installments"]
    types = ["DOUBLE"] * 6
    rows = [[0.0811, 449863.6, 10.5, 3.0, 1.7, 2.9]]
    kinds = column_kinds(cols, types, rows, [["late"], ["price"], ["price", "freight_value"], [], [], ["x"]])
    # rate_of_growth holds 1.7, which is not a share; installments are a count even if summed.
    assert kinds == ["share", "money", "money", "number", "number", "number"]
    assert (show(0.0811, "share"), show(449863.6, "money"), show(45101, "number"), show(4.0864, "number")) == (
        "8.1%", "449,863.60", "45,101", "4.09")
    assert (show(0.0004, "share"), show(0.9996, "share"), show(1, "share"), show(1037, "id")) == (
        "<0.1%", ">99.9%", "100.0%", "1037")


def test_months_are_labelled_like_sep_2016():
    assert label(M(2016, 9), "month") == "Sep 2016"
    assert unit_of([M(2016, 9), M(2016, 10)]) == "month"
    assert unit_of([dt.datetime(2018, 3, 5), dt.datetime(2018, 3, 6)]) == "day"
    assert unit_of([dt.datetime(2018, 3, 5, 10, 30)]) is None  # exact times are not periods


def test_olist_months_show_the_missing_month_as_a_gap():
    rows = [[m, n] for m, n in OLIST]
    axis = time_axis(["month", "orders"], ["TIMESTAMP", "BIGINT"], rows)
    assert len(rows) == 25 and len(axis["periods"]) == 26  # Sep 2016 to Oct 2018
    assert axis["missing"] == ["Nov 2016"]
    nov = next(p for p in axis["periods"] if p["label"] == "Nov 2016")
    assert nov["row"] is None  # a gap, never a zero
    assert axis["labels"][0] == "Sep 2016" and axis["periods"][-1]["label"] == "Oct 2018"
    assert axis["notes"][0] == ("1 month has no rows in the result: Nov 2016. "
                                "The chart leaves a gap there and does not count it as zero.")


def test_olist_edge_months_are_marked_as_maybe_incomplete():
    axis = time_axis(["month", "orders"], ["TIMESTAMP", "BIGINT"], [[m, n] for m, n in OLIST])
    assert axis["incomplete"] == ["Sep 2016", "Sep 2018", "Oct 2018"]
    assert axis["notes"][1].startswith("Sep 2016, Sep 2018 and Oct 2018 may be incomplete: each is less than half")


def test_steady_periods_are_not_marked_and_unordered_results_get_no_gaps():
    steady = [[M(2018, m), 100 + m] for m in range(1, 7)]
    axis = time_axis(["month", "n"], ["TIMESTAMP", "BIGINT"], steady)
    assert axis["missing"] == [] and axis["incomplete"] == [] and axis["notes"] == []
    shuffled = time_axis(["month", "n"], ["TIMESTAMP", "BIGINT"], steady[::-1])
    assert shuffled["periods"] is None and shuffled["labels"][0] == "Jun 2018"
    assert time_axis(["state", "n"], ["VARCHAR", "BIGINT"], [["SP", 1]]) is None


def test_a_cut_result_does_not_mark_its_last_period():
    rows = [[M(2018, m), n] for m, n in zip(range(1, 7), [100, 100, 100, 100, 100, 3])]
    assert time_axis(["m", "n"], ["TIMESTAMP", "BIGINT"], rows)["incomplete"] == ["Jun 2018"]
    assert time_axis(["m", "n"], ["TIMESTAMP", "BIGINT"], rows, truncated=True)["incomplete"] == []
