"""The daily and quarterly refreshes never publish over each other.

Both write data/enriched/* and data/frontend/*, in separate concurrency
groups. GitHub has started scheduled runs up to 17 h late (Dec 2026), so a
quarterly can overlap a daily. If the daily publishes while the quarterly
pulls (~70 min), the quarterly's market caps (taken from its checkout) are
older than live and the release guard blocks the whole quarterly publish;
in the other order the daily is blocked for older fundamentals. A re-run
used to check out the trigger's original commit and fail the same way.

Rules checked here:
- the quarterly waits for a running daily BEFORE its checkout;
- the daily freshness guard steps aside (green, no ping) while a quarterly
  is running;
- both checkouts take the branch's latest commit (`ref: github.ref`);
- both workflows may read Actions runs.

Run: python3 tests/test_data_run_overlap.py
"""

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WF = REPO_ROOT / ".github/workflows"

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


spec = importlib.util.spec_from_file_location("daily_freshness_guard", REPO_ROOT / ".github/scripts/daily_freshness_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def steps_of(text):
    return {b.splitlines()[0].strip(): b for b in text.split("\n      - name: ")[1:]}


daily = (WF / "daily_price_refresh.yml").read_text()
quarterly = (WF / "quarterly_refresh.yml").read_text()
dsteps, qsteps = steps_of(daily), steps_of(quarterly)

print("=== daily guard steps aside for a running quarterly ===")
skip, why = guard.decide("2026-12-10", "2026-12-11", quarterly_running=True)
check("stale prices + quarterly running -> skip", skip is True and "quarterly" in why, why)
check("unreadable dates + quarterly running -> skip", guard.decide(None, None, True)[0] is True)
check("no quarterly -> old rules (behind -> run)", guard.decide("2026-12-10", "2026-12-11")[0] is False)
check("no quarterly -> old rules (current -> skip)", guard.decide("2026-12-11", "2026-12-11", False)[0] is True)


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(counts, seen):
    def opener(req, timeout=0):
        seen.append(req.full_url)
        status = re.search(r"status=(\w+)", req.full_url).group(1)
        return Resp(json.dumps({"total_count": counts.get(status, 0)}).encode())
    return opener


seen = []
check("a run in progress is seen", guard.quarterly_is_running("o/r", "t", opener_for({"in_progress": 1}, seen)) is True)
check("it asks about quarterly_refresh.yml only", all("/workflows/quarterly_refresh.yml/runs" in u for u in seen), str(seen))
check("a queued run is seen", guard.quarterly_is_running("o/r", "t", opener_for({"queued": 1}, [])) is True)
check("nothing running -> False", guard.quarterly_is_running("o/r", "t", opener_for({}, [])) is False)


def broken(req, timeout=0):
    raise OSError("network down")


check("API error fails open (refresh still runs)", guard.quarterly_is_running("o/r", "t", broken) is False)

out = Path(tempfile.mkdtemp()) / "out"
os.environ["GITHUB_OUTPUT"] = str(out)
try:
    guard.write_output(True, deferred=True)
    check("deferred run writes skip=true and deferred=true", out.read_text() == "skip=true\ndeferred=true\n", out.read_text())
finally:
    os.environ.pop("GITHUB_OUTPUT", None)

guard_step = next((b for b in dsteps.values() if "daily_freshness_guard.py" in b), "")
check("guard step has a token for the Actions API", "GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}" in guard_step)
check("a deferred run sends no success ping (prices were not refreshed)",
      "steps.guard.outputs.deferred != 'true'" in dsteps.get("Healthcheck success", ""))
check("a deferred run sends no start ping either (start without success = DOWN)",
      "steps.guard.outputs.deferred != 'true'" in dsteps.get("Healthcheck start", ""))
dorder = list(dsteps)
check("start ping comes after the guard, before the refresh",
      dorder.index("Skip if the live site already has the latest session") < dorder.index("Healthcheck start")
      < dorder.index("Run daily price refresh"), str(dorder))

print("=== quarterly waits for a running daily before its checkout ===")
order = list(qsteps)
wait_name = "Wait for a running daily refresh to finish"
check("wait step exists", wait_name in qsteps, str(order))
check("it is the first step, before Checkout", order[:2] == [wait_name, "Checkout"], str(order[:3]))
wait = qsteps.get(wait_name, "")
check("it watches the daily workflow", "--workflow daily_price_refresh.yml" in wait)
n = re.search(r"seq 1 (\d+)", wait)
s = re.search(r"sleep (\d+)", wait)
wait_min = int(n.group(1)) * int(s.group(1)) // 60 if n and s else 10**6
t = re.search(r"timeout-minutes: (\d+)", quarterly)
check("the wait is bounded (<= 150 min)", wait_min <= 150, f"{wait_min} min")
check("job timeout leaves >= 120 min for the pull and publish after the wait",
      t is not None and int(t.group(1)) - wait_min >= 120, f"timeout {t.group(1) if t else '?'}, wait {wait_min}")

print("=== the wait step itself (stub gh) ===")


def run_wait(gh_script):
    box = Path(tempfile.mkdtemp())
    (box / "gh").write_text("#!/bin/sh\n" + gh_script)
    (box / "sleep").write_text("#!/bin/sh\necho slept >> \"$(dirname \"$0\")/sleeps\"\n")
    for f in ("gh", "sleep"):
        os.chmod(box / f, 0o755)
    body = "\n".join(line[10:] for line in wait.split("run: |\n", 1)[1].splitlines())
    env = {**os.environ, "PATH": f"{box}:{os.environ['PATH']}", "GITHUB_REPOSITORY": "o/r"}
    r = subprocess.run(["bash", "-e", "-c", body], capture_output=True, text=True, env=env)
    sleeps = (box / "sleeps").read_text().count("slept") if (box / "sleeps").exists() else 0
    return r, sleeps


r, sleeps = run_wait('echo 0\n')
check("no daily running -> continues at once", r.returncode == 0 and sleeps == 0, r.stdout + r.stderr)
r, sleeps = run_wait(
    'c="$(dirname "$0")/count"; n=$(cat "$c" 2>/dev/null || echo 0); echo $((n+1)) > "$c"\n'
    'if [ "$n" -lt 2 ]; then echo 1; else echo 0; fi\n')
check("daily running -> waits, then continues when it ends", r.returncode == 0 and sleeps == 2, r.stdout + r.stderr)
r, sleeps = run_wait('exit 1\n')
check("gh keeps failing -> continues after 3 tries (fails open)",
      r.returncode == 0 and sleeps == 2 and "continuing without waiting" in r.stdout, r.stdout + r.stderr)
r, sleeps = run_wait('echo 1\n')
check("a daily that never ends -> gives up after the bound, still exits 0",
      r.returncode == 0 and sleeps == 90 and "still running after" in r.stdout, f"sleeps={sleeps}")

print("=== both checkouts use the branch's latest commit; both may read runs ===")
for name, steps, text in (("daily", dsteps, daily), ("quarterly", qsteps, quarterly)):
    check(f"{name}: main checkout has ref: ${{{{ github.ref }}}}", "ref: ${{ github.ref }}" in steps.get("Checkout", ""))
    perms = text.split("\npermissions:", 1)[1].split("\n\n", 1)[0]
    check(f"{name}: permissions include actions: read", re.search(r"^\s+actions: read\s*$", perms, re.M) is not None, perms)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
