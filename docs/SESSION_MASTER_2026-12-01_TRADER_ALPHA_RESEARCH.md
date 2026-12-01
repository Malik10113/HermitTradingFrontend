# Session master — 2026-12-01 — Trader-alpha research workstreams (spec §10)

**Objective.** Execute the research roadmap's §10: three research-only workstreams
(statistical validation, microstructure/execution, portfolio & factor research), each with
a falsification-first evidence report, plus one consolidated implementation plan. No
strategy implementation, no model changes.

**Method.** `/parallel` run `1201-1105`, base `385ce11`, skeleton `fb237dd`, 17 atoms across
3 waves (6 code, 5 review-fix, 3 heavy evidence runs, 3 review-fix + rerun), 2 clean-context
reviews (both BLOCK → routed fixes), one straggler RSS breach accepted with a rerun.
Ledger and reports: `/tmp/opencode/parallel/1201-1105/`.

## Landed (master, all gates green)

- `fb237dd` microstructure package skeleton (chunked tape reader)
- Wave 1: `ebe20e7` walkforward panel engine · `93a558a` clustered stats · `7c33e9d`
  markouts · `4fc4a43` flow imbalance · `8f0fad2` wallet returns/allocation · `15bad51`
  forward snapshot targets
- Review-fix wave: `ff3435a` provenance paths · `3b9e739` JSON-safe stats · `8fc64ad`
  markouts ROI semantics · `c61802a` returns month attribution · `fac772c` targets
  position clamp
- Wave 2: `2a6e3b3` WS1 evidence report · `885cac0` WS2 evidence report + simulator spec ·
  `dc17c91` WS3 portfolio/factor report
- Wave-2 review fixes: `93eab8c` walkforward clamp + full rerun · `fc2b6ef` like-for-like
  band comparison + rerun · `40dcdc6` WS3 number integrity + cache versioning

## Deliverables

- `docs/RESEARCH_WS1_STATISTICAL_VALIDATION.md`
- `docs/RESEARCH_WS2_MICROSTRUCTURE_EXECUTION.md`
- `docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md`
- `docs/RESEARCH_IMPLEMENTATION_PLAN.md` (consolidated)
- Producers: `scripts/build_trader_{walkforward,microstructure,research_ws3}.py`
  (deterministic, provenance-stamped; artifacts under gitignored `var/factors/`)
- New modules: `backend/data/factors/{walkforward,walkforward_stats,returns,targets}.py`,
  `backend/data/microstructure/{markouts,imbalance}.py` + 6 test files (all green in
  `scripts/test_domains.sh --all`)

## Key findings (see the reports for evidence and kill criteria)

1. A2 dual-skill selection is not statistically validated; A3 survives only without
   multiple-testing correction; `roi_only` matches the dual-skill pooled edge; forward CLV
   is indistinguishable from zero everywhere.
2. The tape's sells exceed recorded buys for 68.6 % of wallet-token pairs (conversions) —
   position-clamped PnL is the only safe accounting; two pre-clamp code paths fabricated
   naked-sell profit and were caught by review.
3. The maker-NO edge is flow-conditional and dies in YES-heavy flow; in-play makers' first
   print is adverse; the 0.35–0.65 band cut discards the most profitable strip — use
   0.30–0.65.
4. Portfolio risk is temporal, not wallet-level (one month = 27 % of absolute PnL);
   monthly overlap cannot measure 56 % of top-25 wallet pairs.
5. The new (wallet, snapshot) target panel is 400 non-null rows / 229 wallets — supports
   pooled/two-stage estimation only, not an 18-factor regression.

## Unresolved / next actions (priority order in RESEARCH_IMPLEMENTATION_PLAN.md)

- P0-a: conversion/naked-sell reconciliation; 123 resolved-but-unsettled conditions.
- P0-b: pre-registered out-of-sample walk-forward with correction applied.
- P0-c: maker/queue simulator for the 2026 book-coverage windows (spec in WS2 §8).
- Open: order-book source for execution-quality factors; weekly return grid for
  correlations; Strategy D calibration holdout.

## Known accepted risks (from reviews, recorded in the ledger)

- `walkforward_stats.top_n_pnl_share` can exceed 1 (signed PnL, documented).
- Unpinned: walkforward provenance compares data_version per call (no mixed-panel
  concat guard); microstructure `__init__` lazy exports not listed in `__all__`;
  float-jitter ±2 in one WS3 audit aggregate at stated precision.
- e2e suite env-skipped (no HTF_E2E) — unchanged from baseline.

**Recommendation:** start any follow-up objective (P0-a data reconciliation or the
simulator) in a fresh orchestration session; this one carries three waves of context.

## Note for the next run (process, not code)

The run took ~4 h 47 m; ~50% was one atom (the walk-forward clamp repair plus its re-run)
and 47% of atoms were review fixes. The defects were accounting conventions, not coding:
each module re-derived what a fill means. Before the next research run:

1. Add one **tests-only contract atom per workstream, in wave 0**: a hand-derived golden
   ledger fixture (naked sell, pre-window entry, cross-month resolution, unresolved market,
   window past data end, band edges 0.30/0.35/0.65), property invariants ("no trade
   sequence may book PnL on tokens never held"), cross-module parity
   (walkforward == targets == oracle), and a 200k-row memory contract. Freeze it like
   `scripts/test_domains.sh`; executors may not edit it.
2. Order atoms by **convention uncertainty, not file**: the clamped position ledger is one
   shared module merged first.
3. Probe heavy runs on a **60 s sample** and record RSS/time before the full pass.
4. Per pick, gate with the atom's own test file; full `--domain data` once per wave;
   `--all` once before push.
5. Set `UV_PROJECT_ENVIRONMENT=/tmp/opencode/venv-<run>` in every brief (no per-worktree
   `.venv`, ~760 MB each); start the next heavy atom as soon as one lands.
6. One research workstream per session where possible.
