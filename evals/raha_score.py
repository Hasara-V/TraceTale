"""Score the Cleaner's error detection on the Raha cleaning sets.

A cell is a real error when the dirty file and the clean file disagree there
(exact text; an empty field counts as empty in both). The Cleaner's profile
is run on the dirty file, and its flagged cells are compared with the real
errors. Two scores are reported:

  Score 1  cells flagged by "Likely error" findings only
  Score 2  cells flagged by "Likely error" plus "Worth checking" findings

Repair scores run the Cleaner's fixes on a copy and compare every cell with
the clean file, twice: with every "Likely error" fix ticked, then with every
available fix ticked. Cells covered by an unticked "Worth checking" finding
stay protected, exactly as in the app. Each changed cell is one of:
  repaired   an error cell changed to the clean value
  wrong      an error cell changed, but not to the clean value
  damaged    a correct cell changed
Deleted rows are counted separately.

Only hospital and beers are used while the rules are being built. flights,
movies_1 and rayyan are held out for the final test: this script refuses
them and never opens their folders.

Percentages are always calculated from the raw counts (never from rounded values).

  .venv\\Scripts\\python -m evals.raha_score [--save]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from engine.data.profile import GROUPS, LIKELY_ERROR, flagged_cells
from engine.data.sources import ROW_ID
from engine.data.sources import quote_ident as q
from engine.data.text import share_text
from engine.data.workspace import Workspace

REPO = Path(__file__).resolve().parent.parent
RAHA = REPO / "data" / "raha"
ALLOWED = ("hospital", "beers")
HELD_OUT = ("flights", "movies_1", "rayyan")
RESULTS = REPO / "evals" / "results" / "raha_detection.json"


class HeldOutError(Exception):
    pass


@dataclass
class Score:
    flagged: int
    correct: int
    errors: int

    @property
    def precision(self) -> float:
        return self.correct / self.flagged if self.flagged else 0.0

    @property
    def recall(self) -> float:
        return self.correct / self.errors if self.errors else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def to_dict(self) -> dict:
        # Ratios are stored unrounded; text is made from the raw counts.
        return {**asdict(self), "precision": self.precision, "recall": self.recall, "f1": self.f1,
                "precision_text": share_text(self.correct, self.flagged),
                "recall_text": share_text(self.correct, self.errors)}


def score(p_flagged: set, errors: set) -> Score:
    return Score(len(p_flagged), len(p_flagged & errors), len(errors))


def real_errors(ws: Workspace, dirty_id: str, clean_id: str) -> set[tuple[int, str]]:
    cur = ws.cursor()
    dcols, ccols = ws.tables[dirty_id].columns, ws.tables[clean_id].columns
    if len(dcols) != len(ccols) or ws.tables[dirty_id].rows != ws.tables[clean_id].rows:
        raise ValueError("dirty and clean files do not have the same shape")
    errors = set()
    for dc, cc in zip(dcols, ccols):  # columns are matched by position: some names differ between the files
        rows = cur.execute(
            f"""SELECT d.{q(ROW_ID)} FROM {q(dirty_id)} d JOIN {q(clean_id)} c ON d.{q(ROW_ID)} = c.{q(ROW_ID)}
                WHERE coalesce(d.{q(dc)}, '') <> coalesce(c.{q(cc)}, '')"""
        ).fetchall()
        errors |= {(r, dc) for (r,) in rows}
    return errors


def check_allowed(name: str) -> None:
    if name in HELD_OUT:
        raise HeldOutError(f"{name} is held out for the final test and is not opened before then.")
    if name not in ALLOWED:
        raise HeldOutError(f"{name} is not one of the sets allowed now: {', '.join(ALLOWED)}.")


def repair_counts(ws: Workspace, dirty_id: str, clean_id: str, cleaned: str) -> dict:
    """Compare the cleaned copy with the clean file, cell by cell, by row number and column position."""
    cur = ws.cursor()
    R = q(ROW_ID)
    repaired = wrong = damaged = 0
    for dc, cc in zip(ws.tables[dirty_id].columns, ws.tables[clean_id].columns):
        d, n, c = f"coalesce(d.{q(dc)}, '')", f"coalesce(n.{q(dc)}, '')", f"coalesce(c.{q(cc)}, '')"
        r, w, x = cur.execute(
            f"""SELECT count(*) FILTER (WHERE {d} <> {c} AND {n} = {c}),
                       count(*) FILTER (WHERE {d} <> {c} AND {n} <> {d} AND {n} <> {c}),
                       count(*) FILTER (WHERE {d} = {c} AND {n} <> {d})
                FROM {q(dirty_id)} d JOIN {q(cleaned)} n ON d.{R} = n.{R} JOIN {q(clean_id)} c ON c.{R} = d.{R}"""
        ).fetchone()
        repaired, wrong, damaged = repaired + r, wrong + w, damaged + x
    deleted = cur.execute(
        f"SELECT count(*) FROM {q(dirty_id)} WHERE {R} NOT IN (SELECT {R} FROM {q(cleaned)})").fetchone()[0]
    return {"repaired": repaired, "wrong": wrong, "damaged": damaged, "rows_deleted": deleted}


def repair_dataset(name: str, root: Path = RAHA) -> dict:
    check_allowed(name)
    folder = root / name
    with tempfile.TemporaryDirectory(prefix="tt-raha-") as tmp:
        ws = Workspace(Path(tmp))
        try:
            [dirty] = ws.add_file(str(folder / "dirty.csv"))
            [clean] = ws.add_file(str(folder / "clean.csv"))
            prof = ws.profile(dirty.id)
            errors = len(real_errors(ws, dirty.id, clean.id))
            runs = {}
            for label, chosen in [
                ("likely_error_fixes", [i.id for i in prof.issues if i.fix and i.group == LIKELY_ERROR]),
                ("all_available_fixes", [i.id for i in prof.issues if i.fix]),
            ]:
                if not chosen:
                    runs[label] = {"ticked": [], "repaired": 0, "wrong": 0, "damaged": 0, "rows_deleted": 0}
                    continue
                result = ws.clean(dirty.id, chosen)
                counts = repair_counts(ws, dirty.id, clean.id, result["candidate"])
                runs[label] = {"ticked": chosen, "cells_changed": result["cells_changed"], **counts,
                               "repaired_text": share_text(counts["repaired"], errors)}
                ws.discard_clean(dirty.id)
        finally:
            ws.close()
    return {"dataset": name, "error_cells": errors, **runs}


def score_dataset(name: str, root: Path = RAHA) -> dict:
    check_allowed(name)
    folder = root / name
    with tempfile.TemporaryDirectory(prefix="tt-raha-") as tmp:
        ws = Workspace(Path(tmp))
        try:
            [dirty] = ws.add_file(str(folder / "dirty.csv"))
            [clean] = ws.add_file(str(folder / "clean.csv"))
            t0 = time.perf_counter()
            ws.profile(dirty.id)
            seconds = time.perf_counter() - t0
            errors = real_errors(ws, dirty.id, clean.id)
            cur = ws.cursor()
            likely = {k for k, g in GROUPS.items() if g == LIKELY_ERROR}
            s1 = score(flagged_cells(cur, dirty.id, likely), errors)
            s2 = score(flagged_cells(cur, dirty.id), errors)
            by_kind = {}
            for kind in GROUPS:
                cells = flagged_cells(cur, dirty.id, {kind})
                if cells:
                    by_kind[kind] = score(cells, errors).to_dict()
        finally:
            ws.close()
    return {"dataset": name, "rows": dirty.rows, "columns": len(dirty.columns),
            "cells": dirty.rows * len(dirty.columns), "error_cells": len(errors),
            "profile_seconds": round(seconds, 2),
            "score_1_likely_error": s1.to_dict(), "score_2_all_findings": s2.to_dict(), "by_kind": by_kind}


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True,
                              text=True, timeout=10).stdout.strip() or None
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("datasets", nargs="*", default=list(ALLOWED))
    ap.add_argument("--save", action="store_true", help=f"write results to {RESULTS.relative_to(REPO)}")
    args = ap.parse_args(argv)
    results = []
    for name in args.datasets:
        try:
            results.append(score_dataset(name))
        except HeldOutError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 2
        results[-1]["repair"] = repair_dataset(name)
    print("DETECTION")
    print(f"{'dataset':<10} {'errors':>7}  {'score':<26} {'flagged':>8} {'correct':>8} {'precision':>9} {'recall':>7} {'F1':>6}")
    for r in results:
        for label, key in [("1: Likely error", "score_1_likely_error"), ("2: + Worth checking", "score_2_all_findings")]:
            s = r[key]
            print(f"{r['dataset']:<10} {r['error_cells']:>7,}  {label:<26} {s['flagged']:>8,} {s['correct']:>8,} "
                  f"{s['precision_text']:>9} {s['recall_text']:>7} {s['f1']:>6.3f}")
    print("REPAIR")
    print(f"{'dataset':<10} {'errors':>7}  {'fixes ticked':<22} {'changed':>8} {'repaired':>9} {'wrong':>6} "
          f"{'damaged':>8} {'deleted rows':>13}")
    for r in results:
        rep = r["repair"]
        for label, key in [("all Likely error", "likely_error_fixes"), ("every available fix", "all_available_fixes")]:
            x = rep[key]
            print(f"{r['dataset']:<10} {rep['error_cells']:>7,}  {label:<22} {x.get('cells_changed', 0):>8,} "
                  f"{x['repaired']:>9,} {x['wrong']:>6,} {x['damaged']:>8,} {x['rows_deleted']:>13,}")
    if args.save:
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        RESULTS.write_text(json.dumps({"commit_before_run": _commit(), "date": time.strftime("%Y-%m-%d"),
                                       "method": "cell-level detection and repair; exact text; dirty vs clean",
                                       "results": results}, indent=2), encoding="utf-8")
        print(f"saved {RESULTS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
