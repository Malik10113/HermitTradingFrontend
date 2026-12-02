---
title: "version-keyed caches miss when the session VAR_DIR moves: materialise VAR_DIR-placed inputs at the same relative layout"
author: Malik10113
date: 2026-12-02
branch: master
id: l-var-dir-relative-version-keys
scope: repo
status: active
src: agent
touches:
  - tests/data/conftest.py
  - backend/data/versions.py
---

## Decided
- `factor_data_version()` relativises hashed inputs against `config.DATA_ROOT`,
  then `config.VAR_DIR`, then `config.ROOT` (`backend/data/versions.py:57-62`).
  An input that lives under the session fixture's `VAR_DIR` therefore hashes as
  `lifecycle/match_lifecycle.parquet` during the session build, but as an
  **absolute path string** inside each test whose `VAR_DIR` is a per-test tmp
  dir — same bytes, different `_rel` class, different version, different memo
  key. The session factor build (the expensive one) silently never hit
  `reuse_or_build`; only test-to-test hits worked (the absolute string is
  stable across tests in a worker). Symptom: session fixtures landed with only
  ~8 % serial improvement and an xdist cross-file poisoning bug.
- Fix (commit e489e17): the per-test fixture copies the session lifecycle and
  settlement inputs into the per-test `var/` at the **same relative layout**
  the session build used (`copy2` preserves mtime/size, so the fingerprint is
  identical). Tests that rewrite a private input copy still miss the memo and
  rebuild — the version gate keeps its meaning. A pin test
  (`tests/data/test_factors_leaderboards.py`) counts real builder invocations:
  default `_build()` = 0, rewritten-input `_build()` = 1; it fails on the
  pre-fix trunk.
- The same trap exists for any content-keyed cache that mixes `_rel` classes:
  a cache writer and its readers must compute the version with the same
  `VAR_DIR`/`DATA_ROOT` placement, or the key must be recorded at build time
  and compared bytewise.

## Ruled out
- Widening `_build_key` to ignore the data version: that would defeat the
  stale-input rebuild tests, which are the point of the gate.
- Keying the memo on params only: rejected for the same reason.

## Rule for next time
- When a session-scoped fixture shares inputs across tests, verify the
  version/fingerprint string is **identical** at build time and use time (print
  both hashes once). A cache that never hits looks green in tests because every
  consumer rebuilds, and only wall-time or a builder-call-count pin exposes it.
