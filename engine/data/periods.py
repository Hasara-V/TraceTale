"""How a query result should be read on a chart: number columns vs IDs, and time periods.

Code decides this, never the AI:
- ID and code columns (order_id, zip_code_prefix, year) are never shown with
  thousands separators, even when they hold numbers.
- Shares (a column named share, rate, ratio... whose values are all between 0
  and 1) are shown as percentages: 0.0811 -> 8.1%. Money (a column named or
  worked out from price, revenue, payment, freight...) has two decimals.
- When the first column holds whole periods (days, weeks, months or years) in
  order, every period between the first and the last is listed. A period with
  no row in the result is a gap: it is never filled in with zero.
- An edge period is marked "may be incomplete" when its value is less than half
  of the next period inward. This is checked from each end, stops at the first
  period that is not marked, and marks at most MAX_EDGE periods per end. A drop
  at the edge may come from data that does not cover the whole period.
"""

from __future__ import annotations

import datetime as dt
import re

from engine.data.text import plural

ID_NAME = re.compile(r"(^|_)(id|code|zip|key|prefix|cep|phone|year|no)$|^(zip|cep|phone)", re.IGNORECASE)
NUMERIC = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT",
           "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL", "REAL")
MAX_EDGE = 3
INCOMPLETE_SHARE = 0.5
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


SHARE_NAME = re.compile(r"(^|_)(share|rate|ratio|pct|percent|percentage|proportion|fraction)(_|$)", re.IGNORECASE)
MONEY_NAME = re.compile(r"price|revenue|sales|payment|paid|freight|amount|cost|value|spend|gmv|income|turnover",
                        re.IGNORECASE)
NOT_MONEY = re.compile(r"installment|count|number|qty|quantity|(^|_)n(_|$)|items|orders|score|rating|days|weight|"
                       r"length|height|width|photos|lenght", re.IGNORECASE)


def _money(name: str) -> bool:
    return bool(MONEY_NAME.search(name)) and not NOT_MONEY.search(name)


def column_kinds(columns: list[str], types: list[str], rows: list[list] | None = None,
                 sources: list[list[str]] | None = None) -> list[str]:
    """'id', 'number', 'money', 'share', 'date' or 'text' for each result column.

    sources: for each column, the table columns it sums, averages or takes the
    minimum or maximum of (sum(price) AS total -> ["price"]), so a total of
    prices is money whatever it is called."""
    out = []
    for i, (c, t) in enumerate(zip(columns, types)):
        if t.startswith(NUMERIC):
            if ID_NAME.search(c):
                out.append("id")
                continue
            values = [r[i] for r in rows or [] if isinstance(r[i], (int, float)) and not isinstance(r[i], bool)]
            src = (sources[i] if sources and i < len(sources) else None) or []
            if SHARE_NAME.search(c) and values and all(0 <= v <= 1 for v in values):
                out.append("share")
            elif _money(c) or (src and all(_money(x) for x in src) and not NOT_MONEY.search(c)):
                out.append("money")
            else:
                out.append("number")
        elif t.startswith(("DATE", "TIMESTAMP")):
            out.append("date")
        else:
            out.append("text")
    return out


def show(v, kind: str | None) -> str:
    """A value as the app shows it: 45,101 / 449,863.60 / 8.1% / codes exactly as stored."""
    if v is None:
        return "(empty)"
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    if kind == "money":
        return f"{v:,.2f}"
    if kind == "share":
        pct = v * 100
        if 0 < pct < 0.1:
            return "<0.1%"
        if 99.9 < pct < 100:
            return ">99.9%"
        return f"{pct:.1f}%"
    if kind == "number":
        if isinstance(v, int) or float(v).is_integer():
            return f"{int(v):,}"
        return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) >= 1 else f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v)


