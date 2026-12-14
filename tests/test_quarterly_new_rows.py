"""A company added this run that the fundamentals pull cannot fill is dropped
before the export (which refuses a row with no as_of_date); it waits for the
next run. Rows that were already live are never touched by this step.

Run: python3 tests/test_quarterly_new_rows.py
"""

import os
import sys
import tempfile
import types
from datetime import date
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

# The fundamentals script imports yfinance at module level; it is faked here.
sys.modules["yfinance"] = types.ModuleType("yfinance")
import refresh_quarterly_fundamentals as quarterly  # noqa: E402
from src.data.export_checks import company_problems  # noqa: E402

failures = 0
checks = 0


def check(name, cond, detail=""):
    global failures, checks
    checks += 1
    if not cond:
        failures += 1
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))


TODAY = date.today().isoformat()
OLD = "2026-09-01"
# OLDCO and STALE were live before this run; NEWGOOD and NEWBAD were just added.
LIVE = pd.DataFrame({
    "symbol": ["OLDCO", "STALE", "NEWGOOD", "NEWBAD"],
    "name": ["Old Co", "Stale Co", "New Good", "New Bad"],
    "revenue": [100.0, 50.0, None, None],
    "as_of_date": [OLD, OLD, None, None],
})
LANDED = {"revenue": 200.0, "as_of_date": TODAY, "data_pull_date": TODAY}
ANSWERS = {"OLDCO": LANDED, "STALE": {}, "NEWGOOD": LANDED, "NEWBAD": {}}


def run_pull(added, limit=None):
    tmp = Path(tempfile.mkdtemp())
    LIVE.to_csv(tmp / "live.csv", index=False)
    (tmp / "added.txt").write_text("".join(f"{s}\n" for s in added))
    asked = []

    def fake_fetch(symbol):
        asked.append(symbol)
        return dict(ANSWERS[symbol])

    quarterly.fetch_fundamentals = fake_fetch
    quarterly.time.sleep = lambda _s: None
    quarterly.FAILURE_RATE_LIMIT = 1.0  # this test is about the drop, not the failure gate
    quarterly.INPUT_FILE = str(tmp / "live.csv")
    quarterly.OUTPUT_CSV = tmp / "snapshot.csv"
    os.environ["DEALSCOPE_ADDED_FILE"] = str(tmp / "added.txt")
    os.environ.pop("DEALSCOPE_LIMIT", None)
    if limit:
        os.environ["DEALSCOPE_LIMIT"] = str(limit)
    quarterly.main()
    return pd.read_csv(tmp / "snapshot.csv"), asked


print("=== Added row with no fundamentals is dropped; export proceeds ===")
out, asked = run_pull(["NEWGOOD", "NEWBAD"])
check("every row was pulled, new ones included", asked == ["OLDCO", "STALE", "NEWGOOD", "NEWBAD"], asked)
check("NEWBAD dropped", "NEWBAD" not in set(out["symbol"]))
check("NEWGOOD kept with fundamentals",
      out.set_index("symbol").at["NEWGOOD", "as_of_date"] == TODAY)
rows = [{"ticker": r.symbol, "name": r.name, "as_of_date": r.as_of_date} for r in out.itertuples()]
check("export check finds no row without as_of_date",
      not [p for p in company_problems(rows, date.today()) if "no as_of_date" in p])

print("=== Pre-existing rows untouched by the drop ===")
by = out.set_index("symbol")
check("OLDCO kept (refreshed)", by.at["OLDCO", "revenue"] == 200.0)
check("STALE kept with its last good values although the pull returned nothing",
      by.at["STALE", "revenue"] == 50.0 and by.at["STALE", "as_of_date"] == OLD)
kept, dropped = quarterly.drop_unfilled_adds(LIVE, ["NEWBAD"])
check("a pre-existing row with no as_of_date is not dropped",
      dropped == ["NEWBAD"] and list(kept["symbol"]) == ["OLDCO", "STALE", "NEWGOOD"])
kept, dropped = quarterly.drop_unfilled_adds(LIVE, [])
check("nothing added this run: nothing dropped", dropped == [] and len(kept) == len(LIVE))

print("=== A test limit cannot skip the new rows at the end of the CSV ===")
_, asked = run_pull(["NEWGOOD", "NEWBAD"], limit=1)
check("limit 1 still pulls the added rows", asked == ["OLDCO", "NEWGOOD", "NEWBAD"], asked)

print("=== No added file (dry run, NSE down): nothing changes ===")
check("missing file reads as nothing added", quarterly.read_added("/nonexistent/added.txt") == [])
check("unset path reads as nothing added", quarterly.read_added(None) == [])

print("=== Workflow wiring ===")
wf = (REPO_ROOT / ".github" / "workflows" / "quarterly_refresh.yml").read_text()
check("updater writes the added list to the runner temp dir",
      '--added-file "$RUNNER_TEMP/universe_added.txt"' in wf)
check("the pull reads the same file",
      "DEALSCOPE_ADDED_FILE: ${{ runner.temp }}/universe_added.txt" in wf)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
