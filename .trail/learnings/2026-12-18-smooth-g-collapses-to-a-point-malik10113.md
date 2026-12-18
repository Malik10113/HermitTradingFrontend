---
title: smooth g collapses to a point in 2026 months; check before trusting
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 5, tokens: 323022 }
id: l-31cd3337
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/skill_gmodel.py#fit_gmodel_exact"
  - backend/data/copy_trade/edge/run_r4.py
---

R4 r4_skill_v4_gmodel (var/edge/r4/3edaf8ec416e1f7c) fits g as essentially one grid point at about -0.0013 to -0.0017/share in every 2026 month. Every wallet, including 300-1,900-lot wallets with +0.15 to +0.37 raw edge, gets P(delta > 0.01) of 1e-36 to 1e-10, so the Bayes-FDR skilled set is empty. A one-hot softmax g is a trivial stationary point: every posterior equals g, so the gradient is exactly 0 and converged=True says nothing about optimality there. Before reading this as 'no skill dispersion', compare the spike's marginal log-likelihood with spread-out alpha starts and with the v3 two-group optimum on the same cells. R5/R6 v4 variants were deliberately not run, so they have no reveals.