def _as_datetime(v) -> dt.datetime | None:
    if isinstance(v, dt.datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    return None


def unit_of(values: list[dt.datetime]) -> str | None:
    if not values or any(v.time() != dt.time(0) for v in values):
        return None
    if all(v.month == 1 and v.day == 1 for v in values) and len(values) > 1:
        return "year"
    if all(v.day == 1 for v in values) and len(values) > 1:
        return "month"
    if len(set(values)) >= 3 and all(v.weekday() == 0 for v in values):
        return "week"
    return "day"


def label(v: dt.datetime, unit: str | None) -> str:
    if unit == "year":
        return str(v.year)
    if unit == "month":
        return f"{MONTHS[v.month - 1]} {v.year}"
    if unit == "week":
        return f"Week of {v.day} {MONTHS[v.month - 1]} {v.year}"
    if unit == "day":
        return f"{v.day} {MONTHS[v.month - 1]} {v.year}"
    return v.isoformat(sep=" ")


def _next(v: dt.datetime, unit: str) -> dt.datetime:
    if unit == "year":
        return v.replace(year=v.year + 1)
    if unit == "month":
        return v.replace(year=v.year + v.month // 12, month=v.month % 12 + 1)
    return v + dt.timedelta(days=7 if unit == "week" else 1)


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def time_axis(columns: list[str], types: list[str], rows: list[list], *, truncated: bool = False) -> dict | None:
    """The period axis for a result whose first column is a date, or None."""
    if not rows or not types or not types[0].startswith(("DATE", "TIMESTAMP")):
        return None
    values = [_as_datetime(r[0]) for r in rows]
    if any(v is None for v in values):
        return None
    unit = unit_of(values)
    axis = {"unit": unit, "labels": [label(v, unit) for v in values], "periods": None,
            "missing": [], "incomplete": [], "notes": []}
    ordered = all(a < b for a, b in zip(values, values[1:]))
    if unit is None or not ordered:
        return axis
    periods, v = [], values[0]
    while v <= values[-1] and len(periods) <= 10_000:
        periods.append(v)
        v = _next(v, unit)
    if len(periods) > 10_000:
        return axis
    at = {v: i for i, v in enumerate(values)}
    axis["periods"] = [{"label": label(p, unit), "row": at.get(p)} for p in periods]
    axis["missing"] = [label(p, unit) for p in periods if p not in at]
    if axis["missing"]:
        m = axis["missing"]
        shown = _join(m[:12]) + (f" and {len(m) - 12:,} more" if len(m) > 12 else "")
        axis["notes"].append(f"{plural(len(m), unit)} {'has' if len(m) == 1 else 'have'} no rows in the result: "
                             f"{shown}. The chart leaves a gap there and does not count it as zero.")
    series = next((i for i, t in enumerate(types) if i > 0 and t.startswith(NUMERIC)), None)
    if series is not None and len(rows) >= 4:
        nums = [r[series] for r in rows]
        if all(isinstance(n, (int, float)) and n >= 0 for n in nums):
            marked = _edges(nums, range(len(nums))) | (set() if truncated else _edges(nums, range(len(nums) - 1, -1, -1)))
            axis["incomplete"] = [axis["labels"][i] for i in sorted(marked)]
    if axis["incomplete"]:
        inc = axis["incomplete"]
        each = "it is" if len(inc) == 1 else "each is"
        axis["notes"].append(f"{_join(inc)} may be incomplete: {each} less than half of the next {unit} inward. "
                             f"The data may not cover the whole {unit}, so a drop there may not be real.")
    return axis


def _edges(nums: list[float], order: range) -> set[int]:
    idx = list(order)
    marked: set[int] = set()
    for k in range(min(MAX_EDGE, len(idx) - 1)):
        here, inward = nums[idx[k]], nums[idx[k + 1]]
        if inward > 0 and here < INCOMPLETE_SHARE * inward:
            marked.add(idx[k])
        else:
            break
    # Never mark most of the chart: the rule is for a few periods at the ends.
    return marked if len(marked) * 3 < len(nums) else set()
