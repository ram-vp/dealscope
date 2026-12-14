# Data refresh

Everything runs by itself. There is no human approval step anywhere.
Machines replace the reviewer, and every gate fails closed: when a check is
not satisfied, nothing new is published and the site keeps serving the last
good data.

| Job | What it refreshes | Cadence | Goes live? |
|---|---|---|---|
| Daily price refresh | Market cap, P/B, P/E | 11:37 UTC weekdays (17:07 IST), plus back-up slots (see "Schedule delays") | Yes, automatically |
| Quarterly fundamentals | Revenue, EBITDA, margins, ROCE, debt, insider holding | 03:23 UTC on the 16th of every month (after each results deadline) | Yes, automatically, if the publish gate passes |
| News refresh | News, NSE filings, BSE notices (`news.json`) | 04:41 UTC Sundays | Yes, through the same validated promote branch |
| Pipeline watchdog | Nothing: it repairs the two jobs above | Every 6 hours | Re-runs / dispatches them, opens one health issue |

## The safety chain

```
refresh -> sanitize -> publish gate -> push branch to frontend
        -> frontend validates (independent code) -> auto-merge -> Vercel deploy
        -> canary reads the live site -> roll back automatically if wrong
```

1. **Sanitizer** (`src/data/sanitize.py`). Values impossible for a real
   company (holding > 100%, negative revenue, |beta| > 10, current ratio >
   100, margin outside +/-300%, margin ~0 with real EBITDA) are replaced by the
   last-good live value, or null. It never invents a number. Every repair is
   written to `data/quality_reports/repairs_<snapshot>.csv`. The export step
   applies it too, so a bad value can never reach the site from any path.
2. **Publish gate** (`src/data/publish_gate.py`). Blocks the whole release if
   the candidate lost tickers (>1%), lost a column, lost field coverage
   (>5 points), moved a median outside its band (a unit bug looks like this),
   needed repairs on >5% of rows (the feed is broken, not just a few rows),
   still has a critical flag, or is older than the live data. Result:
   `data/quality_reports/gate_<snapshot>.md`.
3. **Release guard** (`src/data/release_guard.py`). A publish may never move
   `prices_as_of` or `fundamentals_as_of` backwards or shrink the universe by
   more than 5%. Companies dropped on purpose are listed in
   `data/removed_companies.csv` (symbol, name, ISIN, reason, date); a
   quarterly promotion never brings them back.
4. **Frontend validator** (`dealscope-frontend/scripts/validate_data.py`).
   Separate code, same idea: shape, duplicates, impossible values, coverage,
   never roll back.
5. **Canary** (`apply-data-bot.yml`). After the merge it waits for the Vercel
   deployment, then checks that the live page shows the new "Prices as of /
   Fundamentals as of" dates. A failed deployment or a mismatch reverts the
   merge automatically and opens an issue. (A merely slow deployment is
   reported but not rolled back.)
6. **Watchdog** (`.github/scripts/watchdog.py`). Prices more than one weekday
   behind -> dispatch the daily job. Fundamentals older than 40 days ->
   dispatch the quarterly job. A failed run -> re-run once. A workflow disabled
   by GitHub for inactivity -> enable it. Everything it cannot fix goes into one
   `[DealScope] Pipeline health` issue, closed automatically when healthy.

Re-runs are safe: branch names include the run attempt, and the push script
treats an identical existing branch as success but refuses to overwrite
different data. Smoke tests (`limit` input) never publish.

## Daily

`refresh_daily_prices.py` overwrites market cap in the live CSV (NSE listing
first, BSE listing as a fallback when Yahoo has no NSE market cap), stamps
`market_cap_as_of` (the last NSE trading session, not the run date) only on rows that actually refreshed, regenerates
`dataset-meta.json`, and pushes a `price-sync/<run-id>-<attempt>` branch to
`dealscope-frontend`, which validates, merges, deploys and canary-checks it.

If more than 10% of companies that already had a market cap fail to refresh
(including rows rejected as zero/negative, or as a >20x one-day move that
looks like a feed error), the job exits without writing. A row that fails
keeps yesterday's cap and yesterday's `market_cap_as_of`.

## Quarterly

`refresh_quarterly_fundamentals.py` writes `data/snapshots/dealscope_YYYY-MM-DD.csv`.
`promote_snapshot.py` then sanitizes it, runs the gate and, if it passes,
writes `data/enriched/dealscope_base_<date>.csv`, repoints `data/live.json`
and regenerates the frontend JSON. The workflow pushes a
`promote/<run-id>-<attempt>` branch, waits for the frontend to merge it, then
opens and merges the backend PR (snapshot, live pointer, reports).

