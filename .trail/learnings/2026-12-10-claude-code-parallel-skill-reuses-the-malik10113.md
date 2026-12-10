---
title: Claude Code parallel skill reuses the OpenCode protocol and routes children to Haiku
author: Malik10113
date: 2026-12-10
branch: master
cost: { minutes: 3, tokens: 65359 }
id: l-15713402
scope: repo
status: active
src: agent
---

## Decided
- `.claude/skills/parallel/SKILL.md` is a thin Claude Code adapter over `.opencode/skills/parallel/`: the protocol, gate, brief templates, ledger format and the three `.mjs` scripts stay shared (one source of truth); the adapter carries only a translation table (run dir `/tmp/claude-parallel/<run>/`, `Agent` subagent types, STEER = `SendMessage`, abort = `TaskStop`, `git worktree add -b`).
- Children are `.claude/agents/parallel-{recon,implementer,docs,reviewer}.md`, all `model: haiku`, effort fixed in frontmatter: recon medium, implementer high, docs medium, reviewer high. Invariant brief rules live in the agent definitions so briefs carry only the task.
- Escalation: only a NARROW attempt 2 with a smaller write set may pass `model: "sonnet"`; never a third escalation.

## Watch out
- Do not use `Agent` `isolation: "worktree"` for executors: the master must know the path before dispatch to bootstrap it and write it into the brief.
- Worktree tests use `UV_PROJECT_ENVIRONMENT=<repo>/.venv UV_NO_SYNC=1` so `uv run` neither installs per worktree nor syncs the shared env.
- A change to the OpenCode protocol changes the Claude Code run too; edit the translation table if a shared file gains OpenCode-only mechanics.
