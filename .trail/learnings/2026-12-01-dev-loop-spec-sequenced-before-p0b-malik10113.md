---
title: "dev-loop and storage spec is sequenced before P0-b"
author: Malik10113
date: 2026-12-01
branch: master
id: l-devloop-before-p0b
scope: repo
status: active
src: agent
touches:
  - docs/DEV_LOOP_SPEC.md
  - docs/RESEARCH_IMPLEMENTATION_PLAN.md
  - backend/data/_parquet.py
---

## Decided
- Build `docs/DEV_LOOP_SPEC.md` before P0-b, not after. Measured 2026-12-01 (base
  `3a74ee2`): `docs`/`var/` is 881 MB, of which 842 MB is `var/factors`; the event cache is
  837 MB for 15.5 M rows and is 1.6× the combined 360+166 MB source tapes; the largest
  column is `transaction_hash` at 406 MB (48 %) — stored twice per fill. `tests/data` +
  `tests/api` take 2m00s wall with no test over 2.6 s, so the cost is repeated fixture
  setup (~1.3–2.6 s per API test rebuilding artifacts), not test bodies. `pytest-xdist`
  is absent, `_parquet.write_table` hardcodes Snappy, and the builders have no
  sample/stage flags.
- Prioritisation is explicit: **rung 1** = zstd writer (measured −39 % on a 3 M-row slice;
  zstd-3 chosen over zstd-9, which is only −4 % better at 2× the time), session-scoped
  artifact fixtures, pytest-xdist, and a working `--changed` (today it diffs against
  `HEAD`, so it selects nothing after a commit — the parallel protocol hit this too).
  **Rung 2** = dev sample profile (`--sample-from/--sample-to/--max-wallets` into
  `HTF_VAR=var/dev`), persisted observations keyed by `(data_version, panel hash)`,
  `--timings`/`--stages`, one golden contract test module, `scripts/dev_check.sh`.
  **Rung 3** = dev artifact/UI fixture mode and the cache-column prune (~310 MB measured
  target). **Deferred** = role-collapse fill form (~150–180 MB, touches every consumer).
- P0-b is explicitly gated on rung 1–2 with a green `--all`, so the pre-registered test is
  cheap enough to iterate on.

## Ruled out
- Optimising the panel/fit algorithms again: the last session already made them columnar;
  the remaining cost is data volume, so sampling and stage reuse are the right levers.
- Parallelising artifact-producing builds: reproducibility wins; stage reuse removes the
  reruns instead.
- Shrinking or moving `/root/FundedBetBacktesting/`: read-only upstream, never in scope.

## Rule for next time
- When iteration is slow, measure setup vs body vs full-cache scans separately before
  adding parallelism. Fixture setup and all-or-nothing builder stages dominated here, and
  both were fixed with defaults/keys rather than faster code.
