# DealScope: context for whoever works on this next

Updated 14 Dec 2026. Short on purpose; details live in `docs/`.

## What it is

An Indian M&A target screener: about 2,260 NSE-listed companies, each scored
against its sector peers, with an indicative valuation range, deal history and
news. Public, free, no login: https://dealscope-screener.vercel.app

## Two repos

| Repo | Role |
|---|---|
| `ram-vp/dealscope` (this one) | Python data pipeline. Pulls prices and fundamentals from Yahoo (yfinance), checks them, exports static JSON. Never serves HTTP. |
| `ram-vp/dealscope-frontend` | Next.js site on Vercel. Reads only the JSON the data bot pushes to it. |

The live dataset is whatever `data/live.json` points to. `export_for_frontend.py`
turns it into `data/frontend/*.json`. Layout: `docs/ARCHITECTURE.md`.

## Workflows (all in `.github/workflows/`, times UTC; IST = UTC+5:30)

| Workflow | When | What |
|---|---|---|
| `daily_price_refresh.yml` | Weekdays: cron-job.org dispatch 11:40 and 13:10; GitHub cron 11:37 plus back-up slots to 00:57 next day | Market caps, export, push `price-sync/*` branch to the frontend. A freshness guard makes later slots a 1-minute no-op. |
| `quarterly_refresh.yml` | 03:23 on the 16th of every month | Fundamentals snapshot, sanitizer, publish gate, push `promote/*`, then merge the backend PR. |
| `news_refresh.yml` | 04:41 Sundays | News and filings (`news.json`) through the same `promote/*` path. |
| `watchdog.yml` | :17 every 6 hours | Dispatches a late daily/quarterly run, re-runs a failure once, re-enables a disabled workflow, keeps one `[DealScope] Pipeline health` issue. |
| `tests.yml` | Code PRs and pushes to `main` | `python tests/run_all.py` plus workflow lint. |

Everything publishes by itself. There is no human approval step.

## Safety layers (every gate fails closed: the site keeps the last good data)

1. **Sanitizer** `src/data/sanitize.py`: impossible values become last-good or null, never invented.
2. **Publish gate** `src/data/publish_gate.py`: blocks a quarterly release that lost tickers, columns, coverage, or moved medians.
3. **Release guard** `src/data/release_guard.py`: dates never go backwards; universe may shrink at most 5% per release.
4. **Frontend validator** `dealscope-frontend/scripts/validate_data.py`: separate code, same checks, plus a canary that reverts a bad deploy.
5. **Circuit breakers**: daily stops without writing if >10% of prices fail; quarterly if >25% of fundamentals fail.

Scoring, percentile and valuation math (`src/logic/`) is locked. Missing data stays N/A; it is never estimated.

## Removed companies

`data/removed_companies.csv` (symbol, name, ISIN, reason, date) lists every
company taken off the site on purpose. They are dropped from the live CSV, and
a quarterly promotion never brings them back. A company with no fresh price for 30 days is moved there automatically
with a reason. Review the list once a year.

## Monitoring and triggers (no secrets here)

- **Website monitor (the only thing that emails Ram, since 16 Dec 2026)**: `site_monitor.yml`, hourly (cron-job.org dispatch, GitHub schedule as backup). Emails only if the live site is down (non-200 or no "Prices as of", confirmed 10 min later) or prices are more than 2 NSE trading days old: one `[SITE ALERT]` issue that @mentions Ram, closed as `RECOVERED` when healthy. Add each new year's NSE holidays to `NSE_HOLIDAYS` in `.github/scripts/site_monitor.py`.
- **Healthchecks.io**: a daily check and a quarterly check, pinged at start, success and failure (repo secrets `HEALTHCHECKS_DAILY_URL`, `HEALTHCHECKS_QUARTERLY_URL`). Dashboard only: their email alerts are off; job failures that don't hurt the site are not emails.
- **cron-job.org**: two weekday jobs call `workflow_dispatch` on the daily refresh, because GitHub's own cron ran up to 17 hours late. Fine-grained token, expires 12 Dec 2027.
- **GitHub Apps**: the frontend merges data branches with the DealScope merge bot App.
- **Issues**: a failed run opens a `[DealScope] …` issue; it closes itself when healthy.

## When something breaks, look here

| Symptom | First place to look |
|---|---|
| `[SITE ALERT]` email | The issue says down or stale. Stale: Actions → Daily price refresh. Down: Vercel. |
| Healthchecks shows DOWN | Actions → Daily price refresh: did it start? Was it late? |
| Open `[DealScope] …` issue | The issue body says what failed and what the watchdog already tried. |
| Site shows old "Prices as of" | Frontend repo → Actions → apply-data-bot (validator or canary may have refused it). |
| Quarterly run failed | `quarterly-reports` artifact and `data/quality_reports/gate_<date>.md`. |
| Hundreds of Yahoo failures | yfinance changed: see `MAINTENANCE.md` step 4. |
| A company vanished | `data/removed_companies.csv` says why. |

Other docs: `docs/DATA_REFRESH.md` (full pipeline and recovery), `MAINTENANCE.md` (yearly upkeep), `README.md`.
