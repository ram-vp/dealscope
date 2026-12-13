"""scripts/update_universe.py: add new NSE companies, remove delisted ones safely.

Fake NSE list and fake Yahoo answers; every case runs on temp copies.

Run: python3 tests/test_update_universe.py
"""

import json
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import update_universe as uu  # noqa: E402

failures = 0
checks = 0


def check(name, cond, detail=""):
    global failures, checks
    checks += 1
    if not cond:
        failures += 1
        print(f"  FAIL  {name}{('  -- ' + detail) if detail else ''}")
    else:
        print(f"  ok    {name}")


BASE = [f"CO{i:04d}" for i in range(1600)]
LIVE_HEADER = "symbol,name,sector,revenue,market_cap"
REMOVED_HEADER = "symbol,name,isin,reason,date_removed"


def nse(symbols, extra=()):
    rows = [{"SYMBOL": s, "NAME OF COMPANY": f"{s} Limited", "SERIES": "EQ",
             "ISIN NUMBER": "INE000000000"} for s in symbols]
    return rows + list(extra)


def setup(live_extra=(), removed=(), state=None):
    tmp = Path(tempfile.mkdtemp())
    live = tmp / "live.csv"
    lines = [LIVE_HEADER] + [f"{s},{s} Limited,Industrials,1000.5,2e9" for s in BASE + list(live_extra)]
    live.write_text("\n".join(lines) + "\n")
    removed_csv = tmp / "removed.csv"
    removed_csv.write_text("\n".join([REMOVED_HEADER] + [f"{s},{s} Ltd,,old reason,2026-12-01" for s in removed]) + "\n")
    state_json = tmp / "missing.json"
    if state is not None:
        state_json.write_text(json.dumps(state))
    return live, removed_csv, state_json


def snapshot(*paths):
    return [p.read_text() if p.exists() else None for p in paths]


def go(paths, nse_rows, priced=(), dry_run=False):
    live, removed_csv, state_json = paths
    asked = []

    def has_price(symbol):
        asked.append(symbol)
        return symbol in priced

    rc = uu.run(live_csv=live, removed_csv=removed_csv, state_json=state_json,
                fetch_nse=lambda: nse_rows, has_price=has_price, dry_run=dry_run, today="2026-12-16")
    return rc, asked


def live_symbols(live):
    return [line.split(",")[0] for line in live.read_text().splitlines()[1:]]


print("=== New EQ companies are added ===")
paths = setup(removed=["OLDGONE"])
before_rows = paths[0].read_text().splitlines()
rows = nse(BASE + ["NEWCO", "OLDGONE", "NEWCO-RE"], extra=[
    {"SYMBOL": "BESERIES", "NAME OF COMPANY": "Be Ltd", "SERIES": "BE", "ISIN NUMBER": "INE111111111"}])
rc, _ = go(paths, rows)
syms = live_symbols(paths[0])
check("exit 0", rc == 0)
check("NEWCO added", "NEWCO" in syms)
check("added row is minimal: symbol and name, rest blank",
      paths[0].read_text().splitlines()[-1] == "NEWCO,NEWCO Limited,,,")
check("removed-list symbol not re-added", "OLDGONE" not in syms)
check("BE series not added", "BESERIES" not in syms)
check("rights entitlement not added", "NEWCO-RE" not in syms)
check("existing rows untouched byte-for-byte", paths[0].read_text().splitlines()[: len(before_rows)] == before_rows)

print("=== Renamed symbol (yahoo alias) counts as present, new name not added ===")
paths = setup(live_extra=["ICICIPRULI"])
rc, _ = go(paths, nse(BASE + ["ICICILIFE"]))
syms = live_symbols(paths[0])
check("ICICIPRULI kept", "ICICIPRULI" in syms)
check("ICICILIFE not added as a duplicate", "ICICILIFE" not in syms)
check("no missing entry for the renamed symbol", not paths[2].exists() or "ICICIPRULI" not in json.loads(paths[2].read_text()))

