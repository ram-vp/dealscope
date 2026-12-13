"""Stale companies leave the site through data/removed_companies.csv, never hidden.

Runs the daily refresh's main() on a small temporary CSV with a fake price
feed: a company with no fresh price for over STALE_AFTER_DAYS moves to the
removed list; if more than 5% would go, none go and an alert is raised; a
normal run raises no alert at all.

Run: python3 tests/test_stale_removal.py
"""

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import refresh_daily_prices as rdp  # noqa: E402

spec = importlib.util.spec_from_file_location("healthcheck_ping", REPO_ROOT / ".github" / "scripts" / "healthcheck_ping.py")
ping = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ping)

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


SESSION = "2026-12-14"
REMOVED_HEADER = "symbol,name,isin,reason,date_removed\nOLDCO,Old Co Ltd,,removed earlier,2026-12-01\n"


def run(n_companies, broken, last_price_of_broken="2026-11-01"):
    """main() on n_companies; `broken` of them get no price from the feed."""
    d = Path(tempfile.mkdtemp())
    live, removed, alert = d / "live.csv", d / "removed.csv", d / "alert.md"
    pd.DataFrame({
        "symbol": [f"C{i:03d}" for i in range(n_companies)],
        "name": [f"Company {i}" for i in range(n_companies)],
        "market_cap": [1000.0] * n_companies,
        "market_cap_as_of": ["2026-12-11"] * (n_companies - broken) + [last_price_of_broken] * broken,
        "status": ["ok"] * n_companies,
    }).to_csv(live, index=False)
    removed.write_text(REMOVED_HEADER)
    bad = {f"C{i:03d}" for i in range(n_companies - broken, n_companies)}

    rdp.companies_csv_path = lambda: live
    rdp.REMOVED_COMPANIES_CSV = removed
    rdp.REQUEST_DELAY_SECONDS = 0
    rdp.last_trading_session = lambda: SESSION
    rdp.fetch_price_snapshot = lambda symbol, **_: (None, None) if symbol in bad else (1010.0, 10.0)
    os.environ["DEALSCOPE_ALERT_FILE"] = str(alert)
    sys.argv = ["refresh_daily_prices.py"]
    rdp.main()
    return (pd.read_csv(live), pd.read_csv(removed, dtype=str, keep_default_na=False),
            alert.read_text() if alert.exists() else "", alert)


print("=== A normal run: nothing removed, no alert ===")
live, removed, alert, alert_path = run(40, broken=0)
check("every company stays live", len(live) == 40, str(len(live)))
check("removed list untouched", removed["symbol"].tolist() == ["OLDCO"], str(removed["symbol"].tolist()))
check("no alert written", alert == "", alert)
calls = []
ping.ensure_failure_issue = lambda *a, **k: calls.append((a, k)) or "https://example/issue/1"
os.environ.update(GITHUB_TOKEN="t", GITHUB_REPOSITORY="o/r", GITHUB_RUN_ID="1")
check("notice step: nothing to report, exit 0", ping.notice() == 0)
check("notice step opens no issue on a normal run", calls == [], str(calls))

print("=== A company with no fresh price for over 30 days moves to the removed list ===")
live, removed, alert, alert_path = run(40, broken=1)
check("it is gone from the live CSV", "C039" not in set(live["symbol"]) and len(live) == 39, str(len(live)))
row = removed[removed["symbol"] == "C039"]
check("it is appended to the removed list", len(row) == 1 and removed["symbol"].iloc[0] == "OLDCO", removed.to_string())
check("with its name, a plain reason and today's date",
      len(row) == 1 and row["name"].iloc[0] == "Company 39"
      and row["reason"].iloc[0].startswith("no fresh price for over 30 days (last price 2026-11-01)")
      and len(row["date_removed"].iloc[0]) == 10, row.to_string())
check("columns unchanged", list(removed.columns) == ["symbol", "name", "isin", "reason", "date_removed"])
check("an alert names it", "C039" in alert and "1 companies were taken off the site" in alert, alert)
check("notice step opens the issue with that text",
      ping.notice() == 0 and len(calls) == 1 and calls[0][1].get("detail", "").startswith("1 companies"), str(calls))
check("no status column games: remaining rows are all ok", (live["status"] == "ok").all())

print("=== 29 days without a price is not stale yet ===")
live, removed, alert, _ = run(40, broken=1, last_price_of_broken="2026-11-15")
check("kept live, no alert", len(live) == 40 and alert == "" and len(removed) == 1, f"{len(live)} {alert!r}")

print("=== More than 5% would go: none go, and an alert says so ===")
live, removed, alert, _ = run(40, broken=3)   # 7.5% (under the 10% circuit breaker)
check("all 40 stay live", len(live) == 40, str(len(live)))
check("removed list untouched", removed["symbol"].tolist() == ["OLDCO"], str(removed["symbol"].tolist()))
check("alert says the removal was blocked", alert.startswith("Removal blocked: 3 of 40"), alert)

print("=== Workflows fail loudly ===")
for wf in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
    check(f"{wf.name}: no continue-on-error", "continue-on-error" not in wf.read_text())
daily = (REPO_ROOT / ".github" / "workflows" / "daily_price_refresh.yml").read_text()
check("daily: the removed list is committed with the prices", "data/removed_companies.csv" in daily)
check("daily: notice step runs only on a successful real run",
      "healthcheck_ping.py notice" in daily and "success() && github.event.inputs.limit == ''" in daily.split("- name: Alert on removed companies")[1].split("run:")[0])

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
