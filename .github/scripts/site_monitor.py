"""Website monitor: email Ram ONLY when the live site really fails.

Ram's rule (16 Dec 2026). Alert when EITHER
  1. the live site is down: not HTTP 200, or the page is missing the
     "Prices as of" text, confirmed by 2 checks in a row; OR
  2. the data is stale: prices_as_of is older than 2 NSE trading days
     (weekends and NSE holidays skipped).
One email when it breaks, one "recovered" email when it is fixed. Nothing else.

How the email gets to Ram: on a confirmed failure this opens ONE issue titled
"[SITE ALERT] ..." that @mentions him (GitHub emails him; tested 16 Dec).
While that issue is open, later checks stay silent (no comments, no edits that
notify). The first healthy check retitles it "RECOVERED" (silent) and closes
it, which is the one recovery email. A failed job run of this monitor never alerts: the
script always exits 0, so a GitHub hiccup cannot email anyone.

The monitor's own outages are silent by design (a missed check only delays an
alert, it never sends a false one). The data pipeline's own failures are not
alerts either: they only matter once the site's data is actually stale.

Modes (MONITOR_MODE): "check" (default), "simulate-down", "simulate-stale",
"simulate-ok" (full decision path with faked site results; prints what it
WOULD do and writes nothing), "test-alert" (opens and closes one clearly
marked test issue, to prove the email path).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

REPO = os.environ.get("GITHUB_REPOSITORY", "ram-vp/dealscope")
FRONTEND = os.environ.get("FRONTEND_REPO", "ram-vp/dealscope-frontend")
ALERT_USER = os.environ.get("ALERT_USER", "ram-vp")
SITE_URL = "https://dealscope-screener.vercel.app/"
TITLE_PREFIX = "[SITE ALERT]"
CONFIRM_DELAY_S = int(os.environ.get("CONFIRM_DELAY_S", "600"))  # 2nd check, 10 min later
STALE_AFTER_TRADING_DAYS = 2
IST = timezone(timedelta(hours=5, minutes=30))
MARKET_CLOSE_IST = (15, 30)

# NSE equity trading holidays on weekdays. Source: NSE circular
# NSE/CMTR/71775 (12 Dec 2025). Add next year's list when NSE publishes it
# (mid-December); until then that year falls back to a looser rule (below).
NSE_HOLIDAYS = {
    2026: {
        "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03",
        "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14",
        "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25",
    },
}
# A year without a published list cannot skip holidays, so one unknown holiday
# could look like a missed session. Allow one extra day so it never false-alerts.
UNKNOWN_YEAR_SLACK = 1

MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}
DATE_RE = re.compile(r"Prices as of (\d{1,2}) ([A-Z][a-z]{2}) (\d{4})")


# --- pure logic (unit-tested in tests/test_site_monitor.py) -----------------

def is_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in NSE_HOLIDAYS.get(d.year, set())


def last_completed_session(now: datetime) -> date:
    """The newest NSE session whose close (15:30 IST) has passed."""
    local = now.astimezone(IST)
    d = local.date()
    if (local.hour, local.minute) < MARKET_CLOSE_IST:
        d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def sessions_missed(prices_as_of: date, now: datetime) -> tuple[int, int]:
    """(trading sessions after prices_as_of up to the last completed one,
    extra slack for years whose holiday list is unknown)."""
    end = last_completed_session(now)
    missed, slack_years = 0, set()
    d = prices_as_of + timedelta(days=1)
    while d <= end:
        if is_trading_day(d):
            missed += 1
            if d.year not in NSE_HOLIDAYS:
                slack_years.add(d.year)
        d += timedelta(days=1)
    return missed, UNKNOWN_YEAR_SLACK * len(slack_years)


def parse_prices_as_of(html: str):
    m = DATE_RE.search(html or "")
    if not m:
        return None
    day, mon, year = m.groups()
    try:
        return date(int(year), MONTHS[mon], int(day))
    except (KeyError, ValueError):
        return None


def assess(status, html, meta_fallback, now):
    """One check. Returns (problem or None, details for the log).

    status: HTTP status of the live page (None = no response at all).
    meta_fallback: prices_as_of from the frontend repo's dataset-meta.json,
    used only when the page has the text but its date can't be parsed.
    """
    if status != 200:
        return {"kind": "down", "text": f"the site answered HTTP {status}" if status
                else "the site did not answer"}, {}
    if "Prices as of" not in (html or ""):
        return {"kind": "down", "text": 'the page loads but the "Prices as of" text is missing'}, {}
    prices = parse_prices_as_of(html) or meta_fallback
    if prices is None:
        return {"kind": "stale", "text": "the data date on the site cannot be read"}, {}
    missed, slack = sessions_missed(prices, now)
    info = {"prices_as_of": prices.isoformat(), "sessions_missed": missed,
            "last_completed_session": last_completed_session(now).isoformat()}
    if missed > STALE_AFTER_TRADING_DAYS + slack:
        return {"kind": "stale", "text": f"prices are as of {prices:%d %b %Y}, "
                f"{missed} NSE trading sessions old (limit {STALE_AFTER_TRADING_DAYS})"}, info
    return None, info


def decide(first, second, open_issue):
    """first/second: problems from two checks in a row (second None if the
    first was healthy and no confirmation ran). open_issue: our open alert
    issue number or None. Returns the action: "open", "close" or None."""
    if first is None:
        return "close" if open_issue else None
    if second is None:  # the confirmation check came back healthy: a blip
        return None
    return None if open_issue else "open"


# --- I/O ---------------------------------------------------------------------

def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "dealscope-site-monitor",
                                               "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # noqa: BLE001  DNS, TLS, timeout: no answer
        print(f"fetch failed: {type(exc).__name__}: {exc}")
        return None, ""


def gh(*args):
    p = subprocess.run(["gh", *args], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {p.stderr.strip()}")
    return p.stdout


def repo_meta_prices():
    try:
        raw = gh("api", f"repos/{FRONTEND}/contents/data/dataset-meta.json",
                 "-H", "Accept: application/vnd.github.raw")
        return date.fromisoformat(json.loads(raw)["prices_as_of"][:10])
    except Exception as exc:  # noqa: BLE001
        print(f"could not read dataset-meta.json: {exc}")
        return None


def check_once(now):
    status, html = fetch(f"{SITE_URL}?monitor={int(time.time())}")
    fallback = repo_meta_prices() if status == 200 and parse_prices_as_of(html) is None else None
    return assess(status, html, fallback, now)


def open_alert_issue():
    out = gh("issue", "list", "--repo", REPO, "--state", "open", "--search",
             f'"{TITLE_PREFIX}" in:title', "--json", "number,title,author")
    for i in json.loads(out):
        if i["title"].startswith(TITLE_PREFIX) and "TEST" not in i["title"] and \
                (i.get("author") or {}).get("login") in {"app/github-actions", "github-actions"}:
            return i["number"]
    return None


def run_url():
    return (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{REPO}"
            f"/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}")


def open_issue(problem):
    title = (f"{TITLE_PREFIX} DealScope website is down" if problem["kind"] == "down"
             else f"{TITLE_PREFIX} DealScope website data is stale")
    body = (f"@{ALERT_USER} {SITE_URL} is failing: {problem['text']}.\n\n"
            f"Confirmed by two checks {CONFIRM_DELAY_S // 60} minutes apart ({run_url()}).\n\n"
            "You get one more email when it recovers; this issue then closes itself.")
    # @mention only, no assignee: assigning sends a second, separate email.
    gh("issue", "create", "--repo", REPO, "--title", title, "--body", body)


def close_issue(number, info):
    """One recovery email: retitle and note it silently (edits send no
    email), then close (one "Closed" email under the RECOVERED subject). A
    comment plus close would be two emails."""
    note = f" Prices as of {info['prices_as_of']}." if info.get("prices_as_of") else ""
    title = json.loads(gh("issue", "view", str(number), "--repo", REPO, "--json", "title,body"))
    new_title = title["title"].replace(TITLE_PREFIX, f"{TITLE_PREFIX} RECOVERED:", 1)
    body = (title.get("body") or "") + (f"\n\n**Recovered:** {SITE_URL} is up and fresh again.{note} ({run_url()})")
    gh("issue", "edit", str(number), "--repo", REPO, "--title", new_title, "--body", body)
    gh("issue", "close", str(number), "--repo", REPO)


def summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    text = "\n".join(lines)
    print(text)
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


SIMULATED = {
    "simulate-down": (503, ""),
    "simulate-stale": (200, "Prices as of 1 Dec 2026. Fundamentals as of 1 Dec 2026."),
    "simulate-ok": None,  # real site
}


def main():
    mode = os.environ.get("MONITOR_MODE", "check").strip() or "check"
    now = datetime.now(timezone.utc)

    if mode == "test-alert":
        out = gh("issue", "create", "--repo", REPO,
                 "--title", f"{TITLE_PREFIX} TEST of the website alert email (not a real failure)",
                 "--body", f"@{ALERT_USER} One-off test that the DealScope website alert reaches "
                           f"your inbox. The site is fine. ({run_url()})")
        number = out.strip().rsplit("/", 1)[-1]
        gh("issue", "close", number, "--repo", REPO)
        summary([f"## Site monitor: TEST alert sent and closed (issue #{number})"])
        return 0

    if mode in SIMULATED and SIMULATED[mode]:
        status, html = SIMULATED[mode]
        first, info = assess(status, html, None, now)
        second = first
    else:
        first, info = check_once(now)
        second = None
        if first is not None and mode == "check":
            print(f"first check failed ({first['text']}); confirming in {CONFIRM_DELAY_S}s")
            time.sleep(CONFIRM_DELAY_S)
            now = datetime.now(timezone.utc)
            second, info2 = check_once(now)
            info = info2 or info
        elif first is not None:
            second = first

    existing = open_alert_issue()
    action = decide(first, second, existing)
    state = "HEALTHY" if first is None else ("FAILING" if second else "BLIP (recovered on recheck)")
    lines = [f"## Site monitor ({mode}): {state}", "",
             f"- Time: {now:%Y-%m-%d %H:%M} UTC",
             f"- Details: {json.dumps(info)}",
             f"- Problem: {(second or first or {}).get('text', 'none')}",
             f"- Open alert issue: {('#' + str(existing)) if existing else 'none'}",
             f"- Action: {action or 'none (no email)'}"]
    if mode.startswith("simulate"):
        lines.append(f"- DRY RUN: would {'OPEN an alert issue (email to @' + ALERT_USER + ')' if action == 'open' else 'CLOSE the alert issue (recovery email)' if action == 'close' else 'do nothing (no email)'}")
        summary(lines)
        return 0
    if action == "open":
        open_issue(second)
    elif action == "close":
        close_issue(existing, info)
    summary(lines)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001  never turn a monitor hiccup into an email
        print(f"::warning::site monitor error: {exc}")
        sys.exit(0)
