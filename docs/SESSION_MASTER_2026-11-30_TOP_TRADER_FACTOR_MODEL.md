# Session master — 2026-11-30 (top-trader factor model)

> Supersedes the session scratch notes from the parallel factor-model run.
> `docs/BRIEF.md` and `AGENTS.md` remain authoritative; this file records what
> shipped, how it was gated, what the interrogation found, and what remains
> open. Mainline is `master` at **`142d7b4`** (plus this session's doc/trail
> change), pushed to `origin`.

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
  trader scores and non-negative consensus weights.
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
  panel and model fit. **Not yet successful on the real tape** (see below).
- `backend/api` — `/api/factors/top-traders`, `/top-traders/monthly`,
  `/traders/{wallet}`, `/model`, `/consensus`, with typed 422/404 errors.
- `frontend` — `FactorsPage` plus API types, normalisers and client methods;
  leaderboard, monthly cumulative series, factor decomposition, regression
  summary and consensus.
- `docs/DATA_REGISTER.md` / `docs/data_register.json` — both derived factor
  artifacts registered; the monthly artifact size is now recorded as
  3,544,189 bytes and the panel entry says it is absent because the builder
  OOMs. `scripts/data_register.py render` regenerates the markdown.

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
| artifact | `var/factors/trader_monthly_leaderboards.json`, 3,544,189 bytes |
| schema / builder | 1 / `trader_monthly_leaderboards_v1` |
| months | 25 (`2024-10..2026-10`) |
| rows | 1,227 per metric, 3,681 total |
| distinct wallets | 491 (ROI 293, PnL 212, CLV 197) |
| top-k / λ / floors | 50 / 30 / 20 resolved markets, $1,000 |
| window | 2024-10-08T15:52:23Z .. 2026-10-04T23:59:28Z |
| build | 3m35s, 8.4 GiB peak (CHANGELOG) |

2024-10 is a partial month with 27 eligible rows; all later months are 50.
2025-06/07 and 2026-06/07 are byte-identical frozen boards (no fills, no
resolutions).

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
6. **The 18-factor build is blocked by an eager-Polars OOM, not a DuckDB
   limit.** `tape.py::_as_frame` reads all 17 columns eagerly (measured 2.09 GB
   RSS, 2.39 GB estimated). The maker/taker explosion is 15.5M rows × 33
   columns (~9.3 GB by scaling), and the builder is SIGKILLed at ~9.19 GB on
   the 11 GB / 0-swap box before writing any artifact. The monthly path
   succeeds because it selects a 14-column compact frame and lets DuckDB spill
   (8.4 GiB peak). The panel itself would be small (~26 snapshots × eligible
   wallets × ~40 columns); the cost is the repeated full-tape factor pass.
   No `trader_tape_events.parquet`, `trader_factor_panel.parquet` or
   `trader_model_fit.json` exists, so there are no real factor coefficients,
   R², alpha or consensus weights to interrogate.

## What was measured this session

- `scripts/build_trader_leaderboards.py` output interrogated read-only:
  3,544,189 bytes, 25 months, 3,681 rows, 491 wallets.
- Polars eager read of the tape: 2.09 GB peak RSS, 2.39 GB estimated, 2.6 s.
- DuckDB read-only probes: count/distinct 145–184 MB / 3–4 s; kickoff split
  208 MB / 1.2 s; 1h–6h lead window 976 MB / 2.2 s.
- `scripts/test_domains.sh --domain data --fast` and
  `--domain tooling --fast` run before the push.
- `trail check` before the commit; a durable learning saved with `trail note`.

## Open questions

- **Can the 18-factor build be made to fit?** It needs streaming/chunked event
  extraction (DuckDB `scan_parquet` → partitioned event Parquet) or a larger
  box with swap. Raising RAM alone moves the 9.3 GB threshold without fixing
  the 26-snapshot pass.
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
3. Fix the factor build with streaming event extraction; do **not** claim
   factor/regression results until `trader_factor_panel.parquet` and
   `trader_model_fit.json` exist.
4. Keep the three metrics visually separate and badge every result with its
   metric, dormancy state and CLV trade count.
