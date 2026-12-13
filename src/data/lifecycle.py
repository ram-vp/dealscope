"""Company status: which rows are published, and which count toward the breakers.

The companies CSV's `status` column (once only "ok") carries where a company is
in its life on the site:

  ok        listed and refreshing normally
  new       added by the universe update; published with whatever data could
            be fetched (gaps stay N/A) and no AI profile
  stale     no usable market cap for STALE_AFTER_DAYS straight (Yahoo lost the
            symbol, or never had a share count for it): taken off the site,
            kept in the CSV as history, still tried daily so it can come back,
            and no longer counted toward the daily or quarterly circuit
            breaker, so a few broken symbols can never stop a full run
  delisted  gone from the exchange's list on two universe checks in a row;
            kept in the CSV as history, never published, never fetched

Price health per company lives in two more columns, written by the daily
refresh: `price_fail_since` (the session of the first failure in the current
run of failures, blank when healthy) and `price_fail_runs` (how many runs in a
row have failed).
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

PUBLISHED_STATUSES = ("ok", "new")
OUT_OF_BREAKER_STATUSES = ("stale", "delisted")
NOT_FETCHED_STATUSES = ("delisted",)
STALE_AFTER_DAYS = 30

HEALTH_COLUMNS = ("price_fail_since", "price_fail_runs")


def status_of(value) -> str:
    text = "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value).strip().lower()
    return text or "ok"


def is_published(status) -> bool:
    return status_of(status) in PUBLISHED_STATUSES


def counts_toward_breaker(status) -> bool:
    return status_of(status) not in OUT_OF_BREAKER_STATUSES


def is_fetched(status) -> bool:
    return status_of(status) not in NOT_FETCHED_STATUSES


def _day(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _runs(value) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    return max(number, 0)


def _next_weekday(d):
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def next_price_health(status, fail_since, fail_runs, outcome, session_day, last_good=None):
    """(status, fail_since, fail_runs) after one daily refresh of one company.

    outcome is refresh_daily_prices.classify_price_update()'s answer:
      "update" -> healthy again: a stale company comes back to "ok"
      "fail"   -> no usable cap this run (it had one before)
      "skip"   -> no usable cap this run, and never had one
    Both "fail" and "skip" run the stale clock; neither changes a number.
    session_day: the trading session this run prices (an ISO date string).
    last_good: the row's market_cap_as_of. When a streak starts, it begins the
    session after that date, so a company that had already been without a
    price for weeks before this rule existed is judged on that, not restarted.
    """
    current = status_of(status)
    if outcome == "update":
        return ("ok" if current == "stale" else current), None, 0
    if outcome not in ("fail", "skip"):
        return current, (None if _runs(fail_runs) == 0 else fail_since), _runs(fail_runs)
    today = _day(session_day)
    since = _day(fail_since)
    if since is None:
        good = _day(last_good)
        since = _next_weekday(good) if good and today and good < today else today
    runs = _runs(fail_runs) + 1
    if current in ("ok", "new") and since and today and (today - since).days >= STALE_AFTER_DAYS:
        current = "stale"
    return current, (since.isoformat() if since else None), runs
