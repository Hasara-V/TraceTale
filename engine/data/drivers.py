"""4E: driver analysis. Which segments most of a change came from, worked out by code only (no AI).

The user picks a table (what is counted: orders, items...), a measure, the date
that sets the month, two months and one column to split by (customer state,
product category...). Everything is checked against the options TraceTale
lists for the workspace, so no name or value from the window reaches SQL
unchecked, and every query is one read-only SELECT through the 4A checks.

Each row of the chosen table is counted exactly once, in one segment:
- the split value, as stored ("(empty)" when it is empty);
- "(no match)" when the row has no matching row in the split table;
- "(several)" when the row matches several values (an order with items in two
  categories). It is never counted in both.
The check below proves it: the segments' rows add up to the total rows.

Two kinds of measure:
- additive (a count or a sum): the total is the sum of the segments, so each
  segment's part is its value in the later month minus its value in the earlier one;
- rates (a share of rows, or an average): the total is the weighted average of
  the segments' rates, weighted by each segment's share of rows. Each segment's
  part is split in two, and the two add up exactly:
      own rate part = (rate in B - rate in A) x average share of rows in A and B
      mix part      = (share of rows in B - share in A) x (average rate of the segment
                      in A and B - the overall average rate of A and B)
  A segment with rows in only one month has no rate to compare: all of its part is mix.

The parts must add up to the total change, worked out by a separate query with
no split. If they do not, the result is an error and no parts are shown.
The words are "most of the change came from", never a cause.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from sqlglot import exp

from engine.data.periods import MONTHS, _money, time_axis
from engine.data.query import QueryError, checked_rows
from engine.data.sources import quote_ident as q
from engine.data.text import table_words, words

MIN_ROWS = 30  # fewer measured rows than this in either month: "few rows"
MAX_SEGMENTS = 200
MAX_HOPS = 2
TOLERANCE = 1e-9
PERIOD = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
KINDS = ("count", "sum", "average", "rate_after", "rate_equals")
RATE_KINDS = ("average", "rate_after", "rate_equals")
SPLIT_KINDS = ("category", "text", "free text")  # nothing here is sent to the AI
EMPTY, NO_MATCH, SEVERAL = "(empty)", "(no match)", "(several)"


class DriverError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# ---------------------------------------------------------------- options: what can be picked


def _edges(card: dict) -> dict[str, list[dict]]:
    """table -> joins from that table, each seen from that table's side (many-to-one: many rows here, one there)."""
    flip = {"one-to-many": "many-to-one", "many-to-one": "one-to-many"}
    out: dict[str, list[dict]] = {}
    for j in card["joins"]:
        lt, lc = j["left"].split(".", 1)
        rt, rc = j["right"].split(".", 1)
        rel = j["relationship"]
        out.setdefault(lt, []).append({"from_table": lt, "from_column": lc, "to_table": rt, "to_column": rc,
                                       "relationship": rel})
        out.setdefault(rt, []).append({"from_table": rt, "from_column": rc, "to_table": lt, "to_column": lc,
                                       "relationship": flip.get(rel, rel)})
    return out


def _paths(unit: str, edges: dict[str, list[dict]]) -> list[list[dict]]:
    """Join paths from the unit table, at most MAX_HOPS long, never through a many-to-many join or back."""
    out: list[list[dict]] = []
    frontier: list[list[dict]] = [[]]
    for _ in range(MAX_HOPS):
        nxt = []
        for path in frontier:
            here = path[-1]["to_table"] if path else unit
            seen = {unit} | {e["to_table"] for e in path}
            for e in edges.get(here, []):
                if e["relationship"] == "many-to-many" or e["to_table"] in seen:
                    continue
                nxt.append(path + [e])
        out += nxt
        frontier = nxt
    return out


def _key(path: list[dict]) -> list[tuple]:
    return [(e["from_table"], e["from_column"], e["to_table"], e["to_column"]) for e in path]