Promotion keeps any live market caps that are newer than the snapshot, so
fundamentals move forward without rolling prices back.

If the gate blocks the snapshot the run fails (issue opens, reports are in the
`quarterly-reports` artifact) and the watchdog retries. To re-promote a stored
snapshot without a new 40-minute pull: Actions -> Quarterly data refresh ->
Run workflow -> `snapshot_path` = `data/snapshots/dealscope_YYYY-MM-DD.csv`.

A limited (`limit`) run never publishes.

## Dates on the site

`export_for_frontend.py` writes `dataset-meta.json`:

- `prices_as_of` — max `market_cap_as_of`
- `fundamentals_as_of` — modal `as_of_date`
- `stale_after_days` — 100; the site shows a banner past that

Daily and promote both regenerate this file. Do not edit it by hand.

## Schedule delays

GitHub's `schedule` trigger is best-effort. From mid-October to December 2026
the 11:37 UTC daily slot started 3 hours late at first and 17 hours late by
December (e.g. run 48714820471, due 10 Dec 11:37 UTC, started 11 Dec 04:39 UTC);
the watchdog's 6-hourly slot ran about twice a day instead of four times, and
the frontend's hourly sweep two or three times a day instead of 24. The job
itself takes ~35 minutes; all of the lateness was GitHub starting it late.
That lateness is what made healthchecks.io report `DOWN` at its 23:00 UTC
deadline and `UP` when the late run finished.

What the daily job does about it:

- Six off-the-hour cron slots between 17:07 IST and 06:27 IST the next
  morning. The first one to start does the refresh.
- `.github/scripts/daily_freshness_guard.py` runs first and makes every later
  slot (and any watchdog dispatch) a ~1 minute no-op once the live site
  already has the latest completed session's prices. Dispatch with
  `force: true` to bypass it.
- The watchdog dispatches the daily job when a weekday's prices are still
  missing at 13:00 UTC. A dispatch does not wait in GitHub's schedule queue.
- A run that still lands while NSE is trading (09:00-15:30 IST) prices every
  company at the last completed session's close, not the moving live quote
  (before this, run 48714820471 published Friday 11 Dec intraday caps as
  "Prices as of 10 Dec").

The reliable trigger is external: since 13 Dec 2026 cron-job.org calls
`workflow_dispatch` at 11:40 and 13:10 UTC (17:10 and 18:40 IST) on weekdays
with a fine-grained token that expires 12 Dec 2027 (see `MAINTENANCE.md`).

## Monitoring

Set these repo secrets (free [healthchecks.io](https://healthchecks.io) ping URLs):

- `HEALTHCHECKS_DAILY_URL`
- `HEALTHCHECKS_QUARTERLY_URL`

A run pings `URL/start` when it begins, the URL on success and `URL/fail`
on failure. `limit` smoke tests never ping (they publish nothing, so they must
not mark the check up). A failed run also opens a
GitHub issue so it cannot hide behind `|| true`. Auto-merge no longer
swallows errors either.

Both are set (the quarterly one since 13 Dec 2026). If a URL is missing the
ping step skips it rather than faking a green check; success/failure still
shows in the Actions job summary and as a GitHub issue on failure.

## Credentials (frontend publish)

Never put a token in a clone URL. Never force-push.

Preferred: a GitHub App with a short-lived installation token. (The frontend's own
merge step already uses a separate App, the DealScope merge bot.)

1. [Create a GitHub App](https://github.com/settings/apps/new) named
   `DealScope data bot` on the ram-vp account.
2. Homepage URL: `https://github.com/ram-vp/dealscope`. Uncheck webhook.
3. Repository permissions: **Contents: Read and write**. Nothing else.
4. Install it on `ram-vp/dealscope-frontend` only.
5. Generate a private key.
6. On `ram-vp/dealscope`:
   - variable `DEALSCOPE_APP_ID` = the App ID (number)
   - secret `DEALSCOPE_APP_PRIVATE_KEY` = the PEM contents

Until that App exists, the workflows use a **write deploy key**
(`FRONTEND_DEPLOY_KEY`) scoped to `dealscope-frontend`. It can push
branches; it cannot use the API, change settings, or force-push `main`
(ruleset). After the App is installed, the deploy key can be deleted.

Do **not** restore `FRONTEND_REPO_TOKEN`. That was a long-lived token
embedded in `https://x-access-token:...@github.com/...` clone URLs.

## Branch protection

Both repos:

- Ruleset **Protect main**: block force-push and branch deletion, including
  for admins. Required reviews stay at 0 so the data bot can merge.
- Automatically delete head branches after merge.
- Auto-merge allowed. The data bot merges its own validated branches; the
  frontend canary reverts them if the deployed site is wrong.
