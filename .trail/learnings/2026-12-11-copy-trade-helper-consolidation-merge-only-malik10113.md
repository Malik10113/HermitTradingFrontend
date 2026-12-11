---
title: "Copy-trade helper consolidation: merge only byte-identical copies"
author: Malik10113
date: 2026-12-11
branch: master
cost: { minutes: 60, tokens: 35798 }
id: l-ad958762
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/research/io.py
  - backend/data/copy_trade/research/fmt.py
  - backend/data/copy_trade/research/runner_common.py
  - scripts/copy_trade_exit_policy.py
  - tests/data/test_copy_trade_research_helpers.py
---

Decided in audit batch 3 (B3/B4, run 1211-0324): backend/data/copy_trade/research/ holds only helpers whose script copies were byte- or AST-identical. Same-named variants that differ stay local, because merging them changes artifact bytes or hashes. The differences are: _atomic_write_json indent=2 vs compact+_clean, _sha256_file bare hex vs 'sha256:' prefix (entry_filter_grid, stop_policy, sizing_model), _fmt sentinels 'not available'/'n/a'/'—' and digits 2 vs 3, and _pct with or without x100 and spacing. The four stationary bootstraps (roles, capture, direction, wallet_skill) consume the RNG differently and were not merged.

Watch out:
- Scripts bind the shared helper back to the old private name. A golden test that compares the helper with the script attribute therefore compares the object with itself and can never fail. tests/data/test_copy_trade_research_helpers.py pins literal outputs taken from the 09f799e originals instead.
- copy_trade_exit_policy.py keeps SLTP = SimpleNamespace(_Cohort=..., load_cohorts=...), because stop_policy and stop_policy_v2 call EXIT.SLTP.load_cohorts and their tests monkeypatch it. Dropping load_cohorts from the shim broke both runner tests (fixed in faf39b5).
