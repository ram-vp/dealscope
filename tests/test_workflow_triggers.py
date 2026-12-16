"""Bot PRs must never start the Tests workflow.

14 Dec 2026 (run 49283468865): the daily bot's PR #166 changed
data/removed_companies.csv, which Tests' `pull_request.paths-ignore` did not
list. Tests started, the bot merged and deleted the branch within seconds,
and the run died at startup with zero jobs: a red run and a failure email on
a day the refresh itself worked. The quarterly PR also carries
data/universe_missing.json.

This checks that every path a create-pull-request step may commit
(`add-paths`) is covered by Tests' paths-ignore, so a new data file added to
a bot PR cannot bring the red runs back.

Run: python3 tests/test_workflow_triggers.py
"""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github/workflows"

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


def block_items(text, key):
    """Entries of every `key: |` block scalar or `key:` list in a workflow."""
    items = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(rf"^(\s*){re.escape(key)}:\s*(\|)?\s*$", line)
        if not m:
            continue
        indent = len(m.group(1))
        for nxt in lines[i + 1:]:
            if not nxt.strip():
                continue
            if len(nxt) - len(nxt.lstrip()) <= indent:
                break
            item = nxt.strip()
            if item.startswith("- "):
                item = item[2:]
            items.append(item.strip("'\""))
    return items


def glob_regex(pattern):
    """GitHub filter glob: ** crosses '/', * does not."""
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def covered(add_path, ignores):
    """An add-path is covered when every file it can name matches an ignore.
    Probe with a sample file name in place of each wildcard."""
    sample = add_path.replace("**", "x/y").replace("*", "sample.csv")
    return any(glob_regex(p).match(sample) for p in ignores)


tests_yml = (WORKFLOWS / "tests.yml").read_text()
pr_section = tests_yml.split("pull_request:", 1)[1].split("\n  push:", 1)[0]
ignores = block_items(pr_section, "paths-ignore")

print("=== Tests' paths-ignore covers every bot PR path ===")
check("Tests has a pull_request paths-ignore", len(ignores) >= 5, str(ignores))
found = 0
for wf in sorted(WORKFLOWS.glob("*.yml")):
    text = wf.read_text()
    if "peter-evans/create-pull-request@" not in text:
        continue
    for add_path in block_items(text, "add-paths"):
        found += 1
        check(f"{wf.name}: {add_path} is in Tests' paths-ignore", covered(add_path, ignores), str(ignores))
check("both data workflows' PR paths were read", found >= 8, str(found))

print("=== the matcher itself ===")
check("data/frontend/** covers data/frontend/*", covered("data/frontend/*", ["data/frontend/**"]))
check("an exact file covers itself", covered("data/live.json", ["data/live.json"]))
check("data/removed_companies.csv is not covered by data/frontend/**",
      not covered("data/removed_companies.csv", ["data/frontend/**", "data/enriched/**"]))
check("src/ code is never ignored", not covered("src/data/x.py", ignores))

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
