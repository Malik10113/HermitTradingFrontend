# Copy-trade — implementation performance and exit-boundary programme (2026-12-08)

## Re-run 2026-12-11 (code 0cbd4c6)

Method: `scripts/copy_trade_profile.py --events var/factors/trader_tape_events.parquet --sample 200` on code 0cbd4c6, artifact `var/rerun_1211/performance/copy_trade_profile.json` (SHA-256 prefix `53a0fde4…`); the run took 9 s wall and 4.09 GB peak RSS (F3-compare §16).

| Figure | Published | Re-run 2026-12-11 |
|---|---|---|
| Prints / sells / conditions / tokens (`counts`) | 7,780,757 / 411,136 / 5,988 / 11,921 | unchanged (7,780,757 / 411,136 / 5,988 / 11,921) |
| `load_events`, s (`stages[0].seconds`) | 3.59 | 5.77 |
| `print_index`, s | 1.87 | 1.36 |
| `sell_index`, s | 0.80 | 0.25 |
| `price_path_index`, s | 0.002 | 0.002 |
| `window_lookups`, s | 0.002 | 0.002 |
| `exit_scans`, s | 0.001 | 0.001 |
| `portfolio_report`, s | 0.0001 | 0.00006 |
| Whole-run wall clock / peak RSS | not stated | 9 s / 4.09 GB |

Timings are not comparable: the published run did not record its hardware or load (the original doc says only one machine, warm page cache); the doc says seconds are not a benchmark contract. Only the counts are a like-for-like check.

Partial exits with unknown settlement: 0 (0.00 USD)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

### Superseded statements (re-run 2026-12-11)

- §2 stage timings (l.35–43) are superseded by the table above where they differ (load_events, print_index, sell_index, portfolio_report). The counts in §2 reproduce exactly.

> Follow-on implementation of `docs/COPY_TRADE_CODE_REVIEW_2026-12-08.md`. Nothing here is a
> profitability, significance, effectiveness or tradeability claim: no strategy result was
> produced, no order was placed and no fund moved. This document records what the code now does,
> what was measured, and what the evidence refuted.

## 1. What landed

| Commit | Change |
| --- | --- |
| `e6344f2` | `docs/COPY_TRADE_CODE_REVIEW_2026-12-08.md` — the external review stored as a repo document |
| `80f501b` | `exits._first_trigger` scans stop/take with NumPy masks (vector path + preserved loop fallback for unsorted input) |
| `56a8230` | `sltp._resolve_exit` builds a `PricePath` only when a protective level is active; `simulate(include_excursion=…)` makes the MFE/MAE scan optional (default `True`, artifact-neutral) |
| `46a1c4e` | `portfolio.build_report` computes each series once and derives the summary from the same series |
| `4d71744` | `copy_trade_feasibility.load_events` reads the event tape with one Parquet scan instead of two |
| `fa04c97` | `copy_trade_risk_sizer._sigma_by_signal` memoises duplicate volatility estimates |
| `04673c4` | `sltp._resolve_exit` bounds every exit search at the market resolution time |
| `1640f36` | `model._resolve_exit` (tape path) bounds the sell search at resolution and rejects a fill whose final print is outside the evaluation window |
| `d3937ab` | `exits.select_net_reduction_trigger` + `exits.classify_exposure_change` — net-exposure reduction beside the gross baseline |
| `62c4114` | `scripts/copy_trade_profile.py` — bounded stage profiler writing `copy_trade_profile.v1` JSON |
| `675445e` | resolution bounds aligned per API (`first_after` is exclusive, the rest inclusive) + float-stamp parity + trigger validation order |
| `829f9e4` | volatility memo no longer re-scopes `sigma_reasons`; profiler drops the double-charged stage, gains input/code provenance and a display path |
| `dc10b2a` | tape resolver separates the window bound (`> window_end`) from the resolution bound (`>= resolved_ts`) |

## 2. Measured on the real tape

`scripts/copy_trade_profile.py --events var/factors/trader_tape_events.parquet --sample 200`
(warm page cache, one machine, one run; seconds are wall clock, not a benchmark contract):

