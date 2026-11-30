---
title: Integrating Wave 1 factor-model atoms
author: Malik10113
date: 2026-11-30
branch: master
id: l-8765cfff
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/tape.py
  - backend/data/factors/compute.py
  - backend/data/factors/regression.py
  - docs/DATA_REGISTER.md
---

The three Wave 1 factor modules are disjoint single-file atoms behind the lazy re-exports in `backend/data/factors/__init__.py`: `tape.py` (extract_wallet_events / rank_top_traders_as_of), `compute.py` (CORE_18_FACTORS + compute_trader_factors_as_of) and `regression.py` (fit_factor_regression / score_traders_and_consensus) import each other only through the package __init__, which the F0-S skeleton already froze. So `git cherry-pick -x` of F1-E1, F1-E2 and F1-E3 in any order applies with zero conflicts and no textual merge decides their semantics; the frozen contract does. Expect `trail check` to flag `docs/DATA_REGISTER.md` line 9 ("Registered: **N datasets**") whenever a dataset is added, because that count line matches the older "add a registered v2 source and rebuild" learning - it is a keyword false positive, since `python scripts/data_register.py render` is idempotent (regenerating after F1-DOC leaves the working tree clean).
