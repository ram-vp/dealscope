"""NSE symbol -> Yahoo Finance symbol, and instruments that are not shares.

The dataset keeps the NSE symbol it was built with; only the Yahoo request
changes. Every alias below was checked against Yahoo's own longName on
13 Dec 2026, so no company is swapped for a different one:

  AMIRCHAND -> AEROPLANE.NS  "Amir Chand Jagdish Kumar (Exports) Limited"
  ASHIKA    -> ASHIKAG.NS    "Ashika Global Securities Limited"

Without the alias Yahoo answers 404 for both, so their market cap was blank
on the site and their fundamentals stopped refreshing after 2026-07-11.

Renamed on NSE (old ISIN now under the new symbol on NSE's EQUITY_L list,
and Yahoo's longName matches; checked 14 Dec 2026):

  ICICIPRULI -> ICICILIFE.NS  "ICICI Life Insurance Limited"   INE726G01019
  MAHSCOOTER -> BAJAJNIV.NS   "Bajaj Nivesh Limited"           INE288A01013
  NOVARTIND  -> EVONILE.NS    "Evonile Pharma Limited"         INE234A01025
"""

from __future__ import annotations

YAHOO_SYMBOL_ALIASES = {
    "AMIRCHAND": "AEROPLANE",
    "ASHIKA": "ASHIKAG",
    "ICICIPRULI": "ICICILIFE",
    "MAHSCOOTER": "BAJAJNIV",
    "NOVARTIND": "EVONILE",
}

# NSE lists rights entitlements as separate "-RE" symbols. They are not
# shares of a company: GANGAFO-RE and SUMEET-RE duplicated GANGAFORGE and
# SUMEETINDS (both already in the universe) with every figure blank.
RIGHTS_ENTITLEMENT_SUFFIX = "-RE"


def yahoo_symbol(symbol):
    """The base symbol to ask Yahoo for (no .NS/.BO suffix)."""
    text = str(symbol).strip()
    return YAHOO_SYMBOL_ALIASES.get(text, text)


def is_rights_entitlement(symbol):
    return str(symbol).strip().upper().endswith(RIGHTS_ENTITLEMENT_SUFFIX)
