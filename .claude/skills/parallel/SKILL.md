---
name: parallel
description: Use when the user runs /parallel, says "defer", or asks for a parallel multi-worktree implementation run in Claude Code. Decomposes one change into atomic, non-overlapping tasks, lands a frozen skeleton, dispatches one Haiku subagent per task in its own git worktree, integrates results as they land, runs sharded clean-context Haiku reviewers, and reports progress per feature. The main session only orchestrates.
argument-hint: "[defer] <objective>"
---

# Parallel execution mode — Claude Code edition

This is the Claude Code port of `.opencode/skills/parallel/`. The **protocol, gate, atomicity
rules, brief templates, ledger format and scripts are shared** with the OpenCode skill and live
there; this file carries only what differs in Claude Code: the agents, the model and effort
routing, how to dispatch, steer and stop children, and worktree mechanics.

Load this skill **at most once per session**. Open shared references only when entering the phase
that needs them:

| Shared file (`.opencode/skills/parallel/…`) | Load when |
| --- | --- |
| `SKILL.md` §Gate, §Context discipline, §Worktrees | Once, now (read those sections only) |
| `references/protocol.md` | Once before first dispatch (phases 0–8) |
| `references/recon-brief.md` | Writing a recon brief |
| `references/executor-brief.md` | Writing an executor or docs brief |
| `references/reviewer-brief.md` | Writing a review-shard brief |
| `references/ledger-and-reports.md` | Creating or updating `ledger.json` / `plan.tsv` |
| `scripts/plan_check.mjs` | Before every dispatch wave |
| `scripts/watch_run.mjs` | Between dispatches and on every report |
| `scripts/review_shards.mjs` | Before Phase 6 and on each findings file |

Run scripts as `node .opencode/skills/parallel/scripts/<name>.mjs …` from the repo root.

## Translation table (apply whenever the shared files say…)

| OpenCode term | Claude Code meaning |
| --- | --- |
| `/tmp/opencode/parallel/<run>/` | `/tmp/claude-parallel/<run>/` (same layout: `ledger.json`, `plan.tsv`, `briefs/`, `reports/`, `diffs/`, `wt/`) |
| `subagent` call, `agent: recon` | `Agent` tool, `subagent_type: "parallel-recon"` |
| `agent: implementer` | `subagent_type: "parallel-implementer"` (code) or `"parallel-docs"` (docs-only atom) |
| `agent: reviewer` | `subagent_type: "parallel-reviewer"` |
| `explore` / `general` under defer | `parallel-recon` / `parallel-implementer` (never the built-in Explore/general-purpose, which inherit the session model) |
| `opencode-go/deepseek-v4.1-flash#high` | the agent's own frontmatter (`model: haiku` + per-role `effort`, below) — do not pass `model` or `effort` on attempt 1 |
| STEER by `sessionID` | `SendMessage` to the child's agent ID returned at dispatch (record it as `agent_id` on the ledger task) |
| "subagent exposes no abort" | `TaskStop` the child, then NARROW; Claude Code *can* stop a child |
| `worktree_create` / `worktree_remove` | `git worktree add -b pll/<run>/<task> /tmp/claude-parallel/<run>/wt/<task> <BASE>` / `git worktree remove` + `git branch -D` (master does this, see below) |
| "executor's first command is `git switch -c`" | Not needed: the master creates the branch with `worktree add -b`; the executor only confirms it |
| `experimental.subagent_depth = 1` | Claude Code children cannot spawn agents; feature agents remain personas of the master |
| results arrive in one batch | Children run in the background and notify individually; integrate each `REPORT` as it arrives (Phase 5 works as designed) |

Do not use the `Agent` tool's `isolation: "worktree"` for executors: the master must know the
worktree path before dispatch to bootstrap it and write it into the brief.

## Model and effort routing

All children run on **Haiku**; the main session (this model) only orchestrates. Effort is fixed
per role in `.claude/agents/*.md`:

| Role | Agent | Model | Effort | Why |
| --- | --- | --- | --- | --- |
| Master (`M`) | main session | session model | session | Plans, briefs, integrates, gates; holds the `F` personas |
| Recon | `parallel-recon` | haiku | medium | Bounded read-only lookup driven by trail; the brief names the questions |
| Executor | `parallel-implementer` | haiku | high | Code correctness inside a frozen contract; one commit must pass its gate |
| Docs atom | `parallel-docs` | haiku | medium | Transcription from named artifacts; rules forbid invented numbers |
| Reviewer | `parallel-reviewer` | haiku | high | Finding defects in an unfamiliar diff is the hardest child job |

