---
title: "Copy-trade losers: the wallet holds them too; the copy's subset is the bias"
author: Malik10113
date: 2026-12-04
branch: master
id: l-dd9a7b7c
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/sltp.py
  - scripts/copy_trade_sizing_sltp.py
---

A signal-level diagnostic of the 30 s Cohort A copy (284,938 wallet buys,
142,676 wallet sells, 127 wallets) shows the wallet is not exiting the losers
before the copy. Only 0.8% of signals have a wallet sell inside the copy delay;
46.9% sell after the copy entry, and 52.3% have no wallet sell before the window
end. Among filled positions, 65.6% are held to settlement (7,082 of 10,796) and
the settlement subset loses -$11,572 while the mirrored-sell subset makes
+$2,472. The mean absolute move from the wallet's fill to the copy's entry is
20.8% of price (median 0), and the copy fills only 3.8% of signals (263,899
duplicate-position skips, 8,609 max-position skips).

So the wallet's edge is not a hidden stop: it is a better entry price, the sell
subset, portfolio sizing/hedging, and the trades the copy never takes. The copy
takes only the first buy per (wallet, token), cannot add to a winner, and a held
position blocks later signals, so its book is biased toward the no-sell
settlement tail. Any next study must classify wallet behavior (sold before
entry, sold after, no sell, complement/merge exit, add-on) and add chase,
wallet-sold and trend filters; a better stop alone cannot fix a negative gross
entry. The fixed 5-50% grid is also geometrically wrong in probability space:
5% is too tight at 50c and wider than the entire remaining uncertainty at 98c,
so use p(1-p) and time-to-resolution instead.
