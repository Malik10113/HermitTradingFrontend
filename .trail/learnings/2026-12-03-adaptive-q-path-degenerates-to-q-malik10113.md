---
title: adaptive-q path degenerates to q=0.05
author: Malik10113
date: 2026-12-03
branch: master
id: l-4f47888a
scope: repo
status: active
src: agent
touches:
  - scripts/rolling_cohort_adaptive.py
  - backend/data/factors/adaptive.py
---

Adaptive-q selected q=0.05 in all 15 evaluation months on the 2024-08..2026-10 panel, so the procedure collapses to the fixed-q 0.05 cohort and must not be cited as independent evidence that the selector adds value. The implementation is deterministic and no-lookahead, but 2026-08's nominal window is only partly realised because the tape ends 2026-10-04; the primary summary keeps it for comparability and the note reports an n=10 sensitivity. A real adaptive-q test needs a genuine future out-of-sample window (2026-11+) and a frozen verdict spec.
