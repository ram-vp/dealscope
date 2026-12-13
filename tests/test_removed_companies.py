"""Companies removed for broken or incomplete data stay removed.

data/removed_companies.csv lists every company taken out of the live dataset
(14 Dec 2026) so it can be revisited later. Nothing may re-add them: the daily
and quarterly refresh only iterate the live companies CSV.

Run: python3 tests/test_removed_companies.py
"""

import json
import re
import sys
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.data.yahoo_symbols import YAHOO_SYMBOL_ALIASES, yahoo_symbol  # noqa: E402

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


removed = pd.read_csv(REPO_ROOT / "data" / "removed_companies.csv", dtype=str, keep_default_na=False)
live_csv = json.loads((REPO_ROOT / "data" / "live.json").read_text())["companies"]
live = pd.read_csv(REPO_ROOT / live_csv, usecols=["symbol"])
exported = {c["ticker"] for c in json.loads((REPO_ROOT / "data" / "frontend" / "companies.json").read_text())}

print("=== The removed list ===")
check("columns", list(removed.columns) == ["symbol", "name", "isin", "reason", "date_removed"], str(list(removed.columns)))
check("not empty", len(removed) > 0)
check("one row per symbol", not removed["symbol"].duplicated().any())
check("every row has a symbol, name and reason",
      (removed[["symbol", "name", "reason"]].apply(lambda s: s.str.strip()) != "").all().all())
check("date_removed is an ISO date",
      removed["date_removed"].map(lambda d: bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", d))).all())
check("isin is blank or a 12-character Indian ISIN",
      removed["isin"].map(lambda i: i == "" or bool(re.fullmatch(r"IN[A-Z0-9]{10}", i))).all())

print("=== Removed companies stay removed ===")
back = sorted(set(removed["symbol"]) & set(live["symbol"]))
check("none is in the live companies CSV", not back, ", ".join(back))
back = sorted(set(removed["symbol"]) & exported)
check("none is in the published companies.json", not back, ", ".join(back))
for script in ("refresh_daily_prices.py", "refresh_quarterly_fundamentals.py"):
    src = (REPO_ROOT / script).read_text()
    check(f"{script} reads no other company list", not re.search(r"EQUITY_L|nseindia|archives", src, re.I))

print("=== Renamed on NSE: kept through a Yahoo alias ===")
check("ICICIPRULI -> ICICILIFE", yahoo_symbol("ICICIPRULI") == "ICICILIFE")
check("MAHSCOOTER -> BAJAJNIV", yahoo_symbol("MAHSCOOTER") == "BAJAJNIV")
check("NOVARTIND -> EVONILE", yahoo_symbol("NOVARTIND") == "EVONILE")
check("every aliased company is still live", set(YAHOO_SYMBOL_ALIASES) <= set(live["symbol"]))
clash = sorted(set(YAHOO_SYMBOL_ALIASES.values()) & set(live["symbol"]))
check("no alias target is another live company", not clash, ", ".join(clash))

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
