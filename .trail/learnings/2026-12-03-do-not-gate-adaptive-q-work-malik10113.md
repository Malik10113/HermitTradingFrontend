---
title: do not gate adaptive-q work on unavailable future data
author: Malik10113
date: 2026-12-03
branch: master
id: l-9bceef4e
scope: repo
status: active
src: agent
touches:
  - scripts/rolling_cohort_adaptive.py
  - backend/data/factors/adaptive.py
---

The user corrected the orchestration habit of treating a future data window as the gate for current work. The panel through 2026-10 is the working dataset; current next steps are the 1% fragility check, the wallet-level estimator, and a first strategy backtest, all on that panel. A later out-of-sample check is optional future validation, not a prerequisite. Do not repeat the future-data framing in status updates or handoffs.
