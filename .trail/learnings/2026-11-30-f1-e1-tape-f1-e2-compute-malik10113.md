---
title: "F1-E1 tape -> F1-E2 compute seam silently drops settlement"
author: Malik10113
date: 2026-11-30
branch: master
id: l-ad1ebfea
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/compute.py
  - backend/data/factors/tape.py
---

Wave 1 integration probe found that `backend/data/factors/tape.py:712` names the settlement timestamp `resolved_ts_utc` (a UTC Datetime), while `backend/data/factors/compute.py:476` only derives its `resolved_ts` (epoch int) from `settled_ts_utc` and otherwise leaves it null. Fed `extract_wallet_events()` output - which is exactly what `compute._resolve_events` does when `events=None`, so the production path too - `compute_trader_factors_as_of` reports `resolved_markets_count = 0`, every settlement-dependent factor (`net_pnl_usd`, `net_roi`, `calibration_brier_skill`, `max_drawdown`, `liquidity_adjusted_return`) as null, and `factor_completeness` at 0.28-0.44 instead of 0.94-1.0. Nothing raises: the nulls look like a legitimate thin sample. Aliasing `pl.col("resolved_ts_utc").alias("resolved_ts")` on the tape output restores 5 resolved markets per wallet and makes the factors populate, which isolates the cause to the column name. Each atom test passes because compute's own tests build an event table in compute's documented shape, so no test crosses the seam. Fix belongs in compute's `_normalise_events`: also accept `resolved_ts_utc` (compute.py:476), plus a `tape` -> `compute` test on the shared `wallet_factor_fixture`.
