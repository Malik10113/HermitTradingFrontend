# Testing

How the suite is organized, which tests a change must run, and how to run them.

> The runner has landed. Use `scripts/test_domains.sh` for domain-scoped runs;
> `--changed` prints the mapping it used. Missing prerequisites and domains
> without tests are reported as blocked, not passed. The `e2e` domain is
> operator-gated on `HTF_E2E`: unset, it is reported `skipped` (never a pass,
> and `--all` still exits 0); `HTF_E2E=1` runs the Playwright suite.

## The protocol, in one rule

> **A change runs the tests of the domain it touches, plus every domain that
> depends on it. Nothing else.** The full suite is a pre-push / pre-merge ritual,
> not a per-edit tax.

The suite is split into seven **domains**. One script is the only supported
entry point for domain-scoped runs; it encodes the mapping so nobody has to
remember it.

```bash
scripts/test_domains.sh --changed
scripts/test_domains.sh --changed --fast
scripts/test_domains.sh --changed --since origin/master
scripts/test_domains.sh --group entry-filters
scripts/test_domains.sh --group entry-filters --fast
scripts/test_domains.sh --module backend/data/factors/tape.py
scripts/test_domains.sh --domain engine
scripts/test_domains.sh --domain data --jobs auto
scripts/test_domains.sh --all
scripts/test_domains.sh --all --with-stats             # include the stats_mc Monte Carlo gate
scripts/test_domains.sh --slice edge-stats --jobs auto # the stats_mc tail on its own
```

`--changed` diffs the merge-base of `--since` (default `origin/master`) and
`HEAD`, plus untracked files, so a change committed on a topic branch still
counts until it is pushed/merged. An unresolvable `--since` is a bad usage and
exits `2` (`cannot resolve --since ref: <ref>`); it is never reported as an
empty selection. Changed paths that belong to a feature group run that group;
the rest keep the domain mapping.

`--module <path>` selects the domains whose tests import that module (the path
becomes a dotted module name, e.g. `backend/data/factors/tape.py` →
`backend.data.factors.tape`, and `tests/` is scanned for it), then adds the
dependents. The output names the rule that fired: `module-import` when a test
imports the module, `domain-fallback` when none does and the owning glob
decides instead. If the path is owned by a feature group, the group wins and
the output says `rule: group`.

## Feature groups: the fast inner loop

A domain is the safety net, not the per-edit unit. `tests/groups.json` binds a
leaf feature's source files to the exact test files that cover it:

```json
{
  "schema": "test_groups_v1",
  "groups": {
    "entry-filters": {
      "owns": [
        "backend/data/copy_trade/entry_filter_contracts.py",
        "backend/data/copy_trade/entry_filters.py",
        "scripts/copy_trade_entry_filters.py"
      ],
      "tests": [
        "tests/data/test_copy_trade_entry_filter_contract.py",
        "tests/data/test_copy_trade_entry_filters.py",
        "tests/data/test_copy_trade_entry_filters_runner.py"
      ]
    }
  }
}
```

Then:

```bash
scripts/test_domains.sh --group entry-filters          # only those three files
scripts/test_domains.sh --group entry-filters --fast   # -x, skip @slow
scripts/test_domains.sh --changed                      # groups first, domains for the rest
```

Rules for groups:

- A group is a **leaf feature**, not a shared engine module. `sltp.py`,
  `model.py`, `backend/engine/`, and anything many features import stay
  ungrouped on purpose: their changes must run the domain.
- `--changed` and `--module` prefer a group and fall back to the normal domain
  mapping for every ungrouped path, so a mixed change still runs both.
- An unknown group, a group whose test file is missing, a duplicate path, or a
  path outside the repo is **blocked** (exit `2`), never a silent pass.
- `--all` ignores groups and remains the pre-push / pre-merge gate.
- The manifest is validated by the tooling suite; validate by hand with
  `python3 scripts/test_groups.py --file tests/groups.json validate`.
- Add a group only when its test set is small, fast, and genuinely covers the
  feature; a stale group that misses a test is a false-green risk.

`--jobs N|auto` forwards `-n N` / `-n auto` to pytest-xdist. With no `--jobs`,
**no `-n` flag is passed at all** — the default is the historical serial
behaviour, and `--jobs` never changes which tests are selected.