Escalation is per **attempt**, never mid-attempt: attempt 1 always uses the frontmatter. Only a
NARROW re-dispatch (attempt 2, strictly smaller write set) may pass `model: "sonnet"` on the
`Agent` call. Never escalate a third time — SPLIT or ABANDON instead. Record `model`, `effort`
and `attempt` on the ledger task. Do not pass `effort` on the `Agent` call; the frontmatter owns
it.

Haiku needs tighter briefs than the OpenCode flash model did. Before dispatch, every executor
brief must have: the exact `path:line` spans to edit, the contract verbatim, the test command and
its expected output, and no open design decision. If you cannot write that, the atom is not
ready — recon or land a spine change first.

## Dispatch mechanics

1. Preflight (shared protocol Phase 0) and create the run dir:
   `RUN=$(date -u +%m%d-%H%M); mkdir -p /tmp/claude-parallel/$RUN/{briefs,reports,diffs,wt}`.
2. Tier A worktree per writer, created by the master before dispatch:
   ```sh
   git worktree add -b pll/$RUN/<task> /tmp/claude-parallel/$RUN/wt/<task> <BASE-or-SKELETON>
   ```
   Bootstrap and record it in the ledger and brief:
   - Python: tests run through `uv run`; point the worktree at the canonical env read-only with
     `UV_PROJECT_ENVIRONMENT=/root/HermitTradingFrontend/.venv UV_NO_SYNC=1` in the brief's test
     command, so no per-worktree install happens and the shared env is never synced.
   - Frontend atoms: `cp -a` `frontend/node_modules` into the worktree, or block the atom.
   - Fixtures under `var/` only if the atom needs them: copy read-only, never symlink.
3. Write the brief to `/tmp/claude-parallel/$RUN/briefs/<task>.md` (shared template; the
   invariant rules already live in the agent definition, so the brief carries only the task).
4. Run `node .opencode/skills/parallel/scripts/plan_check.mjs /tmp/claude-parallel/$RUN/plan.tsv`.
5. Dispatch all ready atoms of a wave **in one assistant message**, longest first, each as:
   ```
   Agent(subagent_type="parallel-implementer", description="<task-id> <3 words>",
         prompt="Read /tmp/claude-parallel/<run>/briefs/<task>.md and execute it exactly. Notes go to /tmp/claude-parallel/<run>/reports/<task>.md; return only the REPORT block.")
   ```
   Record `started`, `budget_s`, `model: "haiku"`, `effort`, `attempt`, `agent_id` on the ledger
   task immediately.
6. Children notify on completion. Do not poll them and never predict a result. While waiting,
   run `watch_run.mjs` between dispatches and when a notification arrives.

## Supervision in Claude Code

- **STEER** = `SendMessage` to the task's `agent_id`, ≤ 120 words: fact | boundary | one next
  action | report line expected. At most two per atom.
- **NARROW** = `TaskStop` the child (if still running), `git worktree remove --force` + `git
  branch -D`, new worktree, fresh brief with a smaller write set, new `Agent` call (`attempt: 2`,
  optionally `model: "sonnet"`). The new brief cites `path:line` facts only — never the old
  REPORT, report file or diff.
- **SPLIT / ABANDON** exactly as the shared protocol.
- Never read a child's transcript or output file; the REPORT block, its report-file mtime and
  `git -C <worktree> status --porcelain` are the only signals.

## Defer mode

When the arguments start with `defer` (or the user says "defer"/"use Haiku for everything except
orchestration"), the master performs orchestration only: no repository file reads, edits, test
runs, trail notes, commits or pushes itself. Skeletons, spine changes, single-atom tasks,
integration cherry-picks, gate runs (`scripts/test_domains.sh --all`), `trail check`, commits and
pushes go to a `parallel-implementer` in the canonical checkout (Tier B) with its own brief.
The master may still run the run-dir scripts (`plan_check`, `watch_run`, `review_shards`), `git
worktree`/`git branch` housekeeping, and read files under `/tmp/claude-parallel/`.

Without `defer`, the master integrates, gates and pushes itself, per the shared protocol.

## Gate failure

If the shared gate fails (fewer than two independently mergeable atoms, spine over ~40%, no
shared start wave, or no frozen acceptance harness): name the failing condition in one line,
then either implement normally in this session or, under `defer`, delegate the whole task to one
`parallel-implementer` in the canonical checkout.

## Non-negotiables (in addition to the shared skill's)

- `AGENTS.md` §2 boundaries bind every child; the agent definitions repeat them.
- Children never push. The master (or a Tier B implementer under defer) pushes `master` only
  after `scripts/test_domains.sh --all` and `trail check` are clean.
- One substantial objective per session: finish with `docs/SESSION_MASTER_YYYY-MM-DD_<TOPIC>.md`
  and recommend a fresh session.
- Leave `/tmp/claude-parallel/<run>/` in place as the audit trail; remove only merged worktrees.
