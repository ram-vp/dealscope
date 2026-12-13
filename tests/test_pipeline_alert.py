"""Alert only on what visitors would notice, or on a safety brake.

Run: python3 tests/test_pipeline_alert.py
"""

import importlib.util
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / ".github" / "scripts"))
spec = importlib.util.spec_from_file_location("pipeline_alert", REPO_ROOT / ".github" / "scripts" / "pipeline_alert.py")
pa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pa)

from src.data.abort_marker import record_abort  # noqa: E402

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


NOW = datetime(2026, 12, 18, 12, 30, tzinfo=timezone.utc)   # Friday, after the 11:40 UTC trigger
FRESH = {"prices_as_of": "2026-12-17", "fundamentals_as_of": "2026-12-16"}

print("=== Success ===")
d = pa.decide("daily", "success", [], FRESH, NOW)
check("a successful run is ok", d["level"] == "ok", str(d))
check("success with unreadable live dates is still ok", pa.decide("daily", "success", [], None, NOW)["level"] == "ok")

print("=== Transient failures stay quiet while the data is fresh ===")
d = pa.decide("daily", "failure", [], FRESH, NOW)
check("daily failure, prices 0 sessions behind -> quiet", d["level"] == "quiet", str(d))
check("quiet says how fresh the data is", "trading sessions behind" in (d["freshness"] or ""), str(d))
d = pa.decide("daily", "failure", [], {**FRESH, "prices_as_of": "2026-12-14"}, NOW)   # Mon; Tue-Thu missing
check("3 sessions behind -> still quiet", d["level"] == "quiet", str(d))
d = pa.decide("daily", "cancelled", [], FRESH, NOW)
check("a cancelled or timed-out run is treated the same", d["level"] == "quiet", str(d))
d = pa.decide("daily", "unknown", [], FRESH, NOW)
check("a run that never reported (runner died) is treated the same", d["level"] == "quiet", str(d))
d = pa.decide("quarterly", "failure", [], {**FRESH, "fundamentals_as_of": "2026-10-19"}, NOW)   # 60 days
check("quarterly failure, fundamentals 60 days old -> quiet", d["level"] == "quiet", str(d))
check("news failures are quiet (not one of the alert conditions)", pa.decide("news", "failure", [], FRESH, NOW)["level"] == "quiet")

print("=== Stale live data alerts ===")
d = pa.decide("daily", "failure", [], {**FRESH, "prices_as_of": "2026-12-11"}, NOW)   # Fri; Mon-Thu missing
check("4 sessions behind -> alert", d["level"] == "alert", str(d))
check("the alert says how far behind", any("4 trading sessions behind" in r for r in d["reasons"]), str(d))
d = pa.decide("quarterly", "failure", [], {**FRESH, "fundamentals_as_of": "2026-10-18"}, NOW)   # 61 days
check("fundamentals 61 days old -> alert", d["level"] == "alert", str(d))
d = pa.decide("daily", "failure", [], {"prices_as_of": "soon"}, NOW)
check("a live date that can't be parsed -> alert (the site is wrong)", d["level"] == "alert", str(d))

print("=== Safety brakes alert at once ===")
for reason in ("circuit_breaker", "quarterly_pull_broken", "publish_gate", "release_guard"):
    d = pa.decide("daily", "failure", [reason], FRESH, NOW)
    check(f"{reason} -> alert even with fresh data", d["level"] == "alert", str(d))
d = pa.decide("daily", "failure", ["something_new"], FRESH, NOW)
check("an unrecognised reason is an alert, never ignored", d["level"] == "alert", str(d))
d = pa.decide("daily", "failure", ["circuit_breaker", "circuit_breaker"], FRESH, NOW)
check("a repeated reason is reported once", len(d["reasons"]) == 1, str(d))

print("=== The universe brake is a notice, not a data alert ===")
d = pa.decide("quarterly", "success", ["universe_brake"], FRESH, NOW)
check("refresh succeeded with the universe brake -> ok plus a notice", d["level"] == "ok" and len(d["notices"]) == 1, str(d))

print("=== Can't read the live dates ===")
d = pa.decide("daily", "failure", [], None, NOW)
check("failure + unreadable live dates -> no alert, no ping (deadline decides)", d["level"] == "unknown", str(d))

print("=== Abort markers ===")
check("comma list parsed", pa.parse_aborts("circuit_breaker, release_guard") == ["circuit_breaker", "release_guard"])
check("blank parsed as none", pa.parse_aborts("") == [] and pa.parse_aborts(None) == [])
with tempfile.TemporaryDirectory() as tmp:
    marker = Path(tmp) / "abort"
    os.environ["DEALSCOPE_ABORT_FILE"] = str(marker)
    record_abort("circuit_breaker")
    record_abort("release_guard")
    check("record_abort appends one reason per line", marker.read_text().split() == ["circuit_breaker", "release_guard"])
    try:
        record_abort("typo")
        check("record_abort refuses an unknown reason", False)
    except ValueError:
        check("record_abort refuses an unknown reason", True)
    del os.environ["DEALSCOPE_ABORT_FILE"]
record_abort("circuit_breaker")
check("record_abort without DEALSCOPE_ABORT_FILE is a no-op (local runs)", True)

print(f"\n{checks - failures}/{checks} checks passed")
if failures:
    sys.exit(1)
