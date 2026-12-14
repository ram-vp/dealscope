"""Fundamentals refresh (runs monthly; companies report quarterly).

Re-pulls the numbers that actually change when companies report — revenue,
EBITDA, margins, ROCE, debt, and the related income-statement / ratio fields —
and merges them into a NEW dated snapshot. Never overwrites the live dataset.
promote_snapshot.py then sanitizes it and runs the publish gate; the workflow
publishes automatically if the gate passes. No human review step.

Column-safe: only the fields this script actually fetched are written, and
only when the new value is real. A missing yfinance field never blanks a
last-good number. A failed ticker is left byte-for-byte as it was.

Currency guard: USD-reported symbols (currency_flag != OK) do not get
currency-denominated fields written — the 2026-07 INFY/HCLTECH bug.

Run from the repo root:
    python3 refresh_quarterly_fundamentals.py

Env vars (set by quarterly_refresh.yml):
    DEALSCOPE_INPUT_FILE   live base CSV to merge into
    DEALSCOPE_OUTPUT_DIR   where to write the dated snapshot
    DEALSCOPE_LIMIT        test-only: first N symbols
    DEALSCOPE_ADDED_FILE   symbols scripts/update_universe.py added this run;
                           any of them still without as_of_date after the pull
                           is dropped (the export refuses a row without one)
                           and waits for the updater's next run
"""

from __future__ import annotations

import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import yfinance as yf

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))

from src.data.enrich_v2 import fetch_roce  # noqa: E402 — established ROCE formula, not reimplemented
from src.data.paths import companies_csv_path  # noqa: E402
from src.data.yahoo_symbols import yahoo_symbol  # noqa: E402

