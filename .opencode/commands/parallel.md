---
description: Massively parallel multi-worktree implementation run
---

Load the `parallel` skill (skill ID `parallel`) if it is not already loaded in this session, and
execute it end to end for:

$ARGUMENTS

Apply its parallelizability gate first. If the work has fewer than two independently mergeable
atoms, or the skeleton plus contracts would exceed ~40% of it, name the failing condition and
stop multi-worktree dispatch: when `defer` is active, delegate the task to a single `implementer`
subagent in the main checkout (Tier B); otherwise implement it normally in this session.

Enforce its context-discipline rules:
- Use `opencode-go/deepseek-v4.1-flash#high` (`recon`, `implementer`, `reviewer`) for all non-orchestration subagents —
  unless the parent runs on the `claude-agent` provider, in which case pass `model: "claude-agent/haiku#high"` for every
  one of those roles (AGENTS.md §11, "Subagent model on `claude-agent`").
- Partition recon scopes with zero overlap and cap recon reports at ≤ 1,500 tokens (extended notes on disk).
- Cap executor reports at ≤ 500 tokens (detailed notes on disk).
- Give every atom a `budget_s` (plan field 6 and the brief's `## Budget`); supervise in flight with
  `node .opencode/skills/parallel/scripts/watch_run.mjs <run> --plan <run>/plan.tsv`.
- On `INTERVENE` (overdue, silent, or scope drift): `STEER` the same `sessionID` once with a ≤ 120-word
  directive, then `NARROW` a fresh executor to a smaller write set, then `SPLIT` or `ABANDON`. Never copy
  a child's transcript, report, or diff into your context or a successor's prompt — hand off `path:line`.
- Avoid re-reading unchanged files; use `trail` tools and concise diffs.
- When this objective finishes, write a compact `docs/SESSION_MASTER_YYYY-MM-DD_<TOPIC>.md` and recommend a fresh session before starting any unrelated objective.
