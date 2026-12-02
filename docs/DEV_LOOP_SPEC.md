# Development loop and storage — design spec

> Status: **approved design, delivered** — rungs 1–3 are shipped and the P0-b
> gate is satisfied (P0-b delivered `382ca08`..`02554d5`; its registered verdict
> is `not_evaluable` for both hypotheses). This is a design spec, not a trading
> document; it makes no claim about any strategy or cohort.
>
> Owner: single-user operator. Scope: the trader-factor feature and the repo's local
> verification loop. Upstream data stays read-only.

## 1. Why now

Measured 2026-12-01 on the 11 GB host, base `3a74ee2`:

| Observation | Measured |
|---|---|
| `var/` total | 881 MB — **842 MB is `var/factors`** |
| `trader_tape_events.parquet` | **837 MB**, 15.5 M rows × 34 cols, Snappy |
| largest column | `transaction_hash` **406 MB (48 %)** — stored twice per fill |
| upstream tapes it is built from | 360 MB + 166 MB — **the cache is 1.6× its sources** |
| `tests/data` + `tests/api` wall time | **2m00s**, no single test > 2.6 s |
| API test setup cost | 1.3–2.6 s **per test** rebuilding the same artifacts |
| `pytest-xdist` | not installed |
| writer compression | hardcoded `snappy` in `backend/data/_parquet.py:33` |
| builder stages | one CLI, no sample/stage flags; full extraction on version change |
| leaderboard artifact | panic path after the v3 bump: cache miss falls back to a full in-memory compact over 15.5 M rows |

Two distinct costs: **disk** (one oversized cache) and **iteration** (repeated fixture
setup, full-cache scans, and all-or-nothing builder stages). Build time itself is
acceptable; the complaint this spec answers is iteration latency.

## 2. Design principles

1. **Full-data runs produce artifacts; sample runs drive iteration.** A structurally
   faithful sample (one month / bounded wallets) must exercise every code path the full
   cache does, so a dev loop never needs the 15.5 M-row cache.
2. **One expensive stage, cached by content.** Extraction (cache) is slow and rarely
   changes; derivation (panel → observations → fit) is what iteration touches. Never
   re-extract to change a factor.
3. **Verification cost scales with the change.** Touched-module → dependent-test mapping;
   session-scoped fixture artifacts; no test may read the real `var/` cache by default.
4. **No semantic change rides along.** Storage/format work must be byte-identical in
   logical content and is gated on a content-equality check, not a size target alone.
5. **The upstream tree stays untouched.** Only `var/` is generated and rebuildable.

## 3. Storage workstream (S)

### S1 — zstd parquet writer (rung 1, cheap)

- **Change:** `backend/data/_parquet.py::write_table` gains a `compression` parameter,
  default `zstd` level 3 (was hardcoded `snappy`). One call site plus the parameter.
- **Measured basis:** on a 3 M-row slice of the cache, zstd-3 gave 106.3 MB vs 174.6 MB
  Snappy (−39 %); zstd-9 was only −4 % better and twice as slow, so level 3 is chosen.
- **Acceptance:** a 3 M-row rewrite is ≥ 25 % smaller; every parquet consumer test stays
  green; a re-read of a rewritten artifact is logically identical (row count, column
  names/types, ordered checksum of a sampled key).
- **Not changed:** file layout, columns, semantics, data version.
- **Budget:** 900 s. **Risk:** none material; old Snappy files remain readable.

### S2 — prune the denormalised cache columns (rung 2)

- **Change, all in the event-cache projection only:**
  - drop `timestamp_utc` (derive ISO on read from `timestamp`);
  - replace the 66-char `transaction_hash` with a 64-bit fingerprint (keeps the
    deterministic tie-break; collisions are not a ordering concern at this scale) — or
    drop it entirely if the ordering audit proves `log_index`+`event_order` sufficient;
  - dictionary-encode `wallet`;
  - narrow `log_index` to int32.
- **Measured basis (3 M-row slice, zstd-3): 60.0 MB vs 174.6 MB Snappy baseline.** Scaled
  to the full cache: ~310 MB from 837 MB (−63 %); `var/` ~355 MB.
- **Acceptance:** a full rebuild produces a cache whose consumer outputs are logically
  identical (same rows after the projectors, same factor panel hash); all data-domain
  tests green; a documented one-time rebuild step (data version changes once).
- **Explicitly out:** changing what is computed; only representation changes.
- **Budget:** 1800 s (includes a full rebuild probe with `timeout` and peak-RSS report).
- **Risk:** one consumer may read `transaction_hash` or `timestamp_utc` directly; grep and
  adapt the projection before writing. Reviewer must confirm the tie-break argument.

### S3 — role-collapse fill form (deferred, not scheduled)

- One row per fill with maker/taker wallets instead of two role rows would halve the cache
  again (~150–180 MB) but touches every consumer and test. **Do not build** until a
  consumer needs the reduced form; recorded here so the option is not rediscovered.

## 4. Iteration workstream (D)

### D1 — session-scoped artifact fixtures (rung 1)

- **Change:** `tests/api` (and any `tests/data` module rebuilding factor artifacts per
  test) share one session-scoped, read-only artifact directory built once.
