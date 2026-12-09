---
title: Zero-inflated markouts make median deciles undefined
author: Malik10113
date: 2026-12-09
branch: master
id: l-3a50797d
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/wallet_skill.py
  - backend/data/copy_trade/capture.py
---

In var/research/copy_trade_panel.parquet, 81.4% of taker markouts at 5 s, 64.8% at 30 s and 41.4% at 300 s are exactly 0 bp, because football tokens trade on 1-cent ticks and often do not reprint inside the horizon. Any decile statistic based on the median is therefore identically zero and its rank correlation undefined — a pre-registered test at 30 s returned 'not persistent' mechanically, not evidentially. Use the 300 s horizon and a within-decile 1%/99% winsorised mean plus a hit-rate-among-movers, and state the zero share in the artifact. Also: per-row markout in bp spans -215,000 to +990,000 on 0.001-0.01 fills, so clip before averaging.
