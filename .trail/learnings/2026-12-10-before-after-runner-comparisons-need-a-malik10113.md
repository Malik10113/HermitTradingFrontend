---
title: Before/after runner comparisons need a base worktree whose var/ outlives it
author: Malik10113
date: 2026-12-10
branch: master
cost: { minutes: 2, tokens: 15890 }
id: l-4b672b6a
scope: repo
status: active
src: agent
touches:
  - docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md
  - docs/CHANGELOG.md
  - docs/SESSION_MASTER_2026-12-10_AUDIT_FIXES.md
  - scripts/copy_trade_stop_policy.py
  - scripts/copy_trade_stop_policy_v2.py
---

## Decided
- To isolate a code fix's effect on a copy-trade report, run the same runner twice on the same inputs: a worktree at the pre-fix commit and the fixed checkout, then diff the JSON leaves. This is what showed A7 alone moved the stop/exit/sizing studies.

## Watch out
- Runners refuse outputs outside `ROOT/var` (`_resolve_output` in `scripts/copy_trade_stop_policy.py`), so a base worktree writes into its own `var/`. `git worktree remove` then deletes those outputs: copy them to the main `var/` first. This session lost its "before" artifacts that way (`docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`).
- Give the base worktree's `var/` per-entry symlinks to the main `var/` for read-only inputs, plus `HTF_VAR` for config-based paths. Never symlink the whole `var/`, or the outputs land in the real store.
- `stop_policy_v2` has its own runner (`scripts/copy_trade_stop_policy_v2.py`); the v1 runner rejects the v2 registration schema.
- Two concurrent heavy runners use about 8 GB of the 11 GB box (each about 4–4.6 GB RSS), so run pairs, never three at once.
