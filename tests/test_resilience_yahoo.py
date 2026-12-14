"""Resilience: Yahoo outages, partial answers, rate limits and garbage values.

Every case is offline: Yahoo is faked through the injection points the
scripts already have (ticker_factory, history/intraday factories, or a
monkeypatched fetch). Each pipeline run works on temp copies and proves two
things: the last good data is left as it was, and the run fails visibly
(non-zero exit) when it should.

See docs/RESILIENCE.md for the full failure-mode table.

Run: python3 tests/test_resilience_yahoo.py
"""

import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

# refresh_quarterly_fundamentals reads these at import time and creates the
# output folder: point both at temp paths before importing it.
_QTMP = Path(tempfile.mkdtemp())
os.environ["DEALSCOPE_OUTPUT_DIR"] = str(_QTMP / "snapshots")
os.environ["DEALSCOPE_INPUT_FILE"] = str(_QTMP / "live.csv")

import refresh_daily_prices as rdp  # noqa: E402
import refresh_quarterly_fundamentals as rqf  # noqa: E402
from promote_snapshot import prepare_candidate  # noqa: E402
from src.data.export_checks import company_problems  # noqa: E402
from src.data.paths import companies_csv_path  # noqa: E402
from src.data.sanitize import sanitize  # noqa: E402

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


SESSION = "2026-12-14"
LAST = "2026-12-11"
REMOVED_HEADER = "symbol,name,isin,reason,date_removed\n"


def live_rows(n=100):
    return pd.DataFrame({
        "symbol": [f"S{i:03d}" for i in range(n)],
        "name": [f"Company {i}" for i in range(n)],
        "market_cap": [1e10 + i * 1e8 for i in range(n)],
        "market_cap_as_of": [LAST] * n,
        "price_to_book": [2.0] * n,
        "status": ["ok"] * n,
    })


def run_daily(frame, answer, session=SESSION):
    """Run refresh_daily_prices.main() on a temp copy. answer(symbol) -> market cap."""
    tmp = Path(tempfile.mkdtemp())
    live = tmp / "live.csv"
    frame.to_csv(live, index=False)
    removed = tmp / "removed.csv"
    removed.write_text(REMOVED_HEADER)
    before = live.read_bytes()

    saved = (rdp.companies_csv_path, rdp.last_trading_session, rdp.fetch_price_snapshot,
             rdp.REQUEST_DELAY_SECONDS, rdp.REMOVED_COMPANIES_CSV, sys.argv)
    rdp.companies_csv_path = lambda: live
    rdp.last_trading_session = session if callable(session) else (lambda: session)
    rdp.fetch_price_snapshot = lambda symbol, session_close_on=None: (answer(symbol), None)
    rdp.REQUEST_DELAY_SECONDS = 0
    rdp.REMOVED_COMPANIES_CSV = removed
    sys.argv = ["refresh_daily_prices.py"]
    code, error = 0, None
    try:
        rdp.main()
    except SystemExit as exc:
        code = exc.code
    except Exception as exc:  # noqa: BLE001 - an uncaught error is a non-zero exit
        code, error = 1, exc
    finally:
        (rdp.companies_csv_path, rdp.last_trading_session, rdp.fetch_price_snapshot,
         rdp.REQUEST_DELAY_SECONDS, rdp.REMOVED_COMPANIES_CSV, sys.argv) = saved
    return code, error, before, live.read_bytes(), live


def healthy(symbol):
    return 1e10 + int(symbol[1:]) * 1e8 * 1.01


print("=== Daily: total Yahoo outage ===")
code, _, before, after, _ = run_daily(live_rows(), lambda s: None)
check("every ticker empty -> exit 1", code == 1, str(code))
check("live CSV byte-for-byte unchanged", before == after)

code, error, before, after, _ = run_daily(
    live_rows(), healthy, session=lambda: (_ for _ in ()).throw(RuntimeError("Nifty unreachable")))
check("Nifty (session date) unreachable -> run raises", code == 1 and isinstance(error, RuntimeError), repr(error))
check("live CSV unchanged when the session date is unknown", before == after)


def broken(*_a, **_k):
    raise ConnectionError("Yahoo down")


slept = []
try:
    rdp.last_trading_session(history_factory=broken, intraday_factory=broken,
                             quote_time_factory=broken, sleep=slept.append,
                             now=pd.Timestamp("2026-12-14 18:00", tz="Asia/Kolkata"))
    raised = False