| Stage | Seconds | What it covers |
| --- | --- | --- |
| `load_events` | 3.59 | single Parquet scan + `prepare_events` + `add_token_ids` (7,780,757 BUY prints, 411,136 SELL prints, 5,988 conditions, 11,921 tokens) |
| `print_index` | 1.87 | sort + token slice table for the print pool |
| `sell_index` | 0.80 | wallet/token grouping for sells |
| `price_path_index` | 0.002 | path index construction |
| `window_lookups` | 0.002 | 200 `window_before` calls |
| `exit_scans` | 0.001 | 200 `scan_exit` calls |
| `portfolio_report` | 0.0001 | `build_report` over the sample |

Artifact: `var/benchmarks/copy_trade_profile.json` (gitignored), recording the tape's byte count and
SHA-256, the checkout SHA, and the stage list. This is the benchmark instrumentation the review asked for;
on-wiring the remaining research runners into it remains open work (§5).

Before the single-scan change the loader scanned the same 496 MB file twice. The scanner itself is
not the cost here: data loading and the two index sorts are, which is why the next performance
work belongs in cached prepared frames, not in micro-optimising the simulation loop.

`_first_trigger` (review item 2.3): a 500k-print path with no trigger went from ~171 ms to ~3.6 ms
(≈47×) and a late trigger from ~1.7 ms to ~0.03 ms in the executor's measurement; an immediate
trigger on the same path is slower than the old loop (22 ms vs 0.6 ms) because the masks cover the
whole slice. Real paths are thousands of prints, not 500k, and the no-trigger case is the common
one, so the trade is favourable as written. Bounding the take mask at the stop index would remove
the regression if profiling ever shows early triggers dominating.

## 3. Refuted: sparse `PrintIndex.reset()`

The review's item 2.1 (and its priority rank 4) proposed tracking consumed prints and restoring only
those, replacing the full `np.copyto`. Measured on a 7,791,455-print pool (62 MB), which is the real
`PrintIndex` size:

| Operation | Measured |
| --- | --- |
| full `np.copyto` reset | 3.61 ms |
| tracked single-print write | 1.63 µs vs 0.42 µs plain → **+1.21 µs per consumed print** |
| sparse reset after 200,000 touched prints | 11.89 ms |

Break-even is around 60,000 touched prints *before* counting the write-tracking overhead, which is
already 73 ms at that point. The full reset is a 62 MB memcpy: cheap in absolute terms and paid once
per configuration (861 configurations per sizing/SLTP cohort ≈ 3 s), while a replay consumes far
more prints than it needs to reset. A prototype was implemented, benchmarked and discarded; the
branch was not merged and no code from it remains. This is the review's own "profile before
optimising" rule applied to the review's own recommendation.

## 4. Correctness changes and their effect on existing artifacts

- **Resolution boundary.** Both exit resolvers now stop searching at the market's resolution stamp:
  a print, wallet sell or stop/take trigger at or after `resolved_ts` cannot exit. Bounds are matched
  to each API's inclusive/exclusive convention (`sells_between`, `select_reduction_trigger`,
  `scan_exit(evaluation_end=)` and `PricePathIndex.path(end_ts=)` are inclusive; `first_after` is
  exclusive). With an unknown resolution stamp every path is byte-identical to before.
- **Consequence for stored artifacts.** Any re-run of a study whose signals carry a `resolved_ts`
  will now select different exits for prints at or after resolution. The committed artifacts remain
  valid outputs of the code version recorded in their manifests; they must not be compared
  one-to-one against a post-`04673c4` re-run. No stored artifact was regenerated in this programme.
- **Net-exposure trigger.** `select_net_reduction_trigger` implements
  `R_t = max(0, Q0 − Q_t)/Q0` over signed deltas, capped at 1.0, with `1e-12` tolerance, beside the
  unchanged gross trigger. `classify_exposure_change` labels open/increase/hold/reduce/close/reverse.
  It is **not wired** into `sltp` or any runner: doing so needs a new `wallet_exit_policy` name in
  `sltp_contracts.py` and a frozen registration, which is the review's PR 4 work.
- **Tape resolver.** `model._resolve_exit` now rejects a sell fill whose final print lands after
  `window_end` (only when a resolution stamp exists) or at/after `resolved_ts`; a fill at exactly
  `window_end` with a later resolution is kept.

## 5. Not done (and why)

