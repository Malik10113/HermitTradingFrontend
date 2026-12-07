---
title: "fractional Kelly on a wallet win-rate proxy loses, and the risk overlay makes it worse"
author: Malik10113
date: 2026-12-07
branch: master
cost: { minutes: 90 }
id: l-5083aa50
scope: repo
status: active
src: agent
---

backend/data/copy_trade/risk_sizer.py#wallet_q smooths wallet-bucket win rates toward the pooled bucket and the pooled rate toward price (k=20, alpha=10). On six OOS months the Kelly arm loses (-1.29% at 10 s, -2.80% at 30 s) and the volatility x liquidity overlay makes it worse (-15.14% / -30.75%, DD up to 69.5k) versus fixed stake (+14.71% / +27.93%). The q proxy skipped 52-54% of signals as no-edge and still lost. Also: time_to_scheduled_end_s is null for all 85,057 Stage 1 rows (no_scheduled_end_source); do not use it as a feature, and a fixed horizon cancels in the prior-median ratio. Sigma is missing for ~39% of signals, so the overlay is neutral there. Scaling a negative-edge book is not a fix.
