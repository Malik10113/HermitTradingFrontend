# Session master — 2026-12-15 — Copy-trade edge v2 (roadmap) and copy_trade refactor

> Historical simulation research only. No profit claims. All verdicts are exploratory on revealed months
> (2026-01..05, 08, 09); every run is a counted variant in `var/edge/holdout_ledger.jsonl`.

## Objective
Implement `docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md` end to end. The owner instruction was to run fully
autonomously and continue through stop gates, logging each one. Then run a behaviour-preserving refactor of
`backend/data/copy_trade/**`. Orchestrated with the `parallel` skill (run `1215-0301`; ledger, briefs and reports
under `/tmp/opencode/parallel/1215-0301/`), using `claude-agent/haiku#high` subagents.

## Landed (44 commits, 6a7dbcc..1b94c81, pushed)
- **Contracts and skeleton:** `contracts.py` Edge v2 section (schemas SKILL_V2, SKILL_PI, SKILL_EVENT, PICTURE,
  DISTORTION, RESPONSE, ATTRIB_LEDGER, FIXED_INSTANT, FRESHNESS and LATENCY; owner and orchestrator constants).
- **Modules:** `skill_bayes`, `fair_value`, `events`, `market_picture`, `distortion`, `response`, `fixed_instant`,
  `latency`, `io`; additions to `book` (micro-structure, freshness, `max_age_s`, quiet-book state), `spine` (leg
  prices) and `attribution` (`ledger_rows`).
- **Drivers:** `run_r4`, `run_r5`, `run_r6`, plus scripts `edge_r4/r5/r6/fixed_instant/freshness/latency.py` and
  `capture_espn_live.py`.
- **Docs:** R4–R6 registrations and notes (`docs/edge/`), `docs/EVENT_SOURCE_LATENCY.md`,
  `docs/edge/QUIET_BOOK_PROBE.md`, `docs/COPY_TRADE_EDGE_V2_RESULTS.md`, data-register entries, CHANGELOG, and
  four trail learnings.
- **Refactor (behaviour-preserving):**
  - removed dead code;
  - added `copy_trade/months.py` and `copy_trade/logistic.py`;
  - `clean_wallet` bucket thresholds come from `BUCKET_EDGES`;
  - `research.io` reuse in `policy_common` and in the scripts;
  - one edge parquet writer (`edge/io.py`, byte-identical);
  - direct tests for the `research/` helpers.
- **Refactor candidates deliberately not merged** (copies differ in edge cases, so merging would change
  behaviour): sltp/model settlement stamp, the finite-number guards, the `_logit` copies, attribution vs harness
  bootstrap, and `research.io` vs edge parquet options.

## Results (see `docs/COPY_TRADE_EDGE_V2_RESULTS.md`)
- **Latency (§0):** no stored receive times exist. The market reacts relative to ESPN's wallclock with a median
  of −1 s and a p95 of 12 s (2,977 goals). This is not the publication delay; that needs live capture with
  `scripts/capture_espn_live.py`.
- **Book freshness:** 1.6% of token-time is fresh (≤ 60 s). Owner rule: a quiet book stays valid until the next
  print (cap 6 h). The probe shows the store is change-driven in play and sparse pre-match. The quiet rule priced
  0 copy decisions, by construction.
- **R4 (skill v2):**
  - The first model was buggy: the skilled group was a dispersion group with μ̂ = 1e-6.
  - The corrected model (μ ≥ 0.01, common τ) finds π ≈ 0.009–0.016 in 2026, and Gate A is clear.
  - The acceptance coverage test is **not met** (15/20 and 14/20 against ≥ 18/20).
  - μ̂ 0.19–0.59 is implausible, probably a Gaussian-approximation failure on few longshot lots.
- **R5:** the distortion model is miscalibrated for skilled events (predicted gap ≈ 0.37 vs realised ≈ 0.022).
  κ sits at the grid maximum and γ ≈ 0. Before costs, the realised gap after skilled buys is +0.022/share,
  against −0.006 after placebo buys. A 12 s lag changes nothing.
- **R6:**
  - T0 **fails**: −0.016/share, CI [−0.046, 0.013].
  - T3 passes only because placebo is worse; at a fixed 5 s delay T3 is not significant.
  - T1 and T2a pass by under 0.6 ¢/share.
  - Maker-bid arm (exploratory, no queue model): fill rate 0.74, +0.028/share filled.
  - G4: `not_available` (no settled unseen months).
- **Fixed instants:** buying every token unconditionally gives about −0.010/share, i.e. the crossing cost.
  Half-time is not available.

## Decisions logged
- **Owner:**
  - §10 defaults;
  - continue through stop gates;
  - past recordings only for latency;
  - quiet-book rule;
  - implement binning and parallel months.
- **Orchestrator:**
  - θ = 0.95 placebo quantile;
  - Beta(1,1) prior;
  - HPD intervals;
  - μ floor 0.01 with a common τ;
  - binning opt-in after it failed the real-data check;
  - partial book walks are not executable;
  - `pipeline.py` (R3) keeps the 60 s rule;
  - rows without ESPN coverage are excluded from distortion and counted.

## Verification
`scripts/test_domains.sh --all`: passed data, indicators, engine, api, frontend and tooling. e2e was skipped by
the operator (it needs a built frontend). `trail check`: no conflicts. Heavy skill tests are marked `slow`.

## Open / next
1. Skill likelihood: switch to an exact binomial or beta-binomial likelihood, or set a minimum lot count, then
   re-test coverage and μ̂.
2. Recalibrate the distortion prior once μ̂ is sane.
3. Build a queue-aware maker-bid simulation before trusting that arm.
4. Run live ESPN capture during matches (≥ 20 events, ≥ 2 leagues).
5. Run the confirmatory G4 when 2026-10 and later months settle; compute the MDE first.
6. Review the R5 registration's `trail_flow` mention against the 2026-12-10 learning.

**Recommendation:** start a fresh session for any new objective.
