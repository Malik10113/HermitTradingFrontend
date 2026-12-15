---
title: edge R3 decision rule is degenerate with fallback asks
author: Malik10113
date: 2026-12-15
branch: master
cost: { minutes: 1, tokens: 2062 }
id: l-10d694e7
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/q_model.py#decide"
  - backend/data/copy_trade/edge/run_models.py
  - backend/data/copy_trade/edge/features.py
---

The R3 edge model bought both YES and NO of 2,786 of 2,799 conditions (about 6 tokens per match, 54% within 6 minutes of the kickoff-6h grid start). Why: before kickoff the book snapshot is usually older than 60 s, so features.a_obs falls back to last print + 0.001 while the model offset m is that same last print. With theta = 0 and q_model.decide acting at the FIRST instant where q - a - fee > theta over hundreds of instants, any small positive intercept fires on both sides. The realised edge is then -(overround + fee), which tracks the fee regime by month (zero fee Jan-Mar about +0.002/share; 5% Aug-Sep about -0.014/share). Do not read T1 'pass' or the momentum T2a 'pass' as information. A new registration needs one decision per token at fixed instants, or a theta calibrated on the training-fold max of q-a-fee, plus live-book-only pricing.
