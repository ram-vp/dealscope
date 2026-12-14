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
| NSE list unreachable, empty, HTML page, <1500 EQ rows | Universe unchanged, exit 0 (by design: NSE down never fails the quarter), `::warning::` in the run | U | low |
| NSE renamed/missing columns | Treated as "NSE list unavailable": nothing added, removed or marked missing; `::warning::` | U | low |
| Market holiday / weekend | Session = last Nifty bar; freshness guard skips, run green; forced re-run passes the release guard unchanged | C | low |
| Year rollover (31 Dec -> 2 Jan) | ISO dates compare correctly in guard, gate, promotion and stale arithmetic; non-ISO or future dates refused at export | C | low |
| Non-ISO date in `market_cap_as_of` | Export refuses it (red). The stale check reads only the first 10 characters as ISO, so a date-time keeps its date | C | low |
| Duplicate symbol in live CSV / snapshot | Publish gate blocks (`duplicate_symbol`); export refuses duplicate tickers | U, P | low |
| Duplicate new symbol on NSE | Added once | U | low |
| Rename / demerger | Aliased rename kept, not re-added. Un-aliased: old recorded missing, new added; old removed next run only if Yahoo has no price | U | low |
| Updater removals 4.9 / 5.0 / 5.1% | removed / removed / exit 1 with nothing written | U | low |
| Daily stale removal (#159) 4.9 / 5.0 / 5.1% | removed / removed / nothing removed + "Removal blocked" alert | C | low |
| Release guard shrink 4.9 / 5.0 / 5.1% | allowed / allowed / blocked | C | low |
| Circuit breakers 10% daily / 25% quarterly | At the line publishes; above it exit 1, nothing written | Y | low |
| Export row without `as_of_date` | `ExportValidationError` before any file is written; last good JSON untouched | P | low |
| Removed companies coming back | Updater never re-adds; promotion drops them from the snapshot | U | low |
| Empty live CSV | Daily: zero-byte raises, header-only trips the breaker. Updater: zero-byte crashes; under 1500 rows exits 1 with nothing written; release guard is a second backstop | Y, U | low |
| Corrupt / zero-byte `dataset-meta.json` | Release guard crashes (non-zero) on new or live meta, so nothing is pushed | P | low |
| Data size | companies.json 2.49 MB (budget 6 MB), data/frontend 4.78 MB (budget 12 MB); test prints sizes | P | low |

## Gaps

The failing assertion is in `tests/_gaps_pending.py` (not collected by CI).

1. **Medium: a x20 move in fundamentals is published.** `refresh_quarterly_fundamentals.py:142` writes any finite value. Sanitize only checks impossible ranges, and the gate (`publish_gate.py:116`) checks medians. A 20x revenue on 2% of companies passes all three. Proposed fix: in `sanitize()`, treat revenue/ebitda/net_income/total_debt more than 20x (or under 1/20) from a valid live value as bad and revert it to last good. **Not applied (14 Dec 2026):** on real data, 2.0-2.5% of rows move more than 20x between quarters (small bases, new debt, loss swings), on top of the ~3.7% already repaired, so the rule would have blocked both the 1 Oct and 22 Nov promotions at the 5% repair share. It would also freeze a real 20x change forever, because the next quarter compares against the reverted value. Needs a different design (e.g. a gate check on the share of x20 moves, not a revert).

Fixed (14 Dec 2026), checks moved to `tests/test_resilience_*.py`:

- ~~2. Duplicate new symbol on NSE added twice~~: `plan_changes` keeps a `seen` set (U).
- ~~3. No header check on EQUITY_L.csv~~: fewer than 1500 EQ rows with a `SYMBOL` means "unavailable" (U).
- ~~4. NSE unavailable is silent~~: now a `::warning::` (U).
- ~~5. Empty live CSV counts as a real universe~~: under `MIN_NSE_ROWS` rows exits 1, nothing written (U).
- ~~6. Stale check guesses the date format~~: `find_stale` parses the first 10 characters as `%Y-%m-%d` (C).
- ~~7. Market cap 0 accepted~~: sanitize and the export check treat `market_cap <= 0` as impossible (Y).

Also noted, fails safely: a corrupt live `dataset-meta.json` on the frontend blocks every publish until someone fixes it by hand. The guard prints a traceback, not a `::error::` line.
