---
title: "Sample builds must guard the resolved write target, not VAR_DIR"
author: Malik10113
date: 2026-12-02
branch: master
cost: { minutes: 40 }
id: l-8a2399c9
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/store.py
  - scripts/build_trader_factors.py
---

A sampled factor build wrote the windowed slice to config.TRADER_TAPE_EVENTS_PATH, and only the cache-reuse gate re-checked the sample sidecar. Every other reader (store._load_events, leaderboards, microstructure, walkforward) accepts the cache on data_version alone, so one sample run under the default var/ silently rewrites the provenance of the dashboard and every derived artifact. The guard must test the resolved target path against ROOT/var (paths are module constants frozen at import), not config.VAR_DIR, and --max-wallets counts as sampling because a capped build rewrites the canonical panel and fit too.
