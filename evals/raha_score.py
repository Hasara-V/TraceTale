"""Score the Cleaner's error detection on the Raha cleaning sets.

A cell is a real error when the dirty file and the clean file disagree there
(exact text; an empty field counts as empty in both). The Cleaner's profile
is run on the dirty file, and its flagged cells are compared with the real
errors. Two scores are reported:

  Score 1  cells flagged by "Likely error" findings only
  Score 2  cells flagged by "Likely error" plus "Worth checking" findings

Only hospital and beers are used while the rules are being built. flights,
movies_1 and rayyan are held out for the final test: this script refuses
them and never opens their folders.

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
        return {**asdict(self), "precision": round(self.precision, 4), "recall": round(self.recall, 4),
                "f1": round(self.f1, 4)}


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


def score_dataset(name: str, root: Path = RAHA) -> dict:
    if name in HELD_OUT:
        raise HeldOutError(f"{name} is held out for the final test and is not opened before then.")
    if name not in ALLOWED:
        raise HeldOutError(f"{name} is not one of the sets allowed now: {', '.join(ALLOWED)}.")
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
    print(f"{'dataset':<10} {'errors':>7}  {'score':<26} {'flagged':>8} {'correct':>8} {'precision':>9} {'recall':>7} {'F1':>6}")
    for r in results:
        for label, key in [("1: Likely error", "score_1_likely_error"), ("2: + Worth checking", "score_2_all_findings")]:
            s = r[key]
            print(f"{r['dataset']:<10} {r['error_cells']:>7,}  {label:<26} {s['flagged']:>8,} {s['correct']:>8,} "
                  f"{s['precision']:>9.1%} {s['recall']:>7.1%} {s['f1']:>6.3f}")
    if args.save:
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        RESULTS.write_text(json.dumps({"commit_before_run": _commit(), "date": time.strftime("%Y-%m-%d"),
                                       "method": "cell-level error detection; exact text; dirty vs clean",
                                       "results": results}, indent=2), encoding="utf-8")
        print(f"saved {RESULTS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
