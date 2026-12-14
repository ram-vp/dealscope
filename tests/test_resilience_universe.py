"""Resilience: NSE list changes, duplicates, renames and the company-list guards.

NSE (EQUITY_L.csv) and Yahoo are faked. Each case runs scripts/update_universe.py
on temp copies and checks that the live list is either changed correctly or
left exactly as it was.

See docs/RESILIENCE.md for the full failure-mode table.

Run: python3 tests/test_resilience_universe.py
"""

import io
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import promote_snapshot as ps  # noqa: E402
import update_universe as uu  # noqa: E402
from src.data.export_checks import ExportValidationError, validate_export  # noqa: E402
from src.data.paths import companies_csv_path  # noqa: E402
from src.data.publish_gate import evaluate_gate  # noqa: E402
from src.data.release_guard import check_release  # noqa: E402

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


LIVE_HEADER = "symbol,name,isin,sector,industry,revenue,market_cap,market_cap_as_of,status"
REMOVED_HEADER = "symbol,name,isin,reason,date_removed"
SECTOR = {"sector": "Industrials", "industry": "Auto Parts", "status": "ok", "sector_v2": "Industrials"}


def nse(symbols, series="EQ"):
    return [{"SYMBOL": s, "NAME OF COMPANY": f"{s} Limited", "SERIES": series,
             "ISIN NUMBER": "INE000000000"} for s in symbols]


def setup(symbols, removed=(), state=None):
    tmp = Path(tempfile.mkdtemp())
    live = tmp / "live.csv"
    live.write_text("\n".join([LIVE_HEADER] + [
        f"{s},{s} Limited,INE000000000,Industrials,Auto Parts,100.5,2e9,2026-12-12,ok" for s in symbols]) + "\n")
    removed_csv = tmp / "removed.csv"
    removed_csv.write_text("\n".join([REMOVED_HEADER] + [f"{s},{s} Ltd,,old reason,2026-12-01" for s in removed]) + "\n")
    state_json = tmp / "missing.json"
    if state is not None:
        state_json.write_text(json.dumps(state))
    return live, removed_csv, state_json


def files(paths):
    return [p.read_text() if p.exists() else None for p in paths]


def go(paths, nse_rows, priced=lambda s: True, fetch=None):
    live, removed_csv, state_json = paths
    return uu.run(live_csv=live, removed_csv=removed_csv, state_json=state_json,
                  fetch_nse=fetch or (lambda: nse_rows), has_price=priced, dry_run=False,
                  today="2026-12-16", price_new=lambda s, session: 1e9,
                  get_session=lambda: "2026-12-15", get_sector=lambda s: SECTOR)


def live_symbols(live):
    return pd.read_csv(live, dtype=str)["symbol"].tolist()


BASE = [f"CO{i:04d}" for i in range(1600)]

print("=== NSE EQUITY_L.csv unavailable or short ===")
for label, rows in [("unreachable (None)", None), ("empty file (0 rows)", []),
                    ("1499 rows (< 1500)", nse(BASE[:1499]))]:
    paths = setup(BASE)
    before = files(paths)
    rc = go(paths, rows)
    check(f"{label}: exit 0, nothing written", rc == 0 and files(paths) == before)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fetch_text(text):
    """Run the real fetch_nse_list parser on `text` (no network)."""
    saved = uu.urllib.request.urlopen
    uu.urllib.request.urlopen = lambda *a, **k: FakeResponse(text.encode("utf-8"))
    try:
        return uu.fetch_nse_list()
    finally:
        uu.urllib.request.urlopen = saved


html = "<!DOCTYPE html>\n<html><body>\n<h1>Access Denied</h1>\n</body></html>\n"
rows = fetch_text(html)
paths = setup(BASE)
before = files(paths)
check("HTML error page: parsed as a handful of rows", rows is not None and len(rows) < uu.MIN_NSE_ROWS, str(rows)[:80])
check("HTML error page: exit 0, nothing written", go(paths, rows) == 0 and files(paths) == before)

csv_text = "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, ISIN NUMBER\n" + "".join(
    f"{s},{s} Limited,EQ,01-JAN-2000,10,INE000000000\n" for s in BASE)
rows = fetch_text("﻿" + csv_text)
check("real parser: BOM and padded headers are stripped", rows[0].get("SERIES") == "EQ" and rows[0]["SYMBOL"] == BASE[0])
paths = setup(BASE)
before = files(paths)
check("unchanged NSE list: exit 0, nothing written", go(paths, rows) == 0 and files(paths) == before)

