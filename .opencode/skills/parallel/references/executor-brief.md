# Executor brief template

One file per atomic task, written by the master before dispatch, stored at
`/tmp/opencode/parallel/<run>/briefs/<task-id>.md`. The dispatch prompt is only a pointer
to this file. Fill every field; an empty field means the task is not atomic yet.

Write the brief to `/tmp/opencode/parallel/<run>/briefs/<task-id>.md` first, then send:

```text
Read /tmp/opencode/parallel/<run>/briefs/<task-id>.md and execute it exactly.
Write detailed notes to /tmp/opencode/parallel/<run>/reports/<task-id>.md and return only the REPORT block (≤ 500 tokens). Do not edit outside your worktree.
```

```markdown
# Task <F1-E2> — <one-sentence intent>

You are an executor for feature <F1 "intent">. Work only inside the boundary below.

## Boundary
- Worktree: <absolute path>            (created by master, detached HEAD at <SKELETON sha>)
- Branch: pll/<run>/<F1-E2>            — your first command: `git switch -c pll/<run>/<F1-E2>`
- Bootstrap: fixtures <paths already copied read-only>; env <file>; PORT <n>; DB <path>
- Report file (for detailed notes): `/tmp/opencode/parallel/<run>/reports/<F1-E2>.md`
- Write set (allowed, exclusive):
  - <path>#<symbol or line range>
  - <path2>
- Test scope (exclusive): domain <data|indicators|engine|api|frontend|e2e|tooling>; command
  `scripts/test_domains.sh --domain <domain> [--fast]` (or the narrower single-file command
  in step 3). Never `--all` or `--changed`.
- Read-only (do not modify): <paths>
- Forbidden: any path outside the worktree (except your report file under `/tmp/opencode/parallel/<run>/reports/`);
  `var/`; `.trail/`; `.venv/`; `node_modules/`; `/root/FundedBetBacktesting/`; other worktrees;
  `git push`, `git tag`, `git rebase`, `git reset --hard` outside your own branch.

## Budget and checkpoints
- Wall-clock budget: <budget_s> s (hard). At 80% of it, stop adding work: finish the current
  step, commit if the change is green, and report `PARTIAL` with what remains.
- Report file: `/tmp/opencode/parallel/<run>/reports/<F1-E2>.md`. Before every command you expect
  to run longer than 60 s, and after every completed step, append one line:
  `PROGRESS <epoch_s> phase=<read|change|test|commit|report> last=<command or file> next=<single next action>`
- Any command that can run long must be bounded in the command itself (`timeout 120 …`), never
  left unbounded. A full-dataset build, migration, or install is allowed only if this brief names
  it, its timeout, and the artifact it may write; otherwise report `BLOCKED kind=brief-defect` and
  stop.
- If a command exceeds its `timeout` twice, or peak memory exceeds the brief's ceiling, stop and
  report `BLOCKED` with the command, the timeout used, and the measured peak. Do not retry a
  third time and do not redesign the task.

## Context you need (self-contained)
- Base commit: <BASE>
- Skeleton: merged at <SKELETON sha>; signatures are frozen. If your work needs a different
  signature, report `BLOCKER kind=missing-contract` and stop — do not edit the signature.
- Relevant existing code: <path:lines, 1-3 bullets on how it works today>
- Contract you must honor: <signature / type / schema / CLI shape, verbatim>
- Predecessor: <task id and commit already merged, or "none">

## Work
0. Confirm the skeleton imports and your write set is the only thing you change.
1. Read the files in the write set at the referenced line spans.
2. <Specific change, in 1–4 steps. No design decisions left open.>
3. Run exactly: `scripts/test_domains.sh --domain <domain> [--fast]` (or the narrower
   single-file command named here). Never `--all` and never `--changed`: one widens the scope
   past your atom, the other selects nothing after your commit.
   Expected: <exact expected output or assertion, e.g. "OK" with N tests, or specific
   new test name passing>
4. Stage exactly the write set by path (`git add <path> …`), never `git add -A`;
   `git status --porcelain` must show only write-set paths before you commit.
5. Commit once, message: `<type>(<scope>): <summary>`
6. Write any detailed implementation notes or command outputs to
   `/tmp/opencode/parallel/<run>/reports/<F1-E2>.md`.

## Do not
- Do not fix unrelated failures, refactor beyond the write set, reformat untouched code,
  add dependencies, or change public signatures not listed in the contract.
- Do not amend, squash into other commits, or create more than one commit.
- Do not push. Do not start another subagent (the tool does not exist for you).
- Do not write outside the write set, including "temporary" scratch files in the repository;
  scratch belongs under your report directory or `/tmp/opencode/`.
- Do not run an unbounded command. A build, benchmark, migration or install without an explicit
  budget and `timeout` in this brief is out of scope; report `BLOCKED kind=brief-defect`.

## Steering
The master may send you a short `STEER` message in this same session. It names a fact, the
unchanged boundary, and one next action. Apply it literally, keep your existing context, and do
not re-explain your prior work. If the steer conflicts with the write set or the acceptance
command, reply `BLOCKED kind=brief-defect` with the conflict in one line instead of choosing a
side.

## REPORT
Your final message to the master must contain **only** this block and must stay **under 500
tokens** (≤ 150 words after the header line) unless a blocker requires explanation:

REPORT <F1-E2> <DONE|BLOCKED|PARTIAL> <commit-sha|-> 
files: <comma-separated paths, with line ranges>
check: <command> -> <pass/fail + key line of output>
report_file: /tmp/opencode/parallel/<run>/reports/<F1-E2>.md
elapsed_s: <wall clock you spent, and the budget you were given>
deviations: <none | what you changed vs the brief and why>
blocker: <none | kind: brief-defect|missing-contract|collision|external|test-failure;
          what is missing, from whom, and what you would need to finish>
risk: <none | the one thing most likely to break later>

Never report DONE without a commit and a passing check. Do not paste diffs or full test logs
into your reply; put them in `report_file`.
```

