---
title: Experiment status polling and variant labels from resolved configs
author: Malik10113
date: 2026-11-29
branch: master
id: l-41736b1e
scope: repo
status: active
src: agent
touches:
  - "backend/api/routes.py#get_experiment"
  - "backend/jobs/state.py#create_run"
  - frontend/src/components/results/SweepsPanel.tsx
---

Decided: experiment lists poll every 3 s only while any sweep is queued/running, and stop when every child is terminal. A window event `htf:experiments-changed` refreshes every mounted list immediately after POST /api/experiments, and an expanded detail refreshes when the list's status/completed/updated_at signature changes.

Why: there is no SSE stream for experiments, and the workspace rail needed the same status/progress as the Runs page without a manual refresh. Polling only while active keeps it a slow poll, not a tight loop.

Watch out: do not read swept values from `run.config.strategy.builtin_params.<param>` for built-in experiments. `_prepare` resolves the built-in into indicators and rules and validates a fresh StrategySection, which drops the supplied params (`builtin_params` becomes `{}`), so the table showed "trend period not available".

Fix: `POST /api/experiments` stores each combo in a new nullable `runs.variant_json` (added by `init_db` with ALTER TABLE for existing DBs) and also writes `variants` beside the axes in the experiment config. `GET /api/experiments/{id}` returns `variant` per child and backfills older children from the cartesian axis order; the frontend prefers `run.variant[axis.path]` and only falls back to the prepared config.

Watch out: `_axis_combos` must treat stored JSON axes as dicts explicitly; `hasattr(axis, "values")` is true for a dict via its `.values()` method and fails to iterate.
