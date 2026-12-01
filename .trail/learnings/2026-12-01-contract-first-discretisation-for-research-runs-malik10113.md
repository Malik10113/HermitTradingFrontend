---
title: "Contract-first discretisation for research runs: freeze accounting claims before code"
author: Malik10113
date: 2026-12-01
branch: master
cost: { minutes: 280 }
id: l-bad9d85e
scope: repo
status: active
src: agent
touches:
  - "backend/data/factors/walkforward.py#forward_returns"
  - "backend/data/factors/targets.py#_with_position_ledger"
  - "backend/data/factors/returns.py#wallet_month_returns"
---

## Decided
- The run's expensive defects were accounting conventions, not code: forward PnL
  `(settlement - exec_price) * signed_tokens` invented profit on sells without inventory,
  in two modules written a wave apart, because each executor encoded its own convention
  and its own tests. Next run: one tests-only wave-0 contract atom per workstream, frozen
  like `scripts/test_domains.sh`, holding a hand-derived golden ledger fixture (naked sell,
  pre-window entry, cross-month resolution, unresolved market, band edges 0.30/0.35/0.65),
  property invariants (never book PnL on tokens never held), cross-module parity
  (walkforward == targets == oracle), and a 200k-row memory contract.
- Order atoms by convention uncertainty, not file: the clamped position ledger is ONE
  shared module merged first. Probe heavy runs on a 60 s sample before the full pass.

## Watch out
- Do not over-discretise: 20 atoms around one undefined convention is 20 places to encode
  the same misunderstanding. Target 3-5 checkable claims per feature. Process note only —
  the /parallel skill was deliberately left unchanged.
