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
- Use `opencode-go/deepseek-v4.1-flash#high` (`recon`, `implementer`, `reviewer`) for all non-orchestration subagents.
- Partition recon scopes with zero overlap and cap recon reports at ≤ 1,500 tokens (extended notes on disk).
- Cap executor reports at ≤ 500 tokens (detailed notes on disk).
- Avoid re-reading unchanged files; use `trail` tools and concise diffs.
- When this objective finishes, write a compact `docs/SESSION_MASTER_YYYY-MM-DD_<TOPIC>.md` and recommend a fresh session before starting any unrelated objective.
