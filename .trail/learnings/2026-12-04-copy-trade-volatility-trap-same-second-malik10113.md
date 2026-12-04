---
title: "Copy-trade volatility trap: same-second prints and per-signal sliding percentiles"
author: Malik10113
date: 2026-12-04
branch: master
id: l-4a1e5b41
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/volatility.py
  - scripts/copy_trade_volatility_trend.py
---

The 2026-12-04 volatility/trend copy-trade study hit two non-obvious traps that a clean-context reviewer caught.

1) Same-second prints. The first estimator computed `dL^2 / dt_min` with `dt_min = max(dt/60, 1e-9)`. On a tape with many same-second prints this inflates variance by ~1e9, pushes every stop to the `c_max*p(1-p)` cap, and silently neutralises the chase/trend gates. Collapse to one observation per timestamp (keep the last price in that second) before taking logit differences; then the minimum interval is one second, not 1e-9 minutes. Do not "fix" it by clamping the variance afterwards.

2) Sliding-window percentile cost. `_attach_vol_thresholds` originally called `np.percentile` on a 30-day sample for every signal. With 285k signals and ~50k samples that is billions of operations and it blew a 3000 s run cap. Compute the threshold once per UTC day (the frozen semantics are day-aligned: the previous N UTC days, excluding the signal's own day) and reuse it for every signal in that day. The per-signal lower bound `t - N days` is not the same as the day-aligned bound; document which one is frozen.

Also: the runner's study path must apply the same event filters (`model.prepare_events`-equivalent) as the diagnostic, or the two behaviour mixes disagree; and a wallet-behaviour complement check needs the complement token's buy rows, not just the same-token rows.

Review lesson: the first integrated run "passed" 133 tests but the reviewer found a 1e9 variance bug, an always-zero complement counter, and a threshold estimator that read a different window than its registration. No test pinned the fixed-grid byte identity or the same-second case, so those were invisible to author-written tests.
