---
title: "Experiment B pilot: rolling top-q beats its random control descriptively; 11 paired months cap power"
author: Malik10113
date: 2026-12-03
branch: master
id: l-183595f5
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/rolling.py
  - scripts/rolling_cohort_pilot.py
  - docs/EXPERIMENT_B_PILOT_2026-12-03.md
  - docs/EXPERIMENT_B_PILOT_RESULTS_2026-12-03.md
---

## Decided
- Experiment B ranks the point-in-time walk-forward panel by `shrunk_roi` only (ROI-only frozen
  before any result), eligibility = active within 31 days, >= 20 resolved markets, >= $10k
  cumulative notional. Cohort size per month is `max(1, int(round(q*n)))`; the diagnostic grid is
  q in {0.05, 0.10, 0.20}; baseline is `active_10k` at the same decision month; control is a
  size-matched blake2b random sample of the same pool (seed 20261201). Window = next 2 trading
  months after a 7-day delay, gap-aware (May -> Aug+Sep); the first 12 panel month-ends are
  burn-in and excluded. Stop at the pilot: no verdict, no quoted p-value.

## Found
- On the current tape (data version sha256:044734f0...808c5a, panel 27 months 2024-08..2026-10),
  the pilot has only 11 paired evaluation months, so power is 0.20-0.25 at the observed spread.
  Rolling beat its random control at every q on the mean monthly difference vs `active_10k`:
  q5 +26.30 vs +11.98 pp, q10 +22.93 vs +13.74 pp, q20 +22.24 vs +16.46 pp; sd ~53-57 pp.
  Rolling turnover is ~0.5/month, the random control ~0.9.
- 2026-06 and 2026-07 have a zero eligible pool (off-season inactivity), so their monthly diff is
  null, not zero; 2026-09/10 have no realised window. 2024-05 has no Big-4 market pair and the
  panel starts 2024-08, not 2024-10.

## Watch out
- Do not promote any pilot q to a verdict or quote its power as a test result; the freeze must be
  a new pre-registered document on a future-month (2026-11+) window and pass its own power check.
- The pilot run peaks at ~8.1 GiB RSS cold (panel build) and ~7.1 GiB warm (forward aggregation);
  budget the machine accordingly and keep the panel cache under `var/factors/`.
- The artifact `sources` block needs `markets` (sii/markets.parquet, the resolved_ts basis) and
  `results` (results/polymarket_markets.parquet) separately; conflating them is a provenance bug.
