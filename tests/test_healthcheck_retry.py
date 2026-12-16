"""A dropped healthchecks.io request must not turn a good run red.

healthcheck_ping.py exits 1 when the success ping fails, AFTER the data has
been published. One network blip therefore gave a red run, a /fail ping, a
failure issue and a watchdog re-run. Pings are now retried (2 s, then 5 s);
a ping that keeps failing is still an error. The start ping stays a single,
warning-only attempt so it never delays the refresh.

Run: python3 tests/test_healthcheck_retry.py
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / ".github/scripts/healthcheck_ping.py"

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


spec = importlib.util.spec_from_file_location("healthcheck_ping", SCRIPT)
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)


class Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def flaky(fail_times):
    calls = []

    def urlopen(req, timeout=0):
        calls.append(req.full_url)
        if len(calls) <= fail_times:
            raise OSError("connection reset")
        return Resp()
    return urlopen, calls


real = hc.urllib.request.urlopen
slept = []
try:
    print("=== success/failure pings are retried ===")
    hc.urllib.request.urlopen, calls = flaky(2)
    slept.clear()
    try:
        hc.ping_healthchecks("https://hc-ping.example/abc", "success", sleep=slept.append)
        ok = True
    except Exception as exc:  # noqa: BLE001
        ok, calls = False, calls + [repr(exc)]
    check("two dropped requests, third lands -> no error", ok and len(calls) == 3, str(calls))
    check("waits 2 s then 5 s", slept == [2, 5], str(slept))
    check("same URL every time", set(calls) == {"https://hc-ping.example/abc"}, str(calls))

    hc.urllib.request.urlopen, calls = flaky(99)
    slept.clear()
    try:
        hc.ping_healthchecks("https://hc-ping.example/abc", "failure", sleep=slept.append)
        raised = False
    except OSError:
        raised = True
    check("a ping that keeps failing is still an error", raised and len(calls) == 3, str(calls))
    check("failure ping goes to /fail", calls and calls[0].endswith("/abc/fail"), str(calls))

    hc.urllib.request.urlopen, calls = flaky(0)
    slept.clear()
    hc.ping_healthchecks("https://hc-ping.example/abc", "success", sleep=slept.append)
    check("a healthy ping is sent once, no wait", len(calls) == 1 and slept == [], f"{calls} {slept}")

    print("=== start ping: one attempt only ===")
    hc.urllib.request.urlopen, calls = flaky(99)
    try:
        hc.ping_healthchecks("https://hc-ping.example/abc", "start", retry_waits=(), sleep=slept.append)
    except OSError:
        pass
    check("retry_waits=() makes exactly one attempt", len(calls) == 1, str(calls))
finally:
    hc.urllib.request.urlopen = real

check("main() pings start with no retries", 'ping_healthchecks(ping_url, "start", retry_waits=())' in SCRIPT.read_text())
env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN",)}
env["HEALTHCHECKS_URL"] = "http://127.0.0.1:9/unreachable"
p = subprocess.run([sys.executable, str(SCRIPT), "start"], capture_output=True, text=True, env=env, timeout=60)
check("unreachable start ping is still only a warning", p.returncode == 0 and "warning" in p.stdout, p.stdout + p.stderr)

print(f"\n{checks - failures}/{checks} checks passed")
sys.exit(1 if failures else 0)
