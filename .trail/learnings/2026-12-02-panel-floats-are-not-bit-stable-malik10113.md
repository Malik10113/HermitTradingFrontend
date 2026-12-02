---
title: "Panel floats are not bit-stable, so panel_hash moves run to run"
author: Malik10113
date: 2026-12-02
branch: master
id: l-ce3ac0e8
scope: repo
status: active
src: agent
touches:
  - "backend/data/factors/store.py#_panel_hash"
---

Rebuilding the factor panel twice from identical inputs changes float values by ~7e-10 (net_pnl over 717 rows), fit coefficients by ~8e-13 and holdout IC by ~3.5e-9; the events cache stays byte-identical. `_panel_hash` is SHA-256 over the panel Parquet bytes, so this drift also moves the observations cache key (measured 48fe1a19 -> 3fe933dc) even though nothing changed semantically.

So: judge storage/representation work by frame equality with a tolerance, not by an identical panel_hash, and do not read a new observations key as a regression. The cause (DuckDB/Polars reduction order) was not investigated; it predates the S2 cache prune.
