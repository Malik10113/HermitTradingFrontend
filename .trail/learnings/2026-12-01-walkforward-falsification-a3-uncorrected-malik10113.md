---
title: "walk-forward falsification: A3 survives only uncorrected, roi_only matches, 0.35 band cut is destructive"
author: Malik10113
date: 2026-12-01
branch: master
id: l-4c1f8a02
scope: repo
status: active
src: agent
touches:
  - docs/RESEARCH_WS1_STATISTICAL_VALIDATION.md
  - docs/RESEARCH_WS2_MICROSTRUCTURE_EXECUTION.md
  - docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md
  - docs/RESEARCH_IMPLEMENTATION_PLAN.md
---

## Decided
- After clamped accounting, the A2 "dual-skill" cohort does NOT survive a two-sided 5 %
  test (paired t = 1.71, 17 months, bootstrap CI spans zero). A3 (whale-sharp) survives
  uncorrected (t = 2.43, p = 0.0151) but fails any multiple-testing correction, rests on
  76 wallets / 51 clusters with 5 wallets holding 86 % of forward PnL, and `roi_only`
  (ROI threshold without the CLV condition) matches the dual-skill pooled ROI (10.77 % vs
  9.6–9.9 %). CLV adds nothing; every cohort's forward CLV is indistinguishable from zero.
- The 0.35–0.65 narrowing of the mid band is destructive, not conservative: on the
  exec_price key it keeps 89.3 % of notional but gives up 45.3 % of maker PnL — the cut
  [0.30,0.35] strip is the most profitable slice (+13.95 % maker ROI). Use 0.30–0.65.
- The maker-NO edge is flow-conditional: it dies (−0.01 pp) when the previous hour's flow
  is YES-heavy and peaks at mid flow (+1.77 pp); a static "NO wins more" strategy is
  falsified. In-play makers' first print is adverse (−0.20 pp), so "fill ≈ next print"
  overstates in-play maker returns.
- Full evidence + kill criteria: docs/RESEARCH_WS1..3 and the consolidated plan
  (docs/RESEARCH_IMPLEMENTATION_PLAN.md). The 18-factor regression (holdout R² −0.0626)
  and the new 400-row snapshot panel both cannot drive selection; P3 must use pooled /
  two-stage estimation.

## Watch out
- Do not re-quote the spec's original headline numbers (+8.77 % pooled, +1.08pp uplift,
  t=0.46) as current: they predate the clamped ledger and the full-eligible panel.
- Multiple testing was not pre-registered; the next walk-forward cycle must fix cohorts,
  thresholds and horizon in writing BEFORE looking at held-out months.
