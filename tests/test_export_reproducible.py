"""The committed frontend data is exactly what the export makes from the live CSV.

Re-runs export_for_frontend.py on a scratch copy of the repo and compares its
output with data/frontend/*.json as committed. That pins the published numbers
(scores, percentiles, valuation ranges, every field) to the code and to the
Python / pandas / numpy versions in requirements-pipeline.txt: a toolchain bump
or a code change that moves any published number fails here, before it ships.

If a change is MEANT to change the published data, regenerate it in the same
PR (python export_for_frontend.py) and review that data diff.

Floats are compared to 12 significant digits: Linux x86 (CI, where the data is
made) and Apple silicon can differ in the last binary digit when parsing the
CSV, which is noise, never a visible change. Everything else must be equal.
`generated_at` stamps are ignored.

Run: python3 tests/test_export_reproducible.py
"""

import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FILES = ["companies", "deals", "narratives", "filter-bands", "sector-bands", "dataset-meta"]
IGNORED_KEYS = {"generated_at"}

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


def first_difference(a, b, path="$"):
    """None when equal (floats to 12 significant digits), else where they differ."""
    if isinstance(a, bool) or isinstance(b, bool):
        return None if a is b else f"{path}: {a!r} != {b!r}"
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if isinstance(a, float) or isinstance(b, float):
            return None if math.isclose(a, b, rel_tol=1e-12, abs_tol=0.0) else f"{path}: {a!r} != {b!r}"
        return None if a == b else f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict) and isinstance(b, dict):
        keys = (set(a) | set(b)) - IGNORED_KEYS
        for key in sorted(keys, key=str):
            if key not in a or key not in b:
                return f"{path}.{key}: only in {'committed' if key in a else 'regenerated'}"
            diff = first_difference(a[key], b[key], f"{path}.{key}")
            if diff:
                return diff
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} items committed vs {len(b)} regenerated"
        for i, (x, y) in enumerate(zip(a, b)):
            diff = first_difference(x, y, f"{path}[{i}]")
            if diff:
                return diff
        return None
    return None if a == b else f"{path}: {a!r} != {b!r}"


print("=== Regenerate the frontend export from the committed live CSV ===")
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp) / "repo"
    shutil.copytree(
        REPO_ROOT, work,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "snapshots", "archive", "venv", ".venv"),
    )
    result = subprocess.run(
        [sys.executable, "export_for_frontend.py"], cwd=work, capture_output=True, text=True,
    )
    check("export_for_frontend.py runs", result.returncode == 0, result.stderr[-800:])
    if result.returncode == 0:
        for name in FILES:
            committed = json.loads((REPO_ROOT / "data" / "frontend" / f"{name}.json").read_text())
            regenerated = json.loads((work / "data" / "frontend" / f"{name}.json").read_text())
            diff = first_difference(committed, regenerated)
            check(f"{name}.json is reproduced exactly", diff is None, diff or "")

print("\n=== The comparison itself ===")
check("a last-digit float difference is tolerated", first_difference({"x": 488774991.98913574}, {"x": 488774991.9891357}) is None)
check("a real change is caught", first_difference({"x": 2.97}, {"x": 2.98}) is not None)
check("a type change is caught", first_difference({"x": None}, {"x": 0.0}) is not None)
check("a missing key is caught", first_difference({"x": 1}, {}) is not None)
check("generated_at is ignored", first_difference({"generated_at": "a", "y": 1}, {"generated_at": "b", "y": 1}) is None)

print(f"\n{checks - failures}/{checks} checks passed")
if failures:
    sys.exit(1)