# Renamed column: >= 1500 rows but no SYMBOL key. Nothing is removed on the
# first run (only recorded), and nothing is added. The run stays green and
# every company is marked missing -- see docs/RESILIENCE.md, Gaps.
renamed = [{"TICKER": r["SYMBOL"], **{k: v for k, v in r.items() if k != "SYMBOL"}} for r in nse(BASE)]
paths = setup(BASE)
rc = go(paths, renamed)
missing = json.loads(paths[2].read_text())
check("renamed SYMBOL column: live list unchanged", live_symbols(paths[0]) == BASE)
check("renamed SYMBOL column: removed list unchanged", files(paths)[1].count("\n") == 1)
check("renamed SYMBOL column, run 2, Yahoo still prices them: nothing removed",
      go(paths, renamed) == 0 and live_symbols(paths[0]) == BASE)
check("renamed SYMBOL column, run 2, Yahoo also down: >5% removals -> exit 1, nothing removed",
      go(paths, renamed, priced=lambda s: False) == 1 and live_symbols(paths[0]) == BASE)
check("renamed column today: every company is recorded as missing (silent)", len(missing) == len(BASE) and rc == 0)

no_series = [{k: v for k, v in r.items() if k != "SERIES"} for r in nse(BASE + ["NEWCO"])]
paths = setup(BASE)
check("missing SERIES column: no adds, no removals", go(paths, no_series) == 0 and live_symbols(paths[0]) == BASE)

print("\n=== Duplicate symbols ===")
paths = setup(BASE)
rc = go(paths, nse(BASE + ["CO0001", "CO0002"]))
check("duplicate existing symbols on NSE: nothing added or removed", rc == 0 and live_symbols(paths[0]) == BASE)

LIVE = pd.read_csv(companies_csv_path())
dup = pd.concat([LIVE, LIVE.iloc[[0]]], ignore_index=True)
gate = evaluate_gate(dup, LIVE)
check("duplicate symbol in a candidate -> publish gate BLOCKED",
      not gate.passed and any("duplicate_symbol" in f for f in gate.failures), gate.markdown())
row = {"ticker": "AAA", "name": "A", "as_of_date": "2026-12-01", "sector": "Industrials"}
try:
    validate_export([row, dict(row)], [])
    blocked = False
except ExportValidationError as exc:
    blocked = "duplicated" in str(exc)
check("duplicate ticker in the export -> refused, nothing written", blocked)

print("\n=== Symbol renames and demergers ===")
paths = setup(BASE + ["ICICIPRULI"])
rc = go(paths, nse(BASE + ["ICICILIFE"]))
check("rename with an alias (ICICIPRULI -> ICICILIFE): kept, not re-added, not missing",
      rc == 0 and live_symbols(paths[0]) == BASE + ["ICICIPRULI"] and not paths[2].exists())

paths = setup(BASE + ["OLDNAME"])
rc = go(paths, nse(BASE + ["NEWNAME"]))
state = json.loads(paths[2].read_text())
check("rename without alias, run 1: old recorded missing, kept live",
      "OLDNAME" in live_symbols(paths[0]) and state == {"OLDNAME": "2026-12-16"}, str(state))
check("rename without alias, run 1: new symbol added", "NEWNAME" in live_symbols(paths[0]))
rc = go(paths, nse(BASE + ["NEWNAME"]), priced=lambda s: s != "OLDNAME")
removed = pd.read_csv(paths[1], dtype=str)
check("run 2, old symbol has no Yahoo price: moved to removed list as delisted",
      "OLDNAME" not in live_symbols(paths[0])
      and removed.loc[removed["symbol"] == "OLDNAME", "reason"].tolist() == [uu.DELIST_REASON])
paths = setup(BASE + ["OLDNAME"], state={"OLDNAME": "2026-09-01"})
rc = go(paths, nse(BASE + ["OLDNAME"]))
check("symbol reappears on NSE: its missing entry is cleared", json.loads(paths[2].read_text()) == {})

paths = setup(BASE + ["PARENT"])
rc = go(paths, nse(BASE + ["PARENT", "DEMERGED"]))
check("demerger: parent kept, demerged entity added once",
      live_symbols(paths[0]).count("DEMERGED") == 1 and "PARENT" in live_symbols(paths[0]))

