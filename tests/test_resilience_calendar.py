"""Resilience: holidays, weekends, year rollover and the stale-removal guard.

A holiday or weekend run must publish nothing new and stay green; dates must
compare correctly across 31 Dec -> 2 Jan; the daily stale removal (#159) must
stop at 5% of the universe. Yahoo is faked through the factories
last_trading_session already takes.

See docs/RESILIENCE.md for the full failure-mode table.

Run: python3 tests/test_resilience_calendar.py
"""

import importlib.util
import sys
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import refresh_daily_prices as rdp  # noqa: E402
from promote_snapshot import merge_live_prices  # noqa: E402
from src.data.export_checks import company_problems  # noqa: E402
from src.data.publish_gate import evaluate_gate  # noqa: E402
from src.data.release_guard import check_release  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "daily_freshness_guard", REPO_ROOT / ".github" / "scripts" / "daily_freshness_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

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


IST = "Asia/Kolkata"


def nifty(days):
    """Fake ^NSEI daily bars: one bar per trading day."""
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz=IST) for d in days])
    return pd.DataFrame({"Close": [24000.0 + i for i in range(len(days))]}, index=idx)


def session(days, now, intraday=()):
    return rdp.last_trading_session(
        history_factory=lambda: nifty(days),
        intraday_factory=lambda: nifty(intraday),
        quote_time_factory=lambda: None,
        sleep=lambda *_: None,
        now=pd.Timestamp(now, tz=IST))


WEEK = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]

print("=== Weekends and market holidays ===")
check("Saturday run -> Friday's session", session(WEEK, "2026-12-12 10:00") == "2026-12-11")
check("Sunday run -> Friday's session", session(WEEK, "2026-12-13 18:00") == "2026-12-11")
holiday_week = [d for d in WEEK if d != "2026-12-09"]
check("weekday holiday (no Nifty bar) -> previous session",
      session(holiday_week[:2], "2026-12-09 18:00") == "2026-12-08")
check("today before the 15:30 close -> yesterday, not today",
      session(WEEK, "2026-12-11 14:00", intraday=["2026-12-11"]) == "2026-12-10")
check("today after the close -> today", session(WEEK, "2026-12-11 16:00") == "2026-12-11")

for published, latest, want in [("2026-12-11", "2026-12-11", True), ("2026-12-12", "2026-12-11", True),
                                 ("2026-12-10", "2026-12-11", False), (None, "2026-12-11", False),
                                 ("2026-12-11", None, False), ("garbage", "2026-12-11", False)]:
    skip, why = guard.decide(published, latest)
    check(f"freshness guard: published {published}, latest {latest} -> skip={want}", skip is want, why)

daily_wf = (REPO_ROOT / ".github" / "workflows" / "daily_price_refresh.yml").read_text()
check("daily cron slots are weekday-only (Mon-Fri, or Tue-Sat for the 00:57 UTC catch-up)",
      all(line.strip().endswith(("1-5'", "2-6'")) for line in daily_wf.splitlines() if "- cron:" in line))
check("a guard-skipped run still pings Healthchecks success (green)",
      "steps.guard.outputs.skip != 'true'" in daily_wf and "if: ${{ success() && github.event.inputs.limit == '' }}" in daily_wf)

# Forced run on a holiday: same session as the live data -> same dates; the
# release guard lets an unchanged date through (no regression, no error).
meta = {"prices_as_of": "2026-12-11", "fundamentals_as_of": "2026-10-01", "universe_size": 2000}
check("holiday re-run with unchanged dates passes the release guard", check_release(dict(meta), meta) == [])
check("mid-session re-basing is off at weekends",
      rdp.mid_session_close_date("2026-12-11", pd.Timestamp("2026-12-12 11:00", tz=IST)) is None)

print("\n=== Year rollover (2026-12-31 -> 2027-01-02) ===")
YE = ["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"]
check("Saturday 2 Jan 2027 -> Friday 1 Jan 2027", session(YE, "2027-01-02 09:00") == "2027-01-01")
check("Monday 4 Jan before the close -> 1 Jan (last year's bars too)",
      session(YE, "2027-01-04 10:00") == "2027-01-01")
check("1 Jan at 10:00 IST re-bases to the 31 Dec close",
      rdp.mid_session_close_date("2026-12-31", pd.Timestamp("2027-01-01 10:00", tz=IST)) == date(2026, 12, 31))

for published, latest, want in [("2026-12-31", "2027-01-01", False), ("2027-01-01", "2026-12-31", True)]:
    skip, _ = guard.decide(published, latest)
    check(f"freshness guard across the year: {published} vs {latest} -> skip={want}", skip is want)
check("freshness guard reads ISO date-times", guard._day("2027-01-02T10:00:00+05:30") == date(2027, 1, 2))

