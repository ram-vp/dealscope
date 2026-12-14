"""Keep the company list in step with NSE's own list (runs before the quarterly pull).

  1. Download NSE's EQUITY_L.csv. If NSE is unreachable, or the file has
     fewer than 1500 EQ rows with a SYMBOL (short, HTML, renamed columns),
     change nothing, print a ::warning:: and exit 0: NSE being down must never
     fail the quarterly run. A live CSV under 1500 rows exits 1 unchanged.
  2. Add: an EQ-series symbol on NSE that is neither in the live companies CSV
     nor in data/removed_companies.csv is a candidate. Candidates are taken in
     symbol order and priced the same way as the daily refresh; only a
     company Yahoo has a market cap for AND whose Yahoo industry maps to a
     site sector (src/data/sector_lookup.py) is added, with that market cap,
     the last NSE session as market_cap_as_of, sector, industry and
     status "ok" (symbol, name, isin if the CSV has that column; every other
     field blank for the quarterly pull to fill). Without sector/industry/
     status the export would drop the row. At most MAX_ADDS_PER_RUN are
     added per run; the rest, and any company Yahoo could not price or
     classify, wait for a later run. Adds never fail the run.
  3. Delist: a live symbol missing from NSE's list is recorded in
     data/universe_missing.json (symbol -> first date it was missing). It is
     removed (moved to removed_companies.csv, reason "delisted from NSE") only
     when it was already missing on the previous run AND Yahoo has no price for
     it in the last 10 days. If it reappears, its entry is cleared.
  4. Safety: if removals > 5% of the universe, change nothing, print the list
     and exit 1 so the run fails visibly. (Adds are capped by step 2 instead.)

A symbol renamed on NSE but kept under its old name here (yahoo_symbols
aliases, e.g. ICICIPRULI -> ICICILIFE) counts as present, and its new NSE
symbol is not added a second time.

Rows are copied as text, so untouched companies stay byte-for-byte the same.

Run from the repo root:
    python3 scripts/update_universe.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.request
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.data.paths import PROJECT_ROOT, companies_csv_path  # noqa: E402
from src.data.sector_lookup import lookup_sector  # noqa: E402
from src.data.yahoo_symbols import YAHOO_SYMBOL_ALIASES, is_rights_entitlement, yahoo_symbol  # noqa: E402

NSE_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
NSE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Referer": "https://www.nseindia.com/",
    "Accept": "text/csv,*/*",
}
MIN_NSE_ROWS = 1500
MAX_REMOVAL_SHARE = 0.05
MAX_ADDS_PER_RUN = 60
PRICE_LOOKBACK_DAYS = 10
DELIST_REASON = "delisted from NSE"

REMOVED_CSV = PROJECT_ROOT / "data" / "removed_companies.csv"
STATE_JSON = PROJECT_ROOT / "data" / "universe_missing.json"


def fetch_nse_list():
    """NSE rows as dicts with stripped header names, or None if NSE is unreachable."""
    try:
        request = urllib.request.Request(NSE_URL, headers=NSE_HEADERS)
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode("utf-8-sig")
    except Exception as exc:
        print(f"NSE download failed: {str(exc)[:120]}")
        return None
    reader = csv.DictReader(io.StringIO(text))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def has_recent_price(symbol):
    """True if Yahoo has a close in the last 10 days. Any error counts as priced (keep)."""
    try:
        import yfinance as yf

        start = (date.today() - timedelta(days=PRICE_LOOKBACK_DAYS)).isoformat()
        history = yf.Ticker(f"{yahoo_symbol(symbol)}.NS").history(start=start, auto_adjust=False)
        return not history.empty and history["Close"].notna().any()
    except Exception as exc:
        print(f"  Yahoo check failed for {symbol} ({str(exc)[:80]}); keeping it")
        return True


def price_session():
    """The last completed NSE session, as the daily refresh stamps it."""
    from refresh_daily_prices import last_trading_session

    return last_trading_session()


def price_new_company(symbol, session):
    """Market cap for a new company, as the daily refresh prices it; None if Yahoo has none."""
    from refresh_daily_prices import _ist_now, fetch_price_snapshot, is_positive_number, mid_session_close_date

    market_cap, _price = fetch_price_snapshot(
        symbol, session_close_on=mid_session_close_date(session, _ist_now()))
    return market_cap if is_positive_number(market_cap) else None


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        return header, list(reader)


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def plan_changes(live_symbols, removed_symbols, nse_rows, missing, has_price, today):
    """Work out adds, removals and the new missing-state. Pure apart from has_price."""
    nse_all = {r.get("SYMBOL", "") for r in nse_rows} - {""}
    live = set(live_symbols)
    # Live symbols that NSE now lists under a new name (and Yahoo already follows).
    renamed_to = {YAHOO_SYMBOL_ALIASES[s] for s in live if s in YAHOO_SYMBOL_ALIASES}

    adds, seen = [], set()
    for row in nse_rows:
        symbol = row.get("SYMBOL", "")
        if (row.get("SERIES") == "EQ" and symbol and symbol not in live and symbol not in seen
                and symbol not in removed_symbols and symbol not in renamed_to
                and not is_rights_entitlement(symbol)):
            seen.add(symbol)  # NSE can list a symbol twice; add it once
            adds.append({"symbol": symbol, "name": row.get("NAME OF COMPANY", ""),
                         "isin": row.get("ISIN NUMBER", "")})
    adds.sort(key=lambda a: a["symbol"])

    new_missing, removals = {}, []
    for symbol in live_symbols:
        if symbol in nse_all or yahoo_symbol(symbol) in nse_all:
            continue  # listed (or back on the list): no entry
        first_missing = missing.get(symbol)
        if first_missing is None:
            new_missing[symbol] = today  # first miss: record only
        elif not has_price(symbol):
            removals.append(symbol)
        else:
            new_missing[symbol] = first_missing  # still traded somewhere: keep watching
    return adds, removals, new_missing


def price_adds(candidates, price_new, get_session, get_sector=lookup_sector):
    """Price and classify candidates in symbol order until MAX_ADDS_PER_RUN are ready.

    Returns (adds with market_cap, market_cap_as_of, sector, industry and status,
    symbols Yahoo could not price, symbols priced but with no mappable sector).
    If the last NSE session can't be established, nothing is added this run.
    """
    if not candidates:
        return [], [], []
    try:
        session = get_session()
    except Exception as exc:
        print(f"Could not establish the last NSE session ({str(exc)[:120]}); no companies added this run.")
        return [], [], []
    ready, unpriced, unclassified = [], [], []
    for a in candidates:
        if len(ready) >= MAX_ADDS_PER_RUN:
            break
        market_cap = price_new(a["symbol"], session)
        if market_cap is None:
            unpriced.append(a["symbol"])
            continue
        fields = get_sector(a["symbol"])
        if fields is None:
            unclassified.append(a["symbol"])
            continue
        ready.append({**a, "market_cap": market_cap, "market_cap_as_of": session,
                      "sector": fields["sector"], "industry": fields["industry"],
                      "status": fields["status"], "sector_v2": fields["sector_v2"]})
    return ready, unpriced, unclassified


def run(*, live_csv, removed_csv, state_json, fetch_nse, has_price, dry_run, today=None,
        price_new=None, get_session=None, get_sector=lookup_sector, added_file=None):
    today = today or date.today().isoformat()
    nse_rows = fetch_nse()
    # A renamed SYMBOL/SERIES column or an HTML page counts as unavailable too:
    # otherwise every live company would be recorded as missing.
    eq_rows = 0 if nse_rows is None else sum(r.get("SERIES") == "EQ" and bool(r.get("SYMBOL")) for r in nse_rows)
    if eq_rows < MIN_NSE_ROWS:
        count = "no" if nse_rows is None else f"{len(nse_rows)} rows, {eq_rows}"
        print(f"::warning::NSE list unavailable ({count} EQ rows with a SYMBOL, need {MIN_NSE_ROWS}). "
              "Universe unchanged; the quarterly run continues.")
        return 0

    header, rows = read_csv(live_csv)
    if len(rows) < MIN_NSE_ROWS:
        print(f"::error::Live companies CSV has only {len(rows)} rows (need {MIN_NSE_ROWS}); "
              "refusing to treat it as the universe. Nothing changed.")
        return 1
    removed_header, removed_rows = read_csv(removed_csv)
    missing = json.loads(Path(state_json).read_text()) if Path(state_json).exists() else {}

    col = {name: i for i, name in enumerate(header)}
    live_symbols = [r[col["symbol"]] for r in rows]
    removed_symbols = {r[removed_header.index("symbol")] for r in removed_rows}

    candidates, removals, new_missing = plan_changes(
        live_symbols, removed_symbols, nse_rows, missing, has_price, today)

    print(f"NSE rows: {len(nse_rows)} | universe: {len(rows)} | removed list: {len(removed_rows)}")
    print(f"New on NSE: {len(candidates)} | remove (delisted): {len(removals)} | "
          f"missing from NSE, watching: {len(new_missing)}")
    for s in removals:
        print(f"  - {s}  (missing since {missing[s]}, no Yahoo price in {PRICE_LOOKBACK_DAYS} days)")
    for s, d in sorted(new_missing.items()):
        print(f"  ? {s}  missing from NSE since {d}")

    limit = MAX_REMOVAL_SHARE * len(rows)
    if len(removals) > limit:
        print(f"::error::Too many removals: {len(removals)} > {MAX_REMOVAL_SHARE:.0%} of {len(rows)} "
              f"({limit:.0f}). Nothing changed; check the list above.")
        return 1

    adds, unpriced, unclassified = price_adds(
        candidates, price_new or price_new_company, get_session or price_session, get_sector)
    for a in adds:
        print(f"  + {a['symbol']}  {a['name']}  (market cap {a['market_cap']:.4g}, {a['market_cap_as_of']}; "
              f"{a['sector_v2']} / {a['industry']})")
    for s in unpriced:
        print(f"  . {s}  no Yahoo market cap; not added, retried next run")
    for s in unclassified:
        print(f"  . {s}  no Yahoo sector that maps to a site sector; not added, retried next run")
    print(f"Add: {len(adds)} (max {MAX_ADDS_PER_RUN} per run) | no Yahoo price: {len(unpriced)} | "
          f"no sector: {len(unclassified)} | waiting for later runs: {len(candidates) - len(adds)}")

    if dry_run:
        print("Dry run: nothing written.")
        return 0

    removing = set(removals)
    kept, gone = [], []
    for r in rows:
        (gone if r[col["symbol"]] in removing else kept).append(r)
    for a in adds:
        new_row = [""] * len(header)
        for field in ("symbol", "name", "isin", "market_cap", "market_cap_as_of",
                      "sector", "industry", "status"):
            if field in col:
                new_row[col[field]] = str(a[field])
        kept.append(new_row)

    for r in gone:
        isin = r[col["isin"]] if "isin" in col else ""
        values = {"symbol": r[col["symbol"]], "name": r[col["name"]] if "name" in col else "",
                  "isin": isin, "reason": DELIST_REASON, "date_removed": today}
        removed_rows.append([values.get(h, "") for h in removed_header])

    if adds or removals:
        write_csv(live_csv, header, kept)
    if removals:
        write_csv(removed_csv, removed_header, removed_rows)
    if new_missing != missing:
        Path(state_json).write_text(json.dumps(dict(sorted(new_missing.items())), indent=2) + "\n")
    if added_file:
        # The quarterly pull drops any of these it could not fill (refresh_quarterly_fundamentals.py).
        Path(added_file).write_text("".join(f"{a['symbol']}\n" for a in adds))
    print(f"Written: {len(adds)} added, {len(removals)} removed.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    parser.add_argument("--added-file", help="write the symbols added this run here, one per line")
    args = parser.parse_args(argv)
    return run(live_csv=companies_csv_path(), removed_csv=REMOVED_CSV, state_json=STATE_JSON,
               fetch_nse=fetch_nse_list, has_price=has_recent_price, dry_run=args.dry_run,
               added_file=args.added_file)


if __name__ == "__main__":
    sys.exit(main())
