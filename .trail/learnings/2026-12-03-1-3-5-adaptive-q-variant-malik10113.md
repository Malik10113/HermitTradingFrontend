---
title: 1/3/5 adaptive-q variant switches q but stays exploratory
author: Malik10113
date: 2026-12-03
branch: master
id: l-d0e0f04c
scope: repo
status: active
replaces: l-4f47888a
src: agent
touches:
  - scripts/rolling_cohort_adaptive.py
  - backend/data/factors/adaptive.py
---

The exploratory 1/3/5% variant (Q={0.01,0.03,0.05}, warm-up 6, closed-history floor 6) does switch q: 0.01 in 11 of 18 evaluation months, 0.05 in 7, 0.03 never. But 1% cohorts are only 1-24 wallets, the earliest selection history rests on 1-2-wallet cohorts, and the summary (n=12, mean +32.2 pp, t 1.98, power 0.36) is still descriptive, not evidence. Treat this as a design probe; a real test needs 2026-11+ out-of-sample data and a frozen verdict spec.
