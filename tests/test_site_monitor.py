"""Website monitor: alert only on a real site failure (Ram, 16 Dec 2026).

Down = not HTTP 200 or no "Prices as of" text, confirmed by a second check.
Stale = prices more than 2 NSE trading days old (weekends, holidays skipped).
One email to open, one to recover, silence otherwise.

Run: python3 tests/test_site_monitor.py
"""

import importlib.util
import sys
from datetime import date, datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("site_monitor", REPO_ROOT / ".github" / "scripts" / "site_monitor.py")
sm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sm)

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


def utc(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def page(d):
    return f'<meta content="Prices as of {d}. Fundamentals as of {d}.">'


print("trading calendar")
check("Christmas 2026 is not a session", not sm.is_trading_day(date(2026, 12, 25)))
check("Saturday is not a session", not sm.is_trading_day(date(2026, 12, 19)))
# Wed 16 Dec 2026: 09:00 UTC = 14:30 IST (before close) -> last session Tue 15
check("before 15:30 IST the last session is yesterday",
      sm.last_completed_session(utc(2026, 12, 16, 9)) == date(2026, 12, 15))
check("after 15:30 IST the last session is today",
      sm.last_completed_session(utc(2026, 12, 16, 10, 5)) == date(2026, 12, 16))
check("Monday morning looks back to Friday",
      sm.last_completed_session(utc(2026, 12, 21, 3)) == date(2026, 12, 18))
check("the day after Christmas looks back past the holiday",
      sm.last_completed_session(utc(2026, 12, 26, 12)) == date(2026, 12, 24))

print("healthy site stays quiet")
now = utc(2026, 12, 16, 17)  # Wed 22:30 IST
p, info = sm.assess(200, page("16 Dec 2026"), None, now)
check("today's prices: healthy", p is None, str(p))
p, _ = sm.assess(200, page("14 Dec 2026"), None, now)
check("2 sessions behind (15, 16 Dec missed): still healthy", p is None, str(p))
p, _ = sm.assess(200, page("11 Dec 2026"), None, utc(2026, 12, 16, 9))
check("Wed before close, prices Fri: 2 sessions behind, healthy", p is None, str(p))
p, _ = sm.assess(200, page("24 Dec 2026"), None, utc(2026, 12, 28, 12))
check("over Christmas + weekend (24 Dec -> Mon 28 Dec evening): 1 session, healthy", p is None, str(p))
p, _ = sm.assess(200, page("18 Dec 2026"), None, utc(2026, 12, 21, 8))
check("weekend does not count", p is None, str(p))

print("stale data alerts")
p, _ = sm.assess(200, page("11 Dec 2026"), None, now)
check("3 sessions behind: stale", p and p["kind"] == "stale", str(p))
p, _ = sm.assess(200, page("1 Dec 2026"), None, now)
check("two weeks behind: stale", p and p["kind"] == "stale", str(p))
# 2027 has no published holiday list yet: one extra day of slack.
p, _ = sm.assess(200, page("31 Dec 2026"), None, utc(2027, 1, 5, 12))
check("unknown-holiday year: 3 sessions (Jan 1, 4, 5) still healthy", p is None, str(p))
p, _ = sm.assess(200, page("31 Dec 2026"), None, utc(2027, 1, 6, 12))
check("unknown-holiday year: 4 sessions behind is stale", p and p["kind"] == "stale", str(p))

print("down alerts")
p, _ = sm.assess(503, "", None, now)
check("HTTP 503: down", p and p["kind"] == "down")
p, _ = sm.assess(None, "", None, now)
check("no answer: down", p and p["kind"] == "down")
p, _ = sm.assess(200, "<html>Application error</html>", None, now)
check('200 without "Prices as of": down', p and p["kind"] == "down")

print("date fallback")
p, _ = sm.assess(200, "Prices as of: <span>soon</span>", date(2026, 12, 16), now)
check("unparseable page date uses dataset-meta.json", p is None, str(p))
p, _ = sm.assess(200, "Prices as of: <span>soon</span>", None, now)
check("no date anywhere: alert (monitor would be blind)", p and p["kind"] == "stale")

print("one email to open, one to recover, nothing else")
bad = {"kind": "down", "text": "x"}
check("healthy, no issue: nothing", sm.decide(None, None, None) is None)
check("fail then healthy recheck (blip): nothing", sm.decide(bad, None, None) is None)
check("fail twice in a row, no issue: open", sm.decide(bad, bad, None) == "open")
check("still failing, issue open: nothing (no repeat emails)", sm.decide(bad, bad, 7) is None)
check("healthy, issue open: close (recovery email)", sm.decide(None, None, 7) == "close")

print("workflow")
wf = (REPO_ROOT / ".github/workflows/site_monitor.yml").read_text()
check("dispatchable (cron-job.org trigger)", "workflow_dispatch:" in wf)
check("no concurrency group (it cancels queued runs)", "\nconcurrency:" not in wf)
check("can only write issues", "issues: write" in wf and "contents: read" in wf and "actions: write" not in wf)
src = (REPO_ROOT / ".github/scripts/site_monitor.py").read_text()
check("script never exits non-zero on errors", "sys.exit(0)" in src)
check("no assignee (a second email per alert)", "--assignee" not in src)
check("recovery is one email: no closing comment", '"close", str(number), "--repo", REPO)' in src and "--comment" not in src)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