except RuntimeError:
    raised = True
check("last_trading_session raises rather than inventing a date", raised)
check("it retried the daily bars before giving up", len(slept) == 2, str(slept))

print("\n=== Daily: partial answers (50% of symbols empty) ===")
code, _, before, after, _ = run_daily(live_rows(), lambda s: None if int(s[1:]) % 2 else healthy(s))
check("50% empty -> exit 1", code == 1, str(code))
check("live CSV unchanged", before == after)

print("\n=== Daily: rate limit / 429 / exceptions mid-run ===")
calls = []


class RateLimited:
    def __init__(self, symbol):
        calls.append(symbol)
        raise RuntimeError("429 Client Error: Too Many Requests")


naps = []
cap, price = rdp.fetch_price_snapshot("TCS", ticker_factory=RateLimited, sleep=naps.append)
check("a 429 on every call -> (None, None), never raises", (cap, price) == (None, None))
check("retried on NSE then BSE", calls == ["TCS.NS", "TCS.NS", "TCS.BO", "TCS.BO"], str(calls))
check("backed off between retries", len(naps) == 2, str(naps))

# Rate limited from the 86th symbol on: 15 of 100 fail.
code, _, before, after, _ = run_daily(live_rows(), lambda s: None if int(s[1:]) >= 85 else healthy(s))
check("throttled mid-run (15% failed) -> exit 1", code == 1, str(code))
check("live CSV unchanged", before == after)

print("\n=== Daily: 10% circuit breaker at the line ===")
code, _, _, _, live = run_daily(live_rows(), lambda s: None if int(s[1:]) >= 90 else healthy(s))
check("exactly 10% failed -> publishes (exit 0)", code == 0, str(code))
out = pd.read_csv(live)
check("failed rows keep their last good cap and date",
      (out.loc[90:, "market_cap_as_of"] == LAST).all()
      and (out.loc[90:, "market_cap"] == live_rows().loc[90:, "market_cap"]).all())
check("refreshed rows carry the session date", (out.loc[:89, "market_cap_as_of"] == SESSION).all())

code, _, before, after, _ = run_daily(live_rows(), lambda s: None if int(s[1:]) >= 89 else healthy(s))
check("11% failed -> exit 1, nothing written", code == 1 and before == after, str(code))

print("\n=== Daily: NaN, inf, negative, zero, absurd market caps ===")
for label, value in [("NaN", float("nan")), ("inf", float("inf")), ("-inf", float("-inf")),
                     ("negative", -5e9), ("zero", 0), ("text 'nan'", "nan"), ("text 'Infinity'", "Infinity"),
                     ("x25 jump", 1e10 * 25), ("1/25 crash", 1e10 / 25), ("None", None)]:
    check(f"{label} cap on a priced company is a failure", rdp.classify_price_update(1e10, value) == "fail",
          rdp.classify_price_update(1e10, value))
check("exactly x20 is accepted (line is strictly above 20x)", rdp.classify_price_update(1e10, 2e11) == "update")
check("x20.01 is rejected", rdp.classify_price_update(1e10, 2.001e11) == "fail")
check("never-priced company with garbage stays skipped", rdp.classify_price_update(float("nan"), -1) == "skip")

garbage = {0: float("nan"), 1: float("inf"), 2: -1e9, 3: 0.0, 4: 1e10 * 30}
code, _, _, _, live = run_daily(live_rows(), lambda s: garbage.get(int(s[1:]), healthy(s)))
out = pd.read_csv(live)
base = live_rows()
check("5 garbage rows (5%) -> still publishes", code == 0, str(code))
check("garbage rows keep last good cap, date and P/B",
      (out.loc[:4, "market_cap"] == base.loc[:4, "market_cap"]).all()
      and (out.loc[:4, "market_cap_as_of"] == LAST).all()
      and (out.loc[:4, "price_to_book"] == 2.0).all())
code, _, before, after, _ = run_daily(live_rows(), lambda s: 1e12 if int(s[1:]) < 11 else healthy(s))
check("11% absurd x100 moves trip the breaker, nothing written", code == 1 and before == after, str(code))