## Rules for the brief author

- The write set is contractual. Two in-flight briefs may not share a path; same-file atoms
  must name disjoint symbols and a fixed hunk order.
- Cite the skeleton commit in every brief and treat signatures as frozen. A needed signature
  change is a `missing-contract` blocker, not an edit by the executor.
- Declare the bootstrap (fixtures, env, port, database) explicitly. Two executors must never
  share a writable database or a port; a worktree without its fixtures produces failures
  that look like bad atoms.
- Every acceptance check must be runnable in the worktree as written, with absolute or
  repo-relative paths that exist after `git switch -c` and the bootstrap.
- Scope verification per task: only the domains the write set touches. `--all` is the master's
  pre-merge gate, and `--changed` is wrong here because it diffs against `HEAD` and selects
  nothing after the executor commits.
- If the task needs data under `var/`, say how to materialize it read-only; do not let the
  executor write to the real store.
- If you cannot state the contract verbatim, the task is not atomic: land the skeleton or a
  spine change first.
- One commit per brief. If the change needs two commits, it is two briefs or a sequence.
- A `skip` or `nothing to run` from the domain runner is not a passing check: bootstrap the
  missing dependency (or say why it cannot be bootstrapped) or the executor must report
  `BLOCKED`, never `DONE`.
- Every brief carries a `## Budget and checkpoints` block with a `budget_s` no larger than the
  plan's, the report-file path, and an explicit ceiling for memory if the task can build an
  artifact. A brief that authorizes a heavy command names its `timeout`, its expected peak RSS,
  and the exact artifact path it may write; otherwise the executor must refuse it.
- Never let an executor diagnose an unbounded production build by trial and error. If a build is
  suspected of exceeding the budget, the brief asks for a bounded probe (`timeout 60`, one
  measurement) and a `BLOCKED` report, not a full run.
- Never put README or docs in a facade atom's write set. An atom that imports three or more
  other atoms is a wave-2 facade; docs are an import-free wave-1 atom of their own.
- Say "stage by path, never `git add -A`" in every brief. The usual contamination is
  `__pycache__/`, build output, or an editor swap file: a real executor committed `.pyc`
  files on the first try and had to rebuild the commit.
