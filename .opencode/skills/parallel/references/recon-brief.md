# Recon brief template

One file per read-only recon agent, written by the master before dispatch, stored at
`/tmp/opencode/parallel/<run>/briefs/<recon-id>.md`. Recon agents run on `agent: recon`
(`opencode-go/deepseek-v4.1-flash#high`; `claude-agent/haiku#high` when the master runs on
`claude-agent`).

Partition recon scopes before dispatch so no two recon agents inspect overlapping directories,
modules, or upstream subsystems. Do not dispatch recon for areas already covered by `trail` or an
earlier recon report in the same session.

Write the brief to disk, then send:

```text
Read /tmp/opencode/parallel/<run>/briefs/<recon-id>.md and investigate only that scope.
Write extended notes to the report file on disk and return only the RECON block (≤ 1,500 tokens).
```

## Template

```markdown
# Recon <F1-R1> — <one-sentence investigation objective>

You are a read-only recon agent for feature <F1 "intent">. Investigate only the assigned scope.

## Scope
- Assigned paths / symbols (exclusive):
  - <path or directory>
- Out of scope (owned by other recon agents — do not read):
  - <paths owned by F1-R2, F2-R1, etc.>
- Extended notes file (write detailed notes/traces here, NOT in your final message):
  `/tmp/opencode/parallel/<run>/reports/<recon-id>-notes.md`

## Rules
- Read-only: do not edit repository files, commit, or mutate databases. (You may write only your
  extended notes file under `/tmp/opencode/parallel/<run>/reports/`.)
- Use `trail ask`, `trail grep`, `trail skeleton`, and `trail callers` first before reading source
  files at exact `file:line` spans.
- Never paste full-file dumps or large code blocks into your response.
- Return **at most 1,500 tokens** in your final message. Include detailed evidence only for actual
  findings or defects.
- Budget: <budget_s> s wall clock. Append `PROGRESS <epoch_s> scope=<done step> next=<next step>`
  to your notes file after each completed step so the master can see liveness without reading
  your transcript.
- Scope growth: if answering needs a file or subsystem outside the assigned scope, stop and
  return `RECON <id> SCOPE-GROWTH` naming the path and why. Do not widen your own scope; the
  master re-partitions.

## RECON
End your final message with **only** this block (≤ 1,500 tokens total):

RECON <F1-R1> <DONE|BLOCKED|SCOPE-GROWTH>
notes_file: /tmp/opencode/parallel/<run>/reports/<recon-id>-notes.md
files_and_symbols:
- <path:line-range> — `<symbol>`: <1-line role>
existing_vs_missing:
- existing: <what is already implemented, with exact path:line>
- missing: <what is missing or broken, with exact path:line and concise evidence>
dependencies:
- <internal or upstream module/schema dependency, with exact path:line>
recommended_changes:
- <candidate atom>: <target path#symbol> — <concise change required>
acceptance_tests:
- <exact domain command or pytest/vitest target and what it must assert>
```

## Rules for the master

- Check the ledger's `recon_scopes` map before creating a brief: two recon agents must never
  investigate overlapping areas (including upstream reference repos such as
  `/root/FundedBetBacktesting/`).
- Read the returned `RECON` block to populate `plan.tsv` and executor briefs (citing the exact
  `path:line` references). Open the on-disk `notes_file` or raw source files only if a specific
  contract question remains unresolved.
- `SCOPE-GROWTH` is a routing event, not a failure: re-partition the scopes and dispatch a new
  recon atom for the uncovered path. Do not ask the same agent to read outside its scope.
