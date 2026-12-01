# Session master — 2026-11-30 (top-trader factor model)

> Supersedes the session scratch notes from the parallel factor-model run.
> `docs/BRIEF.md` and `AGENTS.md` remain authoritative; this file records what
> shipped, how it was gated, what the interrogation found, and what remains
> open. Mainline is `master` at **`e7a19a4`** (41 factor-model commits from
> `fbd9aec`, plus this final documentation commit), pushed to `origin`.

## Goal

Ship the top-trader factor model end to end: causal wallet-event extraction,
the 18 point-in-time factors, a walk-forward panel regression, ranked traders,
per-wallet profiles, skill-weighted market consensus, and the dashboard that
reads them — without inventing a number, leaking a future observation or
crossing the read-only/data boundary.

## What shipped

- `backend/data/factors/tape.py` — maker/taker fill explosion into wallet
  events, causal settlement join, point-in-time top-50 ranking by shrunk ROI,
  net PnL or shrunk CLV.
- `backend/data/factors/compute.py` — the 18 factors and cohort z-scores for a
  request cohort, computed strictly before `as_of`. Wallet frames are now
  partitioned once (`partition_by`) instead of scanned per wallet, turning an
  `O(W·N)` profile/leaderboard pass into one `O(N)` partition.
- `backend/data/factors/regression.py` — walk-forward Ridge/ElasticNet fit,
  trader scores and non-negative consensus weights. The design matrix is read
  column-wise through a small `_Rows` view over float64 columns instead of a
  dict per observation and a per-row fit loop.
- `backend/data/factors/store.py` — atomic artifacts under `var/factors`, the
  four read projections, and Wave 3 polish:
  - profile summaries mirror `query_top_traders` (`predicted_alpha`,
    `confidence_score`, `composite_skill_score`, `normalized_weight`,
    `factor_completeness`, `best_*`, `factors`, `factor_z_scores`);
  - a cached fit is reused only when its `data_version` matches the current
    data version;
  - `get_factor_model_summary(as_of=…)` refits causally on outcomes and
    snapshots at or before an `as_of` earlier than `HOLDOUT_END_UTC`;
  - null/zero `signed_tokens` rows carry zero cost, identical in `tape.py` and
    `compute.py`.
- `backend/data/factors/leaderboards.py` — **expanded monthly output**
  (`142d7b4`): cumulative month-end top-50 boards for every month end from the
  first fill through the last, for `shrunk_roi`, `net_pnl_usd` and
  `shrunk_clv`. Compact Polars event extraction → DuckDB clamp/aggregate with
  `memory_limit='4GB'`, spill to `var/cache`, one thread for reproducibility.
- `scripts/build_trader_leaderboards.py` — builds
  `var/factors/trader_monthly_leaderboards.json` (3,544,189 bytes, 25 months,
  2024-10..2026-10, 3 metrics × 1,227 rows).
