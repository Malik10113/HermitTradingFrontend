# C3 v2 edge-power study — pre-registration PROPOSAL (2026-12-19)

> **PROPOSED — NOT REGISTERED. No reveal has been spent.** This is the "edge2" (C3 v2) design. It is separate from
> the v1 proposal `docs/CHALLENGE_EDGE_MAP_PREREGISTRATION_PROPOSAL_2026-12-19.md`, which is unchanged.
>
> **Machine-readable source of truth:** `docs/challenge/edge_map_v2_registration.json`. Its `status` is `proposed`.
> The owner registers it by changing `status` to `registered` and adding a date. After that, any change needs a new
> dated version of this document.
>
> Nothing here is a result. Every figure in "Why" is an exploratory, in-sample 2025 check. Nothing here says a bucket,
> method or policy is or will be profitable, tradeable, or allowed by any firm. No 2026 month is loaded.

## Why

C3 v1 (`docs/CHALLENGE_EDGE_MAP_PREREGISTRATION_PROPOSAL_2026-12-19.md`) cannot resolve the edges C4 needs. Its
price × timing cell intervals are about ±5–20¢ (session master 2026-12-19, §5, `var/challenge/edge_map/estimate_c6999289405d_*`).
C4 needs about 1¢ to move P(pass) by 2–4 points (`docs/SESSION_MASTER_2026-12-19_C3_EDGE_MAP_AND_C4_SENSITIVITY.md`, §3–5).

The v2 design tries four things v1 did not: match weighting, closing-line value (CLV) with pooled calibration, an
outside sharp reference, and in-play short-horizon measures. The exploratory checks below motivate them. They were run
read-only on 2025 data from scratch scripts, which are not committed. They are descriptive, not findings, and the
figures are reproduced here as the owner supplied them (not re-run for this document).

| Check (2025, in-sample) | Result as supplied | Motivates |
|---|---|---|
| Concentration of pre-match fills | Top 10% of matches hold 47–89% of pre-match fills per price band | P1 |
| Match weighting | Narrows the 25–35¢ settlement CI from ±11.6¢ to ±2.9¢ | P1 |
| Kickoff-price calibration at 30¢ | Bias −0.9¢ ±2.2¢ (3,108 tokens, 631 matches), slope 1.04 ±0.12 | P2 |
| Calibrator comparison, 5-fold match-grouped CV log loss (n = 1,880 YES kickoff prices) | identity 1051.9, logistic 1052.7, beta 1053.8 (identity best) | P4 |
| 1X2 kickoff YES sum | median 1.01 (p10 0.99, p90 1.03) | P3 (overround) |
| In-play CLV variance reduction | 37–46× at h = 2 min; 11–17× at h = 5; 7× at h = 15 | I1 |
| In-play calibration at 30¢, by minute bucket | −0.9 to −1.1¢, each ±1.0–1.1¢ | I1 |

## Scope and status

- **Months loaded:** kickoff months 2024-10 to 2025-12 (15 months, listed in the JSON). Training may start in 2024-10.
- **Months scored:** 2025-01 to 2025-12. Each is fitted only on months before it.
- **No 2026 month is loaded.** `common.check_months` enforces this. No holdout reveal is spent. The 2026 check months
  of v1 are not used here.
- **Outputs** go under `var/challenge/edge2/` and are not committed.
- **Fresh-Pinnacle leg: skipped.** A search for a free, fresh Pinnacle close for August to December 2025 found none.
  football-data.co.uk has 2025/26 Pinnacle closes for 635 matches, but the publisher flags them stale. A Zenodo CC-BY
  copy is identical to football-data. **After 2025-07-22, Betfair Exchange is the only outside reference.**

## Question

Across football moneyline markets on Polymarket, does any bucket of taker BUY fills show a realised outcome above the
fill price, after the 1× taker fee? If so, does it hold on the later scored months, and how stable is it month to
month? The study uses the price band × timing grid of v1 and adds the methods below.

## Data