- **Acceptance:** `tests/data` + `tests/api` wall time ≤ 75 % of the measured 2m00s; no
  test gains a skip; tests remain order-independent (run the file twice, reverse order).
- **Budget:** 900 s.

### D2 — pytest-xdist (rung 1)

- **Change:** `pytest-xdist` as a dev dependency; `scripts/test_domains.sh` gains `--jobs N`
  (default 1 for artifact-writing runs, `auto` for read-only domains). Frontend/engine
  untouched.
- **Acceptance:** `--domain data --jobs auto` green twice consecutively; any test that
  writes a shared path is marked to run in a single worker; document the rule in
  `TESTING.md`.
- **Budget:** 900 s.

### D3 — make `--changed` correct and narrower (rung 1)

- **Change:** `--changed` diffs against `--since <ref>` (default `origin/master`) instead
  of `HEAD`; add `--module <path>` mapping one touched file to its dependent tests via
  `trail callers`; keep the existing domain mapping as the fallback.
- **Acceptance:** after a commit on a topic branch, `--changed` selects the touched
  domains (today it selects nothing); a unit test covers the ref resolution and the
  module→test mapping (tooling domain).
- **Budget:** 900 s.

### D4 — dev sample profile for the builders (rung 2)

- **Change:** `scripts/build_trader_factors.py` (and the research builders) gain
  `--sample-from`, `--sample-to`, `--max-wallets`; a sample build writes into
  `HTF_VAR=var/dev` so the real `var/factors` is untouched. No sample flag ⇒ today's
  behaviour, byte-identical.
- **Acceptance:** a one-month sample cache builds in **< 60 s** with bounded RSS; the
  panel, fit and leaderboards produced from it load through the API; a parity test shows
  the sample and full paths share every code branch that differs only by row count.
- **Budget:** 1800 s. **Risk:** sampling must not change window/settlement semantics;
  sample ranges are explicit arguments, never defaults.

### D5 — persist the observations intermediate and print stage timings (rung 2)

- **Change:** after the panel is built, persist the observation/design-matrix frame under
  `var/cache/factors/observations-<hash>.parquet`, keyed by `(data_version, panel hash)`;
  refitting reuses it. Builders gain `--timings` (per-stage wall/RSS) and
  `--stages events,panel,fit`.
- **Acceptance:** a second fit with unchanged panel skips observation construction and
  reproduces identical coefficients; `--timings` names the dominant stage; no artifact
  changes.
- **Budget:** 1500 s.

### D6 — dev artifact script + frontend fixture mode (rung 2, UI loop)

- **Change:** `scripts/build_dev_artifacts.sh` builds the sample from D4 into `var/dev`;
  `FactorsPage` supports a recorded JSON snapshot mode so UI work needs no backend.
- **Acceptance:** the dashboard renders the sample artifacts end to end; snapshot mode
  serves the page with the API stopped.
- **Budget:** 1200 s.

### D7 — one golden contract test module (rung 2, highest process value)

- **Change:** a single hand-derived fixture module covering the semantic contracts that
  rippled this run: naked sell, postponed fixture, half-published settlement, no-sell
  window, as-of boundary, conversion-class telemetry, and the null-vs-0.0 convention.
- **Acceptance:** intentionally reverting one semantic rule fails in this module first
  with a readable diff; the three ripple files (store, API point-in-time, leaderboard
  named-file) reference the same fixture values.
- **Budget:** 1200 s.

### D8 — `scripts/dev_check.sh` (rung 2)

- **Change:** touched paths → reverse dependencies (`trail callers`) → the minimal test
  set, run `-x -q --lf`.
- **Acceptance:** touching `tape.py` selects the factor tests and their dependents, not
  the full suite; exit code matches the subset's result.
- **Budget:** 600 s.

## 5. Sequencing (before P0-b)

| Rung | Atoms | Why first |
|---|---|---|
| 1 | S1, D1, D2, D3 | Cheap, no semantics, immediate loop wins |
| 2 | D4, D5, D7, D8 | Makes factor iteration seconds and semantics changes single-failure |
| 3 | D6, S2 | UI loop and the cache-size cut |
| Deferred | S3 | Only with a consumer need |

P0-b (the pre-registered walk-forward) started only after rungs 1–2 were merged
and the full gate was green, so the test it needs was cheap enough to iterate on
safely. That gate is now satisfied: rungs 1–3 shipped and P0-b is delivered
(`382ca08`..`02554d5`).

## 6. Verification and rollout

- Each atom: own commit, own domain test, `--all` before the wave merges; storage atoms
  additionally prove logical content equality.
- S1/S2 rebuild `var/` once; the data version changes once (an input/representation
  entered the hash) — this is expected, not a defect.
- Rollback: S1 is a parameter; S2 is a rebuild from the retained upstream tapes; D-atoms
  are additive flags/fixtures with defaults equal to current behaviour.

## 7. Non-goals

- No change to factor definitions, cohort rules, or research conclusions.
- No parallelising of artifact-producing builds (reproducibility wins).
- No touching `/root/FundedBetBacktesting/`; no shrinking upstream data.
- No new database engine: the feature store stays Parquet + DuckDB.
