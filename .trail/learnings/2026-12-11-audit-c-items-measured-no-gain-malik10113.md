---
title: "Audit C items: measured no-gain cases and where the time actually goes"
author: Malik10113
date: 2026-12-11
branch: master
cost: { minutes: 40, tokens: 2665 }
id: l-4728fce1
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/capture.py
  - backend/data/copy_trade/event_hedging.py
  - backend/data/copy_trade/model.py
  - scripts/copy_trade_exit_policy.py
---

Profiling in batch 3 (run 1211-0324) found that several audit C targets were not the cost. Each speedup had to reach 1.3x with outputs pinned unchanged, so these were left alone:
- C6 capture.py: re-filtering per (delay, horizon) is about 2.5 % of runtime; bootstrap_ratio_interval is about 95 %. A real capture speedup has to vectorise the bootstrap without changing the RNG draw order.
- C2 event_hedging roll_up: a feeder pre-filter gave only 1.16x at 3M events.
- C9 model.apply_profile: profile_values plus the output-dict build needed by the row schema; no safe 1.3x. SellIndex construction did get 1.5x.
- C10 exit_policy: the cost is in backend event_from_row and the SLTP load_cohorts second scan, not in the runner.
- C8: the sizing-model sigma cache keys on (token, second, price), mirroring the risk sizer.
Pin tests that hard-code digests of the old outputs now guard every optimised function.