1. **On-chain inventory ledger (review priority 1, PR 1).** No `TransferSingle`/`TransferBatch`,
   `PositionSplit`/`PositionsMerge`, redemption or `PositionsConverted` data is registered in
   `docs/DATA_REGISTER.md`, and nothing in `var/` or the sibling repo contains it. Building the
   ledger without on-chain checkpoints would violate the "no invented numbers" boundary and could
   not meet the acceptance criterion (balances reconcile against on-chain checkpoints). The blocker
   is data provenance: register an on-chain event dataset first.
2. **Net-exposure policy wiring and registration (PR 2/PR 4).** The primitive and its tests exist;
   the policy name, `ExitSpec` validation and a pre-registered experiment do not.
3. **`include_excursion=False` in production runs.** The flag is implemented and default-True, but
   no runner passes `False` yet: the grid artifacts currently emit `mfe_avg`/`mae_avg`, so switching
   the flag changes a schema the frozen studies pin. It needs its own registration decision.
4. **Prepared-data cache (review 3.2)** and **consolidating the dynamic script imports (review 3)**.
   Neither was attempted; the profiler now shows where the time goes (loading and sorting), which is
   the evidence those changes need.
5. **Markout / event-study and multi-wallet agreement (review §4).** Research work, not
   infrastructure, and it depends on the ledger for exposure changes.

## 6. Verification

- `scripts/test_domains.sh --all`: data, indicators, engine, api, frontend, tooling pass; e2e
  skipped (no built app), the pre-existing operator-skip path.
- Determinism: `build_report`/`summarise_portfolio`/`utilisation_series` produce byte-identical keys
  and values against `78bf19d` over 0/1/3/17/200-trade fixtures; `load_events` matches the literal
  two-scan reference on rows, order, dtypes and unusable counts; the volatility memo reproduces the
  pre-change per-row reason tally.
- `_first_trigger` vector/scan parity fuzzed over 20,000 cases (int and float stamps, NaN/inf,
  unsorted, negative start, duplicate stamps) with zero mismatches.

## 7. Review findings accepted as risk

- `classify_exposure_change` labels a position opened short from flat as `"reverse"`; documented and
  intentional (a flat book has no side to open from).
- The call-counting portfolio test proves each helper is invoked once, not that no series is
  recomputed inline; the exact-value tests carry the equivalence claim.
- `include_excursion` and the net-exposure trigger are unreachable from the runners until the
  registrations above exist.

## 8. Follow-up: prepared-data cache and the early-trigger bound

Added after the first pass, both result-neutral.

**`backend/data/copy_trade/research/cache.py` + `load_events` wiring.** Prepared event frames are
stored under `var/cache/copy_trade/` in a directory keyed by
`H(schema, namespace, dataset version, loader version, columns, sorted wallet list)`, written
atomically (temp directory + `os.replace`) and pruned to 128 entries / 2 GiB by directory mtime.
The key uses a stat-only fingerprint of the tape (`path, size, mtime_ns`), deliberately not a
DuckDB count/min/max scan, because paying for a second scan to decide whether to skip the first
defeats the cache. `HTF_COPY_TRADE_CACHE=0` disables it and `HTF_COPY_TRADE_CACHE_ROOT` relocates
it; a corrupt, partial or unwritable entry falls back to the uncached path and never fails a run.

Measured on the real tape with one 50-wallet cohort: **miss 9.25 s, hit 1.50 s, entry 94 MB** —
the hit still reads 94 MB of prepared frames, so that is the floor, not the earlier 3.6 s scan
figure (the full cohort load includes `prepare_events` + `add_token_ids`, which the cache also
skips). This is a per-process saving, not a per-configuration one: the cache removes the load cost
from a repeat run, and does not touch the `simulate` loop that dominates an 861-configuration
study.

**`_first_trigger` early-trigger bound.** The vector path now evaluates the take mask only up to
the stop index. Measured on the real ndarray path with an immediate stop trigger: **821 µs →
690 µs** (1.20×, median of 300 interleaved A/B pairs). The no-trigger case is unchanged (~0.98×,
still 170–360× faster than the Python loop). The previously quoted 22 ms regression was a
Python-list input artefact: `np.asarray` conversion dominates there both before and after. The
remaining floor is the monotonicity check and two masks, which the frozen contract does not allow
touching.

## 9. Aggregation: per-trade rows the grid discards

