"""Late scheduled runs: correct prices, no double publish, honest monitoring.

GitHub's `schedule` trigger started the 11:37 UTC daily run 3-17 hours late
in Oct-Dec 2026 (Healthchecks "DOWN" at 23:00 UTC, "UP" when the late run
finished). Run 48714820471 started 11 Dec 04:39 UTC = 10:09 IST, while NSE
was trading, and published Friday's intraday caps as "Prices as of 10 Dec".

Run: python3 tests/test_schedule_resilience.py
"""

import importlib.util
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from refresh_daily_prices import (  # noqa: E402
    _close_on,
    fetch_price_snapshot,
    last_trading_session,
    mid_session_close_date,
)


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


guard = _load("daily_freshness_guard", ".github/scripts/daily_freshness_guard.py")
hc = _load("healthcheck_ping", ".github/scripts/healthcheck_ping.py")
watchdog = _load("watchdog", ".github/scripts/watchdog.py")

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


def ist(y, m, d, hh, mm):
    return pd.Timestamp(datetime(y, m, d, hh, mm)).tz_localize("Asia/Kolkata")


def daily_bars(closes):
    """{'2026-12-10': 1228.0, ...} -> a yfinance-like daily history frame."""
    idx = pd.DatetimeIndex([pd.Timestamp(k) for k in closes]).tz_localize("Asia/Kolkata")
    return pd.DataFrame({"Close": list(closes.values())}, index=idx)


def factory(table, calls):
    """table: {'ABC.NS': (cap, last_price, {day: close} | Exception | None)}"""
    def make(symbol):
        entry = table.get(symbol, (None, None, None))
        cap, price, hist = entry

        def history(**kwargs):
            calls.append((symbol, "history", kwargs))
            if isinstance(hist, Exception):
                raise hist
            return daily_bars(hist or {})

        calls.append((symbol, "fast_info"))
        return SimpleNamespace(fast_info=SimpleNamespace(market_cap=cap, last_price=price), history=history)
    return make


no_sleep = lambda _s: None  # noqa: E731

print("=== mid_session_close_date: only while NSE may be trading ===")
check("Fri 11 Dec 10:09 IST (run 48714820471) -> price at the 10 Dec close",
      mid_session_close_date("2026-12-10", ist(2026, 12, 11, 10, 9)) == date(2026, 12, 10))
check("08:59 IST, before pre-open -> live quote is yesterday's close",
      mid_session_close_date("2026-12-10", ist(2026, 12, 11, 8, 59)) is None)
check("09:00 IST pre-open -> re-base", mid_session_close_date("2026-12-10", ist(2026, 12, 11, 9, 0)) == date(2026, 12, 10))
check("15:29 IST -> re-base", mid_session_close_date("2026-12-10", ist(2026, 12, 11, 15, 29)) == date(2026, 12, 10))
check("run that started 15:10 and is at 15:40: live quote is TODAY's close -> still re-base to 10 Dec",
      mid_session_close_date("2026-12-10", ist(2026, 12, 11, 15, 40)) == date(2026, 12, 10))
check("run that started 08:50 and is at 09:20 -> re-base (market opened mid-run)",
      mid_session_close_date("2026-12-10", ist(2026, 12, 11, 9, 20)) == date(2026, 12, 10))
src = (REPO_ROOT / "refresh_daily_prices.py").read_text()
check("checked per quote, not once per run",
      "fetch_price_snapshot(\n            symbol, session_close_on=mid_session_close_date(session_iso, _ist_now()))" in src)
check("Saturday -> no re-base", mid_session_close_date("2026-12-11", ist(2026, 12, 12, 10, 0)) is None)
check("Thu 07:11 IST (run 48450494342 at 01:41 UTC) -> no re-base",
      mid_session_close_date("2026-12-09", ist(2026, 12, 10, 7, 11)) is None)
check("session already today (run started after the close) -> no re-base", mid_session_close_date("2026-12-11", ist(2026, 12, 11, 18, 0)) is None)
check("missing session -> no re-base", mid_session_close_date(None, ist(2026, 12, 11, 12, 0)) is None)
check("Jan 1 2027 (Friday) 10:00 IST -> 31 Dec close",
      mid_session_close_date("2026-12-31", ist(2027, 1, 1, 10, 0)) == date(2026, 12, 31))

