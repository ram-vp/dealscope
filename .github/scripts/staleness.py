"""When is the live data stale enough to ask a person for help?

One definition, shared by the watchdog and every refresh workflow's report
job, so they can't disagree. A failed run on its own is not an alert: the
watchdog, the extra cron slots and the external trigger retry it. A person is
needed only when visitors would see old data:

  * prices: more than 3 trading sessions behind
  * fundamentals: more than 60 days old

Trading sessions are counted as weekdays. NSE holidays therefore count as
sessions, which can only make an alert come at most a day early around a
holiday, never late; it needs no holiday list to maintain.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

PRICE_SESSIONS_ALERT = 3          # alert when MORE than this many sessions are missing
FUNDAMENTALS_ALERT_DAYS = 60      # alert when fundamentals are MORE than this many days old
DAILY_EXPECTED_BY_UTC = (13, 0)   # a weekday's close should be live by then (run ~11:40 UTC)


def parse_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def previous_weekday(d):
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_price_day(now: datetime):
    """Latest weekday whose prices should be live at `now` (UTC)."""
    d = now.date()
    if d.weekday() < 5 and (now.hour, now.minute) >= DAILY_EXPECTED_BY_UTC:
        return d
    return previous_weekday(d)


def sessions_behind(prices_as_of, now: datetime):
    """Weekday sessions after prices_as_of that should already be live, or None."""
    prices = parse_day(prices_as_of)
    if prices is None:
        return None
    end, n, d = expected_price_day(now), 0, prices
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def fundamentals_age(fundamentals_as_of, now: datetime):
    funda = parse_day(fundamentals_as_of)
    return None if funda is None else (now.date() - funda).days


def price_problem(prices_as_of, now: datetime):
    behind = sessions_behind(prices_as_of, now)
    if behind is None:
        return "cannot read prices_as_of from the live dataset"
    if behind > PRICE_SESSIONS_ALERT:
        return f"live prices are as of {parse_day(prices_as_of)}, {behind} trading sessions behind (limit {PRICE_SESSIONS_ALERT})"
    return None


def fundamentals_problem(fundamentals_as_of, now: datetime):
    age = fundamentals_age(fundamentals_as_of, now)
    if age is None:
        return "cannot read fundamentals_as_of from the live dataset"
    if age > FUNDAMENTALS_ALERT_DAYS:
        return f"fundamentals are {age} days old (as of {parse_day(fundamentals_as_of)}; limit {FUNDAMENTALS_ALERT_DAYS})"
    return None
