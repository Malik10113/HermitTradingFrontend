---
title: Polymarket prediction-market CLOB has no native stop-loss; model trigger and fill separately
author: Malik10113
date: 2026-12-04
branch: master
id: l-2e6ff67b
scope: repo
status: active
src: agent
---

## Decided

For the planned `backend/data/copy_trade/exits.py#scan_exit` work:
Polymarket's prediction-market CLOB has no native stop-loss, take-profit or
bracket order type. The official order lifecycle lists only GTC, GTD, FOK and
FAK, and all orders are limit orders. A take-profit can be a resting GTC sell
limit; a stop-loss must be watched off-book and submitted when triggered. The
separate Polymarket Perps product has TP/SL, but it is not the prediction-market
venue.

A backtest must therefore separate a trigger from a fill. `trigger_limit` is a
stop-limit: after the trigger, a sell limit at the trigger only fills if the
market prints at or above it; a gap below can leave it unfilled.
`first_fill_past` is a stop-market: it fills at the first print beyond the
threshold, usually worse for a stop and better for a take. Parameter selection
in `backend/data/copy_trade/sizing.py#size_position` must use prior months only;
full-sample selection is an in-sample upper bound.

## Tried and ruled out

- Treating the trigger price as the realized fill: overstates exits because it
  ignores gaps and queue.
- Claiming native Polymarket stop-loss automation for outcome tokens: not in
  the prediction-market CLOB.
- Selecting stop/take pairs on the full sample and calling it a result.

## Watch out

- A stop cannot protect against resolution; if the market resolves against the
  position there may be no bid to fill it.
- This repo must not place orders or hold venue credentials.