print("\n=== Updater 5% removal guard at 4.9 / 5.0 / 5.1% ===")
UNIVERSE = [f"U{i:04d}" for i in range(1000)]
FILLER = [f"BE{i:04d}" for i in range(1500)]  # keeps NSE >= 1500 rows, never added (series BE)
for gone, expect_rc in [(49, 0), (50, 0), (51, 1)]:
    away = UNIVERSE[:gone]
    paths = setup(UNIVERSE, state={s: "2026-09-01" for s in away})
    before = files(paths)
    rc = go(paths, nse(UNIVERSE[gone:]) + nse(FILLER, series="BE"), priced=lambda s: False)
    if expect_rc == 0:
        check(f"{gone / 10:.1f}% delisted -> removed, exit 0",
              rc == 0 and len(live_symbols(paths[0])) == 1000 - gone, f"rc={rc}")
    else:
        check(f"{gone / 10:.1f}% delisted -> exit 1, nothing written", rc == 1 and files(paths) == before, f"rc={rc}")

print("\n=== Removed companies never come back ===")
paths = setup(BASE, removed=["GONECO"])
rc = go(paths, nse(BASE + ["GONECO"]))
check("updater never re-adds a company on the removed list", rc == 0 and "GONECO" not in live_symbols(paths[0]))

# promote_snapshot.main() drops removed symbols before anything else sees the snapshot.
tmp = Path(tempfile.mkdtemp())
(tmp / "data" / "snapshots").mkdir(parents=True)
removed_list = pd.read_csv(REPO_ROOT / "data" / "removed_companies.csv", dtype=str)
back = removed_list["symbol"].iloc[0]
(tmp / "data" / "removed_companies.csv").write_text(
    (REPO_ROOT / "data" / "removed_companies.csv").read_text())
snap_path = tmp / "data" / "snapshots" / "dealscope_2026-12-14.csv"
snap = pd.concat([LIVE, LIVE.iloc[[0]].assign(symbol=back)], ignore_index=True)
snap.to_csv(snap_path, index=False)
seen = {}


def capture(snapshot, live):
    seen["symbols"] = set(snapshot["symbol"])
    raise SystemExit(99)  # stop before anything is written


saved = (ps.REPO_ROOT, ps.SNAPSHOTS_DIR, ps.prepare_candidate, sys.argv)
ps.REPO_ROOT, ps.SNAPSHOTS_DIR, ps.prepare_candidate = tmp, tmp / "data" / "snapshots", capture
sys.argv = ["promote_snapshot.py", str(snap_path)]
try:
    ps.main()
except SystemExit:
    pass
finally:
    ps.REPO_ROOT, ps.SNAPSHOTS_DIR, ps.prepare_candidate, sys.argv = saved
check(f"promotion drops a removed company ({back}) that a snapshot brought back",
      "symbols" in seen and back not in seen["symbols"] and LIVE["symbol"].iloc[0] in seen["symbols"])
check("no removed company is in the live CSV today", not set(removed_list["symbol"]) & set(LIVE["symbol"]))

print("\n=== Empty or broken live CSV ===")
paths = setup([])
try:
    zero = paths[0]
    zero.write_bytes(b"")
    before = files(paths)
    go(paths, nse(BASE))
    crashed = False
except StopIteration:
    crashed = True
check("zero-byte live CSV: updater crashes (red), writes nothing", crashed and files(paths) == before)

# Header-only live CSV: the updater treats it as a valid (empty) universe and
# adds up to 60 new companies (docs/RESILIENCE.md, Gaps). The release guard
# is the backstop that stops it reaching the site.
paths = setup([])
rc = go(paths, nse(BASE))
check("header-only live CSV: updater adds at most MAX_ADDS_PER_RUN",
      rc == 0 and len(live_symbols(paths[0])) == uu.MAX_ADDS_PER_RUN, str(len(live_symbols(paths[0]))))
check("...and the release guard blocks publishing 2,000 -> 60 companies",
      any("universe_shrink" in p for p in check_release(
          {"universe_size": 60, "prices_as_of": "2026-12-15", "fundamentals_as_of": "2026-12-15"},
          {"universe_size": 2000, "prices_as_of": "2026-12-12", "fundamentals_as_of": "2026-10-01"})))

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
