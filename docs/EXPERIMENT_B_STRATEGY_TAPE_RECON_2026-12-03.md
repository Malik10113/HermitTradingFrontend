# Experiment B — strategy tape recon: wallet fills → (condition, token, settlement)

## 1. Status

Read-only recon for a future strategy backtest: not a backtest, not a result,
and no claim about profitability, significance or tradeability. Counts were
measured with read-only DuckDB/Polars scans of the files named in §4
(measurement provenance).

- **Data version (tape + markets bundle)** (`tape_data_version`,
  `versions.py:162-173`, in memory):
  `sha256:26bcb9ebca0fbd8fcda3b56ba8955c423bfa9e0eb96ad37fe3c962638e024b9e`.
  It hashes `EPL_TAPE` (`timestamp`), `FOOTBALL_TAPE` (`timestamp`),
  `MARKETS` and the builder version, so it covers the tape + markets bundle,
  not the football tape alone. A football-tape-only fingerprint is **not
  separately recorded** in scope.
- **Tape max timestamp:** `1791158368` = **2026-10-04T23:59:28Z** (min
  `1723576740` = 2024-08-13T19:19:00Z). 7,791,455 fills; 5,988 conditions.
- **Event-cache meta:** `sha256:88d9143…`, 15,527,630 rows — **stale**, §6(a).

## 2. Event contract

One fill becomes **two** events, one per wallet role (`tape.py:363-384`).
Contract `_EVENT_COLUMNS` (`tape.py:96-139`), dtypes `_empty_event_schema`
(`tape.py:945-982`).

| column | dtype | meaning | source |
|---|---|---|---|
| `wallet` | Utf8 | maker or taker address for this role event | `tape.py:334` |
| `condition_id` | Utf8 | Polymarket condition (= market) id | `tape.py:336` |
| `token_symbol` | Utf8 | `YES`/`NO`, derived from `nonusdc_side` | `tape.py:47-52,313-318` |
| `side` | Utf8 | `BUY`/`SELL` for this wallet role | `tape.py:343` |
| `exec_price` | Float64 | token price: `price_yes` for YES, `1-price_yes` for NO | `tape.py:348-351` |
| `signed_tokens` | Float64 | `+token_amount` on BUY, `-token_amount` on SELL | `tape.py:352-355` |
| `price_yes` | Float64 | YES probability at the fill (raw tape value) | `tape.py:344` |
| `timestamp` | Int64 | fill time, Unix seconds (UTC) | `tape.py:339` |
| `yes_settlement` | Float64 | published YES payoff, 0.0/1.0, null if unpublished | `tape.py:1171-1233` |
| `token_settlement` | Float64 | payoff of the traded token: `yes` or `1-yes` | `tape.py:477-480` |
| `settlement_known` | Boolean | both published sides exist; never null | `tape.py:461-463` |
| `resolved_ts` | Int64 | derived knowability instant, Unix seconds | `tape.py:1360-1366` |
| `resolved_ts_utc` | Datetime(us,UTC) | aware mirror of `resolved_ts` | `tape.py:1363-1365` |

`timestamp_utc`/`transaction_hash` are logical only: the cache derives the
former and stores `tx_fingerprint` for the latter (`tape.py:1038-1065`).

## 3. Token and settlement mapping

**Token identity** is `(condition_id, token_symbol)`. `token_symbol` is a side
label, not an ERC-1155 id, derived by a fixed map (`tape.py:47-52,313-318`)
from `_TOKEN_FROM_VENUE_SIDE = {"token1": "YES", "token2": "NO", "yes": "YES",
"no": "NO"}`. That `token1` corresponds to YES is an **assumption**, not a
proof here (§6d). The ledger keys on `condition_id|token_symbol`
(`targets.py:442-449`); returns group on `(wallet, condition_id, token_symbol)`
(`returns.py:201,232`).

**Settlement** is a per-token payoff from the condition-level YES value
(`tape.py:477-480`):

```python
pl.when(pl.col("token_symbol") == "YES").then(pl.col("yes_settlement"))
.otherwise(1.0 - pl.col("yes_settlement")).alias("token_settlement")
```

