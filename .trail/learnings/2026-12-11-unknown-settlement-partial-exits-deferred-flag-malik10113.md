---
title: "Unknown-settlement partial exits: deferred, flag when seen"
author: Malik10113
date: 2026-12-11
branch: master
cost: { minutes: 1, tokens: 1917 }
id: l-1c89c721
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/model.py
  - backend/data/copy_trade/sltp.py
---

On 2026-12-11 the owner chose to leave the rule for partial wallet-sell exits whose settlement is UNKNOWN unchanged for now: model.py excludes the whole trade (net 0, stake returned), while sltp.py books the sold leg and returns the unresolved remainder's pro-rata stake at zero net. The engines therefore still differ on this one case. It was deferred because it touched no trades at the main configs (model.py Cohort A 300 s: 98 partials, all known settlement; sltp.py Cohort A 30 s, 1000 USD stake: 113 partials, all known). The delay and SL/TP sweep configs were not counted. Whenever a run or study shows this case, flag it to the owner with the count and USD amount before publishing results; do not choose a rule yourself. Detect it as model.py summary exit_partial > exit_partial_settled, or sltp.py trades with remainder_kind == 'unresolved' and exit_kind != 'unresolved'.
