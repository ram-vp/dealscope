"""Git authentication in the workflows.

15 Dec 2026 (run 49522219928): the daily refresh failed at "Open pull request
with updated market caps" with `remote: Duplicate header: "Authorization"`
(HTTP 400, git exit 128). actions/checkout v6+ keeps its token in a separate
credentials file pulled in by includeIf.gitdir; create-pull-request v6.1.0
only looked for (and removed) checkout's old in-repo extraheader, found none,
and added its own, so git sent two Authorization headers. Fixed upstream in
create-pull-request v7.0.9 (issue peter-evans/create-pull-request#4228).

These checks stop the class of bug coming back:
- no workflow or script puts a credential in a git remote URL;
- every create-pull-request is pinned by SHA to a release that copes with
  checkout v6+ credentials and runs on Node 24 (v8+).

Run: python3 tests/test_workflow_git_auth.py
"""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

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


WORKFLOWS = sorted((REPO_ROOT / ".github/workflows").glob("*.yml"))
SCRIPTS = sorted(p for p in (REPO_ROOT / ".github/scripts").glob("*") if p.is_file())

# https://<anything>@host/  -> userinfo (user:token) in a URL.
TOKEN_IN_URL = re.compile(r"https?://[^\s/\"'@]+@[^\s/\"']+")
TOKEN_WORDS = re.compile(r"x-access-token:|oauth2:|\$\{\{\s*secrets\.[A-Za-z0-9_]+\s*\}\}@|\$\{?[A-Z_]*TOKEN\}?@")


def offending_lines(path):
    out = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        code = line.split("#", 1)[0] if path.suffix in (".yml", ".sh", ".py") else line
        if TOKEN_IN_URL.search(code) or TOKEN_WORDS.search(code):
            out.append(f"{path.name}:{n}: {line.strip()}")
    return out


print("=== the detector itself ===")
bad = 'git remote set-url origin "https://x-access-token:${GITHUB_TOKEN}@github.com/o/r.git"'
check("flags a token in a remote URL", bool(TOKEN_IN_URL.search(bad) and TOKEN_WORDS.search(bad)))
check("flags ${{ secrets.X }}@ in a URL",
      bool(TOKEN_WORDS.search("https://${{ secrets.PAT }}@github.com/o/r")))
check("leaves a plain URL alone",
      not TOKEN_IN_URL.search('git remote set-url origin "https://github.com/${GITHUB_REPOSITORY}.git"'))
check("leaves a noreply author address alone",
      not TOKEN_IN_URL.search('author: "Ram VP <225523561+ram-vp@users.noreply.github.com>"'))

print("=== no credentials in git remote URLs ===")
check("workflows found", len(WORKFLOWS) >= 4, str(WORKFLOWS))
for path in WORKFLOWS + SCRIPTS:
    hits = offending_lines(path)
    check(f"{path.name}: no token in a URL", not hits, "; ".join(hits))

print("=== create-pull-request is a checkout-v6+-safe, Node 24 release ===")
USES = re.compile(r"uses:\s*peter-evans/create-pull-request@(\S+)(?:\s*#\s*v?(\d+)\.(\d+)\.(\d+))?")
found = 0
for path in WORKFLOWS:
    for m in USES.finditer(path.read_text()):
        found += 1
        ref, major = m.group(1), m.group(2)
        check(f"{path.name}: pinned to a full commit SHA", re.fullmatch(r"[0-9a-f]{40}", ref) is not None, ref)
        check(f"{path.name}: version comment says v8 or later (Node 24, checkout v6+ credentials)",
              major is not None and int(major) >= 8, m.group(0))
check("both data workflows still open their backend PR", found >= 2, str(found))

print("=== 'Point origin' keeps its purpose without a token ===")
for name in ("daily_price_refresh.yml", "quarterly_refresh.yml"):
    text = (REPO_ROOT / ".github/workflows" / name).read_text()
    step = next((b for b in text.split("\n      - name: ") if b.startswith("Point origin at current repository")), "")
    check(f"{name}: step exists", bool(step))
    check(f"{name}: sets origin to the current repository", "git remote set-url origin" in step and "GITHUB_REPOSITORY" in step, step)
    check(f"{name}: step gets no token", "TOKEN" not in step, step)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