- `scripts/build_trader_factors.py` — builder CLI for the event cache, 18-factor
  panel and model fit. All four artifacts are now on disk (see "Artifact
  status"): the cache has 15,527,630 rows, the panel 1,251 rows and the fit
  20,819 bytes. The production build completed in 2m36s at 3.68 GiB peak RSS.
- `backend/api` — `/api/factors/top-traders`, `/top-traders/monthly`,
  `/traders/{wallet}`, `/model`, `/consensus`, with typed 422/404 errors.
- `frontend` — `FactorsPage` plus API types, normalisers and client methods;
  leaderboard, monthly cumulative series, factor decomposition, regression
  summary and consensus.
- `docs/DATA_REGISTER.md` / `docs/data_register.json` — the event cache, panel,
  fit and monthly leaderboards are registered as four derived artifacts with
  their measured 2026-12-01 sizes and row counts (876,745,439 / 366,099 /
  20,819 / 5,497,080 bytes). `scripts/data_register.py render` regenerates the
  markdown.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Requested wallets define the z-score cohort | Profile and leaderboard must rank the same traders on the same scale; computing the whole tape for one row was the Wave 3 blocker | Full-population z-scores on every profile (O(260k) and incomparable cohorts) |
| Fixed factor split `<= 2026-05-31` + OOS `2026-06-01..2026-09-30` | The model contract is stable and reported in `FactorModelSummaryResponse`; backtest run reveals stay on the run holdout ledger | Reusing the backtest ledger for factor evaluation |
| Fit cache keyed by data version | A changed tape must not silently reuse stale coefficients | Reusing any on-disk fit by target only |
| `as_of` earlier than the fixed holdout end refits the panel causally | The endpoint claims point-in-time output; a stored full fit would leak later outcomes | Ignoring `as_of` for the summary (the pre-polish behaviour) |
| Reflecting barrier also zeroes cost for null/zero tokens | A token-less fill cannot inflate cost basis; `tape` and `compute` must agree exactly | Leaving cost on a null-token row |
| Monthly boards are cumulative from tape start | Matches the requested "month-end leaderboard" series and makes one pass reusable for every month | Re-ranking each month independently (rescans 15.5M events per month) |
| Three metrics kept side by side, never merged | Interrogation shows near-orthogonal populations; a merged list would hide the archetypes | A single composite ranking in the monthly artifact |

## Expanded monthly leaderboards — measured output

| property | value |
|---|---|
| artifact | `var/factors/trader_monthly_leaderboards.json`, 5,497,080 bytes |
| schema / builder | 2 / `trader_monthly_leaderboards_v2` |
| months | 25 (`2024-10..2026-10`) |
| rows | 1,227 per metric, 3,681 total (2,983 unique wallet-months) |
| distinct wallets | 491 (ROI 293, PnL 212, CLV 197) |
| top-k / λ / floors | 50 / 30 / 20 resolved markets, $1,000 |
| window | 2024-10-08T15:52:23Z .. 2026-10-04T23:59:28Z |
| median (unique wallet-months) | `shrunk_roi` 7.32%, `notional_shrunk_roi` 5.10%, `pre_kickoff_roi` 15.97%, `in_play_roi` 4.47%, `no_buy_notional_share` 30.23%, `mid_band_notional_share` 37.21%, `clv_coverage_ratio` 93.87% |
| build | 6m41s, 6.85 GiB peak for the standalone 5,499,162-byte run; the final DuckDB cache-read build wrote 5,497,080 bytes |

2024-10 is a partial month with 27 eligible rows; all later months are 50.
2025-06/07 and 2026-06/07 are byte-identical frozen boards (no fills, no
resolutions).

Every v2 row carries the notional-aware shrinkage (`notional_shrunk_roi`), the
dormancy pair (`days_since_last_trade`, `active_within_31d`, `active_in_month`),
the timing split (`pre_kickoff_roi`, `in_play_roi`), the style shares
(`no_buy_notional_share`, `mid_band_notional_share`, `clv_coverage_ratio`) and
the sharp-cohort flags (`is_a2_scalable_sharp`, `is_a3_whale_sharp`). On the
ROI board across 25 months that is 169 A2 and 93 A3 wallet-months from 82 and
44 distinct wallets (188 / 110 across the union of the three boards); the
final month has no A2/A3 wallet because the last board is a long-dormant
legacy cohort (1 of 50 rows is active within 31 days). Notional-aware shrinkage
lowers the median ROI from 7.32% to 5.10%, and the timing split is wide:
15.97% pre-kickoff vs 4.47% in-play over the 2,983 unique wallet-months.

`pre_kickoff_roi` and `in_play_roi` are fill-level ROIs over resolved fills. A
fill whose `match_lifecycle` row is absent has `pre_kickoff = NULL` and is
excluded from **both** buckets, so a wallet with only unknown-lifecycle fills
shows `null` for both rather than a fabricated in-play number.

## Interrogation findings (F1-E1)

Full tables and method: `/tmp/opencode/parallel/top-trader-factor/reports/F1-E1.md`
(scripts beside it: `interrogate.py`, `interrogation.json`, and the read-only
memory/coverage probes).

1. **Multi-metric alignment is weak.** Mean cross-metric overlap is 13.9 /
   11.5 / 10.4 wallets out of 50 for ROI×PnL / ROI×CLV / PnL×CLV; rank
   correlation among overlapping wallets is 0.06–0.13. The pairs diverge
   monotonically (43 → 1 overlap by 2026); the final month shares one wallet
   per pair and the union is 147/150. 76 wallets appear on all three boards at
   least once; 165 are ROI-only, 91 PnL-only, 100 CLV-only.
2. **The ROI board has a longshot tail that λ=30 does not remove.** 26% of ROI
   rows are under $3k notional and 40% under 40 markets. One wallet
   (`0x01b4f80f…`, 26 markets, $1,145 notional, 35 fills, 26.9% win rate, raw
   ROI 5.91) held #1 for 9 months on a last fill of 2025-05-05. Raising λ to
   100/300 churns the middle of the top 10 but leaves it #1; notional-weighted
   λ moves it to #2. A ≥$10k / ≥100-fill floor leaves only 4–15 of the current
   50.
3. **CLV leaders are takers, ROI/PnL leaders are makers.** Median `maker_share`
   is 0.85 (ROI), 0.84 (PnL) and 0.57 (CLV). On the CLV board `maker_share` is
   negatively correlated with raw CLV (−0.32) and positively with raw ROI
   (+0.60) and PnL (+0.53). CLV is price-timing, not spread capture.
4. **The CLV-to-ROI disconnect is structural.** 259/1,227 CLV-board rows
   (21.1%) have negative realised PnL/ROI; the final #1 and #2 are both
   negative. 97/1,227 ROI-board rows have null CLV (2 on PnL, 0 on CLV).
   Cause is the kickoff cutoff: 46.9% of fills are post-kickoff and get no CLV,
   not 1-hour anchor sparsity (97.7% of fills have a fill within 1h). 110 CLV
   rows rest on 10–49 CLV trades with a negative median raw ROI.
5. **Month-over-month retention is mostly legacy.** 55% / 47% / 65% of ROI /
   PnL / CLV rows are dormant >31 days at their month end; 46% / 37% / 59%
   added no fill in the ranking month (excluding partial/frozen months).
   Retained wallets are active only 34% / 52% / 29% of the time, while new
   entrants are 98–99% active. Population mean ROI falls 6.1% → 1.0% while the
   top-50 median rises 4.1% → 26.6% (47× spread).
6. **The 18-factor build was an eager-Polars memory problem, not a DuckDB
   limit — and it is now streamed and columnar.** The v1 builder read all 34
   event columns into one frame (measured 5.95 GB for 15.5M rows) and handed it to
   `compute`, which cast every column (copies), filtered it (another copy),
   sorted it (another copy) and then partitioned ~2M condition/token groups
   into Python frames. The peak crossed the 11 GB box and the build was
   SIGKILLed before writing any artifact. The v2 builder:
   - reads one **projected, time-cut** slice per checkpoint
     (`pl.scan_parquet(...).filter(timestamp <= cutoff)`) with 24 factor
     columns and 14 rank columns instead of the full 33;
   - skips the redundant cutoff filter and sort when the cache already carries
     the canonical `(wallet, condition_id, timestamp, …)` order;
   - casts only columns whose dtype actually differs (casting an already
     `Utf8`/`Float64` column materialised a fresh buffer: ~4 GB per snapshot);
   - computes the flow context with **vectorised numpy segments** per
     condition-hash chunk instead of millions of Polars partitions
     (497 s → 26 s for the largest snapshot);
   - runs the position clamp as one **DuckDB** partitioned/ordered window
     query per chunk and joins the per-row result back (53 s → 5–7 s per
     eighth of the table), with the market table aggregated in Polars exactly
     as before;
   - partitions one wallet at a time instead of a cohort copy;
   - builds the 1.49M-row regression panel with a **Polars join** (the factor
     block is namespaced because `markout_6h` is both a factor id and an
     observation column) and reads the design matrix through a `_Rows` view
     over float64 columns. This removes the 47 s / 1.7 GiB one-dict-per-row
     spike and the 125 s / 4.0 GiB per-row fit loop; the end-to-end build fell
     from 287 s / 7.84 GiB to 156 s / 3.86 GiB in the isolated benchmark, and
     the final production run finished in 2m36s at 3.68 GiB peak RSS.
   The event cache itself is still streamed to Parquet (DuckDB external sort,
   `memory_limit` 4 GB, temp spill) and never becomes a Polars frame. The
   panel is small (1,251 rows across 26 checkpoints × ranked wallets); the cost
   is the repeated per-snapshot pass, now bounded. The 1.49M observation rows
   are by design: every later fill of each checkpoint's 50-wallet cohort is one
   observation, and one whale contributes ~331k fills.

## Artifact status

| artifact | state |
|---|---|
| `var/factors/trader_tape_events.parquet` | **built**, 15,527,630 rows × 34 cols, 876,745,439 bytes |
| `var/factors/trader_factor_panel.parquet` | **built**, 1,251 rows (26 checkpoints, 308 wallets), 366,099 bytes |
| `var/factors/trader_model_fit.json` | **built**, 20,819 bytes |
| `var/factors/trader_monthly_leaderboards.json` | **built**, schema v2, 25 months, 5,497,080 bytes |

The final production build ran in 2m36s at 3.68 GiB peak RSS; the earlier
SIGKILLed runs peaked at 7.9–11.4 GB. A projected snapshot is 3.8 GB, the flow
context peaks at 5.0 GB live and the market table at 5.5 GB live, but the
columnar observation/fit stage no longer adds the 1.49M-dict regression spike,
so the build now fits on the 11 GB box. No swap is required.

### Materialised 18-factor fit

| property | value |
|---|---|
| estimator | Ridge, `l2_alpha=10`, HC1 covariance, league/leg fixed effects |
| target | composite of `clv`, `markout_6h`, `net_return` |
| observations | 1,485,536 raw; 293 right-censored excluded; **1,485,243 fitted** |
| split | train 1,364,035 (≤ 2026-05-31); holdout 121,208 (2026-06-01..2026-09-30) |
| train r² / Spearman IC | 0.0028 / −0.186 |
| holdout r² / Spearman IC | −0.0626 / −0.381 |
| imputed cells | 37,794 (set to the training mean) |

Largest standardised Ridge weights: `liquidity_adjusted_return` β=−0.1599
(t=−2.96, 27.9% of weight), `leg_alpha` β=+0.1327 (t=4.02, 23.2%),
`league_alpha` β=−0.0440 (t=−4.67, 7.7%), `risk_adjusted_return` β=+0.0337
(t=3.95, 5.9%) and `net_clv` β=+0.0211 (t=7.70, 3.7%). The strongest t-stat is
`calibration_brier_skill` at +11.02 (β=+0.0165); `markout_6h` is −8.02. The
negative holdout r²/IC is reported as measured: this is a descriptive
decomposition, not a claim that the factor score predicts returns.

## What was measured this session

- `scripts/build_trader_leaderboards.py` output interrogated read-only:
  3,544,189 bytes, 25 months, 3,681 rows, 491 wallets.
- Polars eager read of the tape: 2.09 GB peak RSS, 2.39 GB estimated, 2.6 s.
- DuckDB read-only probes: count/distinct 145–184 MB / 3–4 s; kickoff split
  208 MB / 1.2 s; 1h–6h lead window 976 MB / 2.2 s.
- `scripts/test_domains.sh --domain data|api|engine|indicators|tooling --fast`
  run before the push.
- Factor pipeline memory probes on the real 15.5M-event cache: 3.80 GB
  projected snapshot, 5.1 GB after normalisation, flow context 26 s / 5.0 GB
  live, market table 50 s / 5.5 GB live (DuckDB clamp 5–7 s per 1/8 chunk).
- Final production `uv run python scripts/build_trader_factors.py`: 2m36s,
  3.68 GiB peak RSS, all four artifacts written. Isolated observation+fit
  benchmark: 287 s / 7.84 GiB → 156 s / 3.86 GiB with a byte-identical frame
  and fit.
- Model fit interrogated read-only: 1,485,243 fitted rows, train r²=0.0028,
  holdout r²=−0.0626, IC −0.186 / −0.381, top weights above.
- v2 leaderboards interrogated read-only: 25 months, 3,681 rows, 2,983 unique
  wallet-months, 491 wallets, 169 A2 / 93 A3 ROI-board wallet-months, medians
  recorded above.
- `scripts/test_domains.sh --domain data|api|frontend|tooling --fast` and
  `trail check` before the final documentation commit.

## Open questions

- **Can the 18-factor build be made to fit?** Yes — resolved. Streaming the
  event cache, the columnar observation join and the `_Rows` design-matrix view
  bring the production build to 2m36s / 3.68 GiB, no swap. The 1.49M rows are
  by design; do not add an upper time bound to shrink them.
- Does the production tape clear the default floors for a *useful* top-50?
  Yes numerically (every month after 2024-10 has 50 rows), but the ROI board is
  dominated by sub-$10k names; the floor is a policy choice, not a data
  constraint.
- Should the profile keep a true rank for wallets outside the top 50? Today
  such a profile returns the factor-derived summary with `rank = null`.
- Playwright coverage for `FactorsPage` — deferred until the browser toolchain
  is installed; the new spec belongs beside `frontend/e2e/workspace.spec.ts`.

## Next step

1. Add dormancy / last-fill / CLV-trade-count fields to the monthly row (or a
   separate read projection) and label frozen/partial months in the series.
2. Add a conviction floor or a second board (≥$10k notional, ≥100 fills) and
   show sample size beside `shrunk_roi`.
3. The panel and fit are now on disk and interrogated. Report the negative
   holdout r²/IC honestly; do **not** present the factor score as predictive or
   profitable without a separate out-of-sample test.
4. Keep the three metrics visually separate and badge every result with its
   metric, dormancy state and CLV trade count.
5. Revisit the Playwright spec for `FactorsPage` when the browser toolchain is
   installed.

## Commit ledger

All 41 factor-model commits from `fbd9aec` through `e7a19a4`, oldest first
(`git log --oneline fbd9aec^..e7a19a4`):

```text
fbd9aec docs(plan): add top-trader factor model plan
13e9d47 feat(factors): add top-trader factor model skeleton and version contract
e5af42e chore(trail): record top-trader factor model spine contract
fe31653 feat(factors): implement causal wallet tape extraction and as-of top-trader ranking
aab16c9 feat(factors): implement 18-factor point-in-time computation engine
666e258 feat(factors): implement point-in-time Ridge/ElasticNet factor regression and consensus scoring
332d979 feat(frontend): add top-trader factor model API types, normalisers, and client methods
2d12cce docs(data): register derived trader_factor_panel artifact in data register
d02faaa chore(trail): record Wave 1 factor-model integration learning
68db92c chore(trail): record tape->compute resolved_ts seam defect found in Wave 1 integration
7df7e7c feat(factors): add factor artifact store, builder CLI, and cross-module seam fixes
5935d63 feat(frontend): add Top-Trader Factor Model page and navigation
6299cec chore(trail): record Wave 2 factor-model integration learning
0c70b61 feat(api): add /api/factors endpoints for top traders, profiles, regression model, and consensus
a345f0a fix(factors): compute full-cohort z-scores in trader profile and align max_drawdown unit
d504e10 fix(factors): partition wallet events in O(N), enrich trader profile summary, and check fit version
339d66e docs: add top-trader factor model session master
73c3e28 chore(test): report e2e domain as not configured when no specs exist
9e9cb46 chore(test): treat unset HTF_E2E as an operator skip in the e2e domain
8cbbe5b docs(testing): point the e2e domain at frontend/e2e and document HTF_E2E gating
142d7b4 feat(factors): add cumulative month-end top-50 leaderboards
e2c666d docs(factors): interrogate expanded monthly leaderboards and correct register
61a43c7 feat(factors): freeze v2 notional shrinkage, sharp cohort and band contracts
1a13768 feat(factors): show v2 monthly leaderboard cohorts and timing bands
7f78965 feat(factors): add notional shrunk ROI, sharp cohorts and timing bands to monthly leaderboards
ce6e908 perf(factors): stream wallet event extraction through DuckDB chunks
8a822b9 merge(parallel): F1-E1 DuckDB streaming factor pipeline
0a77119 merge(parallel): F2-E1 v2 monthly leaderboards enrichment
c947b3b merge(parallel): F3-E1 frontend FactorsPage v2 filters and columns
438ba9e feat(api): expose active-only and cohort filters on monthly top traders
1f91f6f merge(parallel): F2-E2 API active_only and cohort query filters
300d0e1 fix(factors): exclude unknown lifecycle from in-play ROI and filter before top_k slice
04cfb60 perf(factors): stream the factor build and vectorise the global passes
c193d21 perf(factors): read monthly leaderboards from the event cache in DuckDB
b140862 docs(factors): record v2 leaderboards, streamed factor build and timing-bucket fix
54defad docs(factors): register the event cache and record the artifact status
fa91216 perf(factors): reduce the build in DuckDB instead of a 15.5M-row frame
7b94b77 perf(factors): build observations and fit the panel column-wise
158eea3 merge(parallel): P1-E1 columnar factor panel build and 1.5M-row fit
629ac17 merge(parallel): P2-E1 monthly leaderboards read the event cache in DuckDB
e7a19a4 docs(trail): record why the factor panel has 1.49M observation rows
```
