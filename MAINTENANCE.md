# Maintenance: once a year, about 15 minutes

DealScope runs itself. This is the only routine upkeep. Do it every December, and in any case **before 12 Dec 2027**, when the cron-job.org token expires.

## 1. Rotate the cron-job.org token (due before 2027-12-12)

cron-job.org starts the daily refresh at 17:10 and 18:40 IST on weekdays, using a fine-grained GitHub token that expires on 12 Dec 2027.

1. GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token.
   - Repository access: only `ram-vp/dealscope`. Permissions: Actions = Read and write. Nothing else. Expiry: 1 year.
2. cron-job.org → each of the two DealScope jobs → Headers → replace the `Authorization: Bearer …` value with the new token. Save.
3. On one job, click "Run now". Within a minute, `ram-vp/dealscope` → Actions should show a new "Daily price refresh" run (event: workflow_dispatch). On a day that already has prices it finishes in about a minute as a no-op; that's expected.
4. Delete the old token in GitHub. Write the new expiry date at the top of this file.

## 2. Check the version pins against end-of-life dates

| Pin | Where | Current | End of life |
|---|---|---|---|
| Python | `.python-version` (this repo) | 3.13.18 | Oct 2029 |
| Node.js | `.node-version` (frontend repo) | 24 LTS | 30 Apr 2028 |

If a pin is within 12 months of end of life, upgrade it in a PR:

- Python: change `.python-version`, then regenerate the package pins:
  ```bash
  uv pip compile requirements-pipeline.in --python-version 3.13 \
    --python-platform x86_64-manylinux_2_28 -o requirements-pipeline.txt
  ```
  (use the new minor version in `--python-version`). `tests/test_export_reproducible.py` fails if the upgrade would move any published number. Merge only when the Tests workflow is green.
- Node.js: change `.node-version` and `engines.node` in the frontend's `package.json`; its Tests workflow builds and runs the whole site.

No Dependabot version-update PRs arrive in between (they are off on purpose). Dependabot still opens PRs for packages with known security holes; review and merge those when their checks pass.

## 3. Check monitoring still works

- healthchecks.io → the **daily** check (schedule `37 11 * * 1-5`, UTC, grace 3 h) and the **quarterly** check (schedule `23 3 16 * *`, UTC, grace 2 days) both show recent green pings.
- Website alert email: Actions → Website monitor → Run workflow → mode `test-alert` sends one test `[SITE ALERT]` email (Healthchecks emails are off by design).
- `ram-vp/dealscope` → Issues: no open `[DealScope] …` issue. One open means something needs a person; its body says what.

## 4. If Yahoo Finance changes

Prices and fundamentals come from Yahoo through `yfinance`. If many companies start failing at once (the circuit breaker trips, or a run's log shows hundreds of failures), Yahoo has usually changed something: bump `yfinance` in `requirements-pipeline.in`, regenerate as in step 2, and merge when the tests pass.

## Yearly checklist (every December)

- [ ] Renew the cron-job.org GitHub token before 12 Dec 2027 (step 1).
- [ ] Bump Python, Node and the pinned packages once a year, all in one PR (step 2).
- [ ] Check yfinance still works: the last daily run refreshed almost every company (step 4).
- [ ] Check Vercel usage (bandwidth, builds) is well inside the free plan.
- [ ] Review `data/removed_companies.csv`: every reason still true; bring back any company whose data is fixed.
- [ ] Check the GitHub App (DealScope merge bot) and both Healthchecks checks still work (step 3).
