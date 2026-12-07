---
title: a ridge sizing model on market conditions has negative out-of-sample R-squared
author: Malik10113
date: 2026-12-07
branch: master
cost: { minutes: 120 }
id: l-fa68976c
scope: repo
status: active
src: agent
---

backend/data/copy_trade/sizing_model.py#monthly_fractions targets per-dollar trade return and sizes 0.5-5% of bankroll. On six OOS months its R-squared is -0.009 (10 s) and -0.0115 (30 s): it predicts held-out returns worse than the training mean. The learned sizing returns +8.88% at 10 s vs fixed stake +14.71%, and -2.36% at 30 s vs +27.93%; fixed fraction and vol-only also beat the model at 10 s. Removing the 5% signal cap raises average position from ~19 to 394-569 USD and turnover from ~1.7x to 7.8-9.1x, so results are not comparable to capped studies. Practical rules: keep the universe to signals that have model features (Stage 1 keys); do not default 95% of signals to base size; a negative OOS R-squared is a finding, not a reason to tune on the same six months.