print("=== _close_on picks the bar for the IST calendar day ===")
h = daily_bars({"2026-12-10": 1228.0, "2026-12-11": 1217.8})
check("finds 10 Dec", _close_on(h, date(2026, 12, 10)) == 1228.0)
check("missing day -> None", _close_on(h, date(2026, 12, 9)) is None)
check("empty frame -> None", _close_on(pd.DataFrame(), date(2026, 12, 10)) is None)
utc_idx = pd.DataFrame({"Close": [10.0]}, index=pd.DatetimeIndex([pd.Timestamp("2026-12-09T18:45:00Z")]))
check("UTC timestamp 18:45 on 9 Dec is 10 Dec 00:15 IST", _close_on(utc_idx, date(2026, 12, 10)) == 10.0)
nan_frame = pd.DataFrame({"Close": [float("nan")]}, index=pd.DatetimeIndex([pd.Timestamp("2026-12-10")]).tz_localize("Asia/Kolkata"))
check("NaN close -> None", _close_on(nan_frame, date(2026, 12, 10)) is None)

print("=== fetch_price_snapshot re-bases intraday caps to the session close ===")
calls = []
table = {"INFY.NS": (5.0e12, 1217.8, {"2026-12-10": 1228.0, "2026-12-11": 1217.8})}
cap, price = fetch_price_snapshot("INFY", ticker_factory=factory(table, calls), sleep=no_sleep,
                                  session_close_on=date(2026, 12, 10))
check("cap = live cap x close / live price", abs(cap - 5.0e12 * 1228.0 / 1217.8) < 1, str(cap))
check("price is the session close", price == 1228.0, str(price))
check("history asked with auto_adjust=False (same basis as fast_info)",
      any(c[1] == "history" and c[2].get("auto_adjust") is False for c in calls), str(calls))

calls = []
fetch_price_snapshot("INFY", ticker_factory=factory(table, calls), sleep=no_sleep)
check("outside market hours: no extra history request", not any(c[1] == "history" for c in calls), str(calls))

calls = []
table = {"ABC.NS": (1e9, 50.0, {"2026-12-11": 50.0}), "ABC.BO": (1.1e9, 55.0, {"2026-12-10": 54.0})}
cap, price = fetch_price_snapshot("ABC", ticker_factory=factory(table, calls), sleep=no_sleep,
                                  session_close_on=date(2026, 12, 10))
check("NSE lacks the session bar -> BSE re-based cap used", abs(cap - 1.1e9 * 54.0 / 55.0) < 1, str(cap))

table = {"ABC.NS": (1e9, 50.0, {"2026-12-11": 50.0}), "ABC.BO": (1.1e9, 55.0, {})}
r = fetch_price_snapshot("ABC", ticker_factory=factory(table, []), sleep=no_sleep, session_close_on=date(2026, 12, 10))
check("no session close anywhere -> no cap (row keeps its last good value)", r == (None, None), str(r))

table = {"ABC.NS": (1e9, 50.0, RuntimeError("yahoo down")), "ABC.BO": (1.1e9, 55.0, {"2026-12-10": 54.0})}
r = fetch_price_snapshot("ABC", ticker_factory=factory(table, []), sleep=no_sleep, session_close_on=date(2026, 12, 10))
check("NSE history error -> falls through to BSE", r[0] is not None and abs(r[0] - 1.1e9 * 54.0 / 55.0) < 1, str(r))

table = {"ABC.NS": (1e9, 0.0, {"2026-12-10": 54.0})}
r = fetch_price_snapshot("ABC", ticker_factory=factory(table, []), sleep=no_sleep, session_close_on=date(2026, 12, 10))
check("zero live price cannot divide -> no cap", r[0] is None, str(r))

print("=== freshness guard: later triggers are no-ops ===")
check("same day -> skip", guard.decide("2026-12-11", "2026-12-11")[0] is True)
check("published ahead -> skip", guard.decide("2026-12-12", "2026-12-11")[0] is True)
check("published behind -> run", guard.decide("2026-12-10", "2026-12-11")[0] is False)
check("published unreadable -> run (fail open)", guard.decide(None, "2026-12-11")[0] is False)
check("latest session unknown -> run", guard.decide("2026-12-11", None)[0] is False)
check("garbage -> run", guard.decide("soon", "2026-12-11")[0] is False)
check("year rollover: 31 Dec published, 1 Jan session -> run", guard.decide("2026-12-31", "2027-01-01")[0] is False)

