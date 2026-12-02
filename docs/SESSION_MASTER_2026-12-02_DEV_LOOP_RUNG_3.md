# Session master — 2026-12-02 — dev-loop rung 3

> Parallel-skill run `1202-1020`, base `88210f4`, master, width 2 (cap 6), 2 waves plus two
> verification atoms. Objective: "implement the next rung" = rung 3 of `docs/DEV_LOOP_SPEC.md`
> §3/§4: **S2** (cache column prune) and **D6** (dev artifacts + recorded-snapshot mode).

## Gate

Passed: two independently mergeable atoms (backend data vs frontend/scripts), no skeleton
(additive/representation-only, defaults equal to current behaviour), both start from one base,
domain harnesses frozen. Two recon agents with disjoint scopes (`backend/data`+`tests/data` vs
`frontend`+`scripts`), ≤ 1,500-token reports; notes on disk under
`/tmp/opencode/parallel/1202-1020/reports/`.

## What shipped

- `232cadb` **S2** — event cache pruned: on-disk `_CACHE_COLUMNS` split from the logical
  `_EVENT_COLUMNS`; `timestamp_utc` derived on read; `transaction_hash` replaced by an
  **order-preserving** `tx_fingerprint: UInt64` (top 64 bits of the lowercase hex, so row order and
  every downstream value are unchanged); `wallet` dictionary-encoded; `log_index` Int32;
  `FACTOR_BUILDER_VERSION=trader_factors_v2`. Cache 876,745,439 → **494,567,790 B (−43.6 %)**,
  15,527,630 rows; `var/factors` 500,425,399 B. Full rebuild 359.8 s, peak 7.85 GiB; leaderboards
  181 s; data version `sha256:88d91433…3499` (was `a40267d9…`), shared by fit/leaderboards/observations.
- `347700b` **FIX-GUARD** — the S2-era guard (`1c38509`) refused the documented `HTF_VAR=var/dev`
  because it sits under canonical `var/`; canonicality is now decided against the four canonical
  artifacts plus `var/cache/factors`, not the `var/` prefix. Regression test added.
- `ac0feea` **D6** — `scripts/build_dev_artifacts.sh` (explicit sample window, `var/dev` seed,
  factor + leaderboard builds, `--record` of six `/api` bodies, `--check`); runtime
  `?snapshot=1` client mode (`frontend/src/api/snapshot.ts`), Vite `/dev-snapshot` middleware,
  "Recorded snapshot" badge with as-of/metric/league controls disabled; tooling tests; TESTING.md.
- `30615fa` **S2-FIX** (review) — fixture hashes are now real 66-char hex (fingerprints non-null,
  sort-order parity actually exercised); streamed artifact pins dictionary `wallet`, INT32
  `log_index`, INT64 `tx_fingerprint`, no dropped columns; `normalise_event_frame` no longer
  inflates prepared Categorical frames to Utf8 (5.6 → 8.0 MB on 200k rows); DATA_REGISTER rewritten
  to measured numbers.
- `09015c2` **D6-FIX** (review) — `--check` verifies the snapshot index and six bodies before
  starting the server; one temp dir with a trap; `HTF_VAR=var/dev/<subdir>` rejected; Vite
  `fs.allow` narrowed to the frontend root + `var/dev/snapshots`.
- `fe11093` — docstring clarity + a trail learning (panel floats are not bit-stable;
  `panel_hash` moves run to run).

## Verification

- Baseline and final `scripts/test_domains.sh --all`: green (`data indicators engine api frontend
  tooling`; `e2e` skipped, no browser fixture). Per-atom gates: data, frontend, tooling.
- Live D6 acceptance on the merged tree (`V-D6`): sample window 2025-01-01..02-01 → 139.3 s,
  peak 5.07 GiB, tape 146,186 rows, panel 170 rows, six recorded `/api` paths, `--check` `ok`;
  canonical `var/factors` byte-identical during the sample run.
