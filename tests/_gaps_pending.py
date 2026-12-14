"""Known resilience gaps: each check asserts the behaviour we WANT and fails today.

Not collected by CI or tests/run_all.py (the name does not start with test_).
Each gap is described, with file/line and a proposed fix, in
docs/RESILIENCE.md under "Gaps". When a fix lands, move its check into the
matching tests/test_resilience_*.py file.

Run: python3 tests/_gaps_pending.py   (exit 1 while any gap is open)
"""

import sys
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from promote_snapshot import prepare_candidate  # noqa: E402
from src.data.paths import companies_csv_path  # noqa: E402

open_gaps = 0
checks = 0


def gap(name, cond, detail=""):
    global open_gaps, checks
    checks += 1
    if not cond:
        open_gaps += 1
        print(f"  OPEN  {name}{('  -- ' + detail) if detail else ''}")
    else:
        print(f"  fixed {name}")


LIVE = pd.read_csv(companies_csv_path())

print("=== GAP 1 (medium): a x20 jump in fundamentals on a few companies is published ===")
cand = LIVE.copy()
rows = cand.index[cand["revenue"] > 0][:40]  # ~2% of the universe
cand.loc[rows, "revenue"] = cand.loc[rows, "revenue"] * 20
cleaned, repairs, gate = prepare_candidate(cand, LIVE)
kept = (pd.to_numeric(cleaned.loc[rows, "revenue"]) == pd.to_numeric(LIVE.loc[rows, "revenue"])).all()
gap("x20 revenue vs last good is reverted (or the gate blocks)", kept or not gate.passed,
    f"gate={'PASS' if gate.passed else 'BLOCKED'}, repairs={len(repairs)}")

print(f"\n{checks - open_gaps}/{checks} gap checks fixed; {open_gaps} open")
sys.exit(1 if open_gaps else 0)