print("\n=== Daily: empty live CSV ===")
code, _, before, after, _ = run_daily(live_rows().iloc[0:0], healthy)
check("header-only live CSV -> exit 1 (nothing attempted)", code == 1 and before == after, str(code))
tmp = Path(tempfile.mkdtemp()) / "zero.csv"
tmp.write_bytes(b"")
saved = rdp.companies_csv_path
rdp.companies_csv_path = lambda: tmp
try:
    rdp.main()
    zero_raised = False
except pd.errors.EmptyDataError:
    zero_raised = True
finally:
    rdp.companies_csv_path = saved
check("zero-byte live CSV -> run raises (red), file untouched", zero_raised and tmp.read_bytes() == b"")


print("\n=== Quarterly: fetch_fundamentals on garbage Yahoo payloads ===")


class FakeTicker:
    info_by_symbol = {}

    def __init__(self, yahoo):
        self.symbol = yahoo.split(".")[0]
        self.balance_sheet = pd.DataFrame()

    @property
    def info(self):
        value = FakeTicker.info_by_symbol.get(self.symbol, {})
        if isinstance(value, Exception):
            raise value
        return value


class FakeYF:
    Ticker = FakeTicker


rqf.yf = FakeYF
rqf.fetch_roce = lambda symbol: ("", "not fetched in tests")
rqf.SLEEP_BETWEEN = 0
rqf.time.sleep = lambda *_: None  # fetch_fundamentals backs off with time.sleep

GOOD_INFO = {"totalRevenue": 5e10, "ebitda": 1e10, "totalDebt": 2e9, "ebitdaMargins": 0.2,
             "revenueGrowth": 0.1, "financialCurrency": "INR"}
FakeTicker.info_by_symbol = {
    "GOOD": GOOD_INFO,
    "NANS": {"totalRevenue": float("nan"), "ebitda": float("inf"), "totalDebt": "Infinity",
             "trailingPE": float("-inf"), "financialCurrency": "INR"},
    "EMPTY": {},
    "THROTTLED": RuntimeError("429 Too Many Requests"),
    "BADMARGIN": {**GOOD_INFO, "ebitdaMargins": 3.5},
    "USD": {**GOOD_INFO, "financialCurrency": "USD"},
}
f = rqf.fetch_fundamentals("GOOD")
check("good payload lands with as_of_date", rqf.is_landed(f) and f["revenue"] == 5e10)
f = rqf.fetch_fundamentals("NANS")
check("NaN / inf / 'Infinity' are never written", not any(k in f for k in ("revenue", "ebitda", "total_debt", "trailing_pe")), str(f))
check("...and the ticker does not count as landed", not rqf.is_landed(f))
check("empty dict (Yahoo's throttle answer) is not landed", not rqf.is_landed(rqf.fetch_fundamentals("EMPTY")))
try:
    rqf.fetch_fundamentals("THROTTLED")
    threw = False
except RuntimeError:
    threw = True
check("a 429 on .info raises (main counts it failed)", threw)
f = rqf.fetch_fundamentals("BADMARGIN")
check("350% margin dropped with its EBITDA, keeps last good", "ebitda_margin_pct" not in f and "ebitda" not in f, str(f))
f = rqf.fetch_fundamentals("USD")
check("USD-reported payload writes no currency fields", "revenue" not in f and f["currency_flag"] == "USD_REPORTED")


def run_quarterly(n, answer):
    """refresh_quarterly_fundamentals.main() on n fake companies."""
    tmp = Path(tempfile.mkdtemp())
    live = tmp / "live.csv"
    frame = pd.DataFrame({"symbol": [f"Q{i:03d}" for i in range(n)], "revenue": [1e9] * n,
                          "as_of_date": ["2026-10-01"] * n, "status": ["ok"] * n})
    frame.to_csv(live, index=False)
    out_csv = tmp / "snapshots" / "dealscope_2026-12-14.csv"
    out_csv.parent.mkdir()
    FakeTicker.info_by_symbol = {s: answer(i) for i, s in enumerate(frame["symbol"])}
    saved = (rqf.INPUT_FILE, rqf.OUTPUT_CSV)
    rqf.INPUT_FILE, rqf.OUTPUT_CSV = str(live), out_csv
    os.environ.pop("DEALSCOPE_LIMIT", None)
    os.environ.pop("DEALSCOPE_ADDED_FILE", None)
    code = 0
    try:
        rqf.main()
    except SystemExit as exc:
        code = exc.code
    finally:
        rqf.INPUT_FILE, rqf.OUTPUT_CSV = saved
    return code, out_csv, live


