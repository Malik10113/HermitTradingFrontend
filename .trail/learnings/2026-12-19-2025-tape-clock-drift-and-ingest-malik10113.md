---
title: "2025 tape clock drift and ingest-time lifecycle wallclocks: root causes and fixes"
author: Malik10113
date: 2026-12-19
branch: master
cost: { minutes: 68, tokens: 321263 }
id: l-dbc5cf8a
scope: repo
status: active
replaces: l-7f580a29
src: agent
touches:
  - "backend/data/lifecycle.py#observed_rejection"
  - backend/data/challenge/edge2/clock.py
  - "backend/data/challenge/edge2/inputs.py#build_inputs"
  - backend/data/factors/tape.py
---

Root causes found 2026-12-19 (recons R-LC, R-TAPE). (1) Pre-2026 lifecycle rows with 0-minute durations came from cached ESPN keyEvents whose wallclock fields are ingest timestamps, not match time; nothing observed can recover them, so lifecycle 1.1.0 (lifecycle.observed_rejection: duration 100-180 min, kickoff -30/+120 min of the ESPN header date, halftime 30-75, second half 0-40 after halftime) rejects them to phase unknown, and carried rows are re-derived. ESPN now answers HTTP 403 to the backfill, so the cache is the only source. (2) The 'post-result prices labelled pre_match' defect is a clock problem: SII-derived trade timestamps drift piecewise 0 to ~17 h from Polymarket's clock in 2024-10..2025-10 (prices match exactly by tx hash; 2025-11+ clean). Polymarket Data API v2 (data-api.polymarket.com/v2/trades?condition=..., cursor paging, ~45 min for 3,051 conditions) gives the observed clock; edge2 build_inputs(clock_path=...) re-times fills by tx_fingerprint (top 64 bits of the hash, tape._fingerprint_expr) and recomputes phase and kickoff prices: 99.99% matched and the decided-at-kickoff count drops 73 -> 0, so do not reintroduce the 0.97 kickoff-price exclusion as a substitute. trader_tape_events itself is still drifted; anything else reading its phase, close_price_yes or time_to_kickoff for 2024-10..2025-10 is unreliable until it is rebuilt with the clock.
