"""Daily lightweight refresh: market cap and share price only, for all ~2,046
companies. NOT a full fundamentals pull -- revenue, EBITDA, margins, ROCE,
debt, promoter pledge, etc. only change when a company reports (quarterly),
so re-pulling those daily would burn yfinance free-tier quota for numbers
that haven't moved and risk getting the pipeline's IP throttled or blocked.

This script overwrites market_cap, stamps it with the trading session it
belongs to, and moves price_to_book with it (book value only changes when a
company reports). Every other field passes through untouched; trailing P/E
follows automatically because src/data/derive.py computes it from market cap.

Run from the repo root:
    python3 refresh_daily_prices.py

Writes IN PLACE to the companies CSV named in data/live.json. The quarterly
job writes a NEW dated file under data/snapshots/ and a human promotes it
(which updates live.json). Daily refresh cannot wait on that step.

Intended to run on a weekday GitHub Actions schedule after NSE close and
open a small, low-risk auto-mergeable PR (unlike the quarterly fundamentals
refresh, which always requires human review) -- see
.github/workflows/daily_price_refresh.yml.
"""

import math
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.data.abort_marker import record_abort
from src.data.lifecycle import (
    STALE_AFTER_DAYS,
    counts_toward_breaker,
    is_fetched,
    next_price_health,
    status_of,
)
from src.data.paths import companies_csv_path
from src.data.yahoo_symbols import yahoo_symbol

# Deliberately conservative pacing -- weekday evenings after NSE close,
# not 365x/year at the open. A slow, reliable job beats a fast one that
# gets the pipeline's IP rate-limited and breaks the quarterly pull too.
REQUEST_DELAY_SECONDS = 0.6
MAX_RETRIES = 2
# If more than this share of companies that already had a market cap fail
# to refresh, do not write anything — keep the last good file as-is.
FAILURE_RATE_LIMIT = 0.10
# A 20x (or 1/20x) one-day market-cap move is a feed/unit error, not a
# real listed-company move. Those rows keep yesterday's number and count
# as failures toward the circuit breaker.
IMPLAUSIBLE_MOVE_RATIO = 20.0


