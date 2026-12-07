---
title: the two-delay sizing result was not representative of the full delay stack
author: Malik10113
date: 2026-12-07
branch: master
cost: { minutes: 40 }
id: l-f19fd435
scope: repo
status: active
src: agent
touches:
  - scripts/copy_trade_risk_sizer.py
---

When evaluating copy-trade sizing or exits, run the full delay stack 0/1,5,10,15,20,30 s (0 and 1 identical by whole-second timestamps). The two-stage risk sizer looked uniformly negative at 10/30 s, but at 15/20 s Kelly-only is +24.7%/+25.7% and Kelly+overlay +4.0%/+14.9%. Fixed 1,000 USD is positive at every delay and fixed 2% is best at 15/20; the overlay is negative at 0/1,5,10,30 and never has the smallest drawdown. Lesson: a reference-delay subset can flip the sign of a sizing conclusion; report every delay and select none as best rather than narrowing the stack for runtime.
