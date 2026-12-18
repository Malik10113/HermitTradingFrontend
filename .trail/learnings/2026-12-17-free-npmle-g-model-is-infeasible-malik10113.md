---
title: "free NPMLE g-model is infeasible at wallet scale; smooth g needs C0=0 and df>=8"
author: Malik10113
date: 2026-12-17
branch: master
cost: { minutes: 1, tokens: 1517 }
id: l-5818dbc8
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/skill_gmodel.py#fit_gmodel_exact"
  - backend/data/copy_trade/edge/contracts.py
---

Free 201-point NPMLE of the wallet-shift prior by EM or SQUAREM does not converge on 120k wallets with median 2 cells: the KKT gap stalls near 2.5e-4 while share_above drifts from 0.147 to 0.095 between cycles 200 and 700, at about 0.5 s per cycle. Exact row dedupe gives 1.0x because p_eff is continuous. A per-cycle log-likelihood-gain stop ends early on flat likelihoods (share 0.503 vs 0.475 from 50k plain-EM steps). The owner chose Efron's smooth log-spline g instead (skill_gmodel.fit_gmodel_exact). Any penalty C0 > 0 on ||alpha|| pulls g toward uniform and leaks a 0.26-0.38 share above 0.01 on pure-null data, because sparse wallets barely reward a peak at 0. df = 5 cannot form that peak either. C0 = 0 with df = 8 passes dense and sparse null, sparse planted and powered fixtures. df 12 and 20 leak 0.06-0.08 on the sparse null, which suggests knot placement relative to 0. The smooth g does not detect a 3% planted delta = 0.05 when wallets have about 2 cells (share about 0). The pre-declared F1-F5 rule failed first. F1 was then amended (null sd 0.02 to 0.003), which is an orchestrator call, not the owner's.