`_aggregate` built a per-trade row (`_trade_rows`) and a `by_trade` bucket for every profile even
when `simulate(collect_trades=False)`, the grid path, threw them away immediately. The rows are now
attached only when `collect_trades=True`, the month label and the other profile-invariant per-trade
fields are computed once instead of once per profile, and the dead `closed_trades` filter pass is
gone. The `by_trade` net bucket is still built when not collecting, because `totals` and
`is_closed` are derived from it; only the returned rows are skipped.

Measured with interleaved medians of 50 rounds per side, one configuration, `collect_trades=False`:
**26.16 ms → 22.74 ms (1.15×)** on a 400-trade fixture and **188.99 ms → 169.00 ms (1.12×)** on a
3,000-trade one. Equality was proven by running the pre-change module (`git show HEAD:`) beside the
new one on a 6-trade/8-leg mixed fixture across 3 profiles × both `collect_wallet` × both
`collect_trades` — `totals`, `monthly`, `wallet_month`, `counters` and `_trade_rows` identical, key
order preserved.

The residual cost is in `model.apply_profile`, which materialises a ~25-key dict per leg per
profile. That is the next increment; it was left out of scope here because it is a different file
and it is the change most likely to drift a number.

## 10. Execution realism: the Book profile's coverage claim is wrong for 2026

Read-only audit of `../FundedBetBacktesting/data/cache/orderbooks_compact` (registered as
`polymarket_orderbooks_compact`) against the stored signal frame. **No code was changed.**

- The store is 32 Parquet files (`year_month={8} × league={bun,epl,fl1,lal}`), one row per full L2
  ladder snapshot per token side, **17,182,464 rows**, 2026-01-01 → 2026-10-21, 25,694 token ids,
  snapshots every ~3–4 s.
- Coverage against 12,260 sampled decisions: **62.7% overall, 99.3% for 2026 signals**, and **0%**
  for 2025 because the store starts in 2026-01 (2026-06/07 are also absent). Staleness of covered
  pairs p50/p90/p99 = **2.95 / 4.00 / 10.45 s**, well inside the 60 s rule.
- Depth is not the constraint: ask levels p50 24 (p90 42), bid p50 16, spread p50 0.010, and a
  10-level walk is satisfiable on 99.4% of ask sides and 85.9% of both sides.
- `scripts/copy_trade_feasibility.py:1014` hard-codes the `no_book_coverage` reason; nothing scans
  the store. The claim is therefore not measured, and is false for 2026 in-season signals.
- Token identity needs a join: the stored ids are 73–78-digit decimal ERC-1155 ids while the
  simulator's `token_id` is a surrogate integer from `model.add_token_ids`. 2,415 of 3,994 signal
  conditions are present in the store; the join is condition + outcome, not token id.

Consequence: the Book profile is worth building for 2026 signals only, with an explicit
`no_book_coverage` fallback for 2025 and the missing months — and the preflight must report the
window rather than a blanket "none".

## 11. Profile maths: one source, no per-trade dicts in the grid path

`model.apply_profile` copied every trade into a ~25-key dict to produce nine numbers, and
`_aggregate` then built a bucket dict per trade per profile from four of them. The arithmetic now
lives in `model.profile_values(trade, profile)` returning a `ProfileValues` named tuple;
`apply_profile` builds its dicts from that same call, so the artifact path and the grid path share
one implementation. With `collect_trades=False` the grid accumulates a list of those tuples per
profile and never calls `apply_profile` or builds a bucket dict.

Measured with 50 interleaved rounds, `collect_trades=False`, medians: **10.13 → 7.75 ms (1.31×)**
on a 400-trade configuration and **80.81 → 61.31 ms (1.32×)** on 2,982 trades, with the harness
asserting block equality between the pre-change and post-change module on both sizes. Together
with §9 that is roughly **1.5×** on the aggregation half of a configuration. The remaining cost is
the 47-key trade dict built in `simulate` and the per-trade monthly/wallet accumulation, both of
which the aggregation genuinely reads.

Equality is pinned twice: `profile_values` fields are asserted `==` (bit equality) against the
single dict `apply_profile` returns for sell, settlement, unresolved and zero-share shapes, and
the existing whole-block parity test plus the literal `net == 998.0` / `gross == 1000.0` rows are
untouched.
