"""Sector and industry for a company the universe updater adds.

Reads Yahoo's broad `sector` and granular `industry` labels (the same two
fields the original enrichment stored) and maps them with the same taxonomy
load_companies() uses: sector_v2 (classify_sector_v2) and the legacy
ey_bucket (classify_sector). A company is only returned when its industry
maps to a real v2 sector; anything else would export as "Unclassified" with
no peer group, so it waits instead.
"""

from .sector_mapping import classify_sector
from .sector_taxonomy_v2 import UNCLASSIFIED_V2, classify_sector_v2
from .yahoo_symbols import yahoo_symbol


def fetch_yahoo_labels(symbol):
    """Yahoo's (sector, industry) for a symbol, .NS then .BO; (None, None) if neither has them."""
    import yfinance as yf

    for suffix in (".NS", ".BO"):
        try:
            info = yf.Ticker(f"{yahoo_symbol(symbol)}{suffix}").info or {}
        except Exception:
            continue
        sector, industry = info.get("sector"), info.get("industry")
        if sector and industry:
            return sector, industry
    return None, None


def lookup_sector(symbol, fetch_labels=fetch_yahoo_labels):
    """CSV fields for a new company, or None if Yahoo has no sector or it doesn't map.

    Returns {"sector", "industry", "status"} (the live CSV's own columns) plus
    the derived "sector_v2" and "ey_bucket" the export will compute from them.
    """
    try:
        sector, industry = fetch_labels(symbol)
    except Exception as exc:
        print(f"  Yahoo sector lookup failed for {symbol} ({str(exc)[:80]})")
        return None
    sector = (sector or "").strip()
    industry = (industry or "").strip()
    if not sector or not industry:
        return None
    sector_v2 = classify_sector_v2(symbol, industry)
    if sector_v2 == UNCLASSIFIED_V2:
        return None
    return {"sector": sector, "industry": industry, "status": "ok",
            "sector_v2": sector_v2, "ey_bucket": classify_sector(sector, industry)}
