---
title: "Copy-trader feasibility handoff: consistency cohort and hindsight top five"
author: Malik10113
date: 2026-12-03
branch: master
cost: { minutes: 20 }
id: l-a6c67bba
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/consistency.py
  - scripts/walkforward_consistency.py
---

Next phase is a copy-trader feasibility test, not live orders. Two cohorts: (A) the Experiment C consistency top-20, point-in-time, membership in var/factors/walkforward_consistency.json under memberships.consistency_primary; (B) the five wallets named by the prior forward-PnL clustering analysis (0xdc876e68..., 0x37e053..., 0x8b3234..., 0x2c3350..., 0x71cd52...), which are a hindsight/survivorship set and must not be presented as a tradeable selector. Freeze before running: signal delay ladder (0s/30s/5min/1h/next bar), next-fill price model, copy size = min(fixed stake, cap_fraction x observed fill notional, position cap), fees from the data or 'not available', the five execution profiles with Book -> Conservative, no naked short (a sell with no held token is a missed close), hold/exit/settlement rule, evaluation months, cost/capacity/drawdown metrics and a pre-declared feasibility gate. Important: var/factors/trader_tape_events.parquet is stale (factor_data_version 88d9... vs current 73c7...), so rebuild the event frame from the current tape and record the data version; the panel itself is current. The handoff is docs/COPY_TRADE_FEASIBILITY_HANDOFF_2026-12-03.md.
