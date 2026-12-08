---
title: "Exit search bounds must match each index's inclusive or exclusive convention"
author: Malik10113
date: 2026-12-08
branch: master
id: l-7e206522
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/sltp.py#_resolve_exit"
  - "backend/data/copy_trade/model.py#_resolve_exit"
---

With a market resolution stamp, both exit resolvers must reject a wallet sell or stop/take trigger at or after resolved_ts. SellIndex.first_after (model.py) is exclusive (after_ts < ts < before_ts) while SellIndex.sells_between, select_reduction_trigger, scan_exit(evaluation_end=) and PricePathIndex.path(end_ts=) are inclusive (ts <= bound). Passing one min(window_end, resolved_ts - 1) to all of them silently drops the last tradeable second for first_sell and admits a print at exactly resolved_ts for the others; compute an inclusive_end = resolved-1 and an exclusive_end = resolved and use each where its API demands. The tape resolver (model._resolve_exit) also compares the walk's last_ts: > window_end means outside the evaluation window, >= resolved_ts means at the untradeable second, and the two comparisons are not interchangeable.