def options(card: dict) -> dict:
    """Everything the "Explain a change" panel can offer, per table. Requests must match these exactly."""
    tables = {t["name"]: t for t in card["tables"]}
    edges = _edges(card)
    out = []
    for name, t in tables.items():
        cols = t["columns"]
        dates = [{"table": name, "column": c["name"], "path": [], "min": c.get("min"), "max": c.get("max"),
                  "table_words": table_words(name, list(tables))}
                 for c in cols if c["kind"] == "date"]
        for e in edges.get(name, []):
            if e["relationship"] in ("many-to-one", "one-to-one"):
                dates += [{"table": e["to_table"], "column": c["name"], "path": [e], "min": c.get("min"),
                           "max": c.get("max"), "table_words": table_words(e["to_table"], list(tables))}
                          for c in tables[e["to_table"]]["columns"] if c["kind"] == "date"]
        splits = [{"table": name, "column": c["name"], "path": [], "distinct": c.get("distinct"),
                   "table_words": table_words(name, list(tables))}
                  for c in cols if c["kind"] in SPLIT_KINDS and (c.get("distinct") or 0) <= MAX_SEGMENTS]
        for path in _paths(name, edges):
            end = path[-1]["to_table"]
            splits += [{"table": end, "column": c["name"], "path": path, "distinct": c.get("distinct"),
                        "table_words": table_words(end, list(tables))}
                       for c in tables[end]["columns"]
                       if c["kind"] in SPLIT_KINDS and (c.get("distinct") or 0) <= MAX_SEGMENTS]
        out.append({
            "name": name, "words": table_words(name, list(tables)), "rows": t["rows"],
            "numbers": [c["name"] for c in cols if c["kind"] == "number"],
            "dates": dates,
            "values": {c["name"]: c.get("common_values", []) for c in cols if c["kind"] == "category"},
            "splits": splits,
        })
    return {"tables": out, "min_rows": MIN_ROWS, "max_segments": MAX_SEGMENTS}


def _pick(request: dict, card: dict) -> dict:
    """The request, checked against the options. Raises DriverError."""
    opts = {t["name"]: t for t in options(card)["tables"]}
    t = opts.get(request.get("table"))
    if t is None:
        raise DriverError("Pick a table from the list.")
    m = request.get("measure") or {}
    kind = m.get("kind")
    if kind not in KINDS:
        raise DriverError("Pick a measure from the list.")
    dates = {c["column"] for c in t["dates"] if not c["path"]}
    if kind in ("sum", "average") and m.get("column") not in t["numbers"]:
        raise DriverError("Pick a number column of the table for the measure.")
    if kind == "rate_after" and (m.get("late") not in dates or m.get("due") not in dates or m["late"] == m["due"]):
        raise DriverError("Pick two different date columns of the table for the measure.")
    if kind == "rate_after" and m.get("compare") not in ("days", "times"):
        raise DriverError("Say whether whole days or exact times are compared.")
    if kind == "rate_equals" and (m.get("column") not in t["values"] or not isinstance(m.get("value"), str)
                                  or m["value"] not in t["values"][m["column"]]):
        raise DriverError("Pick a category column and one of its values for the measure.")
    d = request.get("date") or {}
    date = next((c for c in t["dates"] if c["table"] == d.get("table") and c["column"] == d.get("column")
                 and _key(c["path"]) == _key(d.get("path") or [])), None)
    if date is None:
        raise DriverError("Pick the date that sets the month from the list.")
    s = request.get("split") or {}
    split = next((c for c in t["splits"] if c["table"] == s.get("table") and c["column"] == s.get("column")
                  and _key(c["path"]) == _key(s.get("path") or [])), None)
    if split is None:
        raise DriverError("Pick a column to split by from the list.")
    a, b = request.get("period_a"), request.get("period_b")
    if not (isinstance(a, str) and PERIOD.match(a) and isinstance(b, str) and PERIOD.match(b)):
        raise DriverError("Pick two months.")
    if a == b:
        raise DriverError("Pick two different months.")
    return {"table": t, "measure": {k: m.get(k) for k in ("kind", "column", "late", "due", "compare", "value")},
            "date": date, "split": split, "a": a, "b": b}


# ---------------------------------------------------------------- SQL (written by code, checked by 4A)


def _text(col: str) -> str:
    return f"coalesce(nullif(trim(CAST({col} AS VARCHAR)), ''), '{EMPTY}')"


