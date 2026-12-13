"""Tell the workflow's report job that a run stopped ON PURPOSE, and why.

A safety brake (the daily circuit breaker, the quarterly pull's brake, the
publish gate, the release guard, the universe brake) stops a run on purpose
because the data looked wrong. A person should hear about that at once. Any
other failure (Yahoo timing out, a runner hiccup) is treated as transient:
the next trigger retries it, and it is reported only if the live data goes
stale (see .github/scripts/pipeline_alert.py).

The workflows set DEALSCOPE_ABORT_FILE; without it (local runs, tests) this
does nothing.
"""

from __future__ import annotations

import os

REASONS = {
    "circuit_breaker": "the daily price circuit breaker tripped: too many companies failed to refresh",
    "quarterly_pull_broken": "the quarterly pull's safety brake tripped: too many companies returned nothing",
    "publish_gate": "the publish gate blocked the new fundamentals",
    "release_guard": "the release guard blocked a publish that would have moved the site backwards",
    "universe_brake": "the company-universe update was stopped: it proposed changing more than 5% of companies",
}


def record_abort(reason: str) -> None:
    if reason not in REASONS:
        raise ValueError(f"unknown abort reason {reason!r}")
    path = os.environ.get("DEALSCOPE_ABORT_FILE")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(reason + "\n")
