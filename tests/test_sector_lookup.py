"""src/data/sector_lookup.py: a new company's sector, from fake Yahoo labels.

Run: python3 tests/test_sector_lookup.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.data.sector_lookup import lookup_sector  # noqa: E402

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


def labels(sector, industry):
    return lambda symbol: (sector, industry)


def boom(symbol):
    raise RuntimeError("Yahoo down")


print("=== Maps ===")
got = lookup_sector("NEWCO", labels("Healthcare", "Drug Manufacturers - Specialty & Generic"))
check("pharma maps to the v2 sector, raw labels kept, status ok",
      got == {"sector": "Healthcare", "industry": "Drug Manufacturers - Specialty & Generic",
              "status": "ok", "sector_v2": "Healthcare & Lifesciences", "ey_bucket": "Lifesciences"},
      str(got))
got = lookup_sector("NEWCO", labels(" Technology ", " Software - Application "))
check("labels are stripped", got and got["industry"] == "Software - Application"
      and got["sector_v2"] == "Technology & IT Services", str(got))
got = lookup_sector("SRF", labels("Industrials", "Conglomerates"))
check("per-symbol override wins, as in the export", got and got["sector_v2"] == "Chemicals", str(got))

print("=== Unmapped or missing -> None ===")
check("no sector", lookup_sector("NEWCO", labels(None, "Auto Parts")) is None)
check("no industry", lookup_sector("NEWCO", labels("Consumer Cyclical", None)) is None)
check("both blank", lookup_sector("NEWCO", labels("", "  ")) is None)
check("industry not in the taxonomy", lookup_sector("NEWCO", labels("Industrials", "Made Up Industry")) is None)
check("Yahoo error", lookup_sector("NEWCO", boom) is None)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
