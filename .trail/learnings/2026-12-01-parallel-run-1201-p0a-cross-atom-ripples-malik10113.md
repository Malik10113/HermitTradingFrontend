---
title: "parallel run 1201-p0a: cross-atom test ripples and session-boundary notes"
author: Malik10113
date: 2026-12-01
branch: master
id: l-p0a-parallel-process
scope: repo
status: active
src: agent
touches:
  - .opencode/skills/parallel
---

## Decided (process, from the P0-a /parallel run)
- A frozen-semantics change (here: `resolved_ts` floors) lands green per atom but breaks
  fixtures in test files no write set owns (store causal as-of 27→20; API point-in-time
  middle snapshot empty; a leaderboard named-file test pinned the pre-change basis). Route
  these as tests-only re-derivation atoms (WF4/WF5) with hand-derive-first briefs; the
  master's one-line verification fix covers only the trivially mis-pinned assertion.
- Watch `pytest -q` tails: a multi-file gate with two failures shows only the last line in
  `tail -1`; one api failure masked a leaderboard failure for an entire wave. Use
  `grep -E "FAILED|passed"` on gate output, not bare `tail`.
- Worktrees created mid-run sit at the then-current master tip: wave-N worktrees do NOT
  contain each other, so cross-atom boundary tests written in a worktree can pin the
  pre-merge behaviour of a sibling atom. Re-gate every pick against trunk, not just the
  reporting atom's own file list.
- One silent session death (RF2-WF attempt 1: branch created, zero edits, session
  unaddressable) was handled by the NARROW rung: fresh executor, same worktree/branch,
  first-PROGRESS-in-60-seconds demand. Cheap and effective; do not wait for a report that
  will never come.
- Budgeted atoms with recorded `started` epochs: record the real dispatch epoch, not an
  estimate — a 3-minute error trips OVERDUE falsely and wastes a supervision cycle.
