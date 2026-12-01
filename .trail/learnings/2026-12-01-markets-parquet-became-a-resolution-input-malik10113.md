---
title: "markets.parquet became a resolution input — every version and cache gate must hash it"
author: Malik10113
date: 2026-12-01
branch: master
id: l-p0a-markets-versioned
scope: repo
status: active
src: agent
touches:
  - backend/data/versions.py
  - backend/data/factors/tape.py
  - backend/data/factors/walkforward.py
  - backend/data/factors/leaderboards.py
---

## Decided
- When the P0-a wave made `markets.end_date` a `resolved_ts` input
  (`tape._resolution_times`), `polymarket/sii/markets.parquet` silently became a factor
  input that no `data_version` hashed: two different `resolved_ts` outputs carried one
  version, and the event cache / leaderboard artifact reuse gates happily served stale
  results. A clean-context review caught it as a blocker.
- The fix (merged): `factor_data_version()` and `walkforward._provenance` append a
  markets fingerprint; the leaderboard artifact schema bumped 2→3 with its own fingerprint;
  the event-cache reuse gate (`store._ensure_events_cache`) compares
  `meta["data_version"] == factor_data_version()`, so the version extension IS the cache
  key. Every existing `data_version` changes ONCE (an input entered the hash) and the
  first factor run after deploy re-extracts the cache — expected, not a bug.

## Ruled out
- Threading the markets frame ambiently through `config.MARKETS` without a path: it is
  undeclared, untestable against a custom file, and reads 545 MB full-width. Explicit
  `markets_path` parameters (walkforward, leaderboards, CLI `--markets`) with projected
  two-column reads replaced it.
- Silently returning an empty frame for a missing/malformed markets file (old
  `leaderboards._markets_frame` behaviour): now raises, except an absent *default*
  `config.MARKETS`, which keeps the documented tape fallback (`event_date + 1d`) — the
  one accepted residual.

## Rule for next time
- Any new file that influences a computed column must land in the SAME commit's version
  hash inputs. When you add an input to a pipeline, grep every `data_version`,
  provenance and cache-reuse gate before you write the feature code.
