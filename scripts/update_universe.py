"""Keep the company list in step with NSE's own list (runs before the quarterly pull).

  1. Download NSE's EQUITY_L.csv. If NSE is unreachable or the file is short
     (< 1500 rows), change nothing and exit 0: NSE being down must never fail
     the quarterly run.
  2. Add: an EQ-series symbol on NSE that is neither in the live companies CSV
     nor in data/removed_companies.csv gets a minimal row (symbol, name, and
     isin if the CSV has that column; everything else blank). The quarterly
     pull fills what Yahoo has; a company still missing what the site needs is
     handled by the existing removal path.
  3. Delist: a live symbol missing from NSE's list is recorded in
     data/universe_missing.json (symbol -> first date it was missing). It is
     removed (moved to removed_companies.csv, reason "delisted from NSE") only
     when it was already missing on the previous run AND Yahoo has no price for
     it in the last 10 days. If it reappears, its entry is cleared.
  4. Safety: if adds + removals > 5% of the universe, change nothing, print the
     list and exit 1 so the run fails visibly.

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
from src.data.yahoo_symbols import YAHOO_SYMBOL_ALIASES, is_rights_entitlement, yahoo_symbol  # noqa: E402

NSE_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
NSE_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Referer": "https://www.nseindia.com/",
    "Accept": "text/csv,*/*",
}
MIN_NSE_ROWS = 1500
MAX_CHANGE_SHARE = 0.05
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

    adds = []
    for row in nse_rows:
        symbol = row.get("SYMBOL", "")
        if (row.get("SERIES") == "EQ" and symbol and symbol not in live
                and symbol not in removed_symbols and symbol not in renamed_to
                and not is_rights_entitlement(symbol)):
            adds.append({"symbol": symbol, "name": row.get("NAME OF COMPANY", ""),
                         "isin": row.get("ISIN NUMBER", "")})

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


def run(*, live_csv, removed_csv, state_json, fetch_nse, has_price, dry_run, today=None):
    today = today or date.today().isoformat()
    nse_rows = fetch_nse()
    if nse_rows is None or len(nse_rows) < MIN_NSE_ROWS:
        count = "no" if nse_rows is None else len(nse_rows)
        print(f"NSE list unavailable ({count} rows, need {MIN_NSE_ROWS}). "
              "Universe unchanged; the quarterly run continues.")
        return 0

    header, rows = read_csv(live_csv)
    removed_header, removed_rows = read_csv(removed_csv)
    missing = json.loads(Path(state_json).read_text()) if Path(state_json).exists() else {}

    col = {name: i for i, name in enumerate(header)}
    live_symbols = [r[col["symbol"]] for r in rows]
    removed_symbols = {r[removed_header.index("symbol")] for r in removed_rows}

    adds, removals, new_missing = plan_changes(
        live_symbols, removed_symbols, nse_rows, missing, has_price, today)

    print(f"NSE rows: {len(nse_rows)} | universe: {len(rows)} | removed list: {len(removed_rows)}")
    print(f"Add: {len(adds)} | remove (delisted): {len(removals)} | "
          f"missing from NSE, watching: {len(new_missing)}")
    for a in adds:
        print(f"  + {a['symbol']}  {a['name']}")
    for s in removals:
        print(f"  - {s}  (missing since {missing[s]}, no Yahoo price in {PRICE_LOOKBACK_DAYS} days)")
    for s, d in sorted(new_missing.items()):
        print(f"  ? {s}  missing from NSE since {d}")

    limit = MAX_CHANGE_SHARE * len(rows)
    if len(adds) + len(removals) > limit:
        print(f"::error::Universe change too large: {len(adds)} adds + {len(removals)} removals "
              f"> {MAX_CHANGE_SHARE:.0%} of {len(rows)} ({limit:.0f}). Nothing changed; check the list above.")
        return 1

    if dry_run:
        print("Dry run: nothing written.")
        return 0

    removing = set(removals)
    kept, gone = [], []
    for r in rows:
        (gone if r[col["symbol"]] in removing else kept).append(r)
    for a in adds:
        new_row = [""] * len(header)
        for field in ("symbol", "name", "isin"):
            if field in col:
                new_row[col[field]] = a[field]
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
    print(f"Written: {len(adds)} added, {len(removals)} removed.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    args = parser.parse_args(argv)
    return run(live_csv=companies_csv_path(), removed_csv=REMOVED_CSV, state_json=STATE_JSON,
               fetch_nse=fetch_nse_list, has_price=has_recent_price, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
