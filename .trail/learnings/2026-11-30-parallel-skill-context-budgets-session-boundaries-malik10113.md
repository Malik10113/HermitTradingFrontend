---
title: "Parallel skill context budgets, session boundaries, and DeepSeek V4.1 Flash subagent routing"
author: Malik10113
date: 2026-11-30
branch: master
id: l-315ddbc6
scope: repo
status: active
src: agent
touches:
  - ".opencode/commands/parallel.md"
  - ".opencode/skills/parallel/SKILL.md"
  - ".opencode/skills/parallel/references/executor-brief.md"
  - ".opencode/skills/parallel/references/ledger-and-reports.md"
  - ".opencode/skills/parallel/references/protocol.md"
  - opencode.jsonc
---

## Decided
- Pin all non-orchestration subagents (`implementer`, `reviewer`, `recon`, `explore`, `general`) in `opencode.jsonc` to `opencode-go/deepseek-v4.1-flash#high` (DeepSeek V4.1 Flash 1017), leaving only `orchestrator` on the primary session model.
- Add `.opencode/skills/parallel/references/recon-brief.md` and update `.opencode/skills/parallel/SKILL.md`, `references/protocol.md`, `references/executor-brief.md`, `references/ledger-and-reports.md`, and `.opencode/commands/parallel.md` to enforce strict context discipline:
  1. Recon reports are capped at `≤ 1,500` tokens returned to the master (`RECON` block with exact `path:line` symbols, existing vs. missing functionality, dependencies, recommended changes, and acceptance tests; extended notes written to `/tmp/opencode/parallel/<run>/reports/<recon-id>-notes.md`). Recon scopes are tracked in `ledger.json` (`recon_scopes`) and must never overlap.
  2. Executor reports are capped at `≤ 500` tokens (`REPORT` block only; detailed notes and logs written to `/tmp/opencode/parallel/<run>/reports/<task-id>.md`).
  3. The orchestrator uses `trail` tools (`trail ask`, `trail grep`, `trail callers`, `trail skeleton`) and exact `path:line` spans from recon rather than re-reading unchanged source files, updates `ledger.json` incrementally without echoing full subagent reports, and loads `parallel` at most once per session.
  4. When a substantial objective completes, the orchestrator writes a session master document (`docs/SESSION_MASTER_YYYY-MM-DD_<TOPIC>.md`) and recommends a fresh session before starting an unrelated objective.

## Tried and ruled out
- Returning full recon and implementation investigations in subagent responses or running multiple unrelated objectives in one conversation: in a two-task session export (audit + portfolio port), cached context grew from ~10K tokens to ~359K tokens per turn (33.18M cache reads across 158 Argon turns) due to 18K–43K-character recon dumps, 81 orchestrator file reads, and carrying Task 1 history into Task 2.