def is_positive_number(value):
    """True for a finite number > 0. Missing, 0, negative, inf → False."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def implausible_cap_move(previous, new_cap):
    """True when new_cap is more than 20x away from previous either way."""
    if not is_positive_number(previous) or not is_positive_number(new_cap):
        return False
    ratio = float(new_cap) / float(previous)
    return ratio > IMPLAUSIBLE_MOVE_RATIO or ratio < (1.0 / IMPLAUSIBLE_MOVE_RATIO)


def classify_price_update(previous, new_cap):
    """Decide what to do with one ticker's fetched market cap.

    Returns:
      "update" — write the new cap and today's as-of date
      "fail"   — had a real cap; the new one is missing or garbage.
                 Keep last good number and do not stamp today's date.
      "skip"   — never had a real cap and still don't
    """
    had_previous = is_positive_number(previous)
    if not is_positive_number(new_cap):
        return "fail" if had_previous else "skip"
    if had_previous and implausible_cap_move(previous, new_cap):
        return "fail"
    return "update"


def circuit_breaker_tripped(failed, attempted, updated=None):
    """True when the pull is too broken to publish.

    Trips when nothing was attempted, nothing succeeded, or more than
    FAILURE_RATE_LIMIT of attempted (previously-capped) names failed —
    including names rejected as implausible one-day moves. Companies already
    marked stale or delisted are left out of all three counts by the caller
    (src/data/lifecycle.py), so a few permanently broken symbols can't trip it.
    """
    if attempted <= 0:
        return True
    if updated is not None and updated <= 0:
        return True
    return (failed / attempted) > FAILURE_RATE_LIMIT


def _close_on(history, day):
    """Close of the daily bar dated `day` (IST calendar date), or None."""
    if history is None or getattr(history, "empty", True) or "Close" not in history:
        return None
    closes = history["Close"].dropna()
    idx = pd.DatetimeIndex(closes.index)
    if idx.tz is not None:
        idx = idx.tz_convert(IST)
    for ts, value in zip(idx, closes.to_numpy()):
        if ts.date() == day:
            return float(value)
    return None


def fetch_price_snapshot(symbol, ticker_factory=None, sleep=time.sleep, session_close_on=None):
    """Return (market_cap, price) for one symbol via yfinance, or
    (None, None) on any failure -- a single bad ticker must never abort the
    whole run.

    session_close_on: a date. Set it when the job runs while NSE is trading
    (GitHub has started the scheduled run up to 17 hours late, e.g. run
    48714820471 at 10:09 IST on 11 Dec 2026). Yahoo's live quote is then the
    moving intraday price, which was published as "Prices as of" the day
    before. With it set, the cap is re-based to that session's daily close
    (market cap / live price x close); if the close for that day is missing,
    the exchange counts as having no cap, so the row keeps its last good
    value instead of getting a mislabelled number.

    Tries the NSE listing first; when Yahoo has no market cap for it, falls
    back to the BSE listing of the same company (44 of the 52 companies stuck
    on 2026-08-21 had a perfectly good .BO market cap and an empty .NS one).

    Zero/negative caps are returned as-is so classify_price_update can
    reject them. `if market_cap or price` used to treat 0 as missing and
    skip the classifier.
    """
    if ticker_factory is None:
        import yfinance as yf

        ticker_factory = yf.Ticker

    nse_price = None
    base = yahoo_symbol(symbol)  # e.g. AMIRCHAND is AEROPLANE on Yahoo
    for suffix in (".NS", ".BO"):
        for attempt in range(MAX_RETRIES):
            try:
                ticker = ticker_factory(f"{base}{suffix}")
                fast_info = ticker.fast_info
                market_cap = getattr(fast_info, "market_cap", None)
                price = getattr(fast_info, "last_price", None)
                if session_close_on is not None and (market_cap is not None or price is not None):
                    close = _close_on(ticker.history(period="5d", auto_adjust=False), session_close_on)
                    if close is None or not is_positive_number(price):
                        market_cap, price = None, None
                    else:
                        if market_cap is not None:
                            market_cap = float(market_cap) * close / float(price)
                        price = close
                if market_cap is not None:
                    return market_cap, (nse_price if nse_price is not None else price)
                if price is not None and nse_price is None:
                    nse_price = price
                break  # answered, just without a market cap: try the next exchange
            except Exception:
                if attempt < MAX_RETRIES - 1:
                    sleep(REQUEST_DELAY_SECONDS * 2)
    if nse_price is not None:
        return None, nse_price
    return None, None


IST = "Asia/Kolkata"
NSE_CLOSE_HOUR, NSE_CLOSE_MINUTE = 15, 30


def _ist_now(now=None):
    ts = pd.Timestamp.now(tz=IST) if now is None else pd.Timestamp(now)
    if ts.tzinfo is None:
        ts = ts.tz_localize(IST)
    return ts.tz_convert(IST)


def _session_completed(day, now_ist):
    """A session counts once it has closed: any earlier day, or today after 15:30 IST."""
    today = now_ist.date()
    if day < today:
        return True
    if day > today:
        return False
    return (now_ist.hour, now_ist.minute) >= (NSE_CLOSE_HOUR, NSE_CLOSE_MINUTE)


# NSE pre-open starts 09:00 IST; the close is 15:30 IST.
NSE_PREOPEN_HOUR, NSE_PREOPEN_MINUTE = 9, 0


def mid_session_close_date(session_iso, now_ist):
    """The date whose close to use for a quote fetched at now_ist, else None.

    From NSE pre-open (09:00 IST) on a weekday, Yahoo's live quote is TODAY's
    price -- moving until 15:30, then today's close -- while session_iso (the
    last COMPLETED session when the run started) is an earlier day. Returning
    that day makes the cap that day's close. Checked per quote, because a
    35-minute run can start before 09:00 and end after it, or start before
    15:30 and end after it. Before 09:00 the live quote already is the last
    close; on a weekday holiday re-basing is a no-op.
    """
    if session_iso is None or now_ist.weekday() >= 5:
        return None
    if (now_ist.hour, now_ist.minute) < (NSE_PREOPEN_HOUR, NSE_PREOPEN_MINUTE):
        return None
    day = date.fromisoformat(str(session_iso)[:10])
    return day if day < now_ist.date() else None


def _days_in(index):
    idx = pd.DatetimeIndex(index)
    if idx.tz is not None:
        idx = idx.tz_convert(IST)
    return {d.date() for d in idx}


def last_trading_session(history_factory=None, sleep=time.sleep,
                         intraday_factory=None, quote_time_factory=None, now=None):
    """ISO date of the most recent COMPLETED NSE session, from the Nifty itself.

    Stamping date.today() published "Prices as of" dates on which the market
    was shut (20 Oct and 10 Nov 2026). Raises if it can't be established: an
    invented date is worse than a red run the watchdog retries.

    Yahoo sometimes leaves the Close of the latest daily bar empty for a day
    or more (seen for 3 Dec 2026), so the daily closes alone can lag a real
    session and the release guard then blocks the publish as a "regression".
    Two more signals from the same feed fill that gap:
      * hourly Nifty bars -- a day with traded hourly bars was a session
        (holidays have none);
      * Yahoo's regularMarketTime -- the time of the latest quote.
    A candidate only counts if that session has already closed.
    """
    if history_factory is None:
        import yfinance as yf

        def history_factory():
            return yf.Ticker("^NSEI").history(period="15d")

        if intraday_factory is None:
            def intraday_factory():
                return yf.Ticker("^NSEI").history(period="10d", interval="60m")

        if quote_time_factory is None:
            def quote_time_factory():
                return yf.Ticker("^NSEI").get_history_metadata().get("regularMarketTime")

    now_ist = _ist_now(now)
    candidates = set()
    last_error = "no sessions returned"
    for attempt in range(3):
        try:
            history = history_factory()
            closes = history["Close"].dropna()
            candidates |= _days_in(closes.index)
            if candidates:
                break
        except Exception as exc:  # noqa: BLE001 - retried, then raised below
            last_error = repr(exc)
        if attempt < 2:
            sleep(5 * (attempt + 1))

    if intraday_factory is not None:
        try:
            intraday = intraday_factory()
            if "Close" in intraday:
                intraday = intraday[intraday["Close"].notna()]
            candidates |= _days_in(intraday.index)
        except Exception as exc:  # noqa: BLE001 - extra signal only
            print(f"  (hourly Nifty bars unavailable: {exc!r})")

    if quote_time_factory is not None:
        try:
            quote_time = quote_time_factory()
            if quote_time is not None:
                candidates |= {_ist_now(quote_time).date()}
        except Exception as exc:  # noqa: BLE001 - extra signal only
            print(f"  (Nifty quote time unavailable: {exc!r})")

    completed = [d for d in candidates if _session_completed(d, now_ist)]
    if completed:
        return max(completed).isoformat()
    raise RuntimeError(f"cannot determine the last NSE trading session: {last_error}")


def rescale_price_to_book(price_to_book, previous_cap, new_cap):
    """Same book value, new price. Unchanged when either cap is unusable."""
    if pd.isna(price_to_book) or not is_positive_number(previous_cap) or not is_positive_number(new_cap):
        return price_to_book
    return price_to_book * float(new_cap) / float(previous_cap)


def main():
    limit = None
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        limit = int(sys.argv[1])

    live_path = companies_csv_path()
    df = pd.read_csv(live_path)
    if "status" not in df.columns:
        df["status"] = "ok"
    for column in ("price_fail_since", "price_fail_runs"):
        if column not in df.columns:
            df[column] = pd.Series([pd.NA] * len(df), dtype="object")
        else:
            df[column] = df[column].astype("object")
    # Delisted companies are history: never fetched, never published.
    symbols = [s for s, st in zip(df["symbol"], df["status"]) if is_fetched(st)]
    if limit:
        symbols = symbols[:limit]
        print(f"TEST MODE: limiting to first {limit} symbols")

    updated, failed, skipped = 0, 0, 0
    uncounted_updated, uncounted_failed = 0, 0
    became_stale, recovered = [], []
    session_iso = last_trading_session()
    if mid_session_close_date(session_iso, _ist_now()) is not None:
        print(f"Running after NSE pre-open ({_ist_now():%H:%M} IST): pricing at the "
              f"{session_iso} close, not the live quote.")
    if "market_cap_as_of" not in df.columns:
        df["market_cap_as_of"] = pd.NA

    for i, symbol in enumerate(symbols, 1):
        market_cap, price = fetch_price_snapshot(
            symbol, session_close_on=mid_session_close_date(session_iso, _ist_now()))
        row_mask = df["symbol"] == symbol
        previous = df.loc[row_mask, "market_cap"].iloc[0]
        status_before = status_of(df.loc[row_mask, "status"].iloc[0])
        counted = counts_toward_breaker(status_before)

        decision = classify_price_update(previous, market_cap)
        if decision == "update":
            df.loc[row_mask, "market_cap"] = market_cap
            df.loc[row_mask, "market_cap_as_of"] = session_iso
            if "price_to_book" in df.columns:
                df.loc[row_mask, "price_to_book"] = rescale_price_to_book(
                    df.loc[row_mask, "price_to_book"].iloc[0], previous, market_cap)
            if counted:
                updated += 1
            else:
                uncounted_updated += 1
        elif decision == "fail":
            # Had a real cap yesterday, didn't get a usable one today —
            # keep last good, do not stamp today's date on a number we
            # did not refresh (or on a 20x feed error).
            if counted:
                failed += 1
            else:
                uncounted_failed += 1
        else:
            skipped += 1

        status_after, since, runs = next_price_health(
            status_before, df.loc[row_mask, "price_fail_since"].iloc[0],
            df.loc[row_mask, "price_fail_runs"].iloc[0], decision, session_iso,
            last_good=df.loc[row_mask, "market_cap_as_of"].iloc[0])
        df.loc[row_mask, "status"] = status_after
        df.loc[row_mask, "price_fail_since"] = since if since else pd.NA
        df.loc[row_mask, "price_fail_runs"] = runs if runs else pd.NA
        if status_after == "stale" and status_before != "stale":
            became_stale.append(symbol)
        elif status_before == "stale" and status_after != "stale":
            recovered.append(symbol)

        if i % 100 == 0:
            print(f"  {i}/{len(symbols)} processed ({updated} updated, {failed} failed, {skipped} no-cap)")

        time.sleep(REQUEST_DELAY_SECONDS)

    attempted = updated + failed
    print(f"\nDone: {updated} updated, {failed} failed, {skipped} already-uncapped "
          f"out of {len(symbols)} (attempted={attempted})")
    if uncounted_updated or uncounted_failed:
        print(f"Stale companies (outside the circuit breaker): {uncounted_updated} came back, "
              f"{uncounted_failed} still failing")
    if became_stale:
        print(f"Taken off the site after {STALE_AFTER_DAYS}+ days without a usable market cap "
              f"(rows kept as history): {', '.join(became_stale)}")
    if recovered:
        print(f"Back to normal: {', '.join(recovered)}")

    if circuit_breaker_tripped(failed, attempted, updated=updated):
        rate = (failed / attempted) if attempted else 1.0
        print(
            f"CIRCUIT BREAKER: {failed}/{attempted} previously-capped tickers failed "
            f"({rate:.0%} > {FAILURE_RATE_LIMIT:.0%}, updated={updated}). "
            "Not writing. Last good dataset is unchanged."
        )
        record_abort("circuit_breaker")
        sys.exit(1)

    if limit:
        print("TEST MODE: not writing the live companies CSV (a limited run only "
              "refreshed a subset — stamping market_cap_as_of over the full file "
              "would misrepresent untouched rows as freshly pulled). Re-run without "
              "a limit for a real refresh.")
        return

    df.to_csv(live_path, index=False)
    print(f"Wrote {live_path}")
    print(f"market_cap_as_of stamped only on the {updated} rows actually refreshed today.")


if __name__ == "__main__":
    main()
