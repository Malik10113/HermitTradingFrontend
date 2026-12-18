---
title: challenge engine conventions and fixes
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 1, tokens: 1203 }
id: l-4af36095
scope: repo
status: active
src: agent
touches:
  - "backend/data/challenge/policies.py#TargetCappedPolicy"
  - backend/data/challenge/engine.py
  - docs/challenge/firms/fundingpredicts_10k.json
  - tests/data/test_challenge_acceptance.py
---

The football tape (football_moneyline_tape.parquet) has no fee column, so realised Polymarket taker fees cannot settle 1x vs 2x from our data; the challenge engine uses the published fee_rate*shares*p*(1-p) and the grid's fee_multiplier=2.0 is a labelled unverified stress, never 'realised'. The engine charges the fee in cash at entry although FP collects it in shares on buys: equal expected cost, different variance. TargetCappedPolicy must return None once the target is reached during the current day (bets_today > 0); returning the base bet there let eod monitoring undo a mid-day hit. It only resumes the base bet at day start when a pass was withheld by the consistency cap. tests/data/test_challenge_acceptance.py is the frozen oracle (gambler's ruin on a dollar lattice, strict breach shifts the floor one step, E[final-start] = -E[fees] for fair bets); do not edit it to make engine changes pass. Executor worktrees must run tests with UV_NO_SYNC=1 UV_PROJECT_ENVIRONMENT=/root/HermitTradingFrontend/.venv, or uv builds a fresh venv.
