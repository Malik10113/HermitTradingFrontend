# Session master — 2026-12-02 — dev-loop rung 1

> Parallel-skill run `1201-2352`, base `82a9a22`, master, width 3 (cap 4).
> Objective: "implement next rung" = rung 1 of `docs/DEV_LOOP_SPEC.md` (S1, D1, D2, D3).

## Goal

Land the four rung-1 atoms of the dev-loop/storage spec: the zstd parquet
writer default (S1), session-scoped artifact fixtures (D1), pytest-xdist
(`--jobs`, D2), and a `--changed` that no longer false-greens after a commit
(D3), each with its own commit, domain gate, and acceptance measurement.

## What shipped

- `05296b9` **S1** — `backend/data/_parquet.py::write_table` takes keyword-only
  `compression="zstd"` / `compression_level=3` (callers untouched); new
  `tests/data/test__parquet.py` pins codec, round-trip, snappy escape hatch and
  an `HTF_SLOW` 3 M-row size gate (zstd ≈ 0.68× snappy).
- `f785b53` **D1** — factor artifacts are built once per session
  (`reuse_or_build` memo + snapshot store) and materialised per test; fixture
  names unchanged; the five highest-rebuild consumers converted.
- `05a953f` **D2+D3** — `scripts/test_domains.sh`: `--changed` now diffs
  against `git merge-base <since>` (default `origin/master`, `--since` flag),
  `--module <path>` maps a touched file to importing test domains with a
  visible rule + fallback, `HTF_REPO_ROOT` enables testing against tmp repos,
  `--jobs N|auto` passes `-n` to pytest (default: no flag, byte-identical);
  pytest-xdist 3.8.0 locked as a dev dependency; TESTING.md documents it all;
  `tests/tooling` pins the topic-branch regression (old trunk: exit 0,
  "nothing to run").
- `0db95fe` — xdist cross-file fix: the memo snapshots artifacts into a session
  store, so a caller corrupting its own `var/` cannot poison later hits.
- `e489e17` — the session factor build now actually hits the version-keyed memo
  (VAR_DIR-relative lifecycle inputs materialised at the same relative layout
  per test); pin test counts builder invocations (0 served / 1 on rewritten
  input) and failed on the pre-fix trunk.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| D2+D3 as one atom, one owner of `scripts/test_domains.sh` | plan_check R3 enforces disjoint write sets across **all** waves, so "sequence D2 after D3" is not expressible | Two colliding worktrees (Tier C) |
| Merge-base two-dot diff, never three-dot | three-dot misses the uncommitted edit that is the normal loop | `<ref>...HEAD` |
| Per-test copies of VAR_DIR-placed inputs instead of widening the memo key | preserves the data-version gate semantics exactly | Keying the memo on params only |
| Old Snappy artifacts stay as-is; no `var/` rewrite in this rung | S1 is a writer change; the 837 MB cache is written by the DuckDB COPY at `backend/data/factors/tape.py:647` (S2/rung 3), **not** by `write_table` | Rewriting `var/` now (data version churn for ~40 % of the cache alone) |

## What was measured

- `scripts/test_domains.sh --all`: 193.1 s (base) → 165.3 s (HEAD), green; e2e
  skipped both times (no browser fixture).
- Serial `pytest tests/data tests/api`, interleaved same-box (load ≈ 4):
  base 132.5/145.8 s vs HEAD 96.4 s (**−27 %**, ≤ 75 % of same-box base).
  Against the spec's own 2m00s figure (measured under load) HEAD is 80 %, so
  D1's letter target is met only on the same-box baseline — recorded honestly.
- xdist (`-n auto`) data+api: **24–35 s**, 448 passed, 2 skipped; twice-green
  via `scripts/test_domains.sh --domain data --jobs auto`.
- zstd size gate: 29-col pinned 3 M-row frame, zstd ≈ 0.68× snappy, logical
  equality after re-read (HTF_SLOW-gated).
- Worktree xdist runs measured during the wave were load-inflated; only the
  post-merge numbers above are authoritative.

## Open questions

- The reviewer's minors are recorded as accepted risk in the run ledger
  (`/tmp/opencode/parallel/1201-2352/ledger.json`): dead `map_changed()`
  (`scripts/test_domains.sh:169`), unquoted path iteration (`:341`), substring
  module matching (`:194`), `compression_level` silently ignored for non-zstd
  codecs (`backend/data/_parquet.py`), `--jobs`/`--since` flag combinations
  unpinned. Answer: fold into the rung-2 atoms (D4/D5) rather than a dedicated
  cleanup.
- `--jobs auto` on the `api` domain is exercised only via the combined runs;
  `tests/api/test_api_filters.py:562` writes the real `var/` through the app
  lifespan. Needs a pin before `--jobs auto` becomes the api default.
- D1's serial target vs the spec's 2m00s figure depends on box load; the
  honest fast path is xdist, which is now twice-proven.

## Next step

Rung 2 (D4 dev sample profile, D5 persisted observations, D7 golden contract
module, D8 `dev_check.sh`) — the P0-b gate needs rungs 1–2 green, and rung 1
is now merged. Start it in a fresh session.