Both `--changed` and `--module` print the paths (or module) that drove the
selection and the resulting domains, and `nothing to run` is spelled out when
the selection is empty; an empty selection is never silently a pass.

`HTF_REPO_ROOT` overrides the checkout the runner maps and tests (default: the
script's own parent). It is test-only, so the harness tests can drive a
throwaway git repo; production runs do not set it.

`--changed` prints the mapping it used, so a surprising selection is visible
before the tests start. Exit codes are 0 (selected checks passed, only operator
skips, or no changed paths), 1 (a test failed), and 2 (invalid usage or a
selected check is blocked). The final summary lists
`passed=...; blocked=...; failed=...; skipped=...`; a `skipped` domain is never
a pass.

## Slices: run one part of the suite on its own

`tests/slices.json` splits **every** test file into one named slice. A file belongs to the first slice, in
manifest order, whose glob matches it. `scripts/test_slices.py check` fails if a file is unassigned or a slice
is empty, and `tests/tooling/test_test_slices.py` runs that check. A new test file therefore has to land in
a slice, usually through an existing glob.

```bash
scripts/test_domains.sh --list-slices                 # name, file count, what it covers
scripts/test_domains.sh --slice challenge --jobs auto
scripts/test_domains.sh --slice edge --slice edge-runs --fast
python3 scripts/test_slices.py files copy-trade       # the files a slice runs
```

| Slice | Covers |
|---|---|
| `edge-stats` | Statistical recovery and coverage tests of the copy-trade edge models. This is the slow tail; each coverage test fits 20 seeds. It is the slice that includes the `stats_mc` gate (see below). |
| `edge-runs`, `edge` | Copy-trade edge run drivers; the edge components. |
| `copy-trade` | Copy-trade studies, cohorts and pre-registrations. |
| `factors`, `microstructure`, `challenge`, `data-core` | The other `tests/data` areas. |
| `indicators`, `engine`, `api`, `tooling` | One slice per domain. |

Slices are for running a part of the suite on its own, for example in separate terminals or CI jobs. Domains
and `--changed` still decide what a change must run, and `--all` still runs everything.

### Why the suite was slow, and the fix

`tests/conftest.py` pins OpenBLAS, OMP and MKL to one thread, and Polars too under xdist, before numpy loads.
Under `-n auto`, every worker used to start one BLAS thread per core, which oversubscribed the machine on the
small vectors these tests use.
- The distortion fit took 5.8 s single-threaded but about 1,300 s per worker under xdist.
- On 2026-12-18 the full Python suite took 2,506 s on 6 cores before the fix.

`--jobs` now also passes `--dist worksteal`, so idle workers take queued tests and the multi-minute
`edge-stats` tests do not leave the other workers waiting at the end.

### Watchdog: per-test budgets and LLM diagnosis

`tests/_watchdog.py` (loaded by `tests/conftest.py`) gives every test a wall-clock budget:
- `@pytest.mark.timeout_s(N)` if the test has one;
- otherwise `HTF_TEST_SLOW_TIMEOUT_S` (default 1200 s) for `@pytest.mark.slow` tests;
- otherwise `HTF_TEST_TIMEOUT_S` (default 300 s). A value of 0 or less disables the budget.

When a test runs past its budget, the watchdog does three things:
1. It writes a bundle to `var/test_watchdog/<run id>/<test>.json`. The bundle holds the test id, the budget,
   the elapsed time, the interrupted stack and its locals, every thread's stack, the thread-pool environment
   variables and the git SHA.
2. It fails the test with `TestBudgetExceeded`, which names the bundle.
3. If the test is stuck in C code and the Python handler cannot run, a `faulthandler` backstop dumps the native
   stacks at twice the budget and ends the worker.

`scripts/test_domains.sh` prints a `== watchdog:` line when any bundle was written. Diagnosis is opt-in:

```bash
scripts/test_domains.sh --all --jobs auto --diagnose        # diagnose after the run
python3 scripts/diagnose_test_timeouts.py var/test_watchdog/<run id>   # or later, by hand
python3 scripts/diagnose_test_timeouts.py <dir> --dry-run   # write the prompts only
```

For each bundle, the diagnosis step:
- builds `<test>.prompt.md` from the bundle plus the repository source around each interrupted frame;
- runs `$HTF_TEST_DIAGNOSE_CMD`, by default
  `opencode run --archived -m claude-agent/haiku#high --agent recon`, a read-only agent;
- writes the answer to `<test>.diagnosis.md`. The answer has four parts: what the test was doing, the likely
  cause, the smallest fix with a file:line, and the confidence.

The prompt carries repository code to the LLM provider, so diagnosis never runs inside the test suite (tests stay
offline) and never edits files. Treat the result as a lead to verify, not a fix.

## Monte Carlo gate (`stats_mc`)

The planted-parameter Monte Carlo tests in `tests/data/test_edge_skill_bayes.py` and
`tests/data/test_edge_skill_bayes_exact.py` (coverage, heterogeneous null, `p_skilled`) carry the
`stats_mc` pytest marker. They fit many seeds each. Together they took about 2,700 of the suite's
3,228 CPU-seconds, so the runner keeps them out of the default loop:

| Invocation | Runs the `stats_mc` tests? |
|---|---|
| `--all`, `--domain`, `--group`, `--module`, `--changed` | No: `-m "not stats_mc"` |
| `--fast` with any of the above | No: `-m "not slow and not stats_mc"` |
| `--slice edge-stats` | Yes |
| `--with-stats` with any selection | Yes, everywhere |
| `--changed` touching `backend/data/copy_trade/edge/skill_bayes*.py` | Yes: an extra `== stats_mc gate` run, `-m stats_mc` on the skill_bayes test files (the data domain ran the rest) |
| `--changed` touching only `tests/data/test_edge_skill_bayes*.py` | Yes: the gate runs those files with no marker filter (the data domain does not own them) |
| `--changed --fast` | No: the gate prints `skipped under --fast` and counts as skipped |

Every domain and the gate print `== … took <N>s`, so a slow step shows up in the run output.

The 20,000-wallet binned-vs-exact parity runs twice: on a mu/tau sub-grid in the default gate (~13 s
per param), and on the full production grid under `stats_mc`
(`test_binned_posterior_matches_exact_on_20000_wallets_full_grid`, ~50 s per param).

Before merging anything that touches `skill_bayes` or its tests, run the gate:

```bash
scripts/test_domains.sh --slice edge-stats --jobs auto
scripts/test_domains.sh --all --with-stats
```

The target is `--all` finishing in 300 s or less on 6 cores without the stats tests. That target is
the design goal for this gate. Measured 2026-12-19 on the 6-core box: `--all --jobs auto` 195 s
(data 112, frontend 35, api 21, tooling 18, engine 6, indicators 3), down from 1032 s; the `stats_mc`
tests alone take ~550 s wall with `-n auto` (longest single test ~300 s).

## Minimal per-edit run: `scripts/dev_check.sh`

Groups are the first choice for a leaf feature; `dev_check.sh` is the
file-level fallback when no group covers the change.

Domain scoping is the floor; when only one module changed, run its own tests:

```bash
scripts/dev_check.sh backend/data/factors/tape.py
scripts/dev_check.sh --since origin/master
scripts/dev_check.sh --since origin/master tests/api/test_factors_api.py
```

File-level reverse dependencies, then one `uv run pytest <files…> -x -q --lf`.
For each touched `.py` file it takes the public symbols from
`trail skeleton --json`, asks `trail callers --json` for each and keeps the hits
under `tests/` (an ambiguous name is scoped to the file that defines it). The
dotted-module import scan (`backend/data/factors/tape.py` →
`backend.data.factors.tape`, plus `from <package> import …` users) is always
unioned in, so a test that merely imports the module is never lost. A touched
test file selects itself. Results are deduped; a bare directory is never passed
to pytest.

The default touched set is the merge-base diff of `--since` (default
`origin/master`) plus untracked files, exactly as `--changed` computes it. A
non-`.py` path, or a selection that resolves to no test file, delegates to
`scripts/test_domains.sh --module <path>`; if that also has nothing, the script
says `nothing to run` and exits `0`.

Exit codes: `0` all passed, nothing to run, or pytest `5` (no tests collected —
reported, never silently green); `1` a test failed; `2` bad usage, an
unresolvable `--since`, or `trail` missing/stale. A stale graph is an error, not
a reason to run the full suite.

Hooks (both test-only): `HTF_REPO_ROOT` overrides the checkout; `HTF_TRAIL_BIN`
points at another `trail` (a PATH shim works too), so the harness needs no real
graph.

## Domains

| Domain | Tests | Owns | Depends on |
|---|---|---|---|
| `frontend` | co-located `frontend/{src,dev}/**/*.test.ts(x)` | `frontend/src` | — |
| `data` | `tests/data` | `backend/data`, `scripts/build_bars.py`, `scripts/build_catalog.py` | — |
| `indicators` | `tests/indicators` | `backend/indicators` | data |
| `engine` | `tests/engine` | `backend/engine` | data, indicators |
| `api` | `tests/api` | `backend/api`, `backend/main.py` | data, indicators, engine |
| `e2e` | `frontend/e2e` | `frontend/src`, `backend` | frontend, api |
| `tooling` | `tests/tooling` | `scripts` | — |

Rules for the runner:

- Map every changed path to the most specific owning glob.
- Add every transitive dependent domain.
- Unknown paths go to `tooling` and are printed, never dropped.
- A selected domain with no tests is blocked; it cannot count as a passing check.
- An operator skip (e2e without `HTF_E2E=1`) is reported `skipped`; it is
  neither a pass nor a failure and leaves the exit code at 0.
- Parallelism is opt-in. With no `--jobs` the runner passes no `-n` flag, so
  every selected pytest domain runs serially. `--jobs N|auto` adds `-n N` /
  `-n auto` to every selected pytest domain, `data` included: its shared
  `var/` paths are session-scoped and memoised by data version, and the suite
  is proven xdist-safe by the twice-green acceptance run. `--jobs` changes
  scheduling only, never the selected domains.

## Dev artifacts and recorded snapshots

For dashboard work that does not need the full canonical `var/`, one script
builds structurally faithful sample artifacts and records what the pages read:

```bash
scripts/build_dev_artifacts.sh --sample-from 2025-01-01 --sample-to 2025-02-01
scripts/build_dev_artifacts.sh --sample-from 2025-01-01 --sample-to 2025-02-01 --record
scripts/build_dev_artifacts.sh --check
```

- **`var/dev` boundary.** The script exports `HTF_VAR=var/dev` and accepts a
  pre-set `HTF_VAR` only when it is unset, empty, or exactly `var/dev`; a
  subdirectory such as `var/dev/alt` is refused with exit 2 naming
  `HTF_VAR=var/dev`. The sample factor build and the
  monthly leaderboards write only under `var/dev/`; `var/dev/{lifecycle,
  settlement,instruments,raw}` are copied from the canonical `var/` once, when
  absent, and never written back. The canonical `var/` and the sibling data
  tree stay read-only. A bare `--sample-from`/`--sample-to` date means midnight
  UTC and the end is exclusive, so `2025-01-01 .. 2025-02-01` is exactly
  January 2025. `--max-wallets N` caps each checkpoint's cohort (useful
  for a fast build), and the factor stage prints `wall_s=` / `rss_mb=` with
  `--timings`.
