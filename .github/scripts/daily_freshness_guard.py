"""Skip the daily refresh when the live site already has the latest session.

GitHub's `schedule` trigger is best-effort: from mid-October to December 2026
the 11:37 UTC daily run started 3 to 17 hours late, and some firings never
came (see docs/DATA_REFRESH.md, "Schedule delays"). The workflow therefore
has several cron slots plus watchdog dispatches. Whichever starts first does
the work; this guard makes every later one a cheap no-op, so the extra
triggers can never publish twice or roll prices back.

Fails OPEN: if the published date cannot be read, the refresh runs (the
release guard still blocks any regression). If the latest session cannot be
determined, the refresh also runs and fails loudly there.

Writes `skip=true|false` to $GITHUB_OUTPUT.

Usage: python .github/scripts/daily_freshness_guard.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def decide(published_prices_as_of, latest_session):
    """(skip, reason). Skip only when both dates are known and the live
    data is already at (or past) the latest completed session."""
    published = _day(published_prices_as_of)
    latest = _day(latest_session)
    if latest is None:
        return False, "latest NSE session unknown: running the refresh"
    if published is None:
        return False, "published prices_as_of unreadable: running the refresh"
    if published >= latest:
        return True, f"live prices are already as of {published} (latest session {latest}): nothing to do"
    return False, f"live prices are as of {published}, latest session is {latest}: refreshing"


def published_prices_as_of(owner, token, ref="main"):
    """prices_as_of from the frontend's data/dataset-meta.json on main.

    That file is what Vercel serves; the API (not raw.githubusercontent.com,
    which caches for minutes) returns the current commit."""
    url = (f"https://api.github.com/repos/{owner}/dealscope-frontend/contents/"
           f"data/dataset-meta.json?ref={ref}")
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github.raw",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "dealscope-daily-guard",
    })
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8")).get("prices_as_of")


def write_output(skip):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"skip={'true' if skip else 'false'}\n")


def main():
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or "RAM-cybe"
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""

    published = None
    try:
        published = published_prices_as_of(owner, token)
    except Exception as exc:  # noqa: BLE001 - fail open
        print(f"::warning::could not read the published prices_as_of: {exc}")

    latest = None
    try:
        from refresh_daily_prices import last_trading_session

        latest = last_trading_session()
    except Exception as exc:  # noqa: BLE001 - the refresh step will raise properly
        print(f"::warning::could not determine the latest NSE session: {exc}")

    skip, reason = decide(published, latest)
    print(reason)
    write_output(skip)
    return 0


if __name__ == "__main__":
    sys.exit(main())
