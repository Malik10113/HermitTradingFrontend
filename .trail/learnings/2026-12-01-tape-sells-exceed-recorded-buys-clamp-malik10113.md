---
title: "tape sells exceed recorded buys — clamp positions, never fabricate naked-sell PnL"
author: Malik10113
date: 2026-12-01
branch: master
id: l-7a3d11e9
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/walkforward.py
  - backend/data/factors/targets.py
  - docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md
---

## Decided
- 68.6 % of (wallet, token) pairs on the tape sell more tokens than the tape records them
  buying (2,483,285 of 3,622,175) even though aggregate bought = sold; positions appear via
  conversions the tape books elsewhere. Any per-fill PnL formula of the form
  `(settlement − exec_price) × signed_tokens` therefore FABRICATES profit on unmatched
  sells. This exact bug was written twice (wave-1 targets.py and the pre-fix walkforward
  forward path) and both were caught only by clean-context review.
- The conservative contract, now in both modules: sequential positions clamped at zero;
  sells match held inventory; unmatched sells book no PnL and no notional and are counted
  (`n_naked_sells` / `forward_naked_sells`); open tokens with in-window settlement are
  marked at settlement. Entry prices for positions opened before a window are read from
  pre-window fills (point-in-time safe).

## Watch out
- The clamp biases per-wallet PnL LOW for conversion-funded wallets (WS3 audit, §7
  finding 1, docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md) — factor-store `_market_table` PnL has
  the same exposure. Fix upstream (book conversions) or cap affected wallets' factors;
  do not "repair" by allowing naked shorts.
- Never report a ratio of naked-sell fills to eligible forward fills: the numerator counts
  fills with any naked quantity, the denominator excludes fully-naked sells — different
  populations (wave-2 review finding).