def _sql_parts(p: dict, with_split: bool = True) -> dict[str, str]:
    """The CTEs and expressions the queries share. with_split=False: no split join (for the totals)."""
    unit = p["table"]["name"]
    m, date, split = p["measure"], p["date"], p["split"]
    ctes, joins = [], []
    if date["path"]:
        e = date["path"][0]
        ctes.append(f"__dates AS (SELECT {q(e['to_column'])} AS k, min({q(date['column'])}) AS d "
                    f"FROM {q(e['to_table'])} GROUP BY 1)")
        joins.append(f"LEFT JOIN __dates ON u.{q(e['from_column'])} = __dates.k")
        date_expr = "__dates.d"
    else:
        date_expr = f"u.{q(date['column'])}"
    path = split["path"] if with_split else []
    if not with_split:
        seg_expr = "NULL"
    elif not path:
        seg_expr = _text(f"u.{q(split['column'])}")
    else:
        e1 = path[0]
        if len(path) == 1:
            value = _text(f"t1.{q(split['column'])}")
            src = f"{q(e1['to_table'])} AS t1"
        else:
            e2 = path[1]
            value = (f"CASE WHEN t2.{q(e2['to_column'])} IS NULL THEN '{NO_MATCH}' "
                     f"ELSE {_text('t2.' + q(split['column']))} END")
            src = (f"{q(e1['to_table'])} AS t1 LEFT JOIN {q(e2['to_table'])} AS t2 "
                   f"ON t1.{q(e2['from_column'])} = t2.{q(e2['to_column'])}")
        # One row per key: a key with several values is "(several)", so a row is never counted twice.
        ctes.append(f"__seg AS (SELECT t1.{q(e1['to_column'])} AS k, count(DISTINCT {value}) AS n, min({value}) AS v "
                    f"FROM {src} WHERE t1.{q(e1['to_column'])} IS NOT NULL GROUP BY 1)")
        joins.append(f"LEFT JOIN __seg ON u.{q(e1['from_column'])} = __seg.k")
        seg_expr = f"CASE WHEN __seg.k IS NULL THEN '{NO_MATCH}' WHEN __seg.n > 1 THEN '{SEVERAL}' ELSE __seg.v END"
    kind = m["kind"]
    if kind == "count":
        num, den = "1", "1"
    elif kind in ("sum", "average"):
        c = f"u.{q(m['column'])}"
        num, den = c, f"CASE WHEN {c} IS NULL THEN 0 ELSE 1 END"
    elif kind == "rate_after":
        late, due = f"u.{q(m['late'])}", f"u.{q(m['due'])}"
        both = f"{late} IS NOT NULL AND {due} IS NOT NULL"
        after = f"CAST({late} AS DATE) > CAST({due} AS DATE)" if m["compare"] == "days" else f"{late} > {due}"
        num, den = f"CASE WHEN {both} AND {after} THEN 1 ELSE 0 END", f"CASE WHEN {both} THEN 1 ELSE 0 END"
    else:
        c = f"u.{q(m['column'])}"
        value = exp.Literal.string(m["value"]).sql(dialect="duckdb")
        num = f"CASE WHEN {c} IS NOT NULL AND CAST({c} AS VARCHAR) = {value} THEN 1 ELSE 0 END"
        den = f"CASE WHEN {c} IS NOT NULL THEN 1 ELSE 0 END"
    periods = ", ".join(f"TIMESTAMP '{x}-01 00:00:00'" for x in (p["a"], p["b"]))
    return {"with": ", ".join(ctes), "from": f"{q(unit)} AS u " + " ".join(joins), "date": date_expr,
            "seg": seg_expr, "num": num, "den": den, "periods": periods}


def _with(s: dict, base: str) -> str:
    return "WITH " + (s["with"] + ", " if s["with"] else "") + f"__base AS ({base}) "


def _rows(s: dict, seg: bool) -> str:
    return (f"SELECT date_trunc('month', {s['date']}) AS p, {s['seg'] + ' AS s, ' if seg else ''}{s['num']} AS num, "
            f"{s['den']} AS den FROM {s['from']}")


