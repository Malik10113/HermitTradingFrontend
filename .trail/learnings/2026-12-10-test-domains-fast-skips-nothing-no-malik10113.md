---
title: "test_domains --fast skips nothing: no slow marker exists, and fetch tests sleep on the real clock"
author: Malik10113
date: 2026-12-10
branch: master
cost: { minutes: 23, tokens: 95817 }
id: l-054bf894
scope: repo
status: active
src: agent
touches:
  - docs/CHANGELOG.md
  - docs/COPY_TRADE_AUDIT_2026-12-10.md
  - scripts/test_domains.sh
  - pyproject.toml
  - tests/data/test_copy_trade_fetch_inventory.py
  - scripts/fetch_wallet_inventory.py
---

## Watch out
- `scripts/test_domains.sh --fast` passes `-m "not slow"`, but `pyproject.toml` registers no `slow` marker and no test uses one, so `--fast` runs everything.
- 9 tests in `tests/data/test_copy_trade_fetch_inventory.py` take 15–31 s each (~212 s) because `scripts/fetch_wallet_inventory.py` `_fetch_activity`/`_fetch_snapshots` (lines ~810, ~845) call `_request` without forwarding the injected sleep, so `backoff_sleep` defaults to `time.sleep`. Copy-trade tests are ~240 s of the 318 s data-domain run, 32 s of it CPU.
- Full audit with the other copy-trade defects: `docs/COPY_TRADE_AUDIT_2026-12-10.md`.
