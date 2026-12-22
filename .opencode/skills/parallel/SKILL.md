---
name: parallel
description: Use when the user runs /parallel or asks for a massively parallel multi-worktree implementation run. Decomposes one high-level change into atomic, non-overlapping tasks, lands a frozen skeleton, dispatches one thinly scoped subagent per task in its own bootstrapped worktree, integrates results as they land, runs sharded clean-context reviewers and starts a fix per shard as its findings land, routes blockers to the owning feature, and reports progress per feature.
compatibility: opencode
metadata:
  workflow: parallel-delivery
  audience: operators
  source: AlphaCollector .opencode/skills/parallel (imported 2026-11-19)
---

# Parallel execution mode

One high-level request becomes features (`F1`, `F2`, …), each feature becomes atomic tasks
(`F1-E1`, …), each task runs in one executor subagent in its own worktree, and results are
integrated, verified, reviewed, and reported. Load this skill **at most once per session**; open
reference files only when entering the phase that needs them (`references/protocol.md` before
first dispatch; `references/recon-brief.md`, `references/executor-brief.md`, or
`references/reviewer-brief.md` only when writing that brief).

## Depth ceiling and model routing

`experimental.subagent_depth` is `1`: only the master (`M`) can call `subagent`. Feature agents
(`F1`, `F2`, …) are personas held by the master, not child sessions.

| Role | Agent | Model | Reality |
| --- | --- | --- | --- |
| Master (`M`) | `orchestrator` | Session primary model | Primary coordinator; holds `F` personas |
| Recon (`F1-R1`) | `recon` | `opencode-go/deepseek-v4.1-flash#high` | Depth-1 child, read-only |
| Executor (`F1-E1`) | `implementer` | `opencode-go/deepseek-v4.1-flash#high` | Depth-1 child, own worktree |
| Reviewer (`R1`) | `reviewer` | `opencode-go/deepseek-v4.1-flash#high` | Depth-1 child, clean context |

All non-orchestration subagents (`recon`, `implementer`, `reviewer`, `explore`, `general`) run on
**DeepSeek V4.1 Flash 1017** (`opencode-go/deepseek-v4.1-flash#high`). Never spend the
orchestrator's model on a child session.

**Parent on `claude-agent` (AGENTS.md §11):** when the master's own model is from the
`claude-agent` provider, every role in the table above (and `explore`/`general`) is launched
with an explicit `model: "claude-agent/haiku#high"` instead of the DeepSeek pin, and the ledger
records that model. Everything below that says "the pinned flash model" then means Haiku #high;
a second attempt that raises the model starts from Haiku. Parents on other providers keep the
DeepSeek pin.

Model choice is per **attempt**, not per session: attempt 1 always uses the pinned flash model.
Only a second attempt on the *same atom* may name a stronger model, and that attempt must also
carry a narrower write set; record `model` on the ledger task. Never swap models mid-attempt and
never escalate a third time without splitting the atom first.

## Gate — run before anything else

Parallelize only if **all four** hold:

1. At least two atoms are independently mergeable, each with its own acceptance check.
2. The serial spine — skeleton, contracts, acceptance harness — is under ~40% of the work.
3. At least two atoms can start in the same wave, from the same merged base.
4. The acceptance harness and each atom's domain check exist and are frozen; neither executors
   nor the reviewer may edit them.

If any fails: name the failing condition in one line and stop multi-worktree dispatch. If **defer** mode is active (or requested), delegate the work to a single `implementer` subagent (`opencode-go/deepseek-v4.1-flash#high`) in the main checkout (Tier B) so the orchestrator does nothing but orchestration; otherwise implement normally in this session.

## Context discipline and output budgets

Context accumulation is the main driver of orchestration cost. Keep working state on disk under
`/tmp/opencode/parallel/<run-id>/` and keep the master's conversation transcript compact:

1. **Recon budget (`≤ 1,500` tokens returned to master):**
   - Never assign overlapping scopes to two recon agents; partition by disjoint directory,
     module, or symbol tree before dispatch. Never repeat recon for an already-investigated area.
   - Recon agents may investigate extensively, but must write extended notes to
     `/tmp/opencode/parallel/<run>/reports/<recon-id>-notes.md` and return **only** a compact
     `RECON` block (exact files/symbols/lines, existing vs missing functionality, dependencies,
     recommended changes, acceptance tests, and evidence only for actual findings). No full-file
     dumps.
2. **Executor budget (`≤ 500` tokens returned to master):**
   - Executors write extended implementation notes to
     `/tmp/opencode/parallel/<run>/reports/<task-id>.md` and return **only** the compact
     `REPORT` block (`DONE|PARTIAL|BLOCKED`, commit SHA, files changed, test command & result,
     deviations, blocker, risk) unless a blocker requires explanation.
3. **Orchestrator file-read discipline:**
   - Maintain `/tmp/opencode/parallel/<run>/ledger.json` as the single source of truth; use
     incremental updates and never echo full executor or recon reports in assistant turns.
   - Do not reread unchanged source files or reconstruct understanding of code a recon or
     implementer agent already investigated.
   - Use `trail ask`, `trail grep`, `trail callers`, and `trail skeleton` for targeted lookups;
     open source files at exact `file:line` spans only when resolving a specific blocker or merge
     conflict.
   - Produce **one concise consolidated summary per feature** (on `DONE`, major chunk, or stall).
