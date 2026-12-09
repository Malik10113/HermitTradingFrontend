---
title: "Fetch resume must point at the next page, not the last one"
author: Malik10113
date: 2026-12-09
branch: pll/1209/F1
id: l-888ae350
scope: repo
status: active
src: agent
touches:
  - scripts/fetch_wallet_inventory.py
  - tests/data/test_copy_trade_fetch_inventory.py
---

`scripts/fetch_wallet_inventory.py` stores `pending[wallet] = {phase, date, cursor}` where
`cursor` is the *next* page to request (the previous response's `next_cursor`), not the page just
staged. Two boundaries broke this invariant and replayed whole wallets on `--resume`:
(1) after the last activity page the entry stayed `phase=activity, cursor=None`, so a failure on the
first snapshot request replayed every activity page; (2) after a snapshot date's last page the entry
stayed `date=D, cursor=None`, so a failure on D+1 replayed all of D. Fix: advance the entry to
`{phase: snapshots, date: dates[0], cursor: None}` before the first snapshot request, and move to
`{date: next_date, cursor: None}` when a date is exhausted in `snapshot_sink`. Do not advance past
the last page of the last date, so the completion `pending.pop(wallet)` still owns that transition.
The per-page sink itself was already correct since 6eb6525; do not "re-fix" it, and note that a
legacy v1 checkpoint can only seed its `current` wallet -- the failed siblings' position was never
written, so seeding them at page 0 with a staging reset is honest, not lossy.
