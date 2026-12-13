"""Per-company price health: off the site after 30 days, never a reason to stop a run.

A company with no usable market cap for 30 days (Yahoo lost the symbol, or
never had a share count) is marked stale: taken off the site, kept in the CSV
as history, and left out of the daily (10%) and quarterly (25%) circuit
breakers. Nothing is ever given a made-up number.

Run: python3 tests/test_ticker_health.py
"""

import importlib
import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.data import lifecycle  # noqa: E402
from src.data.lifecycle import next_price_health  # noqa: E402
from src.data.loaders import load_companies  # noqa: E402
from src.data.paths import companies_csv_path  # noqa: E402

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


print("=== Status transitions ===")
st = next_price_health("ok", None, None, "fail", "2026-12-01")
check("first failure starts a streak", st == ("ok", "2026-12-01", 1), str(st))
st = next_price_health("ok", "2026-12-01", 20, "fail", "2026-12-30")
check("29 days of failures: still ok", st == ("ok", "2026-12-01", 21), str(st))
st = next_price_health("ok", "2026-12-01", 21, "fail", "2026-12-31")
check("30 days of failures: stale", st == ("stale", "2026-12-01", 22), str(st))
st = next_price_health("new", "2026-12-01", 21, "fail", "2026-12-31")
check("a new listing goes stale the same way", st[0] == "stale", str(st))
st = next_price_health("stale", "2026-12-01", 40, "update", "2027-01-20")
check("a stale company that prices again is back to ok, streak cleared", st == ("ok", None, 0), str(st))
st = next_price_health("ok", "2026-12-01", 3, "update", "2026-12-05")
check("one good price clears a short streak", st == ("ok", None, 0), str(st))
st = next_price_health("ok", None, None, "skip", "2026-12-05")
check("never had a cap and still none: the clock starts too", st == ("ok", "2026-12-05", 1), str(st))
st = next_price_health("ok", None, None, "skip", "2026-12-14", last_good="2026-08-21")
check("no cap since 21 Aug (the N/A four): stale on the first run", st == ("stale", "2026-08-24", 1), str(st))
st = next_price_health("ok", None, None, "fail", "2026-12-14", last_good="2026-09-14")
check("Yahoo lost the symbol after 14 Sep (LYPSAGEMS): stale on the first run", st[0] == "stale" and st[1] == "2026-09-15", str(st))
st = next_price_health("ok", None, None, "fail", "2026-12-14", last_good="2026-12-11")
check("one missed session after a good price: streak starts, not stale", st == ("ok", "2026-12-14", 1), str(st))
st = next_price_health("delisted", None, None, "fail", "2026-12-05")
check("delisted never becomes stale", st[0] == "delisted", str(st))
st = next_price_health("", "garbage", "x", "fail", "2026-12-05")
check("blank status and garbage health cells are treated as a fresh start", st == ("ok", "2026-12-05", 1), str(st))
check("published: ok and new only", [lifecycle.is_published(s) for s in ("ok", "new", "stale", "delisted", None)] == [True, True, False, False, True])
check("breaker counts: not stale, not delisted", [lifecycle.counts_toward_breaker(s) for s in ("ok", "new", "stale", "delisted")] == [True, True, False, False])

print("\n=== Loader publishes ok and new, never stale or delisted ===")
base = pd.read_csv(companies_csv_path()).head(12).copy()
base["status"] = ["ok"] * 9 + ["new", "stale", "delisted"]
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "companies.csv"
    base.to_csv(path, index=False)
    loaded = load_companies(path)
    check("10 of 12 rows loaded", len(loaded) == 10, str(len(loaded)))
    check("the stale and delisted rows are not loaded",
          not {base.iloc[10]["symbol"], base.iloc[11]["symbol"]} & set(loaded["symbol"]))
    check("the new row is loaded", base.iloc[9]["symbol"] in set(loaded["symbol"]))

print("\n=== Daily refresh: stale and delisted stay out of the 10% breaker ===")
rdp = importlib.import_module("refresh_daily_prices")
rdp.REQUEST_DELAY_SECONDS = 0
rdp.last_trading_session = lambda: "2026-12-18"
rdp._ist_now = lambda now=None: pd.Timestamp("2026-12-18 19:00", tz="Asia/Kolkata")


def scenario(n_ok, n_failing_ok, n_failing_stale, n_delisted=0, aged_since=None):
    """Run main() on a synthetic universe; returns (exit code, frame, calls, abort marker)."""
    rows = []
    for i in range(n_ok + n_failing_ok + n_failing_stale + n_delisted):
        if i < n_ok:
            status, kind = "ok", "good"
        elif i < n_ok + n_failing_ok:
            status, kind = "ok", "bad"
        elif i < n_ok + n_failing_ok + n_failing_stale:
            status, kind = "stale", "bad"
        else:
            status, kind = "delisted", "bad"
        rows.append({"symbol": f"T{i:03d}{kind}", "market_cap": 1e10, "market_cap_as_of": "2026-12-17",
                     "price_to_book": 2.0, "status": status,
                     "price_fail_since": aged_since if kind == "bad" and status == "ok" else None,
                     "price_fail_runs": 25 if kind == "bad" and status == "ok" and aged_since else None})
    calls = []

    def fake_fetch(symbol, session_close_on=None, **_):
        calls.append(symbol)
        return (1.01e10, 100.0) if symbol.endswith("good") else (None, None)

    rdp.fetch_price_snapshot = fake_fetch
    with tempfile.TemporaryDirectory() as tmp:
        csv = Path(tmp) / "live.csv"
        pd.DataFrame(rows).to_csv(csv, index=False)
        rdp.companies_csv_path = lambda: csv
        marker = Path(tmp) / "abort"
        os.environ["DEALSCOPE_ABORT_FILE"] = str(marker)
        sys.argv = ["refresh_daily_prices.py"]
        code = 0
        try:
            rdp.main()
        except SystemExit as exc:
            code = exc.code or 0
        finally:
            del os.environ["DEALSCOPE_ABORT_FILE"]
        frame = pd.read_csv(csv)
        abort = marker.read_text().split() if marker.exists() else []
    return code, frame, calls, abort


