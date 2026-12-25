---
title: "Irreplaceable-data backup: what is in the bundle and why"
author: Malik10113
date: 2026-12-25
branch: master
cost: { minutes: 13, tokens: 49861 }
id: l-6a8c9596
scope: repo
status: active
src: agent
touches:
  - docs/data_register.json
---

Decided:
- scripts/backup_irreplaceable.py is the recovery path for state that git must not hold and no command can rebuild. GROUPS is the explicit list: append_only_state (var/app.db via the SQLite backup API, and every *ledger* under var/ except var/cache).
- Holdout/dev ledgers are the one thing no rebuild command can recreate; losing them silently resets the reveal count. Re-run the backup after any reveal.
- Excluded on purpose: sibling repo data, credentials, raw API caches, deterministic derived outputs.

Watch out:
- A copy in var/backup on this disk is not a backup; keep an off-machine copy.
- When adding state that cannot be re-created, add it to GROUPS in the same change.
