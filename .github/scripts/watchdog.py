"""Pipeline watchdog: notice drift and repair it without a human.

assess() is a pure function (state in, actions + problems out) so every rule
is unit-tested. main() gathers the state with the `gh` CLI, executes the
actions, and keeps ONE tracking issue open while anything is wrong (closing
it when everything is healthy again).

Rules, in plain words:
  * Live prices missing the latest weekday's close by 13:00 UTC (the daily
    run is scheduled 11:37 UTC and takes ~40 min) -> run the daily refresh.
    GitHub started that scheduled run up to 17 h late in Dec 2026; a
    dispatch is not subject to that delay. On a market holiday the daily
    job's freshness guard turns the dispatch into a no-op.
  * Fundamentals older than 40 days          -> run the quarterly refresh.
  * A scheduled run failed                    -> re-run it once (re-runs are
    safe: branch names include the attempt).
  * A workflow GitHub disabled for inactivity -> enable it again.

Only what visitors would notice opens the "Pipeline health" issue (the same
rules as the refresh workflows' report job, in staleness.py): prices more
than 3 trading sessions behind, fundamentals more than 60 days old, or a live
site whose dates can't be read. Everything else above is repaired or retried
and only logged as a note: a run that failed twice, a disabled workflow, a
data branch waiting on the frontend. Left alone, any of those ends in stale
data, which is then reported.
Dispatches are rate-limited (6h daily, 72h quarterly) so it can never loop.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from staleness import (  # noqa: E402
    expected_price_day as _expected_price_day,
    fundamentals_age,
    fundamentals_problem,
    parse_day as _parse_day,
    price_problem,
)

BACKEND = os.environ.get("GITHUB_REPOSITORY", "ram-vp/dealscope")
_OWNER = BACKEND.split("/", 1)[0]
FRONTEND = os.environ.get("FRONTEND_REPO", f"{_OWNER}/dealscope-frontend")
SITE_URL = "https://dealscope-screener.vercel.app/"
FAILED_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}
WORKFLOWS = {"daily": "daily_price_refresh.yml", "quarterly": "quarterly_refresh.yml"}
ISSUE_TITLE = "[DealScope] Pipeline health"

FUNDAMENTALS_MAX_AGE_DAYS = 40   # dispatch the monthly pull; reported past 60 (staleness.py)
COOLDOWN_HOURS = {"daily": 6, "quarterly": 72}
BRANCH_STUCK_HOURS = 6
ACTIVE_STATES = {"queued", "in_progress", "waiting", "requested", "pending"}


def _parse_ts(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def assess(snapshot, now):
    actions, problems, notes = [], [], []
    meta = snapshot.get("meta") or {}
    runs = snapshot.get("runs") or {}

    def newest_first(kind):
        items = [r for r in (runs.get(kind) or []) if _parse_ts(r.get("created_at"))]
        return sorted(items, key=lambda r: _parse_ts(r["created_at"]), reverse=True)

    def may_dispatch(kind):
        history = newest_first(kind)
        if any(r.get("status") in ACTIVE_STATES for r in history):
            return False
        cutoff = now - timedelta(hours=COOLDOWN_HOURS[kind])
        return not any(_parse_ts(r["created_at"]) > cutoff for r in history)

    rerun_kinds = set()

    # 1. A failed latest run is retried exactly once.
    for kind in ("daily", "quarterly"):
        history = newest_first(kind)
        latest = history[0] if history else None
        if latest and latest.get("status") == "completed" and latest.get("conclusion") in FAILED_CONCLUSIONS:
            if int(latest.get("run_attempt") or 1) == 1:
                actions.append({"type": "rerun", "run_id": latest["id"], "workflow": WORKFLOWS[kind]})
                rerun_kinds.add(kind)
            else:
                notes.append(f"{WORKFLOWS[kind]} failed twice (run {latest['id']}); not retried again")

    # 2. Prices.
    prices = _parse_day(meta.get("prices_as_of"))
    problem = price_problem(meta.get("prices_as_of"), now)
    if problem:
        problems.append(problem)
    if prices is not None:
        if prices < _expected_price_day(now):
            if "daily" not in rerun_kinds and may_dispatch("daily"):
                actions.append({"type": "dispatch", "workflow": WORKFLOWS["daily"]})

    # 3. Fundamentals.
    problem = fundamentals_problem(meta.get("fundamentals_as_of"), now)
    if problem:
        problems.append(problem)
    age = fundamentals_age(meta.get("fundamentals_as_of"), now)
    if age is not None:
        if age > FUNDAMENTALS_MAX_AGE_DAYS:
            if "quarterly" not in rerun_kinds and may_dispatch("quarterly"):
                actions.append({"type": "dispatch", "workflow": WORKFLOWS["quarterly"]})

    # 4. Disabled workflows.
    for name, state in (snapshot.get("workflows") or {}).items():
        if state == "active":
            continue
        if state == "disabled_inactivity":
            actions.append({"type": "enable", "workflow": name})
            notes.append(f"{name} had been disabled for inactivity; re-enabling")
        else:
            notes.append(f"{name} is {state} (left alone: a person disabled it)")

    # 5. Stuck data branches on the frontend.
    for branch in snapshot.get("branches") or []:
        if float(branch.get("age_hours") or 0) > BRANCH_STUCK_HOURS:
            notes.append(f"frontend branch {branch['name']} has been waiting {branch['age_hours']:.0f}h to be applied")

    return {"actions": actions, "problems": problems, "notes": notes}


# ---------------------------------------------------------------------------
# IO layer (not unit-tested; thin on purpose)
# ---------------------------------------------------------------------------

def gh(*args, check=True):
    p = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "dealscope-watchdog"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


MONTHS = {m: i + 1 for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


def meta_from_site():
    # A one-off blip (a Vercel edge hiccup) used to open and, six hours later,
    # close the health issue. Three tries over about a minute first.
    for attempt in range(3):
        try:
            html = fetch_text(f"{SITE_URL}?watchdog={int(time.time())}-{attempt}")
            break
        except Exception:  # noqa: BLE001 - retried, then raised
            if attempt == 2:
                raise
            time.sleep(30)
    m = re.search(r"Prices as of (\d{1,2}) ([A-Z][a-z]{2}) (\d{4})\. Fundamentals as of (\d{1,2}) ([A-Z][a-z]{2}) (\d{4})", html)
    if not m:
        return None
    d1, m1, y1, d2, m2, y2 = m.groups()
    return {"prices_as_of": f"{y1}-{MONTHS[m1]:02d}-{int(d1):02d}",
            "fundamentals_as_of": f"{y2}-{MONTHS[m2]:02d}-{int(d2):02d}"}


def gather(now):
    meta = None
    try:
        meta = meta_from_site()
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::could not read the live site: {exc}")
    runs = {}
    for kind, wf in WORKFLOWS.items():
        out = gh("run", "list", "--repo", BACKEND, "--workflow", wf, "--limit", "10",
                 "--json", "databaseId,event,status,conclusion,createdAt,attempt")
        runs[kind] = [{"id": r["databaseId"], "event": r["event"], "status": r["status"],
                       "conclusion": r["conclusion"], "created_at": r["createdAt"],
                       "run_attempt": r.get("attempt", 1)} for r in json.loads(out)]
    workflows = {}
    for w in json.loads(gh("workflow", "list", "--repo", BACKEND, "--all", "--json", "path,state")):
        workflows[os.path.basename(w["path"])] = w["state"]
    branches = []
    try:
        names = gh("api", f"repos/{FRONTEND}/branches?per_page=100", "--jq", ".[].name").split()
        for name in names:
            if name.startswith(("price-sync/", "promote/")):
                ts = gh("api", f"repos/{FRONTEND}/commits/{name}", "--jq", ".commit.committer.date").strip()
                age = (now - _parse_ts(ts)).total_seconds() / 3600
                branches.append({"name": name, "age_hours": age})
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::could not list frontend branches: {exc}")
    return {"meta": meta, "runs": runs, "workflows": workflows, "branches": branches}


def execute(action):
    t = action["type"]
    if t == "dispatch":
        gh("workflow", "run", action["workflow"], "--repo", BACKEND)
    elif t == "rerun":
        gh("run", "rerun", str(action["run_id"]), "--repo", BACKEND, "--failed")
    elif t == "enable":
        gh("workflow", "enable", action["workflow"], "--repo", BACKEND)
    print(f"executed: {action}")


def own_issues(issues):
    """Anyone can open an issue with our title. Only act on ones we opened."""
    ours = {"app/github-actions", "github-actions"}
    return [i for i in issues if i.get("title") == ISSUE_TITLE and (i.get("author") or {}).get("login") in ours]


def sync_issue(problems):
    out = gh("issue", "list", "--repo", BACKEND, "--state", "open", "--search", f'"{ISSUE_TITLE}" in:title',
             "--json", "number,title,author")
    existing = own_issues(json.loads(out))
    body = "\n".join(f"- {p}" for p in problems)
    run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{BACKEND}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    if problems and existing:
        gh("issue", "comment", str(existing[0]["number"]), "--repo", BACKEND, "--body", f"Still unhealthy ({run_url}):\n{body}")
    elif problems:
        gh("issue", "create", "--repo", BACKEND, "--title", ISSUE_TITLE,
           "--body", f"The watchdog found problems it could not fully repair on its own ({run_url}):\n{body}\n\n"
                     "It repairs what it can automatically and closes this issue when everything is healthy.")
    elif existing:
        gh("issue", "close", str(existing[0]["number"]), "--repo", BACKEND, "--comment", "Everything is healthy again.")


def main():
    now = datetime.now(timezone.utc)
    snapshot = gather(now)
    result = assess(snapshot, now)
    print(json.dumps({"meta": snapshot["meta"], **result}, indent=2, default=str))
    for action in result["actions"]:
        try:
            execute(action)
        except Exception as exc:  # noqa: BLE001 - retried in 6 hours; stale data is what gets reported
            print(f"::warning::could not execute {action}: {exc}")
    for note in result["notes"]:
        print(f"note: {note}")
    try:
        sync_issue(result["problems"])
    except Exception as exc:  # noqa: BLE001
        print(f"::error::could not update the tracking issue: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