print("\n=== Quarterly: outage, partial, throttling and the 25% breaker ===")
code, out_csv, _ = run_quarterly(40, lambda i: RuntimeError("Yahoo down"))
check("total outage -> exit 1", code == 1, str(code))
check("no snapshot written (nothing to promote)", not out_csv.exists())
code, out_csv, _ = run_quarterly(40, lambda i: {} if i % 2 else GOOD_INFO)
check("50% empty -> exit 1, no snapshot", code == 1 and not out_csv.exists(), str(code))
code, out_csv, _ = run_quarterly(40, lambda i: GOOD_INFO if i < 30 else RuntimeError("429"))
check("429 from the 31st ticker on (25%) -> at the line, snapshot written", code == 0 and out_csv.exists(), str(code))
code, out_csv, _ = run_quarterly(40, lambda i: GOOD_INFO if i < 29 else RuntimeError("429"))
check("27.5% failed -> exit 1, no snapshot", code == 1 and not out_csv.exists(), str(code))
check("breaker: 25% publishes, 26% does not",
      not rqf.pull_is_broken(25, 100) and rqf.pull_is_broken(26, 100) and rqf.pull_is_broken(0, 0))

code, out_csv, live = run_quarterly(40, lambda i: GOOD_INFO if i < 35 else {})
snap = pd.read_csv(out_csv)
check("failed tickers keep last good values byte-for-byte",
      (snap.loc[35:, "revenue"] == 1e9).all() and (snap.loc[35:, "as_of_date"] == "2026-10-01").all())
check("live input never written by the quarterly pull", pd.read_csv(live)["revenue"].eq(1e9).all())

print("\n=== Quarterly: impossible values are repaired, then the gate blocks a broken feed ===")
LIVE = pd.read_csv(companies_csv_path())
cand = LIVE.copy()
cand.loc[cand.index[:3], "revenue"] = [-5e9, float("inf"), "n/a"]
cand.loc[cand.index[3], "insider_holding_pct"] = 140.0
cleaned, repairs = sanitize(cand, live=LIVE)
check("negative / inf / text revenue and >100% holding repaired", repairs["symbol"].nunique() == 4,
      repairs.to_string())
check("repaired to the live last-good value, never invented",
      pd.to_numeric(cleaned.loc[cand.index[:3], "revenue"]).tolist()
      == pd.to_numeric(LIVE.loc[LIVE.index[:3], "revenue"]).tolist())
_, _, gate = prepare_candidate(cand, LIVE)
check("4 repaired rows: gate still passes", gate.passed, gate.markdown())

bad = LIVE.copy()
n_bad = int(len(bad) * 0.06) + 1
bad["revenue"] = bad["revenue"].astype(object)
bad.loc[bad.index[:n_bad], "revenue"] = -1.0
_, repairs, gate = prepare_candidate(bad, LIVE)
check(f"negative revenue on {n_bad} rows (>5%) -> gate BLOCKED", not gate.passed
      and any("repair_share" in x for x in gate.failures), gate.markdown())

# A zero/garbage cap cannot reach a snapshot: the quarterly pull never fetches
# market_cap, and promotion takes the live (daily-classified) cap whenever it is
# dated on or after the snapshot's. sanitize and the export also refuse 0 (Gap 7, fixed).
zero = LIVE.head(3).copy()
zero["market_cap"] = 0.0
_, repairs = sanitize(zero)
check("sanitize treats market_cap == 0 as impossible", "market_cap" in set(repairs["field"]), repairs.to_string())
check("export refuses market_cap == 0", company_problems(
    [{"ticker": "A", "name": "A", "as_of_date": "2026-12-01", "market_cap": 0.0}],
    pd.Timestamp("2026-12-14").date()) != [])
check("quarterly pull never writes market_cap", "market_cap" not in rqf.INFO_CORE)
zeroed = LIVE.copy()
zeroed["market_cap"] = 0.0
merged, _, gate = prepare_candidate(zeroed, LIVE)
dated = LIVE["market_cap_as_of"].notna() & LIVE["market_cap"].notna()
check("promotion restores the live cap over a zeroed snapshot cap",
      (merged.loc[dated, "market_cap"] == LIVE.loc[dated, "market_cap"]).all() and gate.passed, gate.markdown())

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
