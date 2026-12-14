"""Known resilience gaps: each check asserts the behaviour we WANT and fails today.

Not collected by CI or tests/run_all.py (the name does not start with test_).
Each gap is described, with file/line and a proposed fix, in
docs/RESILIENCE.md under "Gaps". When a fix lands, move its check into the
matching tests/test_resilience_*.py file.

Run: python3 tests/_gaps_pending.py   (exit 1 while any gap is open)
"""

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import refresh_daily_prices as rdp  # noqa: E402
import update_universe as uu  # noqa: E402
from promote_snapshot import prepare_candidate  # noqa: E402
from src.data.export_checks import company_problems  # noqa: E402
from src.data.paths import companies_csv_path  # noqa: E402
from src.data.sanitize import sanitize  # noqa: E402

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
SECTOR = {"sector": "Industrials", "industry": "Auto Parts", "status": "ok", "sector_v2": "Industrials"}
LIVE_HEADER = "symbol,name,isin,sector,industry,revenue,market_cap,market_cap_as_of,status"


def nse(symbols):
    return [{"SYMBOL": s, "NAME OF COMPANY": s, "SERIES": "EQ", "ISIN NUMBER": "INE0"} for s in symbols]


def updater(live_symbols, nse_rows):
    tmp = Path(tempfile.mkdtemp())
    live, removed, state = tmp / "live.csv", tmp / "removed.csv", tmp / "missing.json"
    live.write_text("\n".join([LIVE_HEADER] + [f"{s},{s},,Industrials,Auto Parts,1,2e9,2026-12-12,ok"
                                               for s in live_symbols]) + "\n")
    removed.write_text("symbol,name,isin,reason,date_removed\n")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = uu.run(live_csv=live, removed_csv=removed, state_json=state, fetch_nse=lambda: nse_rows,
                    has_price=lambda s: True, dry_run=False, today="2026-12-16",
                    price_new=lambda s, session: 1e9, get_session=lambda: "2026-12-15",
                    get_sector=lambda s: SECTOR)
    symbols = pd.read_csv(live, dtype=str)["symbol"].tolist()
    missing = json.loads(state.read_text()) if state.exists() else {}
    return rc, symbols, missing, out.getvalue()


BASE = [f"CO{i:04d}" for i in range(1600)]

print("=== GAP 1 (medium): a x20 jump in fundamentals on a few companies is published ===")
cand = LIVE.copy()
rows = cand.index[cand["revenue"] > 0][:40]  # ~2% of the universe
cand.loc[rows, "revenue"] = cand.loc[rows, "revenue"] * 20
cleaned, repairs, gate = prepare_candidate(cand, LIVE)
kept = (pd.to_numeric(cleaned.loc[rows, "revenue"]) == pd.to_numeric(LIVE.loc[rows, "revenue"])).all()
gap("x20 revenue vs last good is reverted (or the gate blocks)", kept or not gate.passed,
    f"gate={'PASS' if gate.passed else 'BLOCKED'}, repairs={len(repairs)}")

print("\n=== GAP 2 (medium): a symbol listed twice on NSE is added twice ===")
rc, symbols, _, _ = updater(BASE, nse(BASE + ["NEWCO", "NEWCO"]))
gap("NEWCO added once", symbols.count("NEWCO") == 1, f"added {symbols.count('NEWCO')} times")

print("\n=== GAP 3 (low-medium): EQUITY_L.csv with a renamed SYMBOL column is not detected ===")
renamed = [{"TICKER": r["SYMBOL"], **{k: v for k, v in r.items() if k != "SYMBOL"}} for r in nse(BASE)]
rc, symbols, missing, out = updater(BASE, renamed)
gap("treated as 'NSE list unavailable': nobody marked missing", missing == {}, f"{len(missing)} marked missing")
gap("and says so loudly (::warning:: or ::error::)", "::warning::" in out or "::error::" in out)

print("\n=== GAP 4 (low): NSE unreachable leaves no warning in the run ===")
rc, _, _, out = updater(BASE, None)
gap("NSE unavailable emits a ::warning:: annotation", "::warning::" in out, out.strip()[:80])

print("\n=== GAP 5 (low): updater accepts an empty live CSV as a real universe ===")
rc, symbols, _, _ = updater([], nse(BASE))
gap("header-only live CSV: nothing added, run fails", rc != 0 and symbols == [], f"rc={rc}, added {len(symbols)}")

print("\n=== GAP 6 (low): stale check guesses the date format from the first row ===")
frame = pd.DataFrame({"symbol": ["A", "B"], "name": ["a", "b"],
                      "market_cap_as_of": ["2026-12-31", "2026-12-31 00:00:00"]})
stale, _ = rdp.find_stale(frame, "2027-01-02")
gap("a date-time in market_cap_as_of is not read as 'never priced'", stale.empty, str(stale["symbol"].tolist()))

print("\n=== GAP 7 (low): a zero market cap passes sanitize and the export check ===")
zero = LIVE.head(3).copy()
zero["market_cap"] = 0.0
_, repairs = sanitize(zero)
gap("sanitize treats market_cap == 0 as impossible", "market_cap" in set(repairs["field"]))
gap("export refuses market_cap == 0", company_problems(
    [{"ticker": "A", "name": "A", "as_of_date": "2026-12-01", "market_cap": 0.0}],
    pd.Timestamp("2026-12-14").date()) != [])

print(f"\n{checks - open_gaps}/{checks} gap checks fixed; {open_gaps} open")
sys.exit(1 if open_gaps else 0)
