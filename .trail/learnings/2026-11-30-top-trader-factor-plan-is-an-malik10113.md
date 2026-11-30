---
title: "top-trader factor plan is an unapproved proposal, not implemented spec"
author: Malik10113
date: 2026-11-30
branch: master
id: l-5f021009
scope: repo
status: active
src: agent
touches:
  - docs/top-trader-factor-model-plan.md
  - AGENTS.md
---

## Decided
- Keep `docs/top-trader-factor-model-plan.md` as the user's verbatim factor-model proposal, escaped LaTeX and illustrative tables included, because the request was to record it exactly as typed rather than to implement it.
- Do not implement its factors (CLV, markout, lead-lag, conviction calibration, specialisation shrinkage) until the user asks: nothing in the doc is wired to `backend/`, `backend/engine/` or `var/`, so a grep hit here proves only that the idea was written down.

## Watch out
- The tables are stated as hypothetical (the doc says "not actual Polymarket results"). Quoting them as data or backtest output would break AGENTS.md §2's no-invented-numbers rule.
