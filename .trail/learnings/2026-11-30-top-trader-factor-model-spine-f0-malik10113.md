---
title: Top-trader factor model spine (F0-S)
author: Malik10113
date: 2026-11-30
branch: master
id: l-d65a9726
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/__init__.py
  - backend/config.py
  - backend/data/versions.py
  - tests/data/conftest.py
---

The factor-model spine freezes one contract for every later atom: backend/data/factors/__init__.py carries CORE_18_FACTORS, RANKING_METRICS, the shrinkage/threshold constants, the train/holdout split and FACTOR_DEFINITIONS, and re-exports the ten entry points as lazy wrappers over tape/compute/regression/store so the package imports before any leaf module exists.

Versioning: factor_data_version() hashes config.FOOTBALL_TAPE, config.MARKETS_RESULTS and LIFECYCLE_PATH under FACTOR_BUILDER_VERSION=trader_factors_v1. MARKETS_RESULTS is a deliberate alias of POLYMARKET_MARKETS (results/polymarket_markets.parquet); the settlement side is what the model needs, and the alias lets factor code name its intent without duplicating the path. LIFECYCLE_PATH is hashed only when present because it is generated under var/ and may be absent on a clean checkout; an absent lifecycle therefore yields its own honest version and phase=unknown downstream instead of raising.

Fixtures: tests/data/conftest.py keeps _tape_table untouched and adds wallet_factor_fixture, which writes an eight-condition, four-league (epl/lal/bun/fl1), six-wallet football tape with maker/taker directions plus matching results, lifecycle and settlement under tmp_path, and monkeypatches every factor path. Adding wallet columns to _tape_table would have invalidated every existing bar and instrument fixture.
