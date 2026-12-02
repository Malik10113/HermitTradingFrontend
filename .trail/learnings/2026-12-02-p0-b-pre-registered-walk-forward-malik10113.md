---
title: "P0-b pre-registered walk-forward: five paired months is below the six-month floor"
author: Malik10113
date: 2026-12-02
branch: master
id: l-1831b60e
scope: repo
status: active
src: agent
touches:
  - scripts/build_trader_walkforward.py
  - backend/data/factors/walkforward.py
  - docs/p0b_preregistration.json
---

## Decided
- The P0-b pre-registered test (A2 and A3 vs `active_10k`, 2-month horizon, 7-day
  decision delay, holdout 2026-01..2026-10, Holm alpha 0.05, Student-t df=n-1,
  Newey-West lag 1) is `not_evaluable`: both hypotheses have only 5 shared
  holdout months, below the 6-month floor. No p-value was computed and no edge
  is claimed. The artifact is `var/factors/trader_walkforward.json`
  (data_version `sha256:69ddb216…`, code `02554d5`).

## Why
- The four summer month-ends (2025-06/07, 2026-06/07) have no eligible member
  for any cohort, so they are absent from the forward frame (reported as
  `verdict.missing_forward_month_ends`, never imputed).
- A 2-month forward window also makes the last month-ends unresolvable inside
  the data, so the paired sample is 2026-01..05 and 2026-08 only.
- A registration must be checked against the *paired* sample it implies before
  it is frozen, not against the nominal holdout length. Ten holdout months with
  a 2-month horizon and four empty summer ends is five paired months.

## Watch out
- The full-panel descriptive numbers moved with the rung-3 cache rebuild
  (`sha256:69ddb216…`): A2 pooled 6.88 %, A3 7.33 %, `active_10k` 3.26 %,
  `roi_only` 10.53 %. Do not quote the pre-rung-3 figures (9.62/9.91/10.77).
- The top-10 whale ablation now leaves A2 at −0.62 % and A3 at −0.41 % pooled;
  the dollar edge is not robust to that ablation in this sample.
- A 2-month run peaks at 6,388 MiB, above the old 6,144 MiB budget; budget
  ~6.5 GiB for a repeat.