| Use | Source | Terms and coverage |
|---|---|---|
| Entry fills and token prices | Polymarket football tape, as used by v1 (`polymarket_football_tape`, DATA_REGISTER) | The tape has **no rows for 2025-06 or 2025-07** (DATA_REGISTER `edge_layers` note). Those months are loaded but carry no entries. Nothing is interpolated or borrowed from neighbours. |
| Outcome and settlement | `polymarket_results_markets`, `polymarket_events` | `polymarket_events` has no recorded upstream source; owner to confirm (v1 Data). |
| Goal events for in-play methods (I2–I4) | ESPN 2025 summaries in the cached lifecycle backfill, `var/raw/espn/summary` (927 files on disk; the brief's count of 809 for 2025 was not re-counted for this document) | ESPN terms: **personal research use only**; outputs stay internal. |
| Outside sharp closes (P3) | football-data.co.uk CSVs | Owner accepted private-use terms for a one-off download. Pinnacle is fresh to 2025-07-22. Rows dated 2025-07-23 or later are stale (`contracts.py` comment, `OUTSIDE` schema) and are **flagged and excluded**. Betfair Exchange closes are the outside reference after that date. |
| Market reaction lag (I2–I4 timing) | `docs/EVENT_SOURCE_LATENCY.md` §4 (season 2026) | All leagues: median −1.0 s, p90 5.0 s, p95 12.0 s. This is market reaction relative to the ESPN wallclock. **It is not ESPN's publication delay**, which is unmeasured for 2025 (same document, line 63). |

## Methods

Each method is a `MethodSpec` in `backend/data/challenge/edge2/`. Method names match `MethodSpec.name` in the
frozen contracts.

| ID | Method (name) | What it estimates | Basis (as supplied by owner) |
|---|---|---|---|
| P1 | `settle_match`, `settle_fill` | Edge with each match weighted equally (`settle_match`), or each fill weighted equally (`settle_fill`). | Owner decision; a match is the unit of resampling. |
| P2 | `clv_pooled` | Edge split into a CLV part and a calibration part, with calibration pooled across buckets. | Koning & Zijm 2022, *Ann. Oper. Res.* 325:135–148. CLV evidence: Open Family Office 2026, 98,493 matches, profit 240–320× noisier than CLV. |
| P3 | `outside_close` | Edge against a sharp outside close (fresh Pinnacle is skipped; Betfair Exchange after 2025-07-22). | Kaunitz, Zhong & Kreiner 2017, arXiv:1710.02824; Shin 1993; Štrumbelj 2014, *IJF* 30:934–943. |
| P4 | calibrators `identity`, `logistic`, `beta`, `spline` | Calibrator choice, with a Koning–Zijm Wald test and grouped CV log loss. | Kull et al. 2017, AISTATS (beta calibration); Koning & Zijm 2022. |
| I1 | `inplay_markout` | Short-horizon markout CLV at h = 2, 5 and 10 minutes, with minute-bucketed calibration. | Choi & Hui 2014, *JEBO* 107:614–629 (bias decays about 40% per minute); Croxson & Reade 2014, *EJ* 124:62–91. |
| I2 | `goal_surprise` | Calibration of the price move after an ESPN goal event against the goal's surprise. | Choi & Hui 2014; Angelini, De Angelis & Singleton 2022, *IJF* 38:282–299. |
| I3 | `poisson_cv` | Poisson fair price for in-play outcomes, combined with the market through a PPI++-style power-tuned rule. | Dixon & Robinson 1998, *JRSS D* 47:523–538; Angelopoulos, Duchi & Zrnic 2023, arXiv:2311.01453. |
| I4 | `halftime_drift` | Drift in the price across half-time, tested against zero. | Croxson & Reade 2014. |

The citations are as the owner supplied them in the brief. They were not re-checked against the sources for this
document. The method details, the calibrator grid and the CV folds are fixed in code before any run; this document
does not add new parameters.

## Design

- **Splits:** expanding window, monthly step, at least 3 training months (`MIN_TRAIN_MONTHS`). The first scored month
  is 2025-01, which has the three training months 2024-10 to 2024-12.
- **Fee:** 1× only, `0.05 × p × (1 − p)` per share (`FEE_RATE`, `fee.multiplier = 1`). No 2× sensitivity.
- **Sign:** every edge is per share, from the buyer's side: `outcome − price − fee`.
- **Cells:** price band × timing, using the edges in `contracts.py` (`PRICE_EDGES`, `PRE_MINUTES_EDGES`,
  `INPLAY_MINUTES_EDGES`). Horizons for I1 are `HORIZONS_MIN` = 2, 5 and 10 minutes.
- **Multiple comparisons:** BH at q = 0.10, applied per method variant (`FDR_Q`).
- **Minimum size:** at least 10 matches per cell (`MIN_MATCHES`, owner lowered from 30 in v1).
- **Stability:** a cell is stable when at least 3 qualifying months (`STABLE_MIN_MONTHS`) have the same sign as the
  pooled edge, and that is at least 2/3 of them (`STABLE_SHARE`). A qualifying month is a month in which the cell has at
  least `MIN_MATCHES` (10) matches, as implemented in `expanding._pool_group`. Only outcome-based estimands are flagged:
  `*_predicted` rows and the half-time drift test are reported but never enter BH or stability (`expanding.flaggable`).
- **Seed:** 20261219 (`SEED`), for any resampling.

## Outputs

- A table per method, cell and month: `n_entries`, `n_matches`, `edge`, the unadjusted 95% match-cluster interval, and
  the one-sided p-value for H0: edge ≤ 0 (the `ESTIMATE_SCHEMA` columns).
- A stability table, one row per cell, showing every scored month, not only the mean.
- A manifest with the data versions, months, fee convention, seed and excluded-row counts.
- Any 2025 month with no entries (2025-06 and 2025-07) is reported as "not available", never as 0.

## Decision rules

- **Candidate:** BH-rejected at q = 0.10 within its method variant, with at least 10 matches, and stable as defined
  above. A candidate is not a finding. It goes to the owner for review.
- **No candidate** is a valid result, and the output says so.
- This document does not register anything. The owner decides whether to register it.

## Limits

- **Precision.** Our own data is expected to give about ±2.5–3¢ per band (brief). A ±1¢ resolution needs P3. P3 covers
  pre-match only, and for August to December 2025 it has only Betfair Exchange, which may not reach 1¢. The target is
  not guaranteed.
- **In-play timing.** I2–I4 depend on ESPN event timing. The 2025 publication latency is unmeasured. The 2026 market
  reaction lag above is a proxy, not a measured delay.
- **Observed, not scheduled, kickoff.** Buckets use the observed kickoff, which is known only after the match. Any
  policy built on these buckets must use a scheduled kickoff available at decision time. This document registers none.
- **Lifecycle source.** The 2025 lifecycle rows read `source = espn_keyevents`, while DATA_REGISTER describes pre-2026
  rows as a scoreboard backfill (the same discrepancy as v1 Amendment 5). It is unresolved and must be reconciled before
  registration.
- **No delay model.** Estimates are an upper bound for a late entrant.
- **No firm rule.** This study measures market data only. It does not test whether a firm allows the trade.
- **Historical simulation only.** Not a strategy backtest and not an entry rule.
- **Licences.** ESPN-derived fields are personal research use only and are not redistributed. football-data.co.uk
  data is used under the owner's accepted private-use terms.

## Facts recorded from recon

1. **Loader bound.** `backend/data/challenge/edge2/contracts.py` sets `MIN_MONTH = "2024-08"`. The registered load is
   2024-10 to 2025-12, as the owner decided. `MIN_MONTH` is a loader bound, not the loaded set.
2. **Stability share.** `STABLE_SHARE` is 2/3. The JSON stores `0.6666666666666666`, the exact value, not the rounded
   `0.6667` in the brief.
3. **Fresh-Pinnacle search.** Concluded with no free, fresh Pinnacle close for 2025-08 to 2025-12. See Scope.

## Open items for the owner

1. **Qualifying month.** Resolved: ≥ `MIN_MATCHES` (10) matches in the cell that month (see Flags).
2. **Lifecycle source.** Partly resolved: 177 of 874 pre-2026 lifecycle rows have implausible durations and 8 a kickoff
   date mismatch; edge2 excludes them (`inputs.lifecycle_plausibility`). The cause is not diagnosed.
3. **Betfair Exchange coverage.** Measured 2026-12-19: Betfair Exchange closes exist for 103–145 mapped matches per month
   in 2025-08..2025-12 (before the lifecycle gate).
6. **Decided-at-kickoff markets.** 73 of 694 gated 2025 matches have a kickoff YES price ≥ 0.97 on the eventual winner
   (post-result trades labelled pre-match); edge2 excludes them (`inputs.market_decided_keys`). Owner to confirm the gate.
4. **Empty months.** 2025-06 and 2025-07 are scored months with no tape entries. Confirm they should be reported as
   "not available" and left out of the stability count.
5. **Registration.** The owner changes `status` to `registered` and adds a date. Any later check reveal needs a
   separate ledger universe, chosen by the owner.

## Changes to this document

Any change after the owner registers the JSON needs a new dated version, not an edit.