- **`--record`** starts `HTF_VAR=var/dev HTF_PORT=8799 uv run uvicorn
  backend.main:app` on loopback, waits for `/api/health`, and writes exactly six
  paths into `var/dev/snapshots/`: `/api/meta`,
  `/api/factors/top-traders`, `/api/factors/top-traders/monthly`,
  `/api/factors/model`, `/api/factors/consensus`, and
  `/api/factors/traders/<top trader>`, plus `index.json`
  (`generated_at_utc`, `data_version`, `paths`). The server is killed on any
  exit (process group, including failures), and the run's single `mktemp`
  directory is removed on every exit path.
- **`--check`** first verifies the artifacts already under `var/dev` and only
  then starts the same server on 8799 to assert `/api/meta` is 200 and
  `/api/factors/top-traders` returns at least one trader. The artifact
  preflight requires `var/dev/snapshots/index.json` with at least six
  `/api/...` keys, each mapped file present and parsing as a non-empty JSON
  object or array; a missing index or file fails (exit 1) with a message naming
  `var/dev/snapshots` and the offending file, before the backend starts.
  `--check` alone verifies what already exists; pass `--record` to build and
  record first, in which case the freshly recorded tree is verified too.
  `HTF_REPO_ROOT` relocates the checkout the script operates on, and
  `HTF_DEV_CHECK_PREFLIGHT_ONLY=1` stops after the snapshot preflight without
  starting the server (the tooling tests use both against `tmp_path` trees).

