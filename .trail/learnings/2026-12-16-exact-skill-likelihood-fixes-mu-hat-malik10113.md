---
title: exact skill likelihood fixes mu-hat but shrinks the skilled set
author: Malik10113
date: 2026-12-16
branch: master
cost: { minutes: 1, tokens: 2560 }
id: l-c62dd7b0
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/skill_bayes.py#fit_two_group_exact"
  - backend/data/copy_trade/edge/run_r4.py
---

The exact per-cell Bernoulli likelihood (wallet x match x token, y ~ Bern(p_eff+delta)) brings 2026 mu-hat from 0.19-0.59 (v2 Gaussian approximation) to 0.04/share and lifts known-answer coverage to 19/20, 17/20, 19/20 (pi = 0, 0.1, 0.3); acceptance >= 18/20 still fails at 0.1 by one seed (xfail strict records it). Consequence: only 4-6 wallets/month reach p_skilled >= 0.5 (hundreds in v2), so downstream skilled-event sets are tiny and the R5 placebo realised gap equals the skilled one. Cells must have one y: lots in a wallet x match x token share the token's settlement; per-lot-y synthetic fixtures (F.synthetic_lots) are rejected by lot_cells. The floor variant (>= 20 lots, >= 3 matches) drops ~93% of wallets; its pi is a different population and is not comparable.
