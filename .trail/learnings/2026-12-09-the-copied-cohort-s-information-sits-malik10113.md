---
title: "The copied cohort's information sits in its taker fills, not its maker fills"
author: Malik10113
date: 2026-12-09
branch: master
id: l-fa02ba27
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/roles.py
---

Cohort A (the 302 consistency-cohort wallets) makes 89.3% of its fills as maker, but the notional-weighted markout at 30 s is +41.63 bp [24.97, 59.57] on the 10.7% of fills where it takes liquidity and -5.00 bp [-14.82, 4.83] on the maker fills (block bootstrap, 2,000 resamples). Copying their resting orders copies the activity with no measurable forward move; mirroring their aggressive fills copies the part that has one. Consequence: do not build a passive/maker copy strategy on this cohort, and do not select wallets by maker share. Artifact: var/factors/copy_trade_role_split.json, runner scripts/copy_trade_role_split.py.
