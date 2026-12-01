# Session master — 2026-12-01 (orchestrator supervision)

> Records the supervision change to the `parallel` skill and the `defer` contract.
> `AGENTS.md` and `docs/BRIEF.md` remain authoritative; this file records what shipped, why,
> and what is deliberately left open.

## Goal

Give a `defer`-mode orchestrator real control over a running atom — budget it, notice when it is
slow or drifting, and correct it — **without** pulling the child's transcript into the master or
into a successor's prompt. The failure this answers: a factor-panel build ran for 80+ minutes at
8 GB while the master had no signal until it was killed, and the only fallback was to re-brief
from a full report.

## What shipped

- `plan.tsv` field 6 — optional `budget_s` (60–14 400 s), validated by `plan_check.mjs` as part
  of the plan schema. Absent budgets are still legal for a skeleton/docs atom; a dispatched
  implementation atom without one is a brief defect.
- `scripts/watch_run.mjs` — reads `ledger.json` plus the mtime/size of `reports/<task>.md` and
  prints `WATCH <run> HOLD|INTERVENE`, per-task `OK|OVERDUE|STALE|MISSING|STEERED`, and counts.
  `--json` for machine use, `--now` for tests, `--stale-s` and `--budget-s` for thresholds. It
  never opens a transcript: the verdict is derived from three bounded signals (elapsed, report
  mtime, and — at the master's discretion — `git status` for scope drift).
- `SKILL.md` — new **Supervision** section (budget defaults, `PROGRESS` checkpoints, watchdog,
  the intervention ladder, triggers, context hygiene) and a per-attempt model rule: attempt 1 is
  the pinned flash model; a second attempt may raise the model only with a narrower write set.
- `references/protocol.md` — new **Phase 3.5** with the signal table, the STEER → NARROW → SPLIT
  → ABANDON ladder recorded on the ledger, trigger thresholds, and a "must not" list. Dispatch
  now records `started`, `budget_s` and `model` on the ledger task. Phase 4 gained a routing row
  for "no blocker, but overdue / off-track"; Phase 7 gained `overdue atom` and `abandoned atom`
  as delay causes.
- `references/executor-brief.md` — `## Budget and checkpoints` block in the template,
  `PROGRESS` line format, a `## Steering` section, and `Do not` rules banning unbounded commands
  and authorizing heavy builds only with a named timeout, memory ceiling and artifact path.
- `references/recon-brief.md` — budget plus `SCOPE-GROWTH` (stop and re-partition instead of
  widening the read scope).
- `references/reviewer-brief.md` — budget plus a bounded `BLOCK` when the diff exceeds the brief.
- `references/ledger-and-reports.md` — supervision fields (`budget_s`, `model`, `attempt`,
  `verdict`, `steers`, `progress`), `PROGRESS`/`STEER` record formats, and `steered` as a task
  status.
- `AGENTS.md` §11 `defer` — an explicit clause that supervision (budgets, watchdog, steering,
  narrowing, splitting, abandoning) is orchestration, so it is allowed under `defer`, and that
  copying a child's transcript/report/diff into the master or a successor is forbidden.
- `.opencode/commands/parallel.md` — the `/parallel` invocation now tells the master to budget
  each atom, run the watchdog, and intervene on `INTERVENE`.
- `scripts/test_domains.sh --domain tooling` now runs the vendored skill tests
  (`test_plan_check.mjs`, `test_watch_run.mjs`) so the checker and watchdog are covered by the
  repo suite rather than only by manual runs.

## Verification

- `node .opencode/skills/parallel/scripts/test_plan_check.mjs` — 27/27 (5 new budget cases).
- `node .opencode/skills/parallel/scripts/test_watch_run.mjs` — 10/10 (hold, overdue, stale,
  missing, steered, plan override, ignored terminal statuses, `--json`, usage, help).
- `scripts/test_domains.sh --domain tooling --fast` — passed (node tests + `tests/tooling`).

## Deliberate limits

- The watchdog cannot kill a child: the `subagent` tool exposes no abort. Intervention is
  therefore a steer on the same `sessionID`, or a discard of the worktree/branch followed by a
  fresh, narrower atom. The ladder is ordered so the cheapest reversible action comes first.
- `watch_run.mjs` trusts the ledger's `started`/`budget_s`. A master that forgets to record them
  gets `OK` for a task that is actually stalled, which is why dispatch now requires all three
  fields.
- Budgets are wall-clock, not token or cost. Token control stays with the report caps
  (`≤ 1,500` recon, `≤ 500` executor) and the "no transcript" rule.

## Open

- Optional: have the executor's client write `PROGRESS` mechanically (a wrapper around long
  commands) instead of by instruction. Not needed while briefs are followed.
- Optional: a `--fail-on-intervene` exit code for CI-style gating; deliberately left out so the
  script stays advisory and the routing decision stays with the master.
