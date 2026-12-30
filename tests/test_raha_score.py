"""The Raha scorer: correct precision and recall, and held-out sets are never opened."""

import csv
from pathlib import Path

import pytest

from evals.raha_score import HELD_OUT, HeldOutError, Score, score_dataset


def write(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


def test_score_maths():
    s = Score(flagged=4, correct=3, errors=6)
    assert (s.precision, s.recall) == (0.75, 0.5)
    assert round(s.f1, 4) == 0.6
    assert Score(0, 0, 5).precision == 0.0


@pytest.mark.parametrize("name", HELD_OUT)
def test_held_out_sets_are_refused_before_any_file_is_read(name, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr("engine.data.workspace.Workspace.add_file", lambda *a, **k: opened.append(a))
    with pytest.raises(HeldOutError, match="held out"):
        score_dataset(name, root=tmp_path)
    assert opened == []


def test_scores_a_small_known_set(tmp_path):
    clean = [["name", "n"]] + [["Paris", str(i % 3)] for i in range(40)]
    dirty = [list(r) for r in clean]
    dirty[1][1] = "x"        # wrong type: a real error, a likely-error flag
    dirty[2][0] = "paris"    # capitals only: a real error, a likely-error flag
    dirty[3][1] = "7"        # a real error the profile cannot see
    write(tmp_path / "hospital" / "clean.csv", clean)
    write(tmp_path / "hospital" / "dirty.csv", dirty)
    r = score_dataset("hospital", root=tmp_path)
    assert r["error_cells"] == 3
    s1 = r["score_1_likely_error"]
    assert (s1["flagged"], s1["correct"]) == (2, 2)
    assert s1["precision"] == 1.0 and s1["recall"] == 2 / 3 and s1["recall_text"] == "66.7%"
    assert r["score_2_all_findings"]["flagged"] >= 2


def test_percent_text_comes_from_raw_counts():
    s = Score(flagged=1160, correct=1158, errors=4362).to_dict()
    assert s["recall_text"] == "26.5%"  # 1158 / 4362 = 26.547%, not 26.6% from a rounded 0.2655


def test_repair_counts_on_a_small_known_set(tmp_path):
    from evals.raha_score import repair_dataset

    clean = [["id", "name", "n"]] + [[str(i), "Paris", str(i % 3)] for i in range(40)]  # no identical rows
    dirty = [list(r) for r in clean]
    dirty[1][1] = "paris"   # error, the spelling fix repairs it
    dirty[2][2] = "x"       # error; the wrong-type fix empties it, which is not the clean value
    write(tmp_path / "beers" / "clean.csv", clean)
    write(tmp_path / "beers" / "dirty.csv", dirty)
    r = repair_dataset("beers", root=tmp_path)
    likely = r["likely_error_fixes"]
    assert (likely["repaired"], likely["wrong"], likely["damaged"], likely["rows_deleted"]) == (1, 1, 0, 0)


@pytest.mark.parametrize("name", HELD_OUT)
def test_repair_refuses_held_out_sets(name, tmp_path):
    from evals.raha_score import repair_dataset

    with pytest.raises(HeldOutError):
        repair_dataset(name, root=tmp_path)
