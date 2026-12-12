"""Data anomalies found in the 13 Dec 2026 audit of the live dataset.

- 8 companies had no market cap but a market_cap_as_of of 2026-08-21.
- AMIRCHAND and ASHIKA: Yahoo knows them as AEROPLANE and ASHIKAG.
- GANGAFO-RE and SUMEET-RE: NSE rights entitlements duplicating
  GANGAFORGE and SUMEETINDS, every figure blank.

Run: python3 tests/test_data_anomalies.py
"""

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from refresh_daily_prices import fetch_price_snapshot  # noqa: E402
from src.data.export_checks import company_problems  # noqa: E402
from src.data.yahoo_symbols import YAHOO_SYMBOL_ALIASES, is_rights_entitlement, yahoo_symbol  # noqa: E402

failures = 0
checks = 0


def check(name, cond, detail=""):
    global failures, checks
    checks += 1
    if not cond:
        failures += 1
        print(f"  FAIL  {name}{('  -- ' + detail) if detail else ''}")
    else:
        print(f"  ok    {name}")


print("=== Yahoo symbol aliases ===")
check("AMIRCHAND -> AEROPLANE", yahoo_symbol("AMIRCHAND") == "AEROPLANE")
check("ASHIKA -> ASHIKAG", yahoo_symbol("ASHIKA") == "ASHIKAG")
check("everything else unchanged", yahoo_symbol("RELIANCE") == "RELIANCE")
check("whitespace tolerated", yahoo_symbol(" ASHIKA ") == "ASHIKAG")
check("no alias points at another dataset symbol's own name",
      all(k != v for k, v in YAHOO_SYMBOL_ALIASES.items()))

calls = []


def factory(symbol):
    calls.append(symbol)
    caps = {"AEROPLANE.NS": (2.859e10, 276.08)}
    cap, price = caps.get(symbol, (None, None))
    return SimpleNamespace(fast_info=SimpleNamespace(market_cap=cap, last_price=price))


cap, price = fetch_price_snapshot("AMIRCHAND", ticker_factory=factory, sleep=lambda _s: None)
check("daily refresh asks Yahoo for the alias", calls and calls[0] == "AEROPLANE.NS", str(calls))
check("and gets the cap back", cap == 2.859e10, str(cap))

src = (REPO_ROOT / "refresh_quarterly_fundamentals.py").read_text()
check("quarterly fundamentals use the alias for .info", 'yf.Ticker(f"{yahoo_symbol(symbol)}.NS")' in src)
check("quarterly ROCE uses the alias", "fetch_roce(yahoo_symbol(symbol))" in src)

print("=== Rights entitlements ===")
check("GANGAFO-RE is a rights entitlement", is_rights_entitlement("GANGAFO-RE"))
check("SUMEET-RE is a rights entitlement", is_rights_entitlement("sumeet-re"))
check("GANGAFORGE is a share", not is_rights_entitlement("GANGAFORGE"))
check("a symbol merely containing RE is a share", not is_rights_entitlement("RELIANCE"))

from export_for_frontend import clean_companies_for_export  # noqa: E402

frame = pd.read_csv(sorted((REPO_ROOT / "data" / "enriched").glob("dealscope_base_*.csv"))[-1])
before = len(frame)
had_rights = int(frame["symbol"].map(is_rights_entitlement).sum())
cleaned = clean_companies_for_export(frame)
check("export drops every -RE row", not cleaned["symbol"].map(is_rights_entitlement).any())
check("and nothing else", len(cleaned) == before - had_rights, f"{before} -> {len(cleaned)} ({had_rights} -RE)")
check("the real companies stay", {"GANGAFORGE", "SUMEETINDS"} <= set(cleaned["symbol"]))

print("=== Export validation catches the anomalies ===")
base = {"ticker": "ABC", "name": "Abc Ltd", "sector": "Chemicals", "as_of_date": "2026-11-22"}
today = date(2026, 12, 13)
check("clean row passes", company_problems([dict(base, market_cap=1e9, market_cap_as_of="2026-12-11")], today) == [])
p = company_problems([dict(base, market_cap=None, market_cap_as_of="2026-08-21")], today)
check("cap date without a cap is rejected", any("market_cap_as_of with no market_cap" in x for x in p), str(p))
check("no cap and no date is fine (shown as N/A)", company_problems([dict(base, market_cap=None, market_cap_as_of=None)], today) == [])
p = company_problems([dict(base, ticker="GANGAFO-RE")], today)
check("a -RE ticker is rejected", any("rights entitlement" in x for x in p), str(p))

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
