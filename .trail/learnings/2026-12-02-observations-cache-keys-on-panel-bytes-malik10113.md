---
title: "Observations cache keys on panel bytes, so panel construction must be order-stable"
author: Malik10113
date: 2026-12-02
branch: master
id: l-06422ba6
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/store.py
---

The D5 observations cache is keyed by sha256 of the panel parquet file. DuckDB group order made the float sums differ in the last bits between two builds of the same input, so the panel hash was unstable and roughly one in three fits missed the cache. The fix was canonical sorts on the summary frames in _point_in_time_stats before any float-mean consumer; values are unchanged but the file bytes, and therefore the cache key, are now deterministic. Any new panel-level aggregation must sort before summing floats or it will silently defeat the cache.
