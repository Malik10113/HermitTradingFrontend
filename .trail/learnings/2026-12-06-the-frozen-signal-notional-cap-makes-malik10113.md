---
title: "the frozen signal-notional cap makes risk-to-stop sizing tiny, not 500 USD"
author: Malik10113
date: 2026-12-06
branch: master
cost: { minutes: 45 }
id: l-fe46c0eb
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/stop_policy.py
---

The stop/take handoff asks risk_to_stop to risk 0.5 % of a 100 k bankroll (~500 USD) between entry and stop. On this tape the 5 % signal-notional cap (5 % of the copied wallet's fill) binds almost every time: average position is ~19 USD and average realised risk ~0.96 USD. So risk_to_stop collapses toward fixed stake; where a copied fill is large enough to escape the cap, the larger size amplifies the loss (A 10 s first_sell 5 %: -9,461.50 risk vs -7,563.24 fixed). The cap is part of the frozen Stage 2 design, so this is a finding, not a bug: do not report the risk arm as if it tested a 500 USD budget, and do not lift the cap without a new registration. Fixed-stake stops reproduce v1; cost bps rise 26.6 -> 34-36 when a stop adds a second exit fill.
