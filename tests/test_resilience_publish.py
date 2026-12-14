"""Resilience: the last gates before the site (export checks, release guard)
and the size of what is published.

  * the export refuses a bad row (no as_of_date, duplicate ticker) before it
    writes a single file;
  * the release guard fails closed on a missing, empty or corrupt
    dataset-meta.json;
  * data/frontend stays well under a size budget (companies.json < 6 MB).

See docs/RESILIENCE.md for the full failure-mode table.

Run: python3 tests/test_resilience_publish.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import export_for_frontend as efe  # noqa: E402
from src.data import release_guard  # noqa: E402
from src.data.export_checks import ExportValidationError, validate_export  # noqa: E402
from src.data.paths import FRONTEND_DATA_DIR, companies_csv_path  # noqa: E402
from src.data.publish_gate import evaluate_gate  # noqa: E402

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


COMPANIES_JSON_LIMIT = 6 * 1024 * 1024
FRONTEND_TOTAL_LIMIT = 12 * 1024 * 1024

print("=== Export refuses rows without as_of_date ===")
row = {"ticker": "AAA", "name": "A", "as_of_date": "2026-12-01", "sector": "Industrials"}
for label, bad in [("missing", {k: v for k, v in row.items() if k != "as_of_date"}),
                   ("None", {**row, "as_of_date": None}), ("empty", {**row, "as_of_date": ""})]:
    try:
        validate_export([bad], [])
        refused = False
    except ExportValidationError as exc:
        refused = "no as_of_date" in str(exc)
    check(f"as_of_date {label} -> ExportValidationError", refused)
try:
    validate_export([], [])
    refused = False
except ExportValidationError as exc:
    refused = "no companies" in str(exc)
check("no companies at all -> refused", refused)


def export_into(tmp_out, csv_path):
    """Run export_for_frontend.main() against csv_path, writing into tmp_out."""
    saved_out, saved_env = efe.OUT_DIR, os.environ.get("DEALSCOPE_INPUT_FILE")
    efe.OUT_DIR = tmp_out
    os.environ["DEALSCOPE_INPUT_FILE"] = str(csv_path)
    try:
        efe.main()
        return None
    except Exception as exc:  # noqa: BLE001 - the failure is what is being tested
        return exc
    finally:
        efe.OUT_DIR = saved_out
        if saved_env is None:
            os.environ.pop("DEALSCOPE_INPUT_FILE", None)
        else:
            os.environ["DEALSCOPE_INPUT_FILE"] = saved_env


LIVE = pd.read_csv(companies_csv_path())
real_files = {p.name: p.read_bytes() for p in FRONTEND_DATA_DIR.glob("*.json")}
for label, frame in [
    ("one company without as_of_date", LIVE.assign(as_of_date=[None] + LIVE["as_of_date"].tolist()[1:])),
    ("a duplicated company", pd.concat([LIVE, LIVE.iloc[[0]]], ignore_index=True)),
]:
    tmp = Path(tempfile.mkdtemp())
    csv_path, out = tmp / "live.csv", tmp / "frontend"
    out.mkdir()
    frame.to_csv(csv_path, index=False)
    sentinel = b'{"last good": true}'
    for name in ("companies.json", "dataset-meta.json"):
        (out / name).write_bytes(sentinel)
    error = export_into(out, csv_path)
    check(f"full export with {label} -> raises ExportValidationError",
          isinstance(error, ExportValidationError), repr(error)[:120])
    check(f"...and leaves the last good JSON untouched ({label})",
          all((out / n).read_bytes() == sentinel for n in ("companies.json", "dataset-meta.json"))
          and sorted(p.name for p in out.iterdir()) == ["companies.json", "dataset-meta.json"])
check("the failed exports wrote nothing into data/frontend",
      {p.name: p.read_bytes() for p in FRONTEND_DATA_DIR.glob("*.json")} == real_files)

print("\n=== Release guard: missing, empty or corrupt dataset-meta.json ===")
tmp = Path(tempfile.mkdtemp())
good = {"prices_as_of": "2026-12-11", "fundamentals_as_of": "2026-10-01", "universe_size": 2000}
(tmp / "good.json").write_text(json.dumps(good))
(tmp / "empty.json").write_bytes(b"")
(tmp / "corrupt.json").write_text('{"prices_as_of": "2026-12-1')
(tmp / "older.json").write_text(json.dumps({**good, "prices_as_of": "2026-12-10"}))


def guard_exit(new, cur):
    try:
        return release_guard.main([str(tmp / new), str(tmp / cur)])
    except Exception:  # noqa: BLE001 - an uncaught error exits non-zero in the workflow
        return "crash"


check("same meta -> exit 0", guard_exit("good.json", "good.json") == 0)
check("first release (no current meta) -> exit 0", guard_exit("good.json", "nope.json") == 0)
check("new meta missing -> exit 1 (blocked)", guard_exit("nope.json", "good.json") == 1)
check("new meta zero-byte -> fails (non-zero)", guard_exit("empty.json", "good.json") not in (0,))
check("new meta corrupt -> fails (non-zero)", guard_exit("corrupt.json", "good.json") not in (0,))
check("current (live) meta zero-byte -> fails closed", guard_exit("good.json", "empty.json") not in (0,))
check("current (live) meta corrupt -> fails closed", guard_exit("good.json", "corrupt.json") not in (0,))
check("prices one day older -> exit 1", guard_exit("older.json", "good.json") == 1)
check("missing universe_size counts as 0 -> blocked",
      any("universe_shrink" in p for p in release_guard.check_release(
          {k: v for k, v in good.items() if k != "universe_size"}, good)))

push = (REPO_ROOT / ".github" / "scripts" / "push_frontend_branch.sh").read_text()
check("push_frontend_branch.sh runs the release guard and stops on failure",
      "src.data.release_guard" in push and "exit 1" in push.split("src.data.release_guard", 1)[1][:200])
for wf in ("daily_price_refresh.yml", "quarterly_refresh.yml"):
    check(f"{wf} publishes through push_frontend_branch.sh",
          "push_frontend_branch.sh" in (REPO_ROOT / ".github" / "workflows" / wf).read_text())

print("\n=== Publish gate fails closed ===")
check("empty candidate -> blocked", not evaluate_gate(LIVE.iloc[0:0], LIVE).passed)
lost = LIVE.iloc[int(len(LIVE) * 0.02):]
check("2% of tickers lost -> blocked", any("ticker_loss" in f for f in evaluate_gate(lost, LIVE).failures))
check("a crash inside a check -> blocked, never raises",
      not evaluate_gate(LIVE.assign(as_of_date=object()), LIVE).passed)
check("no symbol column -> blocked", not evaluate_gate(LIVE.drop(columns=["symbol"]), LIVE).passed)

print("\n=== Committed frontend data is readable and within budget ===")
sizes = {p.name: p.stat().st_size for p in sorted(FRONTEND_DATA_DIR.glob("*.json"))}
total = sum(sizes.values())
for name, size in sizes.items():
    print(f"    {name:<22} {size / 1024 / 1024:6.2f} MB")
print(f"    {'total':<22} {total / 1024 / 1024:6.2f} MB")
for name in sizes:
    try:
        parsed = json.loads((FRONTEND_DATA_DIR / name).read_text())
        ok = bool(parsed)
    except ValueError:
        ok = False
    check(f"{name} is non-empty valid JSON", ok)
check(f"companies.json under {COMPANIES_JSON_LIMIT // 1024 // 1024} MB",
      sizes.get("companies.json", 0) < COMPANIES_JSON_LIMIT, f"{sizes.get('companies.json', 0)} bytes")
check(f"data/frontend total under {FRONTEND_TOTAL_LIMIT // 1024 // 1024} MB", total < FRONTEND_TOTAL_LIMIT,
      f"{total} bytes")
meta = json.loads((FRONTEND_DATA_DIR / "dataset-meta.json").read_text())
companies = json.loads((FRONTEND_DATA_DIR / "companies.json").read_text())
check("dataset-meta universe_size matches companies.json", meta.get("universe_size") == len(companies),
      f"{meta.get('universe_size')} vs {len(companies)}")
check("every published company has an as_of_date", all(c.get("as_of_date") for c in companies))
check("no duplicate tickers published", len({c["ticker"] for c in companies}) == len(companies))

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
