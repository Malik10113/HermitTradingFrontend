---
title: equal-width likelihood-ratio binning fails on real wallet data
author: Malik10113
date: 2026-12-15
branch: pll/1215-0301/F7-DOC
id: l-ca03876c
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/edge/skill_bayes.py
---

Equal-width likelihood-ratio binning of the wallet lots moved pi by up to 0.010, flipped the near-zero flag in 5 of 19 months and moved 634 wallets across P(skilled)=0.5 on real data (scratch r4_binned_check, commit fa0389b). The longshot tail has too few lots per bin for equal widths. Binning is opt-in; exact per-lot likelihood is the default. Parallel month fits kept (identical outputs, 3d38492).
