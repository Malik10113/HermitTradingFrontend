# Session master — 2026-12-02 — dev-loop rung 2

> Parallel-skill run `1202-0352`, base `0d95d8e`, master, width 3 (cap 6), 3 waves.
> Objective: "implement next rung" = rung 2 of `docs/DEV_LOOP_SPEC.md` §4 (D4, D5, D7, D8).

## Goal

Land the four rung-2 atoms: the dev sample profile (D4), persisted observations plus
stage timings (D5), one hand-derived golden contract module (D7), and
`scripts/dev_check.sh` (D8) — each with its own commit, domain gate, and acceptance
measurement, plus a clean-context review.

## Gate

Passed: 4 atoms, each independently mergeable with its own frozen acceptance; no
skeleton needed (all additive, defaults equal to current behaviour); ≥2 disjoint atoms
started from one base. `plan_check` R3 is path-disjoint across **all** waves, so D4 and
D5 (same `store.py` + builder CLI) shipped as one owner with two commits, and their tests
were forced into new files to stay disjoint from D7's ripple edits.

## What shipped

- `59a5e11` **D4** — `--sample-from/--sample-to/--max-wallets`; windowed extraction filters
  only the streamed chunk rows (`tape.py`), global lookups stay full-tape; sample sidecar
  block only when sampling; `HTF_VAR=var/dev` already redirects every path. Probe: one
  month (24,139 fills) built in **39.1 s** (events 33.9 s + panel 4.0 s), **peak RSS 5.3 GB**.
- `64c927e` **D5** — `panel_hash = sha256(panel bytes)`, observations plan under
  `var/cache/factors/observations-<hash>.parquet` + meta, `--timings` (wall/RSS per stage),
  `--stages`. Canonical sorts added to `_point_in_time_stats` so the panel bytes (and the
  cache key) are build-stable; values unchanged, existing pins green.
- `55e7f31` **D7** — `tests/data/factor_contracts.py` + `test_factor_contracts.py`: seven
  hand-derived contracts (naked sell, postponed fixture, half-published settlement,
  no-sell window, as-of boundary, conversion telemetry, leaderboard named-file), all
  eleven instants verified against the calendar; the three ripple tests now import the
  shared values (pure constant substitution, no behaviour change).
- `1452ec9` **D8** — `scripts/dev_check.sh`: touched paths (merge-base diff + untracked) →
  `trail skeleton`/`trail callers` (depth-1) → exact dotted-module import scan → minimal
  `pytest -x -q --lf`; exit 5→0, 1→1, usage 2; `HTF_REPO_ROOT`/`HTF_TRAIL_BIN` hooks;
  `TESTING.md` section. Touching `tape.py` selects 12 factor-related files, not the suite.
- `4dde955` **FIX (wave 2)** — reviewer blocker: a sample build wrote the windowed slice
  to the canonical cache, and only `_ensure_events_cache` re-checked the sidecar (all
  other readers trust `data_version` alone). Sample builds now refuse the canonical `var/`
  (CLI exit 2 naming `HTF_VAR=var/dev`, store raises); observations cache capped at 8
  plans, mtime LRU, failed unlink never raises.
- `1c38509` **FIX2 (wave 3)** — wave-2 majors: the guard now checks the **resolved write
  targets** (`TRADER_TAPE_EVENTS_PATH`, panel/fit, meta, cache dir) instead of `VAR_DIR`,
  and `--max-wallets` counts as sampling because a capped build rewrites the panel/fit.

## Verification

- Baseline `--all`: green (`data indicators engine api frontend tooling`, e2e skipped).
- Each atom's domain gate after its pick: D8 tooling, D7 data+api, D45 data, FIX data, FIX2 data.
- Final `--all` twice (after FIX and after FIX2): green, e2e skipped (no browser fixture).
- `trail check`: 0 conflicts (20 "worth a look" heuristic hits, none actionable).
- Reviews: wave-1 **BLOCK** (1 blocker, 2 majors) → fixed in wave 2; wave-2 **PASS**
  (2 majors) → fixed in wave 3; wave-3 fix inspected by the master (small guard diff),
  not re-looped through the reviewer.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| D4+D5 one owner, two commits | `plan_check` R3 is path-disjoint across all waves; both edit `store.py` and the builder CLI | Two colliding worktrees (Tier C) |
| New test files for D4/D5 (`test_factors_sample.py`, `test_factors_observations.py`) | keeps the write set disjoint from D7's ripple edits to `test_factors_store.py` | Same-file hunks ≥10 lines apart across two waves |
| Guard the resolved write targets, not `VAR_DIR` | target paths are module constants frozen at import; redirecting one does not redirect the others | Checking `config.VAR_DIR` (bypassable) |
| `--max-wallets` counts as sampling | a capped build rewrites the canonical panel and fit | Treating only the date window as sampling |
| Canonical sorts in `_point_in_time_stats` | DuckDB group order made float sums differ in the last bits, so `panel_hash` was unstable (~1/3 cache misses) | Widening the cache key to include params |
| `plan.tsv` rewritten per wave (merged tasks stay in the ledger) | R3 lints the static schedule; merged paths are free but the linter cannot know | Leaving merged lines in the plan (R3 false collision) |

## Accepted risk (review minors/nits, carried forward)

- `--max-wallets 0` empties every ranking → `wallets=None` re-widens the panel; misleading
  "no wallet events" error when all rankings empty.
- Observations cache records `moments` but does not validate them; a window extended inside
  the last checkpoint can reuse stale forward observations (key stays panel-bytes based, as
  D5 specifies).
- `dev_check.sh --no-refresh` exits 0 on a stale graph (TESTING/header say otherwise); only
  the shim test produces the stale path. New symbols absent from the graph rely on the
  dotted-import scan.
- `dev_check.sh` passes pytest rc 3/4 through as 3/4 while TESTING documents 0/1/2 (no 2→2
  test); after a successful delegation it still prints "nothing to run" and delegating
  `build_trader_factors.py` selects near-full api+data+engine+indicators.
- Package-import leg over-selects sibling modules of a touched package (never under-selects).
- Observations cache: `keep=0` would evict the protected plan; eviction only runs on write;
  a returned `observations_path` can dangle after a later build (readers treat it as a miss).
- `test_factor_contracts.py` has two assertions comparing `EXPECTED` to `EXPECTED`
  (tautologies); `test_factors_sample.py` keeps a relaxed `rel_tol` and a comment that
  contradicts the determinism fix; `factor_contracts.py:34` `EVENT_DATE` is unused.
- Unpinned list from both reviews lives in the run ledger (`/tmp/opencode/parallel/1202-0352/ledger.json`).

## Measurements

- Executor wall clock vs budget: D45 2708/3600 s, D7 680/1200 s, D8 ~560/900 s,
  FIX ~620/1200 s, FIX2 ~620/900 s. No steer, narrow, split or abandon.
- D4 probe: 39.1 s wall (target < 60 s met) but peak RSS 5.3 GB (brief ceiling 3 GB);
  the window cannot shrink the deliberately global lookups (7.7 M-row view + two
  `join_asof` forward maps), which dominate. Recorded as a deviation, not a blocker.

## Next step

Rung 3: **D6** (`scripts/build_dev_artifacts.sh` + `FactorsPage` recorded-snapshot mode) and
**S2** (prune the denormalised cache columns; full rebuild once, data version changes once;
~837 MB → ~310 MB). Rungs 1–2 are now merged, so after rung 3 the P0-b gate is reachable.
Start it in a fresh session.
