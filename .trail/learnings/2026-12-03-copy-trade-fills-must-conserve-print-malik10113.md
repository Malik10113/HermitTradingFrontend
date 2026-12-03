---
title: Copy-trade fills must conserve print liquidity and time exits after entry
author: Malik10113
date: 2026-12-03
branch: master
id: l-0f75ee01
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/model.py
  - scripts/copy_trade_feasibility.py
  - tests/data/test_copy_trade_feasibility.py
  - docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json
---

## Decided

A copy simulation cannot treat every signal's prints as an independent book.
`PrintIndex.walk`/`walk_shares` now decrement a shared `remaining` array and
`PrintIndex.reset()` restores it before each delay run; otherwise two signals,
or an entry and its own exit, fill from the same print and capacity is
overstated. The exit must be looked up strictly after the copy's last entry
print (`entry_fill_ts`), not after the copied wallet's signal timestamp, or a
wallet sell between the signal and the delayed entry closes a position that
does not exist yet. The fill model was re-registered as
`docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json` because v1 had
already published a result; v1 stays in the tree as history. Tests pin the
10-print bound, exit timing, shared-pool depletion, per-delay reset, missed
closes and the version gates.

## Tried and ruled out

- Per-signal independent print capacity (the first implementation): overstates
  fills and capacity because the same print can serve many signals.
- Resolving exits from the copied wallet's signal timestamp: can close a
  position before the delayed copy entry exists.
- Editing the published v1 registration in place: change control requires a new
  registration, so v2 carries `supersedes` and the v1 file is restored.

## Watch out

- A walk must consume prints before the cash/cap rejection path; cap the target
  by cash first so a rejected entry never depletes the shared pool.
- A partial exit whose remainder cannot be priced is excluded, not blended.