### Snapshot mode in the dashboard

With a recording in place, open the app with `?snapshot=1` (Vite dev or preview
only; the production FastAPI server does not serve `/dev-snapshot/`):

- `frontend/src/api/snapshot.ts` reads `window.location.search` **at call
  time** (runtime-only, no `VITE_*` build flag) and answers every `request()`
  from `index.json`. Keys are full request paths with the query stripped, so
  `?as_of=...&metric=...` maps to the recorded path. A path that was not
  recorded throws `snapshot missing for <key>`; it never falls back to
  `/api`. `resetSnapshotCache()` drops the cached index and bodies.
- `frontend/dev/snapshotServerPlugin.ts` serves `/dev-snapshot/<file>` from
  `<repo>/var/dev/snapshots/` in both `vite` and `vite preview`, rejecting
  traversal and 404ing with JSON that names the recorder command. The recording
  lives under gitignored `var/`, never under `frontend/`. The dev server's
  `fs.allow` lists the frontend root plus `<repo>/var/dev/snapshots` only; the
  plugin resolves the recording itself and does not depend on `fs.allow`.
- `FactorsPage` shows a "Recorded snapshot" badge and disables the controls
  that would otherwise re-query (as-of, custom as-of, Apply, Refresh, metric,
  league, monthly cohort/active-only). Rendering is otherwise unchanged, and a
  trader whose profile was not recorded shows the normal error state.