`settlement_known` is **knowledge, not timing**: true only when YES *and* NO were
both published (`tape.py:455-463`). Values come from `_settlement_map`
(`tape.py:1171-1233`): the `settlement.parquet` index is authoritative and
joined first, with a `results/polymarket_markets.parquet` fallback
(`selection_index` 0/1); rows without a YES value are dropped, so an unknown
condition joins to null with `settlement_known = False`.
`targets._settlement_column` prefers `token_settlement` then the same YES/NO
rule (`targets.py:463-487`); `returns._condition_pnl` reads `token_settlement`
directly and nulls a whole condition if any leg is unsettled (`returns.py:226-251`).

## 4. Joins and cardinality (measured)

### Measurement provenance

Every count in §4–§6 comes from read-only DuckDB/Polars scans run for this
note over: the football tape
`polymarket/football/football_moneyline_tape.parquet`, the markets table
`polymarket/sii/markets.parquet`, the derived settlement index
`var/settlement/settlement.parquet`, the lifecycle table
`var/lifecycle/match_lifecycle.parquet`, and the event cache
`var/factors/trader_tape_events.parquet` with its `.meta.json`. Nothing was
written to those files, to `var/`, or to the sibling repository.

These are recon measurements, not a pinned fixture: no query is committed and
the numbers are not a reproducible artifact. A future strategy spec that
depends on any count here must re-measure it or commit the query that produces
it.

| join | key | measured cardinality | direction |
|---|---|---|---|
| tape → settlement | `condition_id` | settlement 17,239 rows / 17,239 unique; 0 of 5,988 tape conditions missing | many-to-one |
| tape → markets | `condition_id` | markets 4,049,900 rows / 4,049,856 unique; only duplicate is `''` (45 rows), never traded; 0 tape conditions missing | many-to-one after dedupe |
| tape → lifecycle | `match_key` | 5,538 of 5,988 tape conditions have a row | many-to-one |
| fill → role events | `(transaction_hash, log_index, role)` | 7,791,455 fills, 7,791,455 unique `(transaction_hash, log_index)`, 2 events each | one-to-two |

Of the 5,988 tape conditions, **5,865 are known** (3,910 YES=0, 1,955 YES=1) and
**123 unknown** (both sides null). Per fill, `token_settlement` is 0 for
3,716,432, 1 for 4,070,325 and null for 4,698; no value lies outside
`{0, 1, null}`. The empty-string markets row must be filtered or it fans a join
out by 45.

## 5. Coverage on the panel months

Tape span 2024-08-13 … 2026-10-04. "Settled ≤ +Nd" = the fill's condition has
`settlement_known` and derived `resolved_ts` ≤ **month end + N days**, where
`resolved_ts = max(lifecycle actual_end, event_date + 1 d, markets.end_date,
last trade)` (`tape.py:1274`) — a *lower bound* on knowability (§6b), so these
shares are an upper bound on coverage.

