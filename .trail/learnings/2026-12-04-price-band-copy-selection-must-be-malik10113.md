---
title: "Price-band copy selection must be per delay and reference the wallet's own sell fill"
author: Malik10113
date: 2026-12-04
branch: master
id: l-10fae6b9
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/bands.py
  - backend/data/copy_trade/model.py
  - scripts/copy_trade_price_band.py
  - tests/data/test_copy_trade_price_band.py
---

## Decided

A price-band copy study must select the band separately for each delay and each
cohort. Pooling monthly results across delays silently makes every delay carry
the same selected band and hides delay-specific reversals. The entry band is
compared with the copied wallet's own BUY fill; the exit band with its own SELL
fill, not the original entry price. Out-of-band prints are skipped without
consuming the shared print pool, so a later in-band print can still fill.
`rolling_1m` uses only month m-1; `expanding` uses only months < m; `full_sample`
is an explicit in-sample upper bound.

The tape timestamp is whole seconds, so 0s and 1s are identical buckets. Report
that rather than implying a 1-second difference.

## Tried and ruled out

- Pooling all delays for one selection: produced a misleading summary where
  every delay repeated the same rolling result.
- Referencing the exit band to the original entry signal price: the owner's
  wording is the sell signal price; mixing the two would compare different
  trades.
- Treating a skipped out-of-band print as consumed: that would understate the
  liquidity available to later in-band prints.

## Watch out

- Cohort B's positive rolling result appears only at 30s and is carried by one
  month; do not read it as a stable edge.
- `full_sample` is in-sample and cannot be described as a selector.
- A band filter is not a live limit order; no in-band print means a miss.
