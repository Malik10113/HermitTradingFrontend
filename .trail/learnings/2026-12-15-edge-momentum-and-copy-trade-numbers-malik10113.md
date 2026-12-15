---
title: edge momentum and copy-trade numbers before 2026 are last-print artifacts
author: Malik10113
date: 2026-12-15
branch: master
cost: { minutes: 1, tokens: 2062 }
id: l-c946d166
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/pipeline.py#r1_reference"
  - "backend/data/copy_trade/edge/target.py#executable_ask"
---

R1 training-month momentum showed +0.042/share [0.031, 0.053], but on 2026 test months with real asks the same baseline was -0.0063 [-0.0164, 0.0040]. Why: before 2026-01-01 there is no L2 book, so target.executable_ask prices buys at last print + Conservative slippage, and the last print lags a rising price, so a momentum buyer looks cheap. Treat any pre-2026 edge that depends on price direction as suspect until it is re-measured on book months.
