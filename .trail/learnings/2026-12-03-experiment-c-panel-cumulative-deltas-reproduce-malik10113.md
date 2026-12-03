---
title: "Experiment C: panel cumulative deltas reproduce the screen; placebo unit discipline"
author: Malik10113
date: 2026-12-03
branch: master
cost: { minutes: 45 }
id: l-bc5ecc68
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/consistency.py
  - scripts/walkforward_consistency.py
  - "backend/data/factors/returns.py#wallet_month_returns"
---

Experiment C's monthly return can be derived exactly from the cached point-in-time panel: for consecutive observed months, roi(t) = (cum_pnl_usd(t) - cum_pnl_usd(t-1)) / (cum_notional_usd(t) - cum_notional_usd(t-1)), skipping the first observed month, the first month after a gap, and any zero notional delta. This reproduced the handoff's exploratory screen exactly (90 wallets with >=10 active months; the 0x71cd... wallet 15/15 positive, 30.4% median monthly ROI, $41k PnL on $133k notional), so the canonical wallet_month_returns path was not needed. The shared var/factors/trader_tape_events.parquet event cache was stale relative to the tape (factor_data_version mismatch), so reading it would have mixed data versions; the panel was built from the current tape. When adding a matched-random placebo, keep the draw statistic in ROI fractions and divide the observed percentage-point mean by 100 before comparing; reporting the observed aggregate with an extra x100 produced 3067 pp instead of 30.67 pp and shifted the two-sided share. The per-month percentiles were already correct because they converted each draw with x100 before comparing to the pp observed value.
