---
title: "Monthly cumulative leaderboards need one-pass aggregates, not repeated as-of ranking"
author: Malik10113
date: 2026-11-30
branch: master
id: l-2f9f6a90
scope: repo
status: active
src: agent
---

Re-running rank_top_traders_as_of for each month end is O(months × 15.5M wallet events): the real 7.76M-fill tape OOMed on the third call and would take tens of minutes for 25 months. Build the cumulative series in one pass instead: explode maker/taker events once, clamp each (wallet, condition, token) with a running-min barrier, aggregate PnL per (wallet, condition) and counts/CLV per (wallet, month), then cumulative-sum over a wallet × month grid and rank each month.

Two traps in the SQL clamp: the barrier is the running `min(cum)` up to the current row, not the partition minimum; and `_token_pnl_usd` uses signed `delta` for effective tokens, while `-delta` is only the sold quantity used to prorate cost. Using `-delta` for the PnL leg overstates sells and breaks parity with `_clamped_token_flows`.

DuckDB with `memory_limit=4GB`, a `var/cache` temp directory and `threads=1` keeps the real build deterministic at ~3m35s / 8.4 GiB peak; Polars alone peaked above the 11 GiB box. Compact numeric events (categorical ids, bool token/role, hashed tx) cut the intermediate parquet from 744 MB to 379 MB.