out = REPO_ROOT / "tests" / ".guard_output_test"
try:
    os.environ["GITHUB_OUTPUT"] = str(out)
    guard.write_output(True)
    guard.write_output(False)
    check("writes skip=true/false to GITHUB_OUTPUT", out.read_text() == "skip=true\nskip=false\n", out.read_text())
finally:
    os.environ.pop("GITHUB_OUTPUT", None)
    if out.exists():
        out.unlink()

print("=== healthcheck start ping ===")
check("start -> /start", hc.ping_target("https://hc-ping.example/abc/", "start") == "https://hc-ping.example/abc/start")
check("failure -> /fail", hc.ping_target("https://hc-ping.example/abc", "failure") == "https://hc-ping.example/abc/fail")
check("success -> base URL", hc.ping_target("https://hc-ping.example/abc", "success") == "https://hc-ping.example/abc")
env = {k: v for k, v in os.environ.items() if k not in ("HEALTHCHECKS_URL", "GITHUB_TOKEN")}
p = subprocess.run([sys.executable, str(REPO_ROOT / ".github/scripts/healthcheck_ping.py"), "start"],
                   capture_output=True, text=True, env=env)
check("start with no URL configured exits 0", p.returncode == 0, p.stdout + p.stderr)
env["HEALTHCHECKS_URL"] = "http://127.0.0.1:9/unreachable"
p = subprocess.run([sys.executable, str(REPO_ROOT / ".github/scripts/healthcheck_ping.py"), "start"],
                   capture_output=True, text=True, env=env)
check("unreachable start ping is a warning, not a failed run", p.returncode == 0 and "warning" in p.stdout, p.stdout + p.stderr)

print("=== watchdog dispatches the daily run once it is overdue ===")


def snap(prices, runs):
    return {"meta": {"prices_as_of": prices, "fundamentals_as_of": "2026-11-22"},
            "runs": {"daily": runs, "quarterly": []},
            "workflows": {}, "branches": []}


def wrun(rid, now, hours_ago, status="completed", conclusion="success"):
    return {"id": rid, "event": "schedule", "status": status, "conclusion": conclusion,
            "run_attempt": 1, "created_at": (now - timedelta(hours=hours_ago)).isoformat()}


def dispatched(result):
    return any(a["type"] == "dispatch" and a["workflow"] == "daily_price_refresh.yml" for a in result["actions"])


thu_14 = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
r = watchdog.assess(snap("2026-12-09", [wrun(1, thu_14, 30)]), thu_14)
check("Thu 14:00 UTC, prices still Wed -> dispatch now (not 17 h later)", dispatched(r), str(r))
check("...without opening a health issue (1 day is not yet a problem)", r["problems"] == [], str(r))
thu_12 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
check("Thu 12:00 UTC (run may be in flight) -> wait",
      not dispatched(watchdog.assess(snap("2026-12-09", [wrun(1, thu_12, 28)]), thu_12)))
fri_02 = datetime(2026, 12, 11, 2, 0, tzinfo=timezone.utc)
check("Fri 02:00 UTC, prices still Wed -> dispatch",
      dispatched(watchdog.assess(snap("2026-12-09", [wrun(1, fri_02, 40)]), fri_02)))
check("...but not while a run is in progress",
      not dispatched(watchdog.assess(snap("2026-12-09", [wrun(1, fri_02, 0.5, status="in_progress", conclusion=None)]), fri_02)))
check("...and not inside the 6 h cooldown",
      not dispatched(watchdog.assess(snap("2026-12-09", [wrun(1, fri_02, 3)]), fri_02)))
sat = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
check("Saturday with Friday prices -> nothing", watchdog.assess(snap("2026-12-11", [wrun(1, sat, 20)]), sat)["actions"] == [])
mon_10 = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
check("Monday 10:00 UTC with Friday prices -> nothing",
      watchdog.assess(snap("2026-12-11", [wrun(1, mon_10, 50)]), mon_10)["actions"] == [])
jan1 = datetime(2027, 1, 1, 15, 0, tzinfo=timezone.utc)
check("Fri 1 Jan 2027 15:00 UTC, prices 31 Dec -> dispatch (year rollover)",
      dispatched(watchdog.assess(snap("2026-12-31", [wrun(1, jan1, 27)]), jan1)))

