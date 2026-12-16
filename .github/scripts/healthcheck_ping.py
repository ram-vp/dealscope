"""Ping monitoring after a refresh workflow.

Always writes a GitHub Actions job summary. If HEALTHCHECKS_URL is set,
pings that URL (success) or URL/fail (failure) and does not swallow errors.
On failure, opens or updates a GitHub issue so a red run is visible even
without healthchecks.io.

`start` pings URL/start when a run begins, so healthchecks.io can tell a
run that is in progress from one that never started (GitHub delayed the
scheduled daily run by up to 17 hours in Dec 2026). A failed start ping is
only a warning: monitoring must never stop the refresh itself.

`notice` raises an alert on a run that otherwise succeeded: the daily refresh
writes one to DEALSCOPE_ALERT_FILE when it removes companies or a removal is
blocked (refresh_daily_prices.py). No file, or an empty one, means a normal
run: nothing is sent.

Usage:
    python .github/scripts/healthcheck_ping.py start
    python .github/scripts/healthcheck_ping.py success
    python .github/scripts/healthcheck_ping.py failure
    python .github/scripts/healthcheck_ping.py notice
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ISSUE_TITLE = {
    "daily": "[DealScope] Daily price refresh failed",
    "quarterly": "[DealScope] Quarterly fundamentals refresh failed",
    "promote": "[DealScope] Snapshot promotion failed",
    # Needs its own title: unknown kinds share (and would close) the daily issue.
    "news": "[DealScope] News refresh failed",
}
NOTICE_TITLE = "[DealScope] Companies removed from the site"
def request(method, url, token, body=None, _redirects=0):
    """GitHub API call. Follow 301/302/307/308 even for POST/PATCH.

    After a username rename, /repos/OLD-OWNER/... returns 307 to the new
    owner. urllib does not follow that for non-GET, which made the daily
    failure monitor itself fail with HTTP 307.
    """
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 307, 308) and _redirects < 5:
            loc = exc.headers.get("Location")
            # The bearer token goes with the request, so only to GitHub's API.
            if loc and loc.startswith("https://api.github.com/"):
                return request(method, loc, token, body, _redirects + 1)
        raise


def write_summary(action, kind, ping_url, extra):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"## Refresh monitor — {kind} — **{action.upper()}**",
        "",
        f"- Time: {now}",
        f"- Healthchecks ping: {'configured' if ping_url else 'NOT CONFIGURED'}",
        extra,
        "",
    ]
    with open(path, "a") as f:
        f.write("\n".join(lines))


def ping_target(url, action):
    target = url.rstrip("/")
    if action == "failure":
        return f"{target}/fail"
    if action == "start":
        return f"{target}/start"
    return target


# Waits between ping attempts. One dropped request to healthchecks.io used to
# turn a run that had already published into a red run (and a re-run).
PING_RETRY_WAITS = (2, 5)


def ping_healthchecks(url, action, retry_waits=None, sleep=time.sleep):
    target = ping_target(url, action)
    waits = PING_RETRY_WAITS if retry_waits is None else retry_waits
    for attempt in range(len(waits) + 1):
        try:
            req = urllib.request.Request(target, method="GET")
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"healthchecks ping HTTP {resp.status}")
            return
        except Exception as exc:  # noqa: BLE001 - retried, then re-raised
            if attempt == len(waits):
                raise
            print(f"healthchecks ping attempt {attempt + 1} failed ({exc}); retrying in {waits[attempt]}s")
            sleep(waits[attempt])


def find_open_issue(repo, token, title):
    q = urllib.parse.urlencode({"state": "open", "per_page": 50})
    url = f"https://api.github.com/repos/{repo}/issues?{q}"
    issues = request("GET", url, token)
    for issue in issues:
        if (
            issue.get("title") == title
            and "pull_request" not in issue
            # Public repo: anyone can open an issue with this title.
            and (issue.get("user") or {}).get("login") == "github-actions[bot]"
        ):
            return issue
    return None


def ensure_failure_issue(repo, token, title, run_url, detail=None):
    body = detail or (
        "The scheduled refresh failed. This issue is opened automatically so "
        "the failure is visible — it is not a data bug in the live site "
        "(failed runs do not publish)."
    )
    body += f"\n\n{'Run' if detail else 'Failed run'}: {run_url or '(unknown)'}\n"
    existing = find_open_issue(repo, token, title)
    if existing:
        request(
            "POST",
            f"https://api.github.com/repos/{repo}/issues/{existing['number']}/comments",
            token,
            {"body": body if detail else f"Failed again: {run_url or '(unknown)'}"},
        )
        return existing["html_url"]
    created = request(
        "POST",
        f"https://api.github.com/repos/{repo}/issues",
        token,
        {"title": title, "body": body},
    )
    return created.get("html_url", "")


def close_failure_issue(repo, token, title):
    existing = find_open_issue(repo, token, title)
    if not existing:
        return
    request(
        "POST",
        f"https://api.github.com/repos/{repo}/issues/{existing['number']}/comments",
        token,
        {"body": "Refresh succeeded. Closing this monitor issue."},
    )
    request(
        "PATCH",
        f"https://api.github.com/repos/{repo}/issues/{existing['number']}",
        token,
        {"state": "closed"},
    )


def notice():
    """Open (or comment on) the notice issue if the run left an alert."""
    path = os.environ.get("DEALSCOPE_ALERT_FILE") or ""
    text = open(path, encoding="utf-8").read().strip() if path and os.path.isfile(path) else ""
    if not text:
        print("monitor notice: nothing to report")
        return 0
    print(f"::warning::{text.splitlines()[0]}")
    token = os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    run_id = os.environ.get("GITHUB_RUN_ID")
    run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{run_id}"
    if not (token and repo):
        print("::error::GITHUB_TOKEN or GITHUB_REPOSITORY missing; cannot open the notice issue")
        return 1
    issue_url = ensure_failure_issue(repo, token, NOTICE_TITLE, run_url, detail=text)
    print(f"monitor notice: {issue_url}")
    return 0


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in {"start", "success", "failure", "notice"}:
        print("Usage: healthcheck_ping.py start|success|failure|notice")
        sys.exit(2)

    action = sys.argv[1]
    kind = os.environ.get("HEALTHCHECK_KIND", "daily")
    ping_url = (os.environ.get("HEALTHCHECKS_URL") or "").strip()

    if action == "notice":
        sys.exit(notice())

    if action == "start":
        if not ping_url:
            print("monitor start: HEALTHCHECKS_URL not set; nothing to ping")
            return
        try:
            ping_healthchecks(ping_url, "start", retry_waits=())
            print(f"monitor {kind} start: ok")
        except Exception as exc:  # noqa: BLE001 - never block the refresh
            print(f"::warning::healthchecks start ping failed: {exc}")
        return
    token = os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    run_url = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if repo and run_id:
        run_url = f"{run_url}/{repo}/actions/runs/{run_id}"

    extra = ""
    errors = []

    if ping_url:
        try:
            ping_healthchecks(ping_url, action)
            extra = f"- Pinged healthchecks.io: `{action}`"
        except Exception as exc:
            errors.append(f"healthchecks ping failed: {exc}")
    else:
        extra = (
            "- HEALTHCHECKS_URL secret is not set. Add a free healthchecks.io "
            "check URL as HEALTHCHECKS_DAILY_URL / HEALTHCHECKS_QUARTERLY_URL."
        )
        # Optional extra channel: the tracking GitHub issue below is the
        # primary failure signal, so a missing ping URL is never an error.
        print(f"::warning::{extra}")

    title = ISSUE_TITLE.get(kind, ISSUE_TITLE["daily"])
    if token and repo:
        try:
            if action == "failure":
                issue_url = ensure_failure_issue(repo, token, title, run_url)
                extra += f"\n- Tracking issue: {issue_url}"
            else:
                close_failure_issue(repo, token, title)
        except Exception as exc:
            errors.append(f"GitHub issue update failed: {exc}")
    elif action == "failure":
        errors.append("GITHUB_TOKEN or GITHUB_REPOSITORY missing; cannot open a failure issue")

    write_summary(action, kind, ping_url, extra)

    if errors:
        for err in errors:
            print(f"::error::{err}")
        sys.exit(1)

    print(f"monitor {kind} {action}: ok")


if __name__ == "__main__":
    main()
