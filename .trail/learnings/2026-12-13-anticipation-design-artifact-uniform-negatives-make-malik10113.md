---
title: "Anticipation design artifact: uniform negatives make match timing the signal"
author: Malik10113
date: 2026-12-13
branch: master
cost: { minutes: 1, tokens: 19131 }
id: l-ea055150
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/anticipate.py
  - scripts/copy_trade_anticipate.py
---

The anticipation study (v2-v4 design) separates cohort taker fills from negatives drawn uniformly over each token's whole print span (backend/data/copy_trade/anticipate.py _negative_buckets ~264-268, span ~626). Positives are mostly in play and negatives mostly days before kickoff, so time_to_kickoff_s and phase_code alone give pooled AUC ~0.96; dropping them gives ~0.60 (diagnostic F3-R4, run 1211-2019). No feature reads the positive fill or later data (keys stop at ts-6), but phase/kickoff use realised kickoff/end (scripts/copy_trade_anticipate.py:186-194), not scheduled times. v2's 'predictable' (AUC 0.90) was also on the hindsight Cohort A union fixed by 2572ac6 and reproduces only on pre-fix code. Owner decided 2026-12-13 not to run v4; a v5 must match negatives on phase/time-to-kickoff (docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_DRAFT_2026-12-13.md lists the open choices). Do not read a high AUC from this design as anticipation.
