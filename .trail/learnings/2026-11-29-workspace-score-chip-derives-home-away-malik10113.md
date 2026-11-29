---
title: Workspace score chip derives home-away from goal is_home
author: Malik10113
date: 2026-11-29
branch: master
id: l-e9cbf55e
scope: repo
status: active
src: agent
touches:
  - "backend/data/events.py#match_state"
  - "backend/data/events.py#_score_events"
  - frontend/src/components/PriceChart.tsx
---

Decided: the workspace OHLC chip shows the as-of-bar score, not a goal count, and the lifecycle API exposes `match_state.score` as a cumulative [{ts,home,away}] series.

Why: a bare goal count discards which side scored, which is the moneyline signal. ESPN's `match_events` parquet has `home_score`/`away_score` but every row in the registered dataset is null, so the score must be derived from goals.

Watch out: for `own-goal` rows ESPN sets `team` to the beneficiary, not the player's team, so counting by `is_home` is correct for every goal type; do not subtract own goals. If any goal has `is_home = NULL`, `_score_events` returns `None` for the whole series rather than silently crediting one side.

Watch out: the score is cumulative over observed goals, so a covered match with no goal yet reads 0–0; an uncovered match or unknown side reads "n/a" and never 0–0.

Also decided: the Runs experiment setup moved to `frontend/src/lib/experiment.ts` + `frontend/src/components/ExperimentSetup.tsx` and is the rail's third mode between Quick and Advanced; the rail passes its instrument/range/bar type, while the base config keeps the Runs defaults (Conservative, fixed $100 stake).