| month | fills | conds | tokens | settled ≤ +30 d | settled ≤ +60 d | not settled at +60 d |
|---|---:|---:|---:|---:|---:|---:|
| 2024-08 | 8,414 | 90 | 180 | 8,360 (99.4%) | 8,360 (99.4%) | 54 |
| 2024-09 | 14,498 | 96 | 192 | 14,455 (99.7%) | 14,455 (99.7%) | 43 |
| 2024-10 | 22,769 | 120 | 239 | 22,708 (99.7%) | 22,769 (100.0%) | 0 |
| 2024-11 | 32,857 | 120 | 240 | 32,857 (100.0%) | 32,857 (100.0%) | 0 |
| 2024-12 | 104,478 | 217 | 431 | 91,081 (87.2%) | 104,328 (99.9%) | 150 |
| 2025-01 | 73,093 | 156 | 312 | 70,892 (97.0%) | 72,111 (98.7%) | 982 |
| 2025-02 | 53,149 | 155 | 308 | 53,149 (100.0%) | 53,149 (100.0%) | 0 |
| 2025-03 | 24,139 | 112 | 214 | 24,139 (100.0%) | 24,139 (100.0%) | 0 |
| 2025-04 | 41,662 | 195 | 379 | 41,662 (100.0%) | 41,662 (100.0%) | 0 |
| 2025-05 | 38,140 | 126 | 252 | 38,140 (100.0%) | 38,140 (100.0%) | 0 |
| 2025-06/07, 2026-06/07 | **0** | — | — | — | — | **zero rows in tape** |
| 2025-08 | 85,644 | 345 | 666 | 85,644 (100.0%) | 85,644 (100.0%) | 0 |
| 2025-09 | 136,478 | 492 | 956 | 136,478 (100.0%) | 136,478 (100.0%) | 0 |
| 2025-10 | 200,911 | 564 | 1,089 | 200,911 (100.0%) | 200,911 (100.0%) | 0 |
| 2025-11 | 549,899 | 598 | 1,140 | 549,607 (99.9%) | 549,899 (100.0%) | 0 |
| 2025-12 | 647,103 | 554 | 1,065 | 641,406 (99.1%) | 647,103 (100.0%) | 0 |
| 2026-01 | 886,713 | 659 | 1,286 | 883,504 (99.6%) | 886,713 (100.0%) | 0 |
| 2026-02 | 949,933 | 627 | 1,212 | 949,933 (100.0%) | 949,933 (100.0%) | 0 |
| 2026-03 | 939,273 | 544 | 1,056 | 936,405 (99.7%) | 939,273 (100.0%) | 0 |
| 2026-04 | 949,460 | 606 | 1,170 | 949,460 (100.0%) | 949,460 (100.0%) | 0 |
| 2026-05 | 1,041,122 | 450 | 900 | 1,041,122 (100.0%) | 1,041,122 (100.0%) | 0 |
| 2026-08 | 419,631 | 373 | 686 | 419,631 (100.0%) | 419,631 (100.0%) | 0 |
| 2026-09 | 570,367 | 463 | 876 | 567,391 (99.5%) | 567,391 (99.5%) | 2,976 |
| 2026-10 | 1,722 | 109 | 165 | 0 (0.0%) | 0 (0.0%) | 1,722 |

`tokens` = distinct `(condition_id, token_symbol)`. **Partial/truncated months:**
2024-08 starts 08-13; 2026-08 starts 08-02 with only 3/5/28/12 fills on Aug 2–5
(otherwise complete); 2026-10 covers Oct 1–4 only, 1,722 fills, all unsettled —
the unrealised tail. **Zero-fill months are absent rows, not zeros** (2025-06/07,
2026-06/07; consistent with the football off-season — an interpretation). A
window ending there has zero exposure, not zero return (`targets.py:776-781`).
The 4,698 unknown-settlement fills are all in 2026-09 (2,976) and 2026-10
(1,722); no earlier fill belongs to an unknown condition.

## 6. Blocking gaps and risks

**(a) Stale event cache.** Cache 15,527,630 rows / 7,763,815 fills / 5,781
conditions vs tape 7,791,455 fills / 5,988 conditions: **27,640 fills and 207
conditions absent**; mtime 2026-12-02T10:38Z vs 21:53Z. The meta carries
`factor_data_version` `sha256:88d9143…`, while `sha256:26bcb9eb…` is the
tape + markets bundle version (§1); the two are not a like-for-like hash pair.
The row-count and mtime evidence, not the hash pair, is what shows staleness.
*Impact:* reads truncate ~11 h of tape. *Freeze:* rebuild with a cache keyed on
the bundle data version and its row count, and fail on mismatch.

**(b) No authoritative settlement timestamp.** `settled_ts_utc` is
`markets.updated_at` when `closed`, "not a verified settlement timestamp"
(`settlement.py:9-12,105`), and `resolved_ts` never reads it
(`tape.py:1267-1366`). Of 5,865 known conditions, **5,405 `settled_ts` after the
derived `resolved_ts`, 458 before, 2 equal**; median lag +121.0 d, p90 +463.4,
max +607.0. *Impact:* the clock is a lower bound that can fire early — a
look-ahead risk at the settlement mark (`targets.py:739-749`). *Freeze:* use
`resolved_ts` only, never clock on `settled_ts_utc`.