- Canonical one-time rebuild (`V-S2`): cache 494.6 MB / 15,527,630 rows / new data version;
  events cache byte-identical to a fresh merged-tree build; panel max |Δ| 6.99e-10 and fit
  coefficients ≤ 8.3e-13 vs a fresh baseline (run-to-run float drift, see learning); leaderboards
  re-run byte-identical.
- Review: one clean-context reviewer, verdict **PASS** (2 major, 6 minor, 4 nit); both majors and
  four minors fixed in wave 2; remaining minors/nits accepted below.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Order-preserving fingerprint = top 64 bits of the hex | keeps `_EVENT_SORT_COLUMNS` order, so panel/fit/leaderboards values cannot move | hash-to-int (would reorder ties and shift values) |
| `_EVENT_COLUMNS` kept as the logical contract; pruned set is the on-disk one | one normaliser at cache reads; compute/store/leaderboards unchanged | rewriting every consumer projection |
| Cache gate tests `_CACHE_COLUMNS` | a pruned cache is usable, a v1-shaped one misses | testing the logical set (would force re-extraction every run) |
| Guard canonicality = canonical artifact paths | `var/dev` is the documented dev tree; prefix matching refused it | hardcoding `var/dev` as the only exception |
| Snapshot mode = runtime `?snapshot=1`, index keyed by query-stripped `/api` path, filters frozen | no `VITE_*` in the public bundle, no invented re-query labels | full path+query keying (profile blow-up) |
| Snapshot files under `var/dev/snapshots` + Vite middleware | generated state stays under `var/` | `frontend/public/` (state outside `var/`) |
| Two fix atoms rather than re-review | protocol: one review cycle per wave; fixes routed by feature | looping the reviewer |

## Accepted risk (review minors/nits, carried forward)

- Snapshot mode keeps trader rows clickable; the 49 unrecorded wallets show the normal error state
  (`snapshot missing for /api/factors/traders/<wallet>`), by design.
- `frontend/dev/snapshotServerPlugin.ts` traversal safety rests on the single-name filter; the two
  post-join checks are tautological nits.
- `store.py` canonical guard hardcodes the four artifact relpaths; a renamed canonical artifact
  would silently stop being guarded.
- `read_event_cache` asked for `timestamp_utc` alone returns `read_parquet(columns=[])` → 0 rows.
- `tx_fingerprint` ties on the first 16 hex chars are untested beyond today's 5.57 M hashes; order
  would fall through to role/wallet.
- Unpinned from the review: v1-shaped cache rejection (generic schema test only), non-hex/short/
  uppercase hash parity, `is_canonical_write_target` accepting arbitrary `var/<other>`,
  recorder server-group kill under SIGKILL, plugin default root outside a `frontend/` root,
  `maybeSnapshot` intercepting non-GET, v1→v2 numeric equality on the real tape (fixture-level).
- Known pre-existing: panel floats drift ~7e-10 between identical builds, so `panel_hash` (file
  bytes) and the observations cache key move; not investigated, recorded as a trail learning.
- `trail check` reports 2 phrase-level conflicts on `tape.py` (`:142`, `:986`) against unrelated
  learnings; explained in `fe11093`'s commit body, no behaviour reintroduced.

## Measurements

- Executor wall clock vs budget: S2 2898/3600 s, D6 1130/2400 s (PARTIAL, guard defect),
  FIX-GUARD 220/900 s, S2-FIX 802/1500 s, D6-FIX 470/900 s. No steer, narrow, split or abandon.
- Sample dev build: 139.3 s (events 61.5 s, panel 10.0 s), peak 5.07 GiB — 86 % of the 6 GiB
  ceiling; a wider window would breach it.
- `var/dev` (gitignored) holds the sample artifacts and six recorded snapshots; `var/factors` is
  the rebuilt 494.6 MB cache.

## Next step

Rungs 1–3 are merged and the full gate is green, so **P0-b (pre-registered walk-forward) is
reachable**. Before starting it: read the unpinned list above, and treat any further panel-hash
movement as the known float drift, not a regression. Start P0-b in a fresh session — this one
carries the rung-3 recon, executor and review context.
