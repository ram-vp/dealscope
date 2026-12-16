"""The bot's PR branch is built on the newest main.

16 Dec 2026 (run 49723232105): the quarterly checked out main, and during
its ~70 min pull a code PR changing daily_price_refresh.yml was merged.
create-pull-request then pushed promote/<run> on top of the old checkout;
GitHub read the new branch as undoing that workflow change and refused the
push ("refusing to allow a GitHub App to create or update workflow ...
without `workflows` permission"). The frontend had already published, the
backend kept the old live pointer.

Both data workflows now fast-forward to origin/main right before the PR
step. This test runs that step's shell against real temporary repos.

Run: python3 tests/test_catch_up_main.py
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WF = REPO_ROOT / ".github/workflows"
STEP = "Catch up with main before opening the PR"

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


def steps_of(text):
    return {b.splitlines()[0].strip(): b for b in text.split("\n      - name: ")[1:]}


print("=== both data workflows catch up right before their PR step ===")
bodies = {}
for name, pr_step, gate in (
    ("daily_price_refresh.yml", "Open pull request with updated market caps", "steps.guard.outputs.skip != 'true'"),
    ("quarterly_refresh.yml", "Open backend pull request (snapshot, live pointer, reports)", "steps.decide.outputs.publish == 'true'"),
):
    steps = steps_of((WF / name).read_text())
    order = list(steps)
    check(f"{name}: step exists", STEP in steps, str(order))
    if STEP not in steps:
        continue
    check(f"{name}: it is directly before the PR step", order.index(STEP) + 1 == order.index(pr_step), str(order))
    check(f"{name}: same gate as the PR step", gate in steps[STEP])
    check(f"{name}: fast-forward only, never a merge commit or reset", "merge --ff-only" in steps[STEP] and "reset" not in steps[STEP])
    bodies[name] = "\n".join(line[10:] for line in steps[STEP].split("run: |\n", 1)[1].splitlines())

print("=== the step itself, on real repos ===")


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def scenario(upstream_file, body):
    box = Path(tempfile.mkdtemp())
    git(box, "init", "-q", "--bare", "-b", "main", "remote.git")
    git(box, "clone", "-q", str(box / "remote.git"), "runner")
    run = box / "runner"
    git(run, "checkout", "-q", "-B", "main")
    (run / "wf.yml").write_text("v1\n")
    (run / "data.csv").write_text("old\n")
    git(run, "add", ".")
    git(run, "commit", "-qm", "seed")
    git(run, "push", "-q", "origin", "main")
    # Someone merges while the runner works.
    git(box, "clone", "-q", str(box / "remote.git"), "dev")
    (box / "dev" / upstream_file).write_text("changed upstream\n")
    git(box / "dev", "commit", "-qam", "upstream change")
    git(box / "dev", "push", "-q", "origin", "main")
    # The runner's uncommitted data refresh.
    (run / "data.csv").write_text("new data\n")
    (run / "new_snapshot.csv").write_text("snap\n")
    r = subprocess.run(["bash", "-e", "-c", body], cwd=run, capture_output=True, text=True)
    return r, run, box


body = bodies.get("quarterly_refresh.yml", "exit 1")
check("daily and quarterly run the same shell", bodies.get("daily_price_refresh.yml") == body)

r, run, box = scenario("wf.yml", body)
head = git(run, "rev-parse", "HEAD")
remote_main = git(box / "remote.git", "rev-parse", "main")
check("upstream workflow change -> checkout fast-forwards to it", r.returncode == 0 and head == remote_main, r.stdout + r.stderr)
check("the data refresh is kept", (run / "data.csv").read_text() == "new data\n" and (run / "new_snapshot.csv").exists())
check("the workflow file now matches main", (run / "wf.yml").read_text() == "changed upstream\n")

r, run, box = scenario("data.csv", body)
check("upstream touched the same data file -> warning, step still passes",
      r.returncode == 0 and "Could not fast-forward" in r.stdout, r.stdout + r.stderr)
check("and the refresh is untouched", (run / "data.csv").read_text() == "new data\n")

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
