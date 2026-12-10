---
title: "Settlement gates need exit_ts in every runner's column list"
author: Malik10113
date: 2026-12-10
branch: master
cost: { minutes: 20, tokens: 183944 }
id: l-ba4c01e4
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/entry_filters.py#select_specs"
  - "backend/data/copy_trade/sizing_model.py#monthly_fractions"
  - scripts/copy_trade_entry_filter_grid.py
  - scripts/copy_trade_sizing_model.py
  - backend/data/copy_trade/cohort_windows.py
---

## Decided
- Look-back selection (entry_filters.select_specs, expanding) and the sizing-model fit count a trade only once exit_ts < start of the month being decided. Both refuse rows that lack the exit_ts key (ValueError), because each runner selects a fixed TRADE_COLUMNS tuple: the entry-filter grid runner's list omitted exit_ts, so after the gate landed its expanding selection would silently have selected nothing. Any new runner feeding these functions must add exit_ts to its column list.
- Cohort A is tagged only via backend/data/copy_trade/cohort_windows.py (consistency_primary, model.decision_windows). Wallet skill scores trailing history on every fill of the candidate wallets and windows only the evaluated fills; windowing before scoring truncates causal history.
- sizing_model oos_r2 baseline is the training-target mean (user decision), not the test month's own mean.

## Tried and ruled out
- A13 (delay-0 capture walk includes same-second prints) is not a defect: the capture pre-registration line 56 defines d = 0 that way and tests pin it.
- A24 (missing league under historical fees) follows the fee pre-registration §4 all-sports column.