def build_sql(p: dict) -> dict[str, str]:
    s = _sql_parts(p)
    segments = (_with(s, _rows(s, True))
                + "SELECT strftime(p, '%Y-%m') AS period, s AS segment, count(*) AS row_count, "
                  "coalesce(sum(num), 0) AS num, coalesce(sum(den), 0) AS den FROM __base "
                  f"WHERE p IN ({s['periods']}) GROUP BY 1, 2 ORDER BY 1, 2")
    # The totals come from a separate query with no split join, so they check the parts.
    s2 = _sql_parts(p, with_split=False)
    totals = (_with(s2, _rows(s2, False))
              + "SELECT strftime(p, '%Y-%m') AS period, count(*) AS row_count, coalesce(sum(num), 0) AS num, "
                "coalesce(sum(den), 0) AS den FROM __base "
                f"WHERE p IN ({s['periods']}) GROUP BY 1 ORDER BY 1")
    months = (_with(s2, f"SELECT {s2['date']} AS d FROM {s2['from']}")
              + "SELECT date_trunc('month', d) AS month, count(*) AS row_count, min(d) AS first, max(d) AS last "
                "FROM __base WHERE d IS NOT NULL GROUP BY 1 ORDER BY 1")
    return {"segments": segments, "totals": totals, "months": months}


# ---------------------------------------------------------------- the split (pure: tested on known answers)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= TOLERANCE * max(1.0, abs(a), abs(b))


def decompose(additive: bool, segs: dict[str, dict], totals: dict[str, tuple]) -> dict:
    """Split the change from period "a" to "b" by segment.

    segs: {segment: {"a": (rows, num, den) or None, "b": ...}}; totals: {"a": (rows, num, den), "b": ...} from a
    separate query. Raises DriverError when the segments do not add up to the totals, or the parts to the change."""
    for per in ("a", "b"):
        rows = sum(v[per][0] for v in segs.values() if v.get(per))
        num = sum(v[per][1] for v in segs.values() if v.get(per))
        den = sum(v[per][2] for v in segs.values() if v.get(per))
        t_rows, t_num, t_den = totals.get(per) or (0, 0, 0)
        if rows != t_rows:
            raise DriverError(f"The segments hold {rows:,} rows in one month but the total is {t_rows:,}: some rows "
                              "would be counted twice or lost. No result is shown.")
        if not _close(num, t_num) or den != t_den:
            raise DriverError("The segments do not add up to the total of one month. No result is shown.")
    out: dict[str, Any] = {"segments": {}}
    if additive:
        va, vb = totals["a"][1], totals["b"][1]
        for s, v in segs.items():
            a = v["a"][1] if v.get("a") else 0
            b = v["b"][1] if v.get("b") else 0
            out["segments"][s] = {"value_a": a, "value_b": b, "part": b - a}
        out.update(total_a=va, total_b=vb, change=vb - va)
    else:
        (_, na, da), (_, nb, db) = totals["a"], totals["b"]
        if not da or not db:
            raise DriverError("One of the months has no rows the measure can use, so there is no rate to compare.")
        ra, rb = na / da, nb / db
        mean = (ra + rb) / 2
        for s, v in segs.items():
            wa = v["a"][2] / da if v.get("a") else 0.0
            wb = v["b"][2] / db if v.get("b") else 0.0
            sra = v["a"][1] / v["a"][2] if v.get("a") and v["a"][2] else None
            srb = v["b"][1] / v["b"][2] if v.get("b") and v["b"][2] else None
            if sra is None and srb is None:
                rate_part = mix_part = 0.0
            elif sra is None or srb is None:  # in one month only: no rate to compare, all of it is mix
                r = srb if sra is None else sra
                rate_part, mix_part = 0.0, (wb - wa) * (r - mean)
            else:
                rate_part = (srb - sra) * (wa + wb) / 2
                mix_part = (wb - wa) * ((sra + srb) / 2 - mean)
            out["segments"][s] = {"rate_a": sra, "rate_b": srb, "weight_a": wa, "weight_b": wb,
                                  "rate_part": rate_part, "mix_part": mix_part, "part": rate_part + mix_part}
        out.update(total_a=ra, total_b=rb, change=rb - ra, mean=mean,
                   rate_part=sum(x["rate_part"] for x in out["segments"].values()),
                   mix_part=sum(x["mix_part"] for x in out["segments"].values()))
    parts = sum(x["part"] for x in out["segments"].values())
    out["sum_of_parts"] = parts
    out["difference"] = parts - out["change"]
    if not _close(parts, out["change"]):
        raise DriverError(f"The parts add up to {parts!r}, but the total change is {out['change']!r}. "
                          "No result is shown.")
    return out


# ---------------------------------------------------------------- running and words


