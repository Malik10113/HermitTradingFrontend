---
title: "Wave 2 factor-model integration: store facade and /factors page"
author: Malik10113
date: 2026-11-30
branch: master
id: l-58810118
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/store.py
  - backend/data/factors/compute.py
  - scripts/build_trader_factors.py
  - frontend/src/pages/FactorsPage.tsx
---

F1-E4 and F3-E2 cherry-pick onto master one at a time with zero conflicts, and the Wave 1 blocker L-W1-1 belongs to the same pick rather than a follow-up repair.

Why: F1-E4's diff deliberately carried the cross-module seam fix. backend/data/factors/compute.py now derives resolved_ts from resolved_ts_utc before settled_ts_utc, instead of ignoring the aware column tape emits at tape.py:717. tests/data/test_factors_compute.py::test_tape_events_feed_compute_without_a_resolution_timestamp_seam asserts the alias holds and that resolved_markets_count is non-zero on real tape output, which is the cross-atom test Wave 1 lacked: per-atom suites all passed while the seam was silently dropping settlement.

Rule going forward: when a facade atom consumes two sibling atoms, its acceptance test must drive real upstream output through it, not hand-built frames, because per-atom suites each pass while the seam between them is broken. Cherry-pick wave 2 after wave 1's blocker is folded into the facade diff rather than opening a separate repair commit.