print("=== last_trading_session across the year end ===")
bars = daily_bars({"2026-12-30": 1.0, "2026-12-31": 1.0, "2027-01-01": 1.0})
check("1 Jan 2027 18:00 IST -> 2027-01-01",
      last_trading_session(history_factory=lambda: bars, sleep=no_sleep, now=ist(2027, 1, 1, 18, 0)) == "2027-01-01")
check("1 Jan 2027 10:00 IST (session open) -> 2026-12-31",
      last_trading_session(history_factory=lambda: bars, sleep=no_sleep, now=ist(2027, 1, 1, 10, 0)) == "2026-12-31")

print("=== workflow wiring ===")
wf = (REPO_ROOT / ".github/workflows/daily_price_refresh.yml").read_text()
crons = re.findall(r"cron: '([^']+)'", wf)
check("several schedule slots", len(crons) >= 4, str(crons))
check("no slot at minute 0 (GitHub's busiest)", all(not c.startswith("0 ") for c in crons), str(crons))
check("no slot before the 10:00 UTC close on a weekday",
      all(int(c.split()[1]) >= 10 or c.split()[4] == "2-6" for c in crons), str(crons))
steps = {}
for block in wf.split("\n      - name: ")[1:]:
    steps[block.splitlines()[0].strip()] = block
must_gate = [n for n in steps if any(k in steps[n] for k in (
    "refresh_daily_prices.py", "export_for_frontend.py", "push_frontend_branch.sh",
    "wait_for_frontend_pr.sh", "create-pull-request", "merge_pr_retry.sh", "require_frontend_credentials"))]
check("every refresh/publish step is found", len(must_gate) >= 7, str(must_gate))
for n in must_gate:
    check(f"'{n}' is skipped when the guard says so", "steps.guard.outputs.skip != 'true'" in steps[n])
guard_step = next((b for n, b in steps.items() if "daily_freshness_guard.py" in b), "")
check("guard step has id: guard", "id: guard" in guard_step)
check("guard never runs for smoke tests or forced runs",
      "github.event.inputs.limit == ''" in guard_step and "github.event.inputs.force != 'true'" in guard_step)
check("'Healthcheck start' never fires for a limit smoke test", "github.event.inputs.limit == ''" in steps.get("Healthcheck start", ""))


def report_job(text):
    """The `report` job (success/failure pings and issues since Dec 2026)."""
    return text.split("\n  report:\n", 1)[1] if "\n  report:\n" in text else ""


report = report_job(wf)
check("a report job sends the success/failure pings", "pipeline_alert.py" in report and "HEALTHCHECKS_DAILY_URL" in report)
check("the report job never runs for a limit smoke test", "github.event.inputs.limit == ''" in report.split("\n    steps:")[0])
check("the report job runs whatever the refresh did (always())", "always()" in report.split("\n    steps:")[0])
check("a refresh failure alone can't turn the run red (report job decides)", "continue-on-error: true" in wf.split("\n  report:\n")[0])
check("no other step pings success or failure", "healthcheck_ping.py success" not in wf and "healthcheck_ping.py failure" not in wf)
order = list(steps)
check("start ping comes before the refresh", order.index("Healthcheck start") < order.index("Run daily price refresh"))
check("concurrency group kept (two firings never overlap)", "group: daily-price-refresh" in wf)

print("=== quarterly workflow: smoke tests stay silent ===")
qwf = (REPO_ROOT / ".github/workflows/quarterly_refresh.yml").read_text()
qsteps = {b.splitlines()[0].strip(): b for b in qwf.split("\n      - name: ")[1:]}
check("quarterly 'Healthcheck start' never fires for a limit smoke test", "github.event.inputs.limit == ''" in qsteps.get("Healthcheck start", ""))
qreport = report_job(qwf)
check("quarterly report job never runs for a limit smoke test", "github.event.inputs.limit == ''" in qreport.split("\n    steps:")[0])
check("quarterly report job uses the quarterly ping URL", "HEALTHCHECKS_QUARTERLY_URL" in qreport)
check("a gate block is recorded for the report job", "echo publish_gate >> \"$DEALSCOPE_ABORT_FILE\"" in qwf)
check("quarterly runs monthly on the 16th (no Jan 1 slot any more)", "cron: '23 3 16 * *'" in qwf)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
