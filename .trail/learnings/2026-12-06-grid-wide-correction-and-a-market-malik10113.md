---
title: grid-wide correction and a market holdout retire the two Stage 3 entry-filter survivors
author: Malik10113
date: 2026-12-06
branch: master
cost: { minutes: 60 }
id: l-35a4be43
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/entry_filter_grid.py
  - scripts/copy_trade_entry_filter_grid.py
---

Stage 3's two 10 s price_band survivors (p000_010, p090_100) do not survive the 42-cell family: Holm over the 154 evaluable spec tests gives 0.4407 and 0.5759, BH q 0.1945, and the 42 cell minima also reject nothing. On a deterministic sha256(condition_id) selection/holdout split both keep the sign but the paired difference falls from 905/1028 to 73/261 USD per month (raw p 0.78/0.29, within-cell Holm 1.0), so the registered outcome is sign_only. Practical rules: the family must list 231 tests but the step procedure only sees the 154 non-null cohort-A values (cohort B has no evaluable paired months); the holdout is post-selection because the bands came from the full matrix; and a paired band-minus-baseline p is not an absolute-return test. Do not quote the two cells as findings.
