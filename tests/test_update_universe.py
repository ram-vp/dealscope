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
from src.data.sector_lookup import lookup_sector  # noqa: E402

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
LIVE_HEADER = "symbol,name,sector,industry,revenue,market_cap,market_cap_as_of,status"
REMOVED_HEADER = "symbol,name,isin,reason,date_removed"


def nse(symbols, extra=()):
    rows = [{"SYMBOL": s, "NAME OF COMPANY": f"{s} Limited", "SERIES": "EQ",
             "ISIN NUMBER": "INE000000000"} for s in symbols]
    return rows + list(extra)


def setup(live_extra=(), removed=(), state=None):
    tmp = Path(tempfile.mkdtemp())
    live = tmp / "live.csv"
    lines = [LIVE_HEADER] + [f"{s},{s} Limited,Industrials,Auto Parts,1000.5,2e9,2026-12-12,ok" for s in BASE + list(live_extra)]
    live.write_text("\n".join(lines) + "\n")
    removed_csv = tmp / "removed.csv"
    removed_csv.write_text("\n".join([REMOVED_HEADER] + [f"{s},{s} Ltd,,old reason,2026-12-01" for s in removed]) + "\n")
    state_json = tmp / "missing.json"
    if state is not None:
        state_json.write_text(json.dumps(state))
    return live, removed_csv, state_json


def snapshot(*paths):
    return [p.read_text() if p.exists() else None for p in paths]


SESSION = "2026-12-15"


def no_session():
    raise RuntimeError("Yahoo down")


YAHOO_LABELS = ("Industrials", "Specialty Industrial Machinery")


def go(paths, nse_rows, priced=(), dry_run=False, unpriced_new=(), get_session=lambda: SESSION,
       labels=None, added_file=None):
    """labels: symbol -> fake Yahoo (sector, industry); default YAHOO_LABELS for all."""
    live, removed_csv, state_json = paths
    asked, priced_new = [], []

    def has_price(symbol):
        asked.append(symbol)
        return symbol in priced

    def price_new(symbol, session):
        priced_new.append(symbol)
        return None if symbol in unpriced_new else 1e9

    def get_sector(symbol):
        return lookup_sector(symbol, fetch_labels=lambda s: (labels or {}).get(s, YAHOO_LABELS))

    rc = uu.run(live_csv=live, removed_csv=removed_csv, state_json=state_json,
                fetch_nse=lambda: nse_rows, has_price=has_price, dry_run=dry_run, today="2026-12-16",
                price_new=price_new, get_session=get_session, get_sector=get_sector,
                added_file=added_file)
    go.priced_new = priced_new
    return rc, asked


def live_symbols(live):
    return [line.split(",")[0] for line in live.read_text().splitlines()[1:]]


print("=== New EQ companies are added ===")
paths = setup(removed=["OLDGONE"])
before_rows = paths[0].read_text().splitlines()
rows = nse(BASE + ["NEWCO", "OLDGONE", "NEWCO-RE"], extra=[
    {"SYMBOL": "BESERIES", "NAME OF COMPANY": "Be Ltd", "SERIES": "BE", "ISIN NUMBER": "INE111111111"}])
added_file = paths[0].parent / "added.txt"
rc, _ = go(paths, rows, added_file=added_file)
syms = live_symbols(paths[0])
check("exit 0", rc == 0)
check("NEWCO added", "NEWCO" in syms)
check("added symbols written for the quarterly pull", added_file.read_text() == "NEWCO\n")
check("added row: symbol, name, sector, industry, market cap, its session date, status ok; rest blank",
      paths[0].read_text().splitlines()[-1]
      == f"NEWCO,NEWCO Limited,Industrials,Specialty Industrial Machinery,,1000000000.0,{SESSION},ok",
      paths[0].read_text().splitlines()[-1])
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

print("=== Adds are capped per run and never fail it ===")
paths = setup()
new = [f"NEW{i:03d}" for i in range(61)]
rc, _ = go(paths, nse(BASE + list(reversed(new))))
syms = live_symbols(paths[0])
check("61 new: exit 0", rc == 0)
check("61 new: 60 added", len(syms) == 1660, str(len(syms)))
check("added in symbol order; the last one waits", syms[1600:] == new[:60] and "NEW060" not in syms)
check("pricing stops once 60 are priced", go.priced_new == new[:60])
paths = setup()
rc, _ = go(paths, nse(BASE + [f"NEW{i:03d}" for i in range(243)]))
check("243 new (the real backlog): exit 0, 60 added", rc == 0 and len(live_symbols(paths[0])) == 1660)

print("=== A new company Yahoo can't price is not added ===")
paths = setup()
rc, _ = go(paths, nse(BASE + new), unpriced_new={"NEW000", "NEW005"})
syms = live_symbols(paths[0])
check("exit 0", rc == 0)
check("unpriced ones not added", "NEW000" not in syms and "NEW005" not in syms)
check("next priced ones fill the 60", len(syms) == 1659 and syms[-1] == "NEW060", str(len(syms)))
check("no added row has a blank market cap or date",
      all(line.split(",")[5] and line.split(",")[6] for line in paths[0].read_text().splitlines()[1:]))

print("=== A new company with no mappable Yahoo sector is not added ===")
paths = setup()
rc, _ = go(paths, nse(BASE + [f"NEW{i:03d}" for i in range(70)]), labels={
    "NEW001": (None, None),                      # Yahoo has no sector
    "NEW002": ("Industrials", "Made Up Industry"),  # sector present, industry unmapped
})
syms = live_symbols(paths[0])
check("exit 0", rc == 0)
check("no-sector and unmapped not added", "NEW001" not in syms and "NEW002" not in syms)
check("next classified ones fill the 60", len(syms) == 1660 and syms[-1] == "NEW061", str(len(syms)))
check("every added row has sector, industry and status ok",
      all(line.split(",")[2] and line.split(",")[3] and line.split(",")[7] == "ok"
          for line in paths[0].read_text().splitlines()[1601:]))

print("=== No NSE session date = nothing added, run still passes ===")
paths = setup(live_extra=["GONE"], state={"GONE": "2026-11-16"})
rc, _ = go(paths, nse(BASE + ["NEWCO"]), get_session=no_session)
syms = live_symbols(paths[0])
check("exit 0", rc == 0)
check("NEWCO not added", "NEWCO" not in syms)
check("removal still applied", "GONE" not in syms)

print("=== More than 5% removals aborts ===")
gone = [f"GONE{i:03d}" for i in range(90)]
paths = setup(live_extra=gone, state={s: "2026-11-16" for s in gone})
before = snapshot(*paths)
rc, _ = go(paths, nse(BASE + ["NEWCO"]))
check("90 of 1690 removals: exit non-zero", rc != 0)
check("nothing written (no adds either)", snapshot(*paths) == before)
gone = gone[:84]
paths = setup(live_extra=gone, state={s: "2026-11-16" for s in gone})
rc, _ = go(paths, nse(BASE))
check("84 of 1684 (under 5%) is allowed", rc == 0 and len(live_symbols(paths[0])) == 1600)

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
check("no continue-on-error; failure is carried by an output and failed at the end",
      "continue-on-error" not in wf and "steps.universe.outputs.failed == 'true'" in wf)
check("removed list and state are committed with the promotion",
      "data/removed_companies.csv" in wf and "data/universe_missing.json" in wf)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