**(c) Silent missing-settlement path.** A missing settlement/lifecycle/markets
file becomes an empty frame, not an error (`tape.py:204-221`), so every join
yields null payoffs with `settlement_known = False`; the engine path rebuilds
instead (`runner.py:106-114`). *Freeze:* assert the file exists, is non-empty,
and `settlement_known` covers the expected count; fail closed.

**(d) YES/NO orientation is an assumption.** `token_symbol` is a label derived
from `nonusdc_side` (`tape.py:47-52`); the only independent authority is
`selection_index` (0 = YES, 1 = NO) in the results table (`settlement.py:3-5`),
which the tape does not carry (`markets.token1/token2` are ids and
`outcome_prices` is a last price, not a settlement). Nothing in scope proves
`token1 == YES`; a flip would invert every payoff. *Freeze:* record the
**assumption** and spot-check one condition whose price and payoff agree.

**(e) Zero-notional fills.** 10,698 fills have `usd_amount = 0.0`, 26 have
`token_amount = 0.0`, none is negative. They satisfy `_eligible` as buys
(`targets.py:638-653`) but add zero exposure, inflating `n_forward_fills`; ROI is
unaffected. *Freeze:* decide whether they count as observations.

**(f) Price-basis mismatch (small).** `usd_amount / token_amount` vs
`exec_price`: median relative deviation 1.5e-5, p90 0.17%, but **14,659 fills
(0.19%) deviate >50%** (max 1.5×). `targets` prices at `exec_price × tokens`
(`targets.py:615-626`); `returns` uses `cost_usd` (`returns.py:194-223`).
*Freeze:* pick one cash-flow basis.

**(g) Lifecycle predates the tape.** Dated 2026-11-19; 450 of 5,988 tape
conditions have no row, so `resolved_ts` falls back and `phase` is `unknown`.
*Freeze:* rebuild lifecycle or exclude unlabelled conditions.

## 7. What the future strategy spec must freeze

1. **Entry/rebalance:** snapshot grid and `as_of_ts`; horizons 7/30/60 days,
   primary 30 (`targets.py:114-116`); window `(snapshot, snapshot + h days]`.
2. **Token selection:** `(condition_id, token_symbol)`, one token per condition
   or both legs; never mix YES and NO payoffs in one aggregate.
3. **Settlement gate:** `settlement_known = True` and non-null
   `token_settlement`; never impute a payoff for the 123 unknown conditions.
4. **Tail cutoff:** drop windows ending after 2026-10-21T18:00Z
   (`targets.py:533-545`); 2026-10 is unrealised, 2026-09 partial.
5. **Position arithmetic:** clamped ledger, a sell only reduces held tokens, no
   naked short (`targets.py:548-655`, `returns.py:194-223`).
6. **Sources/versions:** data version (tape + markets bundle)
   `sha256:26bcb9eb…` (not a football-tape-only hash, §1), `settlement.parquet`
   (17,239 rows), lifecycle, `markets.parquet`; no fallback to another source.

## 8. References

```
tape.py:47-52,313-318   token1→YES/token2→NO; token_symbol derivation
tape.py:96-139,195-221,945-982  _EVENT_COLUMNS; _as_frame empty; event dtypes
tape.py:324-384         _role_events (exec_price/signed_tokens); _explode_roles
tape.py:455-463,477-480 settlement_known = both sides; token_settlement = yes | 1-yes
tape.py:1038-1065       read_event_cache: hash -> tx_fingerprint
tape.py:1171-1233       _settlement_map: index first, results fallback
tape.py:1267-1366       _resolution_times: max(end, event_date+1d, market end, last trade)
targets.py:114-116,442-453  horizons (7,30,60; primary 30); token key
targets.py:463-487,533-545  settlement column; censoring bound
targets.py:548-655,615-626  position ledger; _eligible at 653; cash at exec_price
targets.py:739-749,776-781  settled mark; n_unresolved / has_outcome
returns.py:194-251,311-344  clamped flows (cost_usd); condition PnL; booking month
settlement.py:1-12,69-133,105  provenance; build_settlement; settled_ts is metadata
runner.py:106-114; versions.py:162-173,204-210  rebuild; version inputs
```
