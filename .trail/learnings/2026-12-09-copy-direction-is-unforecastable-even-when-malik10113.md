---
title: Copy direction is unforecastable even when the fill timing is predictable
author: Malik10113
date: 2026-12-09
branch: master
id: l-408ddf68
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/direction.py
  - backend/data/copy_trade/anticipate.py
---

On cohort A taker fills: timing is predictable 5 s ahead (pooled out-of-fold AUC 0.93), but the sign of the 30 s markout is not (AUC 0.5646, decile Spearman -0.82, top decile 133 bp vs 618 bp overall). Two traps recorded: (1) the direction registration listed m0_price as a feature, but m0_price is the markout's own anchor — leakage, so 0.56 is an upper bound; (2) markout in bp is extremely fat-tailed (rows from -215,000 to +990,000 bp on 0.001-0.01 fills), so mean-based deciles invert while AUC stays flat — winsorise or use medians. Consequence: a copy strategy can know when a wallet acts but not which way the price will go, and the capture curve says two thirds of the 30 s move is gone at a 5 s delay.
