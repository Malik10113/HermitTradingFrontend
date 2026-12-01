---
title: "resolution end terms are floors (null-aware greatest), never preferences"
author: Malik10113
date: 2026-12-01
branch: master
id: l-p0a-resolution-floors
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/tape.py
  - docs/DATA_TRACE.md
---

## Decided
- Frozen contract: `resolved_ts = max_horizontal(actual_end_utc, event_date + 1d)` (a
  null-aware GREATEST — both terms are floors), then `max(known_end, markets.end_date,
  last_trade_ts)`. No end term may ever PULL resolution earlier; `end_date` is a lower
  bound, not a preference.
- Why: the first implementation preferred `end_date` over the old basis and moved 198
  lifecycle-less conditions EARLIER (≤12 h); the first fix attempt
  (`coalesce(actual_end, event_date+1d)`) re-introduced an earlier-move when
  `actual_end_utc < event_date + 1d` with the markets row missing. Only the greatest-of-
  both-floors form is safe at every boundary. Measured regression over all 5,781
  conditions: 180 moved later, 0 moved earlier.
- `settled_ts_utc` is a row-update proxy (`updated_at`) and `resolved_ts` means "match
  finished", never "outcome published" — 123 conditions carry `resolved_ts` with null
  settlement (all `closed=0` upstream at capture; `settlement.coverage()` audits this:
  17,032 conditions / 0 closed-but-unsettled). `settlement_known` is true only when BOTH
  published sides are non-null.

## Ruled out
- Booking conversions to repair naked sells: the tape has no CTF conversion record and
  `neg_risk=1` everywhere, so conversion cause stays `unknown` and buy-side quantity is
  never fabricated; exposure flows through naked-sell telemetry
  (`wallet_inventory_completeness`, `{h}d` magnitude columns) with NULL, never 0.0, for
  no-sell windows.

## Ripples to remember
- Changing `resolved_ts` semantics rewrites fixture expectations in test files far from
  the edit (store causal as-of, API point-in-time, leaderboard named-file tests). Budget
  tests-only re-derivation atoms for them; hand-derive each condition's new instant from
  the fixture rows instead of rubber-stamping whatever the run produces.
