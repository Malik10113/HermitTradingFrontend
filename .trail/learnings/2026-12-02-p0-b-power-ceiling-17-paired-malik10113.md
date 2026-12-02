---
title: "P0-b power ceiling: 17 paired months max, rolling quantile rule is the next lever"
author: Malik10113
date: 2026-12-02
branch: master
id: l-9b964737
scope: repo
status: active
src: agent
touches:
  - docs/P0B_V2_HANDOFF.md
  - backend/data/factors/walkforward.py
  - docs/p0b_preregistration.json
---

## Decided
- The fixed A2/A3 monthly-mean test cannot reach 80 % power on this tape at the observed
  effect. Measured from the merged artifact: monthly paired difference d = 0.51 (A2,
  mean 55.26 pp, sd 108.93 pp) and d = 0.62 (A3, 71.99 pp, 116.21 pp). With Holm alpha
  0.05 (first test at 0.025) and Student-t tails, 80 % power needs ~39 paired months for
  A2 and ~27 for A3. The full panel contains at most 17 paired months (2024-10..2026-08,
  after the four summer month-ends and the tail); at 17, power is ~0.36 (A2) / ~0.53
  (A3) and the MDE is ~0.8 sd (~87-93 pp).
- The binding constraint is the estimator, not only the calendar: the monthly mean
  collapses thousands of rows to one number and the A3 cohort has only 1-17 wallets per
  month. The next lever is a rolling top-q% shrunk-ROI cohort (hundreds per month, rule
  re-derived point-in-time, random-top-q control) and/or a wallet-level within-month
  estimator with month fixed effects and wallet-clustered SEs. The rolling procedure is
  genuinely out-of-sample for the rule; a fixed rule evaluated on old months is only a
  temporal replication.

## Watch out
- Gap-aware May -> next trading months: 2025-05 has only 4 A2/A3 wallets (descriptive,
  not in the series); 2026-05 has 26/16 and can enter. 2024 is unavailable: the football
  tape starts 2024-10-08, EPL Polymarket markets start 2024-08, and the other Big-4
  leagues start in 2025.
- The June/July emptiness is the Big-4 off-season (zero matches, zero markets, zero
  fills), not missing data. A 2-month window starting in May looks into that hole.
- Do not lower the 6-month floor or alpha, and do not choose the metric after seeing the
  verdict. The pilot is descriptive; freeze the specification before the verdict run.