def _label(period: str) -> str:
    y, m = period.split("-")
    return f"{MONTHS[int(m) - 1]} {y}"


def _incomplete(months: list[tuple], period: str) -> str | None:
    """Why a chosen month may be incomplete, or None."""
    rows = [[r[0], r[1]] for r in months]
    axis = time_axis(["month", "rows"], ["TIMESTAMP", "BIGINT"], rows) if rows else None
    label = _label(period)
    if axis and label in axis["incomplete"]:
        return (f"{label} may be incomplete: it has less than half the rows of the next month inward. The data may "
                "not cover the whole month.")
    if not months:
        return None
    first, last = months[0][2], months[-1][3]
    y, m = (int(x) for x in period.split("-"))
    start = dt.datetime(y, m, 1)
    end = dt.datetime(y + m // 12, m % 12 + 1, 1)
    f = first if isinstance(first, dt.datetime) else dt.datetime.combine(first, dt.time())
    la = last if isinstance(last, dt.datetime) else dt.datetime.combine(last, dt.time())
    if start < f < end:
        return f"{label} may be incomplete: the data starts on {f.day} {MONTHS[f.month - 1]} {f.year}, inside this month."
    if start <= la < end and la < end - dt.timedelta(days=1):
        return f"{label} may be incomplete: the data ends on {la.day} {MONTHS[la.month - 1]} {la.year}, inside this month."
    if not (f < end and la >= start):
        return f"{label} has no rows in the data."
    return None


def _definition(p: dict, unit: str) -> tuple[str, str]:
    m, date = p["measure"], p["date"]
    by = words(date["column"]) + ("" if not date["path"] else f" (from {table_words(date['table'])})")
    if m["kind"] == "count":
        name, text = f"number of {unit}", f"The number of {unit}. Each row of the table is one {unit}."
    elif m["kind"] == "sum":
        name = f"total {words(m['column'])}"
        text = f"The sum of {words(m['column'])} over the {unit}. Empty values add nothing."
    elif m["kind"] == "average":
        name = f"average {words(m['column'])}"
        text = f"The average {words(m['column'])} over the {unit} that have a value. {unit.capitalize()} with no value are left out of the average."
    elif m["kind"] == "rate_after":
        how = ("whole days are compared, so a date on the same day counts as not after" if m["compare"] == "days"
               else "exact times are compared")
        name = f"share of {unit} with {words(m['late'])} after {words(m['due'])}"
        text = (f"The share of {unit} whose {words(m['late'])} is after their {words(m['due'])} ({how}), among the "
                f"{unit} that have both dates. {unit.capitalize()} missing either date are left out of the rate.")
    else:
        name = f"share of {unit} with {words(m['column'])} “{m['value']}”"
        text = (f"The share of {unit} whose {words(m['column'])} is “{m['value']}”, among the {unit} that have a "
                f"value. {unit.capitalize()} with no value are left out of the share.")
    return name, f"{text} The month is set by {by}."


def run(ws, request: dict, cur=None) -> dict:
    """The driver analysis for one request from the panel. Raises DriverError or QueryError."""
    from engine.agents.storyteller import schema_card

    for tid in list(ws.tables):
        if tid not in ws.profiles:
            ws.profile(tid)
    card = schema_card(ws)
    p = _pick(request, card)
    names = ws.names()
    cur = cur or ws.cursor()
    sql = build_sql(p)
    seg_rows = checked_rows(cur, sql["segments"], names, limit=2 * MAX_SEGMENTS + 1)
    if len({r[1] for r in seg_rows}) > MAX_SEGMENTS:
        raise DriverError(f"{words(p['split']['column'])} has more than {MAX_SEGMENTS} values in these months. "
                          "Pick a column with fewer values.")
    tot_rows = checked_rows(cur, sql["totals"], names)
    months = checked_rows(cur, sql["months"], names, limit=5_000)
    per = {p["a"]: "a", p["b"]: "b"}
    segs: dict[str, dict] = {}
    for period, seg, n, num, den in seg_rows:
        segs.setdefault(seg, {"a": None, "b": None})[per[period]] = (int(n), num, int(den))
    totals = {per[r[0]]: (int(r[1]), r[2], int(r[3])) for r in tot_rows}
    for k in ("a", "b"):
        totals.setdefault(k, (0, 0, 0))
    additive = p["measure"]["kind"] in ("count", "sum")
    parts = decompose(additive, segs, totals)
    return _result(p, sql, segs, totals, parts, months, additive, list(names))


def _fmt_value(v: float | None, kind: str, money: bool) -> str:
    if v is None:
        return "–"
    if kind in RATE_KINDS and kind != "average":
        return f"{v * 100:.2f}%"
    if money or kind == "average":
        return f"{v:,.2f}"
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"


def _fmt_change(v: float, kind: str, money: bool) -> str:
    places = 2 if kind in ("rate_after", "rate_equals", "average") or money or not float(v).is_integer() else 0
    if round(v * (100 if kind in ("rate_after", "rate_equals") else 1), places) == 0:
        v = 0.0  # a tiny part reads "0.00", not "-0.00"
    if kind in ("rate_after", "rate_equals"):
        return f"{v * 100:+.2f} points"
    if money or kind == "average":
        return f"{v:+,.2f}"
    return f"{v:+,.0f}" if float(v).is_integer() else f"{v:+,.2f}"


def _result(p, sql, segs, totals, parts, months, additive, table_names) -> dict:
    kind = p["measure"]["kind"]
    money = kind in ("sum", "average") and _money(p["measure"]["column"])
    unit = table_words(p["table"]["name"], table_names)
    name, definition = _definition(p, unit)
    la, lb = _label(p["a"]), _label(p["b"])
    fv = lambda v: _fmt_value(v, kind, money)  # noqa: E731
    fc = lambda v: _fmt_change(v, kind, money)  # noqa: E731
    split_words = words(p["split"]["column"])

    def fig(value, text, formula=None, inputs=None, query="segments", row=None) -> dict:
        return {"value": value, "text": text, "formula": formula, "inputs": inputs or [], "query": query, "row": row}

    rows = []
    for s, v in segs.items():
        x = parts["segments"][s]
        a, b = v.get("a"), v.get("b")
        measured = (lambda t: t[2] if not additive else t[0])
        flags = []
        if not a:
            flags.append(f"only in {lb}")
        if not b:
            flags.append(f"only in {la}")
        if (a and measured(a) < MIN_ROWS) or (b and measured(b) < MIN_ROWS):
            flags.append("few rows")
        seg_row = lambda per, t: {"period": per, "segment": s, "row_count": t[0], "num": t[1], "den": t[2]}  # noqa: E731
        r: dict[str, Any] = {"segment": s, "flags": flags,
                             "rows_a": fig(a[0] if a else 0, f"{a[0] if a else 0:,}", row=seg_row(p["a"], a) if a else None),
                             "rows_b": fig(b[0] if b else 0, f"{b[0] if b else 0:,}", row=seg_row(p["b"], b) if b else None)}
        if additive:
            r["value_a"] = fig(x["value_a"], fv(x["value_a"]), row=seg_row(p["a"], a) if a else None)
            r["value_b"] = fig(x["value_b"], fv(x["value_b"]), row=seg_row(p["b"], b) if b else None)
            r["part"] = fig(x["part"], fc(x["part"]), f"{s} in {lb} − {s} in {la} = {fv(x['value_b'])} − {fv(x['value_a'])}",
                            [f"{s} in {la}: {fv(x['value_a'])}", f"{s} in {lb}: {fv(x['value_b'])}"])
        else:
            def rate(key, label, t, r_):
                if not t or r_ is None:
                    return fig(None, "–")
                formula = (f"sum {t[1]:,.2f} / {t[2]:,} {unit} with a value" if kind == "average"
                           else f"{t[1]:,} / {t[2]:,} measured {unit}")
                return fig(r_, fv(r_), formula, [f"{s} in {label}: {t[0]:,} {unit}, {t[2]:,} measured"],
                           row=seg_row(p[key], t))
            r["rate_a"] = rate("a", la, a, x["rate_a"])
            r["rate_b"] = rate("b", lb, b, x["rate_b"])
            r["weight_a"] = fig(x["weight_a"], f"{x['weight_a'] * 100:.1f}%",
                                f"{a[2] if a else 0:,} / {totals['a'][2]:,} measured rows in {la}")
            r["weight_b"] = fig(x["weight_b"], f"{x['weight_b'] * 100:.1f}%",
                                f"{b[2] if b else 0:,} / {totals['b'][2]:,} measured rows in {lb}")
            if x["rate_a"] is not None and x["rate_b"] is not None:
                rf = (f"({fv(x['rate_b'])} − {fv(x['rate_a'])}) × average share of rows "
                      f"({x['weight_a'] * 100:.2f}% + {x['weight_b'] * 100:.2f}%) / 2")
                mf = (f"({x['weight_b'] * 100:.2f}% − {x['weight_a'] * 100:.2f}%) × (segment average rate "
                      f"{fv((x['rate_a'] + x['rate_b']) / 2)} − overall average rate {fv(parts['mean'])})")
            else:
                one = x["rate_a"] if x["rate_b"] is None else x["rate_b"]
                rf = "no rate in one of the months, so there is no own rate part"
                mf = (f"({x['weight_b'] * 100:.2f}% − {x['weight_a'] * 100:.2f}%) × (its rate {fv(one)} − "
                      f"overall average rate {fv(parts['mean'])})") if one is not None else "no rate in either month"
            r["rate_part"] = fig(x["rate_part"], fc(x["rate_part"]), rf)
            r["mix_part"] = fig(x["mix_part"], fc(x["mix_part"]), mf)
            r["part"] = fig(x["part"], fc(x["part"]), f"own rate part ({fc(x['rate_part'])}) + mix part ({fc(x['mix_part'])})")
        rows.append(r)
    rows.sort(key=lambda r: (-abs(r["part"]["value"]), r["segment"]))

    def tot(per_key, label):
        t = totals[per_key]
        value = parts[f"total_{per_key}"]
        formula = None if additive else (f"{t[1]:,.2f} / {t[2]:,}" if kind == "average" else f"{t[1]:,} / {t[2]:,}")
        return fig(value, fv(value), formula, [f"{label}: {t[0]:,} {unit}, {t[2]:,} measured"], "totals",
                   {"period": p["a" if per_key == "a" else "b"], "row_count": t[0], "num": t[1], "den": t[2]})

    change = parts["change"]
    total = {"a": tot("a", la), "b": tot("b", lb),
             "change": fig(change, fc(change), f"{lb} − {la} = {fv(parts['total_b'])} − {fv(parts['total_a'])}",
                           query="totals")}
    check = {"ok": True,
             "sum_of_parts": fig(parts["sum_of_parts"], fc(parts["sum_of_parts"]), "sum of every segment's part"),
             "total_change": total["change"],
             "difference": parts["difference"],
             "text": "The parts add up to the total change, which comes from a separate query with no split."}
    if not additive:
        check["rate_part"] = fig(parts["rate_part"], fc(parts["rate_part"]), "sum of the segments' own rate parts")
        check["mix_part"] = fig(parts["mix_part"], fc(parts["mix_part"]), "sum of the segments' mix parts")

    notes = [definition]
    several = [r for r in rows if r["segment"] == SEVERAL]
    n_rows = totals["a"][0] + totals["b"][0]
    if several:
        k = several[0]["rows_a"]["value"] + several[0]["rows_b"]["value"]
        notes.append(f"{k:,} of the {n_rows:,} {unit} in the two months have more than one {split_words}. Each is "
                     f"counted once, in “{SEVERAL}”, so no {unit[:-1] if unit.endswith('s') else unit} is counted twice.")
    else:
        notes.append(f"Each {unit[:-1] if unit.endswith('s') else unit} is counted once, in one {split_words}.")
    for special, why in ((NO_MATCH, f"have no matching {table_words(p['split']['table'], table_names)}"),
                         (EMPTY, f"have an empty {split_words}")):
        hit = next((r for r in rows if r["segment"] == special), None)
        if hit:
            k = hit["rows_a"]["value"] + hit["rows_b"]["value"]
            notes.append(f"{k:,} {unit} {why}: they are shown as “{special}”.")
    if not additive:
        left = [(lab, totals[k][0] - totals[k][2]) for k, lab in (("a", la), ("b", lb))]
        if any(n for _, n in left):
            notes.append("Rows the measure cannot use are left out of the rate: "
                         + " and ".join(f"{n:,} {unit} in {lab}" for lab, n in left) + ".")
    few = [r["segment"] for r in rows if "few rows" in r["flags"]]
    if few:
        notes.append(f"{len(few)} {'segment has' if len(few) == 1 else 'segments have'} fewer than {MIN_ROWS} measured "
                     f"rows in a month and {'is' if len(few) == 1 else 'are'} marked “few rows”: their rates can move a "
                     "lot by chance. They are still shown and still counted.")
    warnings = [w for w in (_incomplete(months, p["a"]), _incomplete(months, p["b"])) if w]

    if additive:
        method = (f"The {name} of a month is the sum of the segments. Each segment's part is its value in {lb} minus "
                  f"its value in {la}. The parts add up to the total change.")
    else:
        method = (f"The {name} of a month is the average of the segments' rates, weighted by each segment's share "
                  "of the measured rows. Each segment's part is split in two, and the two add up exactly. Own rate "
                  f"part = (the segment's rate in {lb} − its rate in {la}) × its average share of rows in the two "
                  f"months. Mix part = (its share of rows in {lb} − its share in {la}) × (its average rate in the two "
                  "months − the overall average rate of the two months). A segment with rows in only one month has "
                  "no rate to compare, so all of its part is mix. The parts of all segments add up to the total change.")
    return {"name": name, "definition": definition, "unit": unit, "kind": "additive" if additive else "rate",
            "period_a": {"key": p["a"], "label": la}, "period_b": {"key": p["b"], "label": lb},
            "split": {"table": p["split"]["table"], "column": p["split"]["column"], "words": split_words},
            "total": total, "check": check, "segments": rows, "story": _story(rows, total, check, additive, la, lb),
            "method": method, "notes": notes, "warnings": warnings, "sql": sql, "min_rows": MIN_ROWS}


def _story(rows, total, check, additive, la, lb) -> list[dict]:
    """The summary in words, written by code. Every number is a clickable figure. Never a cause."""
    out: list[dict] = []

    def t(text):
        out.append({"text": text})

    def f(seg_label, figure):
        out.append({"text": figure["text"], "fig": figure, "segment": seg_label})

    change = total["change"]["value"]
    t("From ")
    t(la)
    t(" to ")
    t(lb)
    t(", the measure went from ")
    f(None, total["a"])
    t(" to ")
    f(None, total["b"])
    t(": a change of ")
    f(None, total["change"])
    t(". ")
    moved = [r for r in rows if abs(r["part"]["value"]) > TOLERANCE]
    if abs(change) <= TOLERANCE * max(1.0, abs(total["a"]["value"] or 0)):
        if not moved:
            t("There was no change, and no segment changed.")
            return out
        up = max(moved, key=lambda r: r["part"]["value"])
        down = min(moved, key=lambda r: r["part"]["value"])
        t("The total did not change: segments moved in opposite directions and cancel out. The largest rise was ")
        t(up["segment"] + " (")
        f(up["segment"], up["part"])
        t(") and the largest fall was ")
        t(down["segment"] + " (")
        f(down["segment"], down["part"])
        t(").")
        return out
    sign = 1 if change > 0 else -1
    ranked = sorted((r for r in rows if r["part"]["value"] * sign > 0), key=lambda r: -r["part"]["value"] * sign)
    chosen, cum = [], 0.0
    for r in ranked[:3]:
        chosen.append(r)
        cum += r["part"]["value"]
        if cum * sign >= abs(change) / 2:
            break
    if chosen and cum * sign >= abs(change) / 2:
        t("Most of the change came from ")
        for i, r in enumerate(chosen):
            if i:
                t(" and " if i == len(chosen) - 1 else ", ")
            t(r["segment"] + " (")
            f(r["segment"], r["part"])
            t(")")
        t(".")
    elif ranked:
        t("No one, two or three segments make up most of the change. The largest part came from ")
        t(ranked[0]["segment"] + " (")
        f(ranked[0]["segment"], ranked[0]["part"])
        t(").")
    if not additive:
        t(" Across all segments, ")
        f(None, check["rate_part"])
        t(" came from the segments' own rates changing and ")
        f(None, check["mix_part"])
        t(" from the mix of rows changing.")
    return out


def check_request(body: Any) -> dict:
    """Shape check of a request from the window (the real check is _pick, against the options)."""
    if not isinstance(body, dict):
        raise DriverError("The request is not valid.")
    return body


__all__ = ["DriverError", "QueryError", "options", "run", "decompose", "build_sql", "check_request"]