4. **Session boundaries (one substantial objective per session):**
   - Never reload `parallel` or its references if already in context.
   - When the original objective completes, write a session master document
     (`docs/SESSION_MASTER_YYYY-MM-DD_<TOPIC>.md`) recording findings, landed commits, tests,
     unresolved issues, and next steps, then **stop and recommend a fresh session** before
     starting a new objective or unrelated feature work.

## Supervision — budgets, steering, intervention

A dispatched child does not stream progress back to the master, so supervision works from
bounded state on disk, never by absorbing the child's transcript.

- **Budget every atom.** `plan.tsv` field 6 (`budget_s`) and the brief's `## Budget` both carry
  the wall-clock cap. Defaults: 600 s docs, 900 s single-file atom, 1800 s multi-file atom;
  ceiling 14 400 s. An atom without a budget is not dispatch-ready.
- **Checkpoints.** The executor appends a `PROGRESS` line to its report file before every command
  it expects to run longer than 60 s, and after each completed step. That file's mtime is the
  only liveness signal the master reads.
- **Watch.** Between dispatches and on every report, run
  `node scripts/watch_run.mjs /tmp/opencode/parallel/<run> --plan <run>/plan.tsv`. It reads
  `ledger.json` and report-file mtimes, and prints `HOLD` or `INTERVENE` with the overdue or
  stalled task.
- **Intervene in this order, at most twice per atom:**
  1. `STEER` — continue the *same* `sessionID` with a directive of ≤ 120 words: the fact, the
     boundary, the single next command or file, and the report line expected. The child keeps its
     own context; the master imports none of it.
  2. `NARROW` — order a stop-and-report, discard the branch, and re-brief a **fresh** executor
     with a smaller write set. The fresh child gets the brief and `path:line` facts, never the
     predecessor's prose.
  3. `SPLIT` — apply the split ladder (protocol, Phase 1) to the failing atom.
  4. `ABANDON` — remove the worktree, mark the task `abandoned` with the cause, re-plan.
- **Triggers:** elapsed > 1.5 × budget; two steers with no commit; report silent past
  `--stale-s`; `git status` in the worktree showing a path outside the write set; the same command
  failing twice.
- **Context hygiene.** Copying a child's transcript or report into another child's prompt is a
  defect: it re-imports the drift the re-brief exists to remove. Reconstruct the handoff from
  `path:line`, the contract, and the acceptance command.

## Worktrees and non-negotiables

- **Tier A (default):** one bootstrapped worktree per writer (`git switch -c pll/<run>/<task>` first;
  read-only copy of ignored fixtures; isolated port/DB; absolute paths in brief).
- **Tier B:** main checkout for read-only recon or file-disjoint tasks with no tree-wide formatter.
- **Tier C (forbidden):** shared write set, shared worktree, shared writable DB/port, or writes
  outside the worktree.
- Do not write feature code while ≥2 executors are in flight (except merge conflicts, skeleton
  contracts, or 1-line verification fixes). When **defer** is active, this is stricter: the
  orchestrator does **zero** repository file reads, edits, or test runs itself—even skeleton
  commits, single-atom tasks, verification runs, and merge resolutions are delegated to an
  `implementer` subagent.
- Do not dispatch without a brief on disk or before `node scripts/plan_check.mjs <plan.tsv>`
  passes (R1: wave-1 has no cross-atom imports; R2: facade with ≥3 imports is wave 2 and
  docs-free; R3: disjoint write sets; R4: docs in wave 1).
- Do not dispatch an atom without a `budget_s` (plan field 6 and the brief's `## Budget`). A
  brief that authorizes a full-dataset build or any command expected to exceed 60 s must name
  the `timeout`, the expected peak RSS, and the artifact it may write.
- Do not leave a dispatched atom unsupervised: run `watch_run.mjs` between dispatches and steer,
  narrow, split or abandon on the triggers above rather than waiting for a report that may never
  come.
- Scope executor tests to touched domains only (`scripts/test_domains.sh --domain <d> [--fast]`);
  never `--all` or `--changed` in a subagent. A `skip` or `nothing to run` is `BLOCKED`, not a
  pass. The master runs `--all` before a wave merges.
- Reviewers are read-only and clean-context (`git diff <BASE>..HEAD` + acceptance script only;
  never briefs, reports, or ledger). Review is **sharded** (semantics, docs, one per feature);
  each shard returns as it finishes and its `blocker`/`major` findings start a fix atom
  immediately, while the other shards keep reviewing. Reviewers run the shard's `--group`
  tests, never `--all`. A fix is re-reviewed only on its own fix diff, one cycle.
- Never touch `/root/FundedBetBacktesting/` (read-only upstream data). Executors never push; only
  the master pushes after the gate and `trail check` pass.

## Files

| Path | Load when |
| --- | --- |
| `SKILL.md` | Once per session on trigger (this contract) |
| `references/protocol.md` | Once before first dispatch (phases 0–8, dispatch math, blocker routing) |
| `references/recon-brief.md` | Dispatching read-only recon agents (`≤ 1,500`-token budget) |
| `references/executor-brief.md` | Writing an atomic task brief (`≤ 500`-token report budget) |
| `references/reviewer-brief.md` | Dispatching a sharded wave reviewer |
| `references/ledger-and-reports.md` | Creating or updating `ledger.json`, `plan.tsv`, or reports |
| `scripts/plan_check.mjs` | Validating `plan.tsv` before dispatch (incl. optional `budget_s`) |
| `scripts/watch_run.mjs` | Supervising in-flight atoms: `HOLD` / `INTERVENE`, no transcript read |
| `scripts/review_shards.mjs` | Before Phase 6: partition the diff into review shards and route findings |
