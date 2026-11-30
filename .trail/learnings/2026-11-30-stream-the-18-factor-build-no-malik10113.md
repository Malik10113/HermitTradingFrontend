---
title: "Stream the 18-factor build: no full event table, no Polars window over()"
author: Malik10113
date: 2026-11-30
branch: master
id: l-111b802e
scope: repo
status: active
src: agent
touches:
  - docs/CHANGELOG.md
  - docs/SESSION_MASTER_2026-11-30_TOP_TRADER_FACTOR_MODEL.md
  - docs/data_register.json
---

The 18-factor build (build_factor_artifacts) must never materialise the 15.5M-row event table.
Three separate copies caused the 9.2 GB OOM: (1) Polars `cast` of an already-`Utf8`/`Float64`
column copies the whole column, so `_normalise_events` added ~4 GB; (2) `partition_by` over ~2M
(condition, token) groups builds millions of Python frames (497 s, +3 GB); (3) Polars `over()`
with string group keys re-sorts the frame for every window expression (53 s per 1/8 of the table,
and it OOMs when the group columns are not contiguous).

What works: only cast when `df.schema[col] != target`; read one projected, `timestamp <= cutoff`
slice per checkpoint with `pl.scan_parquet`; compute the flow context as vectorised numpy segments
keyed by `segment*2**32 + timestamp`; compute the position clamp as one DuckDB ordered window
query per condition-hash chunk and join the per-row result back; write the event cache wallet-first
so `compute_trader_factors_as_of(assume_sorted=True)` can skip its sort. Flow went 497 s -> 26 s,
clamp 53 s -> 5 s per chunk, and every data-domain test still passes.