print("=== First miss only records ===")
paths = setup(live_extra=["GONE"])
rc, asked = go(paths, nse(BASE))
check("exit 0", rc == 0)
check("GONE still live", "GONE" in live_symbols(paths[0]))
check("first-miss date recorded", json.loads(paths[2].read_text()) == {"GONE": "2026-12-16"})
check("Yahoo not asked on a first miss", asked == [])

print("=== Second miss + no Yahoo price removes ===")
paths = setup(live_extra=["GONE"], state={"GONE": "2026-11-16"})
rc, asked = go(paths, nse(BASE))
check("exit 0", rc == 0)
check("Yahoo asked for GONE", asked == ["GONE"])
check("GONE removed from live", "GONE" not in live_symbols(paths[0]))
last = paths[1].read_text().splitlines()[-1]
check("moved to removed list with reason", last == "GONE,GONE Limited,,delisted from NSE,2026-12-16", last)
check("state entry cleared", json.loads(paths[2].read_text()) == {})

print("=== Second miss but still priced keeps ===")
paths = setup(live_extra=["GONE"], state={"GONE": "2026-11-16"})
before_removed = paths[1].read_text()
rc, _ = go(paths, nse(BASE), priced={"GONE"})
check("GONE kept", "GONE" in live_symbols(paths[0]))
check("removed list unchanged", paths[1].read_text() == before_removed)
check("first-miss date kept", json.loads(paths[2].read_text()) == {"GONE": "2026-11-16"})

print("=== Reappearing clears its entry ===")
paths = setup(live_extra=["BACK"], state={"BACK": "2026-11-16"})
rc, asked = go(paths, nse(BASE + ["BACK"]))
check("BACK kept", "BACK" in live_symbols(paths[0]))
check("entry cleared", json.loads(paths[2].read_text()) == {})
check("Yahoo not asked", asked == [])

print("=== More than 5% change aborts ===")
paths = setup(live_extra=["GONE"], state={"GONE": "2026-11-16"})
before = snapshot(*paths)
rc, _ = go(paths, nse(BASE + [f"NEW{i:03d}" for i in range(90)]))
check("exit non-zero", rc != 0)
check("nothing written", snapshot(*paths) == before)
paths = setup()
rc, _ = go(paths, nse(BASE + [f"NEW{i:03d}" for i in range(80)]))
check("exactly 5% (80 of 1600) is allowed", rc == 0 and len(live_symbols(paths[0])) == 1680)

print("=== NSE down = no change ===")
for label, rows in (("download failed", None), ("short list (< 1500 rows)", nse(BASE[:1000]))):
    paths = setup(live_extra=["GONE"], state={"GONE": "2026-11-16"})
    before = snapshot(*paths)
    rc, asked = go(paths, rows)
    check(f"{label}: exit 0", rc == 0)
    check(f"{label}: nothing written", snapshot(*paths) == before)
    check(f"{label}: Yahoo not asked", asked == [])

print("=== --dry-run writes nothing ===")
paths = setup(live_extra=["GONE", "LOST"], state={"GONE": "2026-11-16"})
before = snapshot(*paths)
rc, _ = go(paths, nse(BASE + ["NEWCO"]), dry_run=True)
check("exit 0", rc == 0)
check("nothing written", snapshot(*paths) == before)

print("=== Workflow wiring ===")
wf = (REPO_ROOT / ".github" / "workflows" / "quarterly_refresh.yml").read_text()
check("step runs the script", "scripts/update_universe.py" in wf)
check("runs before the fundamentals pull",
      wf.index("scripts/update_universe.py") < wf.index("python refresh_quarterly_fundamentals.py"))
check("manual dry_run input defaults to true", "dry_run:" in wf and "default: 'true'" in wf)
check("removed list and state are committed with the promotion",
      "data/removed_companies.csv" in wf and "data/universe_missing.json" in wf)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
