---
title: "Adaptive-q 1/3/5 fragility: concentration in 2026-01; stop before strategy"
author: Malik10113
date: 2026-12-03
branch: master
cost: { minutes: 90 }
id: l-1bc1d835
scope: repo
status: active
src: agent
touches:
  - scripts/adaptive_q_fragility.py
  - docs/EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_2026-12-03.md
  - docs/EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_SPEC_2026-12-03.md
---

Decided: the post-hoc 1/3/5 adaptive-q fragility check is done and says stop before building strategy B/C. The raw 12-month primary mean of 32.20 pp is concentrated: 2026-01 alone contributes 214.31 pp; dropping it leaves 15.65 pp. Pooled 1/99 winsorization gives 18.04 pp (sd 19.56), and months with >=20 adaptive members give 9.02 pp raw / 8.55 pp winsorized over 6 months. The 12 primary months have median 19.5 members, not the 18-month median 14.5. Treat any resumption as a new pre-registered question with a new spec hash and holdout; do not tune q/warm-up or gate on 2026-11+ data. Watch out: the frozen spec's §7/§8 wording can be read as winsorizing every summary; resolve by reporting raw and winsorized rows for the primary and both size cuts, with the raw primary kept only to reproduce the stored artifact. Also: forward_returns does not use the trader_tape_events cache when explicit settlement/lifecycle paths are passed, so provenance must not claim it did.
