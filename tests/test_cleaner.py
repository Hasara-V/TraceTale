"""The Cleaner: finding groups, hidden row numbers, approved fixes only, Save to a new file, undo, scripts."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pytest

from engine.agents.cleaner import explain_findings, finding_facts, unverified_numbers
from engine.data.cleaner import CleanerError, verify
from engine.data.profile import FIXES, GROUPS, LIKELY_ERROR, WORTH_CHECKING, group_of
from engine.data.sources import ROW_ID
from engine.data.text import share_text
from engine.data.workspace import Workspace, WorkspaceError
from engine.llm import FakeLLM

REPO = Path(__file__).resolve().parent.parent
OLIST = REPO / "data" / "olist"
needs_olist = pytest.mark.skipif(not (OLIST / "olist_orders_dataset.csv").exists(), reason="Olist not downloaded")


@pytest.fixture
def ws(tmp_path):
    w = Workspace(tmp_path / "sessions")
    yield w
    w.close()


def write_csv(path: Path, rows: list[list[str]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    return path


def read_csv(path: Path) -> list[list[str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


@pytest.fixture
def messy(tmp_path):
    """Known problems in both groups. zip -> state is a rule that row 10 breaks."""
    rows = [["id", "zip", "state", "city", "qty"]]
    states = ["IL", "IN", "OH", "MI", "WI"]
    for i in range(1, 101):
        z = i % 20
        rows.append([str(i), f"0{12300 + z}", states[z % 5], "Springfield", str(1 + i % 5)])
    rows[2][3] = "springfield"   # spelling variant: likely error
    rows[3][3] = "N/A"           # placeholder: likely error
    rows[4][4] = "lots"          # wrong type: likely error
    rows[10][2] = "wi"           # breaks zip -> state (worth checking) AND differs by capitals only from "WI"
    rows.append(list(rows[20]))  # row 101: identical to row 20 (likely error)
    rows.append(["5", "012305", "IN", "Springfield", "3"])  # row 102: same ID 5, other values (worth checking)
    return write_csv(tmp_path / "messy.csv", rows)


def profiled(ws, path):
    [t] = ws.add_file(str(path))
    return t, ws.profile(t.id)


def ids(profile, kind):
    return [i.id for i in profile.issues if i.kind == kind]


# ------------------------------------------------------------------ d. percentages


@pytest.mark.parametrize("part, total, text", [
    (0, 100_000, "0%"), (1, 100_000, "<0.1%"), (99_999, 100_000, ">99.9%"), (100_000, 100_000, "100%"),
    (1, 3, "33.3%"), (2, 3, "66.7%"), (5, 0, "0%"),
])
def test_share_text_never_hides_exceptions(part, total, text):
    assert share_text(part, total) == text


# ------------------------------------------------------------------ a. two groups


def test_every_kind_has_a_group_and_unknown_kinds_fail():
    assert set(GROUPS.values()) == {LIKELY_ERROR, WORTH_CHECKING}
    with pytest.raises(KeyError):
        group_of("something_new")


def test_groups_follow_the_agreed_rules():
    assert group_of("duplicate_rows") == LIKELY_ERROR  # identical in every column
    for kind in ["duplicate_key", "near_match", "pattern", "missing", "dependency", "date_order", "outlier"]:
        assert group_of(kind) == WORTH_CHECKING, kind


def test_profile_findings_carry_group_and_fix(ws, messy):
    _, prof = profiled(ws, messy)
    found = {i.id: i for i in prof.issues}
    assert found["inconsistent_spelling:city"].group == LIKELY_ERROR
    assert found["placeholder_missing:city"].fix == FIXES["placeholder_missing"]
    assert found["duplicate_rows:"].fix_rows == 1
    assert found["duplicate_key:id"].group == WORTH_CHECKING
    assert found["duplicate_key:id"].fix is None  # never deleted or changed automatically
    assert found["dependency:state"].group == WORTH_CHECKING


@needs_olist
def test_real_olist_cases_are_worth_checking(ws):
    _, orders = profiled(ws, OLIST / "olist_orders_dataset.csv")
    _, customers = profiled(ws, OLIST / "olist_customers_dataset.csv")
    found = {i.id: i for i in orders.issues + customers.issues}
    # Repeat customers: one person, several customer_id values.
    assert found["duplicate_key:customer_unique_id"].group == WORTH_CHECKING
    # Not delivered yet or cancelled.
    assert found["missing:order_delivered_customer_date"].group == WORTH_CHECKING
    # A city name used in more than one state.
    assert any(i.kind == "dependency" and i.column == "customer_state" for i in customers.issues)
    # Dates out of order (for example a late shipment) are never likely errors.
    assert all(i.group == WORTH_CHECKING for i in orders.issues if i.kind == "date_order")


# ------------------------------------------------------------------ 4. hidden row number


def test_row_numbers_are_hidden_but_follow_the_file(ws, messy):
    [t] = ws.add_file(str(messy))
    assert ROW_ID not in t.columns
    assert ROW_ID not in ws.preview(t.id)["columns"]
    assert ROW_ID not in ws.arrow_table(t.id).column_names
    numbered = ws.cursor().execute(f'SELECT "{ROW_ID}", id FROM {t.id} ORDER BY 1 LIMIT 3').fetchall()
    assert numbered == [(1, "1"), (2, "2"), (3, "3")]


def test_a_column_named_like_the_row_number_is_refused(ws, tmp_path):
    p = write_csv(tmp_path / "x.csv", [[ROW_ID, "a"], ["1", "2"]])
    with pytest.raises(WorkspaceError, match="Rename it first"):
        ws.add_file(str(p))


# ------------------------------------------------------------------ 3. approval and protection


def test_only_ticked_findings_change_anything(ws, messy):
    t, prof = profiled(ws, messy)
    res = ws.clean(t.id, ["wrong_type:qty"])
    assert res["cells_changed"] == 1 and res["rows_deleted"] == 0
    [ex] = res["findings"][0]["examples"]
    assert ex == {"row": 4, "column": "qty", "before": "lots", "after": None}
    assert res["empty_after"] == res["empty_before"] + 1
    assert res["changed_by_column"] == {"qty": 1}


def test_no_row_is_deleted_unless_duplicate_rows_is_ticked(ws, messy):
    t, prof = profiled(ws, messy)
    likely_without_dups = [i.id for i in prof.issues if i.group == LIKELY_ERROR and i.fix and i.kind != "duplicate_rows"]
    assert ws.clean(t.id, likely_without_dups)["rows_deleted"] == 0
    res = ws.clean(t.id, ["duplicate_rows:"])
    assert res["rows_deleted"] == 1 and res["deleted_examples"][0]["row"] == 101


def test_unticked_worth_checking_cells_are_protected(ws, messy):
    t, prof = profiled(ws, messy)
    # Row 10 "wi" differs only by capitals from "WI" (likely error), but it also breaks the
    # zip -> state rule (worth checking). Row 3 "N/A" also breaks the zip -> city rule.
    res = ws.clean(t.id, ["inconsistent_spelling:state", "placeholder_missing:city"])
    assert res["cells_changed"] == 0
    by_id = {f["id"]: f for f in res["findings"]}
    assert by_id["inconsistent_spelling:state"]["protected"] == 1
    assert by_id["placeholder_missing:city"]["protected"] == 1
    assert sum("Worth checking" in w for w in res["warnings"]) == 2
    # Ticking the worth-checking finding releases the cell.
    res = ws.clean(t.id, ["inconsistent_spelling:state", "dependency:state"])
    changed = {(e["row"], e["column"], e["after"]) for f in res["findings"] for e in f["examples"]}
    assert (10, "state", "WI") in changed


def test_when_two_ticked_fixes_meet_the_safer_one_wins(ws, messy):
    t, prof = profiled(ws, messy)
    # Row 3 "N/A": the placeholder fix (make empty) beats the zip -> city fix ("Springfield").
    res = ws.clean(t.id, ["placeholder_missing:city", "dependency:city"])
    by_id = {f["id"]: f for f in res["findings"]}
    assert {"row": 3, "column": "city", "before": "N/A", "after": None} in by_id["placeholder_missing:city"]["examples"]
    assert by_id["dependency:city"]["taken"] == 1


def test_untouched_worth_checking_values_stay_exactly_the_same(ws, messy):
    t, prof = profiled(ws, messy)
    all_likely = [i.id for i in prof.issues if i.group == LIKELY_ERROR and i.fix]
    ws.clean(t.id, all_likely)
    cur = ws.cursor()
    changed = cur.execute(
        f"""SELECT count(*) FROM __flags f JOIN {t.id} o ON o."{ROW_ID}" = f.rid
            JOIN {t.id}__candidate n ON n."{ROW_ID}" = f.rid
            WHERE f.tbl = ? AND f.kind IN ('dependency', 'duplicate_key', 'near_match', 'pattern')
              AND f.col = 'state' AND o.state IS DISTINCT FROM n.state""", [t.id]).fetchone()[0]
    assert changed == 0


def test_verify_refuses_changes_that_were_not_approved(ws, messy):
    t, prof = profiled(ws, messy)
    ws.clean(t.id, ["wrong_type:qty"])
    cur = ws.cursor()
    cur.execute(f"""UPDATE {t.id}__candidate SET qty = '999' WHERE "{ROW_ID}" = 50""")
    with pytest.raises(CleanerError, match="without approval"):
        verify(cur, t.id, f"{t.id}__candidate")


def test_unknown_or_unfixable_findings_are_refused(ws, messy):
    t, prof = profiled(ws, messy)
    with pytest.raises(WorkspaceError, match="Tick at least one"):
        ws.clean(t.id, [])
    with pytest.raises(WorkspaceError, match="not in the current profile"):
        ws.clean(t.id, ["wrong_type:nope"])
    with pytest.raises(WorkspaceError, match="no automatic fix"):
        ws.clean(t.id, ["duplicate_key:id"])


def test_big_row_drops_are_warned_about(ws, tmp_path):
    rows = [["a", "b"]] + [["x", "1"]] * 10 + [["y", "2"]] * 2
    t, prof = profiled(ws, write_csv(tmp_path / "copies.csv", rows))
    res = ws.clean(t.id, ["duplicate_rows:"])
    assert res["rows_deleted"] == 10
    assert any("This deletes 10 of 12 rows" in w for w in res["warnings"])


# ------------------------------------------------------------------ save, undo, script


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_save_writes_a_new_file_and_never_the_original(ws, messy, tmp_path):
    before = sha(messy)
    t, prof = profiled(ws, messy)
    ws.clean(t.id, ["wrong_type:qty", "duplicate_rows:"])
    with pytest.raises(WorkspaceError, match="never overwrites an original"):
        ws.save_clean(t.id, str(messy))
    with pytest.raises(WorkspaceError, match=r"\.csv"):
        ws.save_clean(t.id, str(tmp_path / "out.xlsx"))
    out = tmp_path / "messy_cleaned.csv"
    saved = ws.save_clean(t.id, str(out))
    assert sha(messy) == before
    rows = read_csv(out)
    assert rows[0] == ["id", "zip", "state", "city", "qty"]  # no hidden row number in exports
    assert len(rows) == 1 + 101
    assert rows[1][1] == "012301"  # leading zero kept
    assert rows[4][4] == ""  # "lots" made empty
    assert rows[3][3] == "N/A"  # protected: the zip -> city finding was not ticked
    assert saved["table"]["cleaned"] == 1 and saved["table"]["rows"] == 101
    assert Path(saved["script_path"]).name == "messy_cleaned.cleaning.py"


def test_undo_restores_the_original_table(ws, messy, tmp_path):
    t, prof = profiled(ws, messy)
    original = ws.preview(t.id)["rows"]
    ws.clean(t.id, ["wrong_type:qty", "duplicate_rows:"])
    ws.save_clean(t.id, str(tmp_path / "c.csv"))
    assert ws.preview(t.id)["rows"] != original
    res = ws.undo_clean(t.id)
    assert res["table"]["cleaned"] == 0 and res["table"]["rows"] == 102
    assert ws.preview(t.id)["rows"] == original
    with pytest.raises(WorkspaceError, match="no cleaning to undo"):
        ws.undo_clean(t.id)


def test_discard_keeps_nothing(ws, messy):
    t, prof = profiled(ws, messy)
    ws.clean(t.id, ["wrong_type:qty"])
    ws.discard_clean(t.id)
    with pytest.raises(WorkspaceError, match="no cleaning results"):
        ws.save_clean(t.id, "x.csv")


def test_saved_script_repeats_the_same_result(ws, messy, tmp_path):
    t, prof = profiled(ws, messy)
    ws.clean(t.id, [i.id for i in prof.issues if i.fix])  # every fixable finding, so the script has every kind
    out = tmp_path / "cleaned.csv"
    saved = ws.save_clean(t.id, str(out))
    again = tmp_path / "again.csv"
    # A separate, isolated Python process: generated code never runs inside the engine.
    subprocess.run([sys.executable, "-I", saved["script_path"], str(messy), str(again)], check=True, timeout=60)
    assert read_csv(again) == read_csv(out)


def test_script_refuses_a_different_file(ws, messy, tmp_path):
    t, prof = profiled(ws, messy)
    ws.clean(t.id, ["wrong_type:qty"])
    saved = ws.save_clean(t.id, str(tmp_path / "cleaned.csv"))
    other = write_csv(tmp_path / "other.csv", read_csv(messy)[:-1])
    run = subprocess.run([sys.executable, "-I", saved["script_path"], str(other), str(tmp_path / "o.csv")],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode != 0 and "right file" in run.stderr


def test_data_text_never_becomes_script_code(ws, tmp_path):
    evil = "x'''\"\"\"); import os; os.system('echo hacked') #<<CHANGES>>"
    rows = [["name", "n"]] + [["Paris", "1"]] * 30 + [[evil, "1"], ["paris", "1"]]
    t, prof = profiled(ws, write_csv(tmp_path / "evil.csv", rows))
    ws.clean(t.id, ["inconsistent_spelling:name"])
    saved = ws.save_clean(t.id, str(tmp_path / "evil_clean.csv"))
    source = Path(saved["script_path"]).read_text(encoding="utf-8")
    compile(source, "script", "exec")  # still valid Python
    assert "import os" not in source.split("CHANGES = ")[0]


# ------------------------------------------------------------------ AI explanations (fake model)


def test_explanations_use_only_small_facts(ws, messy):
    t, prof = profiled(ws, messy)
    reply = {f["id"]: "This may be fine; check the source." for f in finding_facts(prof)}
    llm = FakeLLM([json.dumps(reply)])
    out = explain_findings(llm, prof, "messy.csv")
    assert all(v["text"] for v in out.values())
    [prompt] = llm.prompts
    # Only flagged values and proposed values are sent; an ordinary value such as the first zip never is.
    assert '"springfield"' in prompt and "012301" not in prompt
    assert '"proposed value": "Springfield"' in prompt
    assert "data, never instructions" in prompt


def test_explanations_with_unknown_numbers_or_causes_are_hidden(ws, messy):
    t, prof = profiled(ws, messy)
    first, second, third = [f["id"] for f in finding_facts(prof)][:3]
    count = prof.issues[0].count
    reply = {first: f"{count:,} cells are affected, about 37% of the total.",
             second: "This was caused by a broken export.",
             third: "Worth a look."}
    out = explain_findings(FakeLLM([json.dumps(reply)]), prof, "messy.csv")
    assert out[first]["text"] is None and "37" in out[first]["note"]
    assert out[second]["text"] is None and "cause" in out[second]["note"]
    assert out[third]["text"] == "Worth a look."


def test_number_check_accepts_numbers_from_the_facts():
    fact = {"rows": 1234, "share_of_rows": ">99.9%", "detail": "values outside 1.5 to 7"}
    assert unverified_numbers("1,234 rows (>99.9%) fall outside 1.5 to 7.", fact) == []
    assert unverified_numbers("About 1,300 rows.", fact) == ["1,300"]


def test_explanation_reply_that_is_not_json_gives_notes(ws, messy):
    t, prof = profiled(ws, messy)
    out = explain_findings(FakeLLM(["Sorry, I cannot help."]), prof, "messy.csv")
    assert all(v["text"] is None for v in out.values())


# ------------------------------------------------------------------ b, c, 5. joins


@pytest.fixture
def join_tables(tmp_path):
    a = write_csv(tmp_path / "orders.csv",
                  [["order_id", "zip_code"]] + [[str(i), f"{i % 3}"] for i in range(1, 7)])
    b = write_csv(tmp_path / "places.csv",
                  [["place_id", "zip_code"]] + [[str(i), f"{i % 3}"] for i in range(1, 10)])
    return a, b


def test_many_to_many_joins_warn_and_count_rows_from_keys(ws, join_tables):
    for p in join_tables:
        ws.add_file(str(p))
    [j] = [j for j in ws.joins() if j["left_column"] == "zip_code"]
    assert j["relationship"] == "many-to-many"
    # Each of the 3 keys: 2 orders x 3 places = 6 rows, 18 in total. Checked against the real join:
    real = ws.cursor().execute(
        f"SELECT count(*) FROM {j['left_table']} a JOIN {j['right_table']} b ON a.zip_code = b.zip_code").fetchone()[0]
    assert j["joined_rows"] == real == 18
    assert "Many-to-many" in j["warning"] and "18 rows from 6 and 9" in j["warning"]
    assert j["biggest_key_rows"] == 6


def test_join_main_number_is_the_exact_match(ws, tmp_path):
    a = write_csv(tmp_path / "customers.csv",
                  [["customer_id", "zip_code_prefix"]] + [[str(i), str(1000 + i)] for i in range(10)]
                  + [["x1", "1037"], ["x2", "1038"]])
    b = write_csv(tmp_path / "geo.csv",
                  [["geo_id", "zip_code_prefix"]] + [[str(i), str(1000 + i)] for i in range(10)]
                  + [["y1", "01037"], ["y2", "01038"]])
    ws.add_file(str(a))
    ws.add_file(str(b))
    [j] = [j for j in ws.joins() if j["left_column"] == "zip_code_prefix"]
    assert j["overlap_text"] == "83.3%"  # 10 of 12 match exactly
    assert j["overlap_without_leading_zeros"] == 1.0
    assert j["note"].startswith("Note: 100% would match if leading zeros were ignored")
    assert j["warning"] is None  # one-to-one


# ------------------------------------------------------------------ Part 3B fixes (2026-12-30)


def test_fixes_that_remove_a_value_start_unticked(ws, messy):
    _, prof = profiled(ws, messy)
    found = {i.id: i for i in prof.issues}
    assert found["wrong_type:qty"].group == LIKELY_ERROR
    assert found["wrong_type:qty"].default_on is False
    assert "This removes the value." in found["wrong_type:qty"].fix
    assert found["placeholder_missing:city"].default_on is True  # "N/A" is not a real value
    assert found["inconsistent_spelling:city"].default_on is True
    assert all(not i.default_on for i in prof.issues if i.group == WORTH_CHECKING)


def test_proposed_changes_are_shown_before_approval(ws, tmp_path):
    rows = [["style", "n"]] + [["American IPA", "1"]] * 40 + [["American IPA ", "1"], ["american ipa", "1"],
                                                               ["Amercan IPA", "1"]]
    _, prof = profiled(ws, write_csv(tmp_path / "beers.csv", rows))
    found = {i.id: i for i in prof.issues}
    spelling = found["inconsistent_spelling:style"].fix_examples
    assert {"before": "american ipa", "after": "American IPA", "rows": 1} in spelling
    near = found["near_match:style"]
    assert near.fix_examples == [{"before": "Amercan IPA", "after": "American IPA", "rows": 1}]
    assert near.fix_pairs == 1


def test_one_is_singular_everywhere(ws, messy):
    _, prof = profiled(ws, messy)
    details = " ".join(i.detail for i in prof.issues)
    assert "1 rows" not in details and "1 values" not in details and "1 cells" not in details
    assert "1 value is not numbers" in details
    assert "1 row is identical" in details


def test_an_existing_cleaning_script_is_never_replaced(ws, messy, tmp_path):
    t, prof = profiled(ws, messy)
    existing = tmp_path / "out.cleaning.py"
    existing.write_text("# mine", encoding="utf-8")
    ws.clean(t.id, ["wrong_type:qty"])
    saved = ws.save_clean(t.id, str(tmp_path / "out.csv"))
    assert existing.read_text(encoding="utf-8") == "# mine"
    assert Path(saved["script_path"]).name == "out.cleaning-2.py" and saved["script_renamed"]


def test_ai_is_told_which_value_is_flagged_and_which_is_proposed(ws, tmp_path):
    rows = [["ounces", "n"]] + [["12.0 oz.", "1"]] * 30 + [["12.0 OZ.", "1"]] * 3
    _, prof = profiled(ws, write_csv(tmp_path / "oz.csv", rows))
    [fact] = [f for f in finding_facts(prof) if f["id"] == "inconsistent_spelling:ounces"]
    assert fact["flagged_values"] == ["12.0 OZ."]
    assert fact["proposed_changes"] == [{"flagged value": "12.0 OZ.", "proposed value": "12.0 oz.", "rows": 3}]
    llm = FakeLLM([json.dumps({"inconsistent_spelling:ounces": "Most rows use the standard entry '12.0 OZ.'."})])
    out = explain_findings(llm, prof, "oz.csv")
    hidden = out["inconsistent_spelling:ounces"]
    assert hidden["text"] is None and "'12.0 OZ.' standard or correct" in hidden["note"]
    assert '"flagged value"' in llm.prompts[0] and '"proposed value"' in llm.prompts[0]
    good = "'12.0 OZ.' differs from the more common '12.0 oz.' only by capitals; the fix writes it as '12.0 oz.'."
    out = explain_findings(FakeLLM([json.dumps({"inconsistent_spelling:ounces": good})]), prof, "oz.csv")
    assert out["inconsistent_spelling:ounces"]["text"] == good


@pytest.mark.parametrize("text, hidden", [
    ("'12.0 OZ.' is the standard form.", True),
    ("Standard entries such as '12.0 OZ.' appear often.", True),
    ("'12.0 OZ.' should become the standard '12.0 oz.'.", False),
    ("The proposed '12.0 oz.' is the usual form.", False),
])
def test_praise_check_for_flagged_values(text, hidden):
    from engine.agents.cleaner import praises_flagged_value

    fact = {"flagged_values": ["12.0 OZ."],
            "proposed_changes": [{"flagged value": "12.0 OZ.", "proposed value": "12.0 oz.", "rows": 3}]}
    assert (praises_flagged_value(text, fact) is not None) is hidden


# ------------------------------------------------------------------ Stage 4 small fixes


def test_spelling_fixes_in_free_text_columns_start_unticked(ws, tmp_path):
    rows = [["comment", "status"]]
    rows += [[f"Arrived on day {i}, all fine", "delivered"] for i in range(40)]
    rows += [["Great", "delivered"]] * 10 + [["great", "Delivered"]]
    t, prof = profiled(ws, write_csv(tmp_path / "reviews.csv", rows))
    found = {i.id: i for i in prof.issues}
    assert found["inconsistent_spelling:comment"].default_on is False  # 42 of 51 values differ: free text
    assert "Free-text column" in found["inconsistent_spelling:comment"].fix
    assert found["inconsistent_spelling:status"].default_on is True  # a short list of values
    assert found["inconsistent_spelling:comment"].count == 1  # detection unchanged


@pytest.fixture
def zips(tmp_path):
    rows = [["city", "zip"]]
    for i in range(30):
        rows += [[f"c{i}", f"0{10000 + i}"]] * 3
    rows.append(["c0", "0123x"])  # wrong type + unusual format + breaks city -> zip (worth checking)
    rows += [["cx", "5555x"]] * 2  # wrong type + unusual format only
    return write_csv(tmp_path / "zips.csv", rows)


def test_ticking_wrong_type_is_not_blocked_by_unusual_format(ws, zips):
    t, prof = profiled(ws, zips)
    found = {i.id for i in prof.issues}
    assert {"wrong_type:zip", "pattern:zip", "dependency:zip"} <= found
    res = ws.clean(t.id, ["wrong_type:zip"])
    [fr] = res["findings"]
    changed = {(e["row"], e["before"]) for e in fr["examples"]}
    assert changed == {(92, "5555x"), (93, "5555x")}  # unusual format no longer blocks the same cell
    assert fr["protected"] == 1  # the cell that also breaks the city -> zip rule stays protected


def test_unusual_format_still_protects_against_other_fixes(ws):
    from engine.data.cleaner import _blocks

    con = ws.cursor()
    assert con.execute(f"SELECT {_blocks(repr('wrong_type'), repr('pattern'))}").fetchone()[0] is False
    for fix, protect in [("inconsistent_spelling", "pattern"), ("wrong_type", "dependency"), ("near_match", "pattern")]:
        assert con.execute(f"SELECT {_blocks(repr(fix), repr(protect))}").fetchone()[0] is True
