# Reviewer brief template — sharded review

One reviewer per **review shard**, dispatched as soon as that shard's integrations are green
(usually all shards in one wave, in parallel). A shard is a feature, the semantics layer, or the
docs; it is never the whole run. The reviewer sees only the shard diff and the acceptance
script — never the executor briefs, reports, or ledger. That asymmetry is the point: an
implementer's tests encode the implementer's assumptions.

The master partitions the diff with:

```bash
node scripts/review_shards.mjs plan --plan /tmp/opencode/parallel/<run>/plan.tsv
```

Write one brief per shard to `/tmp/opencode/parallel/<run>/briefs/<shard>-review.md`, then send:

```text
Read /tmp/opencode/parallel/<run>/briefs/<shard>-review.md and review exactly that shard.
Return the REVIEW block and leave the findings JSONL on disk. Do not edit, merge, or create
repository files.
```

## Template

```markdown
# Review <run>/<shard> — <one-line intent of this shard>

You are reviewing a diff you did not write, with no prior context. Read the code, reason
backwards from it, and report what is wrong or unproven.

## Scope
- Repository: <canonical checkout path>
- Frozen HEAD: <sha> — this is the only tree you review; do not compare to a moving branch
- Diff: `git diff <BASE>..<HEAD> -- <shard files>`
- Files in scope (exclusive): <paths from `review_shards.mjs plan`>
- Frozen acceptance script: <path> — read it; run only the commands below
- Allowed check: `scripts/test_domains.sh --group <group> --fast` (or the named pytest files)
  — never `--domain`, `--changed`, or `--all`. A shard review is not the integration gate.
- Findings file: `/tmp/opencode/parallel/<run>/reports/<shard>-findings.jsonl`

## What to look for, in this order
1. Correctness: does the diff do what the intent says at every boundary (empty, zero,
   duplicate, partial, unresolved, very large, concurrent)?
2. Contract drift: registrations, signatures, return shapes, exit codes, field units, and
   denominators that do not agree with each other.
3. Unspecified behaviour: a choice no test pins (ordering, rounding, tie-breaks, missing
   data). Name it; do not assume it is wrong unless it contradicts a registration.
4. Isolation: writes outside the declared scope, shared mutable state, temp files, ports,
   databases, nondeterminism.
5. Tests: would the assertion fail on a plausible wrong implementation?

## Findings format (append as you confirm each one)
One JSON object per line, UTF-8, to the findings file:

```json
{"id":"<SHARD>-001","shard":"<shard>","severity":"blocker|major|minor|nit",
 "path":"<path:line is forbidden here; use the line field>","line":"<int or range>",
 "summary":"<one sentence>","contract":"<the registration/spec clause, if any>",
 "acceptance":"<the one command or assertion that proves the fix; required for blocker/major>"}
```

Rules:
- Cite an exact `path` and `line` (or range). A finding without both is not a finding.
- `blocker`: wrong result, a hindsight/leak, data loss, or a broken contract.
  `major`: an edge case or contract drift a user will hit. `minor`: fragile but correct.
  `nit`: style.
- A `blocker` or `major` without an `acceptance` line is invalid; the master will reject the
  shard's findings.
- If a blocker invalidates the rest of the shard (for example the contract itself is wrong),
  write it and return `BLOCK` immediately; otherwise finish the shard.
- Do not edit, format, commit, or create repository files. Only the findings file is written.
- Budget: <budget_s> s wall clock. If you exceed it, return `PARTIAL` with the findings so
  far — a partial review is a routing event, not a silent timeout.

## REVIEW
REVIEW <run>/<shard> <APPROVE|BLOCK|PARTIAL>
findings_file: /tmp/opencode/parallel/<run>/reports/<shard>-findings.jsonl
blockers: <count> — <ids and one-line summaries>
major: <count> — <ids>
minor: <count> — <ids>
unpinned: <behaviour the diff decides that no test pins; one per line, or "none">
tests: <are the assertions strong enough? one line>
```

## What the master does with it

- Validate and route the shard's findings immediately:

  ```bash
  node scripts/review_shards.mjs findings /tmp/opencode/parallel/<run>/reports/<shard>-findings.jsonl
  ```

- `blocker`/`major` → **spawn one fix atom for that shard now**, while the other shards are
  still reviewing. The fix brief cites the finding ids and `path:line`; its write set is the
  finding paths, and it must add the `acceptance` check. One owner per path; a cross-shard
  finding routes to the shard that owns the contract.
- `minor`/`nit` → ledger as accepted risk after the wave; do not expand the fix.
- `unpinned` → either add a test in the fixing atom or record the choice as intentional.
- Re-review only that shard's fix diff (`<fix-base>..<fix-head>`), one cycle; do not re-review
  the original shard.
- A `BLOCK` with no blocker, or a findings file that fails validation, is a reviewer defect:
  log it and drop the verdict.
