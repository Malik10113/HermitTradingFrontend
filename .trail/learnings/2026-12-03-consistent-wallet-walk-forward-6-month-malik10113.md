---
title: "Consistent-wallet walk-forward: 6-month startup, expanding window accepted"
author: Malik10113
date: 2026-12-03
branch: master
cost: { minutes: 30 }
id: l-dbb79941
scope: repo
status: active
src: agent
touches:
  - "backend/data/factors/returns.py#wallet_month_returns"
---

Decided for the next experiment: use a consistency-first wallet selector, not the A2/A3 whale tail. The user accepted a six-month startup (2024-10..2025-03) followed by an expanding-window walk-forward from 2025-04 through 2026-08; 2026 is accepted as a quasi-out-of-sample evaluation region even though it has already been seen, and the phase does not gate on 2026-11+ data. Live testing is deferred until a functioning strategy exists. Freeze one primary variant (median monthly ROI / downside deviation, top 20, positive-month share >= 0.60, minimum 4 active months), report the other scores and K=10/50 descriptively, and do not pick the best variant after the run. Watch out: the exploratory 90-wallet screen and the +28 pp top-20 result were in-sample and already seen; January 2026 still dominates, so the walk-forward must report the monthly path, drop-largest, and matched random control rather than a headline mean. The handoff is docs/EXPERIMENT_C_CONSISTENT_WALLET_HANDOFF_2026-12-03.md; implement it in scripts/walkforward_consistency.py#walk_forward_consistency later.
