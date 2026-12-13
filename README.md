# DealScope

Indian M&A target screener and peer valuation engine: about 2,380 NSE-listed companies, scored against sector peers, with indicative valuation ranges.

This repo is the data side. It pulls prices and fundamentals, checks them, and publishes static JSON to the website.

- Live site: [dealscope-screener.vercel.app](https://dealscope-screener.vercel.app)
- Website code: [ram-vp/dealscope-frontend](https://github.com/ram-vp/dealscope-frontend) (Next.js on Vercel)

## How it runs

Everything runs on GitHub Actions with no manual step (details in `docs/DATA_REFRESH.md`):

| Workflow | When | What |
|---|---|---|
| `daily_price_refresh.yml` | Weekdays after the NSE close | Market caps, then export and publish |
| `quarterly_refresh.yml` | 16th of each month | Fundamentals, sanitizer, publish gate, publish |
| `news_refresh.yml` | Sundays | News and filings |
| `watchdog.yml` | Every 6 hours | Re-runs or dispatches what is late |
| `tests.yml` | Every code PR and push to `main` | Tests, workflow lint |

## Toolchain

- Python version: `.python-version` (one exact version for every workflow and the tests).
- Packages: `requirements-pipeline.txt`, fully pinned, generated from `requirements-pipeline.in`.
- Upgrades are deliberate, once a year: see `MAINTENANCE.md`.

## Run the tests locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-pipeline.txt
python tests/run_all.py
```

## Retired: the Streamlit app

`app.py` was the first version of DealScope (Streamlit, hosted on Render). That host is gone and the website above replaced it. The file stays only because `scripts/batch_generate_rationale.py`, the manual tool that wrote the AI company profiles, reuses its prompt and model-provider code; `requirements.txt` is for that tool. Nothing in the automated pipeline uses either.
