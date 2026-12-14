# Resilience audit (14 Dec 2026)

"Fails safely" means the site keeps its last good data **and** the run goes red (non-zero exit, failed workflow or alert). Every row is proven offline by a test (Yahoo and NSE faked). Files: `tests/test_resilience_yahoo.py` (Y), `_universe.py` (U), `_calendar.py` (C), `_publish.py` (P).

| Failure mode | What happens today | Test | Risk |
|---|---|---|---|
| Yahoo total outage | Daily: every ticker fails, breaker trips, exit 1, CSV untouched. Nifty unreachable: `last_trading_session` raises. Quarterly: exit 1, no snapshot | Y | low |
| Yahoo partial (50% empty) | Daily breaker (>10%) and quarterly breaker (>25%) exit 1, nothing written | Y | low |
| 429 / exceptions mid-run | Caught per ticker, retried NSE then BSE; failed tickers count toward the breaker | Y | low |
| NaN, inf, negative, zero, x20 market cap | Row keeps last good cap and date and counts as a failure; 20x exactly is accepted, 20.01x is not | Y | low |
| NaN / inf / "Infinity" / negative fundamentals | Never written (NaN, inf) or repaired to last good by sanitize; >5% repaired rows blocks the gate | Y | low |
| Absurd (x20) fundamentals on a few companies | **Published** (see Gap 1) | gaps | **med** |
| NSE list unreachable, empty, HTML page, <1500 rows | Universe unchanged, exit 0 (by design: NSE down never fails the quarter). No warning (Gap 4) | U | low |
| NSE renamed/missing columns | Nothing added or removed. A renamed `SYMBOL` marks every company missing; still green (Gap 3) | U | low-med |
| Market holiday / weekend | Session = last Nifty bar; freshness guard skips, run green; forced re-run passes the release guard unchanged | C | low |
| Year rollover (31 Dec -> 2 Jan) | ISO dates compare correctly in guard, gate, promotion and stale arithmetic; non-ISO or future dates refused at export | C | low |
| Non-ISO date in `market_cap_as_of` | Export refuses it (red). The stale check reads it as "never priced" (Gap 6) | C, gaps | low |
| Duplicate symbol in live CSV / snapshot | Publish gate blocks (`duplicate_symbol`); export refuses duplicate tickers | U, P | low |
| Duplicate new symbol on NSE | **Added twice**, then the gate blocks the whole quarterly run (Gap 2) | gaps | **med** |
| Rename / demerger | Aliased rename kept, not re-added. Un-aliased: old recorded missing, new added; old removed next run only if Yahoo has no price | U | low |
| Updater removals 4.9 / 5.0 / 5.1% | removed / removed / exit 1 with nothing written | U | low |
| Daily stale removal (#159) 4.9 / 5.0 / 5.1% | removed / removed / nothing removed + "Removal blocked" alert | C | low |
| Release guard shrink 4.9 / 5.0 / 5.1% | allowed / allowed / blocked | C | low |
| Circuit breakers 10% daily / 25% quarterly | At the line publishes; above it exit 1, nothing written | Y | low |
| Export row without `as_of_date` | `ExportValidationError` before any file is written; last good JSON untouched | P | low |
| Removed companies coming back | Updater never re-adds; promotion drops them from the snapshot | U | low |
| Empty live CSV | Daily: zero-byte raises, header-only trips the breaker. Updater: zero-byte crashes; header-only adds 60 (Gap 5), release guard blocks the publish | Y, U | low |
| Corrupt / zero-byte `dataset-meta.json` | Release guard crashes (non-zero) on new or live meta, so nothing is pushed | P | low |
| Data size | companies.json 2.49 MB (budget 6 MB), data/frontend 4.78 MB (budget 12 MB); test prints sizes | P | low |

## Gaps (no pipeline code changed in this PR)

The failing assertions are in `tests/_gaps_pending.py` (not collected by CI). Ranked:

1. **Medium: a x20 move in fundamentals is published.** `refresh_quarterly_fundamentals.py:142` writes any finite value. Sanitize only checks impossible ranges, and the gate (`publish_gate.py:116`) checks medians. A 20x revenue on 2% of companies passes all three. Fix: in `sanitize()`, treat revenue/ebitda/net_income/total_debt more than 20x (or under 1/20) from a valid live value as bad and revert it to last good. That counts toward the 5% repair-share block, so a broken feed still stops the run.
2. **Medium: a duplicate new symbol on NSE is added twice.** `scripts/update_universe.py:134-139` appends one add per NSE row. The candidate then has a duplicate, and the gate blocks the whole quarterly promotion. Fix: skip a symbol already in `adds` (keep a `seen` set).
3. **Low-medium: no header check on EQUITY_L.csv.** `scripts/update_universe.py:193` checks only the row count. If `SYMBOL` is renamed (or an HTML page has 1500+ lines), every company is written to `universe_missing.json` and the run stays green. Fix: if `SYMBOL`/`SERIES` are missing, or fewer than 1500 rows are EQ, treat the list as unavailable and print `::warning::`.
4. **Low: NSE unavailable is silent.** `scripts/update_universe.py:195` prints a plain line. Fix: make it `::warning::` (the run stays green, by design).
5. **Low: an empty live CSV counts as a real universe.** At `scripts/update_universe.py:199`, header-only means 60 adds are written, and only the release guard stops the publish. Fix: exit 1 when the live CSV has fewer than `MIN_NSE_ROWS` rows.
6. **Low: the stale check guesses the date format.** At `refresh_daily_prices.py:322`, pandas infers the format from the first row. A date-time or non-ISO value then becomes NaT ("never priced"), and fewer than 5% of these would be removed. Today only ISO is written. Fix: `pd.to_datetime(df["market_cap_as_of"].astype(str).str[:10], format="%Y-%m-%d", errors="coerce")`.
7. **Low: market cap 0 is accepted.** `src/data/sanitize.py:37` and `src/data/export_checks.py:20` are inclusive at 0. No live path writes 0: the daily classifier rejects it, and promotion keeps the live cap. Fix: treat `market_cap <= 0` as impossible in both.

Also noted, fails safely: a corrupt live `dataset-meta.json` on the frontend blocks every publish until someone fixes it by hand. The guard prints a traceback, not a `::error::` line.
