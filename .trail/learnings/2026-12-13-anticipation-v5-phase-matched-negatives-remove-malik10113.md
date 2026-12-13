---
title: "Anticipation v5: phase-matched negatives remove the timing artifact; registered verdict not_predictable"
author: Malik10113
date: 2026-12-13
branch: master
cost: { minutes: 18, tokens: 386927 }
id: l-15a5f5fc
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/anticipate.py
  - scripts/copy_trade_anticipate.py
---

Owner-chosen v5 design (docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md): negatives drawn from the same token and the same lifecycle phase as their positive (sample_buckets_phase_matched), phase_code and time_to_kickoff_s dropped as features, fewer than 4 negatives kept, secondary result excluding each test month's top 3 wallets. Registered run 2026-12-13: pooled AUC 0.5675 (< 0.60) -> not_predictable; 4 of 6 months >= 0.55; secondary 0.5566. Compared with the v4 design's 0.96 this confirms the earlier score was match timing. v5 lives in REGISTRY_V5 (scripts/copy_trade_anticipate.py), apart from REGISTRY, because tests pin REGISTRY to v2-v4 and the default stays v4: pass --prereg for v5. The v5 note rounds monthly AUC to 3 decimals, so 0.5497 prints as 0.550; read the JSON for threshold checks.