new = {"prices_as_of": "2027-01-01", "fundamentals_as_of": "2027-01-01", "universe_size": 2000}
old = {"prices_as_of": "2026-12-31", "fundamentals_as_of": "2026-10-01", "universe_size": 2000}
check("release guard: 2026-12-31 -> 2027-01-01 is forward", check_release(new, old) == [])
check("release guard: 2027-01-01 -> 2026-12-31 is a regression",
      any("prices_regress" in p for p in check_release(old, new)))
check("release guard: a non-ISO date (02/01/2027) can't sneak past an ISO one",
      any("prices_regress" in p for p in check_release({**new, "prices_as_of": "02/01/2027"}, old)))

frame = pd.DataFrame({"symbol": ["A", "B", "C", "D"], "name": list("abcd"),
                      "market_cap_as_of": ["2026-12-31", "2026-12-03", "2026-12-02", None]})
stale, reasons = rdp.find_stale(frame, "2027-01-02")
check("days-stale across the new year: 2 / 30 days kept, 31 days and never-dated stale",
      stale["symbol"].tolist() == ["C", "D"], str(stale["symbol"].tolist()))
check("the reason names the last price date", "2026-12-02" in reasons[0] and "never" in reasons[1], str(reasons))
frame = pd.DataFrame({"symbol": ["A", "B"], "name": ["a", "b"],
                      "market_cap_as_of": ["2026-12-31", "2026-12-31 00:00:00"]})
stale, _ = rdp.find_stale(frame, "2027-01-02")
check("a date-time in market_cap_as_of is read as its date, not 'never priced' (Gap 6, fixed)",
      stale.empty, str(stale["symbol"].tolist()))

snap = pd.DataFrame({"symbol": ["A"], "market_cap": [1.0], "market_cap_as_of": ["2026-12-31"]})
live = pd.DataFrame({"symbol": ["A"], "market_cap": [2.0], "market_cap_as_of": ["2027-01-02"]})
check("promotion keeps the newer live cap across the new year",
      merge_live_prices(snap, live)["market_cap"].iloc[0] == 2.0)
check("promotion keeps the newer snapshot cap across the new year",
      merge_live_prices(live, snap)["market_cap"].iloc[0] == 2.0)

base = pd.DataFrame({"symbol": ["A", "B"], "as_of_date": ["2026-12-31", "2026-12-30"]})
newer = pd.DataFrame({"symbol": ["A", "B"], "as_of_date": ["2027-01-02", "2026-12-30"]})
check("publish gate: a 2027 candidate is not 'stale' against 2026 live",
      not any("stale_candidate" in f for f in evaluate_gate(newer, base).failures))
check("publish gate: a 2026 candidate against 2027 live is stale",
      any("stale_candidate" in f for f in evaluate_gate(base, newer).failures))

row = {"ticker": "A", "name": "A", "market_cap": 1.0}
jan2 = date(2027, 1, 2)
check("export accepts 2026-12-31 and 2027-01-02 on 2 Jan 2027", company_problems(
    [{**row, "as_of_date": "2026-12-31", "market_cap_as_of": "2027-01-02"}], jan2) == [])
for bad in ("02/01/2027", "2027-1-2", "2027-01-05"):
    check(f"export refuses market_cap_as_of={bad!r} (non-ISO or future)", company_problems(
        [{**row, "as_of_date": "2026-12-31", "market_cap_as_of": bad}], jan2) != [])

print("\n=== Daily stale removal (#159) 5% guard at 4.9 / 5.0 / 5.1% ===")
for n_stale, removed_expected in [(49, True), (50, True), (51, False)]:
    tmp = Path(tempfile.mkdtemp())
    removed_csv = tmp / "removed.csv"
    removed_csv.write_text("symbol,name,isin,reason,date_removed\n")
    df = pd.DataFrame({"symbol": [f"S{i:04d}" for i in range(1000)], "name": "x",
                       "market_cap_as_of": ["2026-10-01"] * n_stale + ["2026-12-31"] * (1000 - n_stale)})
    out, alert = rdp.remove_stale(df, "2027-01-02", removed_path=removed_csv, today=jan2)
    removed = pd.read_csv(removed_csv)
    if removed_expected:
        check(f"{n_stale / 10:.1f}% stale -> removed and listed, alert names them",
              len(out) == 1000 - n_stale and len(removed) == n_stale and "taken off the site" in alert)
    else:
        check(f"{n_stale / 10:.1f}% stale -> nothing removed, alert says blocked",
              len(out) == 1000 and len(removed) == 0 and alert.startswith("Removal blocked"), alert[:60])

print("\n=== Release guard universe shrink at 4.9 / 5.0 / 5.1% ===")
cur = {"prices_as_of": "2026-12-11", "fundamentals_as_of": "2026-10-01", "universe_size": 1000}
for size, ok in [(951, True), (950, True), (949, False)]:
    problems = check_release({**cur, "universe_size": size}, cur)
    check(f"1000 -> {size} ({(1000 - size) / 10:.1f}% smaller): {'allowed' if ok else 'blocked'}",
          (problems == []) is ok, str(problems))

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
