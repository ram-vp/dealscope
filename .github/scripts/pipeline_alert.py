"""Decide, after a refresh run, whether a person needs to hear about it.

Runs in each refresh workflow's `report` job, after the `refresh` job (which
has continue-on-error, so a transient failure can't turn the run red by
itself). Three answers:

  ok     the refresh succeeded: ping healthchecks.io, close any failure issue
  quiet  the refresh failed, but nothing a visitor would notice: live prices
         are at most 3 trading sessions behind (daily) or fundamentals at most
         60 days old (quarterly). The next trigger retries it. healthchecks.io
         gets a success ping with a note (it tracks "is the live data fresh",
         not "did this one run work"); no issue; the run stays green with a
         warning on it.
  alert  a safety brake stopped the run on purpose (circuit breaker, publish
         gate, release guard: see src/data/abort_marker.py), or the live data
         is past those limits. healthchecks.io gets /fail, the failure issue
         opens (or gets a comment) saying why, and the run goes red.

A brake that leaves the data path running (the universe brake) only opens
its own issue; the refresh it belongs to still reports ok.

If the live dates can't be read, the run is not alerted and healthchecks.io is
not pinged: its own deadline then decides, so a long outage is still caught.

Environment: KIND (daily|quarterly|news), OUTCOME (the refresh job's status),
ABORT (comma-separated reasons), HEALTHCHECKS_URL, GITHUB_TOKEN,
GITHUB_REPOSITORY, GITHUB_REPOSITORY_OWNER, GITHUB_SERVER_URL, GITHUB_RUN_ID.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1]))

import healthcheck_ping  # noqa: E402
from staleness import fundamentals_problem, price_problem, sessions_behind, fundamentals_age  # noqa: E402
from src.data.abort_marker import REASONS  # noqa: E402

BLOCKING = {"circuit_breaker", "quarterly_pull_broken", "publish_gate", "release_guard"}
NOTICE = {"universe_brake"}
NOTICE_TITLE = "[DealScope] Company universe update needs a look"


def parse_aborts(raw):
    return [a for a in (part.strip() for part in str(raw or "").replace("\n", ",").split(",")) if a]


def decide(kind, outcome, aborts, meta, now):
    """Pure decision. Returns {"level", "reasons", "notices", "freshness"}."""
    aborts = list(dict.fromkeys(aborts))
    blocking = [a for a in aborts if a in BLOCKING or a not in REASONS]
    notices = [REASONS[a] for a in aborts if a in NOTICE]
    freshness = None
    if meta is not None:
        if kind == "daily":
            behind = sessions_behind(meta.get("prices_as_of"), now)
            freshness = None if behind is None else f"live prices as of {meta.get('prices_as_of')} ({behind} trading sessions behind; alert above 3)"
        elif kind == "quarterly":
            age = fundamentals_age(meta.get("fundamentals_as_of"), now)
            freshness = None if age is None else f"live fundamentals as of {meta.get('fundamentals_as_of')} ({age} days old; alert above 60)"

    if blocking:
        reasons = [REASONS.get(a, f"the run stopped with an unrecognised reason: {a}") for a in blocking]
        return {"level": "alert", "reasons": reasons, "notices": notices, "freshness": freshness}
    if outcome == "success":
        return {"level": "ok", "reasons": [], "notices": notices, "freshness": freshness}

    # A failure no brake explains: transient until the live data says otherwise.
    if kind not in ("daily", "quarterly"):
        return {"level": "quiet", "reasons": [], "notices": notices, "freshness": None}
    if meta is None:
        return {"level": "unknown", "reasons": ["could not read the live dates"], "notices": notices, "freshness": None}
    problem = price_problem(meta.get("prices_as_of"), now) if kind == "daily" else fundamentals_problem(meta.get("fundamentals_as_of"), now)
    if problem:
        return {"level": "alert", "reasons": [problem], "notices": notices, "freshness": freshness}
    return {"level": "quiet", "reasons": [], "notices": notices, "freshness": freshness}


def live_meta(owner, token):
    """The frontend's data/dataset-meta.json on main: what Vercel serves."""
    url = f"https://api.github.com/repos/{owner}/dealscope-frontend/contents/data/dataset-meta.json?ref=main"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github.raw",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "dealscope-pipeline-alert",
    })
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    kind = os.environ.get("KIND", "daily")
    outcome = (os.environ.get("OUTCOME") or "").strip() or "unknown"
    aborts = parse_aborts(os.environ.get("ABORT"))
    ping_url = (os.environ.get("HEALTHCHECKS_URL") or "").strip()
    token = os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or repo.split("/")[0]
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    title = healthcheck_ping.ISSUE_TITLE.get(kind, healthcheck_ping.ISSUE_TITLE["daily"])

    meta = None
    try:
        meta = live_meta(owner, token)
    except Exception as exc:  # noqa: BLE001 - decided below as "unknown"
        print(f"::warning::could not read the live dates: {exc}")

    now = datetime.now(timezone.utc)
    d = decide(kind, outcome, aborts, meta, now)
    print(json.dumps({"kind": kind, "outcome": outcome, "aborts": aborts, **d}, indent=2))

    errors = []
    level = d["level"]
    lines = [f"- Refresh job: {outcome}"]
    if d["freshness"]:
        lines.append(f"- {d['freshness'][0].upper()}{d['freshness'][1:]}")

    if level == "ok":
        if ping_url:
            try:
                healthcheck_ping.ping_healthchecks(ping_url, "success")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"healthchecks ping failed: {exc}")
        if token and repo:
            try:
                healthcheck_ping.close_failure_issue(repo, token, title)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"GitHub issue update failed: {exc}")
        lines.append("- Monitoring: success reported")
    elif level == "quiet":
        note = (f"Run {run_url} failed ({outcome}) without a safety brake; "
                f"{d['freshness'] or 'nothing visitors see depends on it'}. The next trigger retries it.")
        print(f"::warning title=Retried automatically, no alert::{note}")
        if ping_url and kind in ("daily", "quarterly"):
            try:
                healthcheck_ping.ping_healthchecks(ping_url, "success", body=note)
            except Exception as exc:  # noqa: BLE001 - a missed ping is caught by its own deadline
                print(f"::warning::healthchecks ping failed: {exc}")
        lines.append("- Monitoring: no alert (within limits; retried by the next trigger)")
    elif level == "unknown":
        print("::warning::Run failed and the live dates could not be read: no alert sent; "
              "healthchecks.io's deadline will alert if no run succeeds in time.")
        lines.append("- Monitoring: not pinged (live dates unreadable); healthchecks.io's deadline decides")
    else:  # alert
        detail = "Why a person is needed:\n" + "\n".join(f"- {r}" for r in d["reasons"])
        if d["freshness"]:
            detail += f"\n\nNow: {d['freshness']}."
        if ping_url:
            try:
                healthcheck_ping.ping_healthchecks(ping_url, "failure", body=detail)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"healthchecks ping failed: {exc}")
        if token and repo:
            try:
                url = healthcheck_ping.ensure_failure_issue(repo, token, title, run_url, detail=detail)
                lines.append(f"- Tracking issue: {url}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"GitHub issue update failed: {exc}")
        for r in d["reasons"]:
            print(f"::error::{r}")

    for notice in d["notices"]:
        print(f"::warning::{notice}")
        if token and repo:
            try:
                url = healthcheck_ping.ensure_failure_issue(
                    repo, token, NOTICE_TITLE, run_url,
                    detail=f"{notice[0].upper()}{notice[1:]}. The existing company list was left exactly as it "
                           "was and the rest of the refresh carried on. Look at the run's job summary for "
                           "the proposed changes before deciding anything.",
                    opening="The automatic company-universe update stopped itself.")
                lines.append(f"- Universe notice: {url}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"GitHub notice issue failed: {exc}")

    healthcheck_ping.write_summary(level, kind, ping_url, "\n".join(lines))
    # Only an alert turns the run red. A lost ping on a healthy run is caught
    # by healthchecks.io's own deadline; it isn't worth an email of its own.
    for err in errors:
        print(f"::{'error' if level == 'alert' else 'warning'}::{err}")
    return 1 if level == "alert" else 0


if __name__ == "__main__":
    sys.exit(main())
