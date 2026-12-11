---
title: model.py partial exits with known settlement
author: Malik10113
date: 2026-12-11
branch: master
cost: { minutes: 1, tokens: 2143 }
id: l-28381531
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/model.py
  - tests/data/test_copy_trade_audit_sim.py
---

In backend/data/copy_trade/model.py a partial wallet-sell exit with known settlement is now settled per leg: the sold shares book at the walked sell price and the unsold remainder settles at the known 0/1 price (exit_partial_settled counter; trade keeps exit_kind sell, remainder_kind settlement, shares_sold/shares_settled, settlement_price; exit_ts is the settlement stamp, matching sltp). Slippage applies to the sold leg only. Partial exits with UNKNOWN settlement are still excluded as unresolved (whole trade, stake returned, net 0): this is pending the owner's decision, do not change it without asking. Results produced with model.py before this change that had partial exits are affected and were not re-run. Pinned by tests in tests/data/test_copy_trade_audit_sim.py, including a sltp parity check under Frictionless.