Tests for this area (no build, no network, no `var/` writes):

```bash
cd frontend && npx vitest run src/api/snapshot.test.ts src/pages/FactorsPage.snapshot.test.tsx dev/snapshotServerPlugin.test.ts
uv run pytest tests/tooling -q
```

## Conventions

- Unit: Vitest for `frontend`; pytest for the Python domains.
- E2E: Playwright against a built app with real `var/` fixtures. The suite is
  `frontend/e2e/` (`testDir: "./e2e"` in `frontend/playwright.config.ts`);
  `tests/e2e/` is empty and is not the suite. The runner invokes it as
  `cd frontend && npx playwright test`. It drives the system Google Chrome
  (`channel: "chrome"`), so no browser download is needed at run time, but the
  runner's toolchain probe still expects `@playwright/test` and a Playwright
  browser cache. One-time setup, then build the frontend and start the app:

  ```bash
  cd frontend && npm i -D @playwright/test && npx playwright install --with-deps
  cd frontend && npm run build
  uv run uvicorn backend.main:app --host 127.0.0.1 --port 8788
  cd frontend && HTF_E2E=1 HTF_E2E_BASE_URL=http://127.0.0.1:8788 npx playwright test
  ```

  Run the whole domain through the runner with
  `HTF_E2E=1 scripts/test_domains.sh --domain e2e`. Without a reachable app the
  spec skips with a reason; it never silently passes. The runner reports e2e
  `skipped` when `HTF_E2E` is unset (a skip is never a pass; `--all` still exits
  0) and `blocked` when `HTF_E2E=1` but `@playwright/test` or the browser cache
  is missing.
- Golden fixtures: one indicator fixture per indicator, one deterministic
  backtest fixture with a known equity curve and trade count, and one fixture per
  execution profile (Frictionless = zero cost, Optimistic/Conservative/Stress =
  exact bps plus minimum absolute, Book = book walk, Book with stale/missing
  snapshot = Conservative fallback).
- Deterministic: seed anything random. A test that depends on wall-clock time
  is a bug.
- No network access. A test that needs the sibling data uses a checked-in
  fixture or skips with a reason.
- A test may not pass by mocking the thing under test.
- Missing data or a missing browser reports **skipped with a reason**, never a
  silent pass.
