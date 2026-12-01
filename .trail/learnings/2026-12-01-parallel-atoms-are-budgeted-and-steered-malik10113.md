---
title: "Parallel atoms are budgeted and steered from ledger plus report mtime, never a transcript"
author: Malik10113
date: 2026-12-01
branch: master
id: l-0eac5393
scope: repo
status: active
src: agent
touches:
  - ".opencode/commands/parallel.md"
  - ".opencode/skills/parallel/SKILL.md"
  - ".opencode/skills/parallel/references/executor-brief.md"
  - ".opencode/skills/parallel/references/ledger-and-reports.md"
  - ".opencode/skills/parallel/references/protocol.md"
  - ".opencode/skills/parallel/references/recon-brief.md"
  - ".opencode/skills/parallel/references/reviewer-brief.md"
  - ".opencode/skills/parallel/scripts/plan_check.mjs"
  - ".opencode/skills/parallel/scripts/test_plan_check.mjs"
  - AGENTS.md
---

## Decided
- `.opencode/skills/parallel/plan_check.mjs` accepts an optional sixth `plan.tsv` field
  `budget_s` (60..14400 s, malformed outside that) and `scripts/watch_run.mjs` turns
  `ledger.json` `started`/`budget_s` plus the mtime of `reports/<task>.md` into
  `HOLD|INTERVENE`, per-task `OK|OVERDUE|STALE|MISSING|STEERED`. Reason: a dispatched child
  cannot stream progress, so the master needs a bounded on-disk liveness signal.
- Intervention ladder in `references/protocol.md` Phase 3.5 and `SKILL.md`: STEER the same
  `sessionID` (<=120 words: fact, boundary, one next action), then NARROW a fresh executor to a
  smaller write set, then SPLIT, then ABANDON; at most two steers per atom. Reason: steering
  keeps the child's context where it belongs, and a fresh narrower atom is cheaper than
  untangling a drifting one.
- Model choice is per attempt: attempt 1 pinned flash; attempt 2 may raise the model only
  together with a narrower write set (`model` on the ledger task).
- `AGENTS.md` §11 `defer` now states supervision is orchestration, so budgets/watch/steer are
  allowed in defer mode, and copying a child transcript/report/diff into the master or a
  successor brief is a defect.
## Tried and ruled out
- Waiting for a stalled executor to report: `subagent` exposes no abort, and the factor-panel
  build ran 80+ minutes at ~8 GB with no signal until killed.
- Reading or pasting the child's transcript into a successor prompt: re-imports exactly the
  drift the re-brief exists to remove; hand off `path:line`, the contract and the failing
  command instead.
- Per-task timeouts only in the brief text: unvalidated and invisible to tooling, so the budget
  moved into `plan.tsv` where `plan_check.mjs` rejects a bad value.
## Watch out
- Dispatch must record `started`, `budget_s` and `model` on the ledger task; without them
  `watch_run.mjs` sees a zero elapsed time and reports `OK` for a stalled atom.
- `scripts/test_domains.sh --domain tooling` now runs the vendored node tests, so editing the
  skill scripts without rerunning it will show as a tooling failure.