code, frame, calls, abort = scenario(n_ok=90, n_failing_ok=0, n_failing_stale=10)
check("10 broken symbols already stale: the run publishes", code == 0 and not abort, f"code={code} abort={abort}")
check("stale symbols are still tried (they may come back)", sum(c.endswith("bad") for c in calls) == 10)
check("their last real caps stay in the CSV as history, not invented",
      (frame[frame["symbol"].str.endswith("bad")]["market_cap"] == 1e10).all())
check("their old dates are kept too (never stamped with today's session)",
      (frame[frame["symbol"].str.endswith("bad")]["market_cap_as_of"] == "2026-12-17").all())

code, frame, calls, abort = scenario(n_ok=85, n_failing_ok=15, n_failing_stale=0)
check("15% of normal companies failing still trips the breaker", code == 1, f"code={code}")
check("the trip is recorded for the report job", abort == ["circuit_breaker"], str(abort))
check("a tripped run writes nothing", (frame["market_cap_as_of"] == "2026-12-17").all())

code, frame, calls, abort = scenario(n_ok=88, n_failing_ok=4, n_failing_stale=8)
check("12 failing, 8 of them stale: 4/92 counted, no trip", code == 0 and not abort, f"code={code} abort={abort}")

code, frame, calls, abort = scenario(n_ok=95, n_failing_ok=5, n_failing_stale=0, n_delisted=3)
check("delisted companies are never fetched", not any(c.startswith(("T100", "T101", "T102")) for c in calls), str(calls[-5:]))
check("delisted rows are kept as history", (frame["status"] == "delisted").sum() == 3)

code, frame, calls, abort = scenario(n_ok=95, n_failing_ok=5, n_failing_stale=0, aged_since="2026-11-17")
newly = frame[frame["symbol"].str.endswith("bad")]
check("failing for 31 days (since 17 Nov, session 18 Dec): marked stale", (newly["status"] == "stale").all(), str(newly["status"].tolist()))
check("the streak start is kept", (newly["price_fail_since"] == "2026-11-17").all())
healthy = frame[frame["symbol"].str.endswith("good")]
check("healthy rows carry no streak", healthy["price_fail_since"].isna().all() and healthy["price_fail_runs"].isna().all())
check("healthy rows get today's session", (healthy["market_cap_as_of"] == "2026-12-18").all())

print("\n=== Quarterly pull: stale and delisted stay out of the 25% breaker ===")
with tempfile.TemporaryDirectory() as tmp:
    rows = [{"symbol": f"Q{i:03d}", "status": "stale" if i >= 70 else "ok", "revenue": 1.0} for i in range(100)]
    rows += [{"symbol": "QDEL", "status": "delisted", "revenue": 1.0}]
    src = Path(tmp) / "live.csv"
    pd.DataFrame(rows).to_csv(src, index=False)
    os.environ["DEALSCOPE_INPUT_FILE"] = str(src)
    os.environ["DEALSCOPE_OUTPUT_DIR"] = str(Path(tmp) / "snaps")
    os.environ["DEALSCOPE_ABORT_FILE"] = str(Path(tmp) / "abort")
    sys.modules.pop("refresh_quarterly_fundamentals", None)
    rqf = importlib.import_module("refresh_quarterly_fundamentals")
    rqf.SLEEP_BETWEEN = 0
    fetched = []

    def fake_fundamentals(symbol):
        fetched.append(symbol)
        # 30 stale companies return nothing; every normal one answers.
        return {} if int(symbol[1:]) >= 70 else {"revenue": 2.0, "as_of_date": "2026-12-16"}

    rqf.fetch_fundamentals = fake_fundamentals
    sys.argv = ["refresh_quarterly_fundamentals.py"]
    code = 0
    try:
        rqf.main()
    except SystemExit as exc:
        code = exc.code or 0
    check("30% failing but all stale: the pull is not broken", code == 0, f"code={code}")
    check("the delisted company is never fetched", "QDEL" not in fetched)

    def mostly_broken(symbol):
        fetched.append(symbol)
        return {} if int(symbol[1:]) < 30 else {"revenue": 2.0, "as_of_date": "2026-12-16"}

    rqf.fetch_fundamentals = mostly_broken
    code = 0
    try:
        rqf.main()
    except SystemExit as exc:
        code = exc.code or 0
    check("30 of 70 normal companies failing (43%): broken, recorded", code == 1 and
          (Path(tmp) / "abort").read_text().split() == ["quarterly_pull_broken"], f"code={code}")
    for key in ("DEALSCOPE_INPUT_FILE", "DEALSCOPE_OUTPUT_DIR", "DEALSCOPE_ABORT_FILE"):
        del os.environ[key]

print(f"\n{checks - failures}/{checks} checks passed")
if failures:
    sys.exit(1)
