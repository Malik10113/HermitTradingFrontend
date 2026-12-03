---
title: "Adaptive-q test: choose q only from closed forward windows, never from the pilot"
author: Malik10113
date: 2026-12-03
branch: master
id: l-6192462f
scope: repo
status: active
src: agent
touches:
  - docs/EXPERIMENT_B_ADAPTIVE_Q_HANDOFF_2026-12-03.md
  - backend/data/factors/rolling.py
---

## Decided
- The next experiment selects the quantile per decision month: `q_t = argmax over {0.05,0.10,0.20}`
  of the mean past paired difference (rolling top-q minus `active_10k`) over months whose 2-trading-
  month forward window had fully closed before `t` (`window_end(m) < month_end(t)`, roughly
  `m <= t-3`; a gap-aware May month enters only after its Aug+Sep window closes). Warm-up is 12
  panel month-ends, with at least 6 closed months before the first selection; ties go to the
  smallest q. The experiment B pilot is a comparator only, never an input to the design.
- The runner needs fixed-q forward frames for the whole panel first (to build each month's
  history), then one adaptive-cohort forward pass. Artifact `rolling_cohort_adaptive_q_v1`
  records the `q_t` path and the history used per month.

## Watch out
- No-lookahead proof: perturbing any outcome dated after `t` must leave `q_t` unchanged; a
  month's own outcome must never enter its selection. Null months are skipped, never zero-filled;
  2026-06/07 have a zero eligible pool and stay null.
- Do not tune Q, warm-up, criterion or window after seeing the run; freeze them in a
  pre-registration first.
- Full spec and suggested atoms: `docs/EXPERIMENT_B_ADAPTIVE_Q_HANDOFF_2026-12-03.md`.