INPUT_FILE = os.environ.get("DEALSCOPE_INPUT_FILE", str(companies_csv_path()))
OUTPUT_DIR = Path(os.environ.get("DEALSCOPE_OUTPUT_DIR", REPO_ROOT / "data" / "snapshots"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
_STAMP = datetime.now().strftime("%Y-%m-%d")
OUTPUT_CSV = OUTPUT_DIR / f"dealscope_{_STAMP}.csv"

SLEEP_BETWEEN = 1.2
# Above this share of tickers returning nothing, the pull is broken: go red.
FAILURE_RATE_LIMIT = 0.25
BATCH_SIZE = 100
MAX_RETRIES = 2

# yfinance info keys -> dataset columns. Ratios arrive as fractions (0.129)
# and are stored as percentages (12.9), same convention as enrich_universe_gap.py.
INFO_CORE = {
    "revenue": ("totalRevenue", False),
    "ebitda": ("ebitda", False),
    "total_debt": ("totalDebt", False),
    "net_income": ("netIncomeToCommon", False),
    "revenue_growth_pct": ("revenueGrowth", True),
    "ebitda_margin_pct": ("ebitdaMargins", True),
    "return_on_equity_pct": ("returnOnEquity", True),
    "current_ratio": ("currentRatio", False),
    "quick_ratio": ("quickRatio", False),
    "debt_to_equity": ("debtToEquity", False),
    "return_on_assets": ("returnOnAssets", False),
    "beta": ("beta", False),
    "peg_ratio": ("pegRatio", False),
    "enterprise_value": ("enterpriseValue", False),
    "total_cash": ("totalCash", False),
    "operating_cash_flow": ("operatingCashflow", False),
    "free_cash_flow": ("freeCashflow", False),
    "price_to_book": ("priceToBook", False),
    "trailing_pe": ("trailingPE", False),
    # Published as promoter_holding_pct. Was never refreshed after July 2026.
    "insider_holding_pct": ("heldPercentInsiders", True),
}

# Never write these from a USD-reported yfinance payload.
CURRENCY_SENSITIVE = {
    "revenue",
    "ebitda",
    "total_debt",
    "net_income",
    "total_assets",
    "retained_earnings",
    "working_capital",
    "total_cash",
    "operating_cash_flow",
    "free_cash_flow",
    "enterprise_value",
}


def pct(value):
    return round(value * 100, 4) if isinstance(value, (int, float)) else None


def scalar(frame, label):
    if frame is None or getattr(frame, "empty", True) or label not in frame.index:
        return None
    latest = frame.columns[0]
    value = frame.loc[label, latest]
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def fetch_fundamentals(symbol):
    """Return a dict of dataset-column -> value. Missing keys mean 'leave last good'."""
    ticker = yf.Ticker(f"{yahoo_symbol(symbol)}.NS")
    info = None
    last_err = None
    for attempt in range(MAX_RETRIES):
        try:
            info = ticker.info
            break
        except Exception as exc:
            last_err = exc
            if attempt < MAX_RETRIES - 1:
                time.sleep(SLEEP_BETWEEN * 2)
    if info is None:
        raise RuntimeError(f".info failed: {last_err}")

    fin_currency = info.get("financialCurrency", "INR") or "INR"
    currency_ok = fin_currency == "INR"
    out = {
        "financial_currency": fin_currency,
        "currency_flag": "OK" if currency_ok else "USD_REPORTED",
        "data_pull_date": date.today().isoformat(),
    }

    for column, (info_key, as_pct) in INFO_CORE.items():
        raw = info.get(info_key)
        value = pct(raw) if as_pct else raw
        if value is None or isinstance(value, str):  # Yahoo sends "Infinity" as text
            continue
        if isinstance(value, float) and (pd.isna(value) or value in (float("inf"), float("-inf"))):
            continue
        if not currency_ok and column in CURRENCY_SENSITIVE:
            continue
        out[column] = value

    # margin 0 with no EBITDA is Yahoo's "not applicable" (banks). The one case
    # where a missing value must replace last-good: the last-good was this fake zero.
    if out.get("ebitda_margin_pct") == 0 and info.get("ebitda") is None:
        out["ebitda_margin_pct"] = float("nan")

    # Impossible margin is a data error, not a real company. Keep last good.
    margin = out.get("ebitda_margin_pct")
    if margin is not None and abs(margin) > 100:
        out.pop("ebitda_margin_pct", None)
        out.pop("ebitda", None)

    try:
        bs = ticker.balance_sheet
    except Exception:
        bs = pd.DataFrame()

    if not getattr(bs, "empty", True) and currency_ok:
        total_assets = scalar(bs, "Total Assets")
        retained = scalar(bs, "Retained Earnings")
        current_assets = scalar(bs, "Current Assets")
        current_liab = scalar(bs, "Current Liabilities")
        if total_assets is not None:
            out["total_assets"] = total_assets
        if retained is not None:
            out["retained_earnings"] = retained
        if current_assets is not None and current_liab is not None:
            out["working_capital"] = current_assets - current_liab

    roce_value, _reason = fetch_roce(yahoo_symbol(symbol))
    if roce_value not in ("", None):
        try:
            out["return_on_capital_employed_pct"] = float(roce_value)
        except (TypeError, ValueError):
            pass

    # Stamp as_of_date only when at least one core P&L / leverage field landed.
    core_landed = any(
        k in out and not pd.isna(out[k])
        for k in ("revenue", "ebitda", "total_debt", "return_on_capital_employed_pct", "ebitda_margin_pct")
    )
    if core_landed:
        out["as_of_date"] = date.today().isoformat()

    return out


def apply_fields(frame, symbol, fields):
    """Write only provided fields onto the matching row."""
    mask = frame["symbol"] == symbol
    for column, value in fields.items():
        if column not in frame.columns:
            frame[column] = pd.NA
        frame.loc[mask, column] = value


def is_landed(fields):
    """Yahoo answers a throttled request with an empty dict, not an exception."""
    return "as_of_date" in fields


def read_added(path):
    """Symbols the universe updater added this run (empty if no file)."""
    if not path or not Path(path).exists():
        return []
    return [s.strip() for s in Path(path).read_text().splitlines() if s.strip()]


def drop_unfilled_adds(frame, added):
    """Drop rows added this run that still have no as_of_date. Pre-existing rows are never touched."""
    if not added or "as_of_date" not in frame.columns:
        return frame, []
    unfilled = frame["symbol"].isin(added) & frame["as_of_date"].isna()
    return frame[~unfilled].reset_index(drop=True), frame.loc[unfilled, "symbol"].tolist()


def pull_is_broken(failed, attempted):
    return attempted <= 0 or failed / attempted > FAILURE_RATE_LIMIT


def main():
    print(f"Loading live dataset: {INPUT_FILE}")
    df = pd.read_csv(INPUT_FILE)
    print(f"Loaded {len(df)} companies, {len(df.columns)} columns")

    symbols = df["symbol"].tolist()
    limit = os.environ.get("DEALSCOPE_LIMIT")
    if limit:
        symbols = symbols[: int(limit)]
        print(f"DEALSCOPE_LIMIT={limit} — refreshing first {len(symbols)} of {len(df)} "
              f"(output still has all {len(df)} rows)")
    # Companies added this run sit at the end of the CSV; a limit must never skip them.
    added = read_added(os.environ.get("DEALSCOPE_ADDED_FILE"))
    live = set(df["symbol"])
    symbols += [s for s in added if s in live and s not in symbols]

    merged = df.copy()
    updated, failed = 0, 0

    for i, symbol in enumerate(symbols, 1):
        print(f"[{i}/{len(symbols)}] {symbol}.NS ...", end=" ", flush=True)
        try:
            fields = fetch_fundamentals(symbol)
            if is_landed(fields):
                apply_fields(merged, symbol, fields)
                updated += 1
                print("OK")
            else:
                failed += 1
                print("EMPTY: no fundamentals returned; keeping last good")
        except Exception as exc:
            failed += 1
            print(f"ERROR: {str(exc)[:80]}")

        if i % BATCH_SIZE == 0:
            merged.to_csv(OUTPUT_CSV, index=False)
            print(f"  Saved progress ({updated} updated, {failed} failed)")

        time.sleep(SLEEP_BETWEEN)

    attempted = updated + failed
    if pull_is_broken(failed, attempted):
        print(f"::error::Fundamentals pull is broken: {failed}/{attempted} tickers returned nothing "
              f"(limit {FAILURE_RATE_LIMIT:.0%}). Nothing will be promoted.")
        sys.exit(1)

    merged, dropped = drop_unfilled_adds(merged, added)
    print(f"New companies: {len(added)} added this run, {len(dropped)} dropped with no fundamentals "
          f"(they wait for the next run){': ' + ', '.join(dropped) if dropped else ''}")

    merged.to_csv(OUTPUT_CSV, index=False)
    print(f"\nDone: {updated} updated, {failed} failed of {len(symbols)} attempted; "
          f"{len(merged)} rows written -> {OUTPUT_CSV}")

    if limit:
        print("TEST MODE: snapshot written for pipeline smoke-test. Do not promote a limited run.")


if __name__ == "__main__":
    main()
