# Changelog

Newest first. One entry per discrete change: what changed, why, and what was
measured. Keep entries short enough to scan; link the commit or PR.

## Template

```markdown
## YYYY-MM-DD  <short title>

- **Changed:** <what the diff does, in one or two lines>
- **Why:** <the reason; link the issue, learning or decision>
- **Measured:** <what was run, and the result; "not measured" is a valid answer>
- **Notes:** <anything a reviewer would otherwise have to reconstruct>
```

---

## 2026-12-19  edge3: data defects fixed (lifecycle 1.1.0, Polymarket clock), calibration fixes, research loop

- **Changed:**
  - **Lifecycle:** rejects ingest-time keyEvents wallclocks; builder 1.1.0, rebuilt.
  - **Clock:** new `polymarket_trade_clock` dataset (Data API v2) re-times every edge2 fill.
  - **Calibration:** YES-only fits; rank-checked Koning–Zijm test.
  - **Research modules:** `conditional`, `maker`, `consensus`, `flow`, `sentiment`, wired into the CLI.
  - **Determinism:** `cluster_mean` sums in sorted order.
- **Why:** the 2025 tape clock drifted 0–17 h and 179 lifecycle rows were ingest timestamps; owner asked for a research
  loop.
- **Measured:**
  - **Re-timing:** 99.99 % of fills; decided-at-kickoff matches 73 → 0.
  - **Run:** `var/challenge/edge2/41d83653a37e`.
  - **Survivors:** maker buys on favourites (in-play 65–85¢ +4.9¢, CI +2.7 to +7.2); taker in-play favourite signals
    vanish under a 300 s event lag.
  - **Gate:** `--all` passed.
- **Notes:** `docs/SESSION_MASTER_2026-12-19_EDGE3_DATA_FIX_AND_RESEARCH_LOOP.md`.

## 2026-12-19  edge2: C3 v2 edge-power study (eight estimators, expanding window, data gates)

- **Changed:**
  - **Package:** new `backend/data/challenge/edge2/`: inputs, P1–P4 pre-match estimators, I1–I4 in-play estimators,
    calibrators, expanding-window runner, and `scripts/challenge_edge2.py`.
  - **Data:** football-data closes, 2025 ESPN events from cache, and their register entries.
  - **Gates:** lifecycle plausibility and decided-market gates.
- **Why:** C3 v1 could not resolve ~1¢. Owner asked for every technique discussed, run 2025-only on an expanding window.
- **Measured:** `--all` passed.
  - **Run:** `var/challenge/edge2/4f81e82a8ae0` (6 scored months, 0 reveals).
  - **Precision:** median CI ±0.33–0.59¢ for the CLV-style estimators with an identity calibrator, ±5.1¢ for
    match-weighted settlement.
  - **Flags:** 0 candidates survive a 300 s event-visibility lag.
  - **Data defects:** 177+8 implausible lifecycle rows; 73 matches with post-result prices labelled pre-match.
- **Notes:** `docs/SESSION_MASTER_2026-12-19_EDGE2_C3V2.md`.

## 2026-12-19  C3 edge map, measured spreads, C4 edge sweep, FP risk threshold

- **Changed:** new `backend/data/challenge/spreads.py` + `scripts/challenge_spreads.py` (half-spread per band from L2);
  new `backend/data/challenge/edge_map.py` + `scripts/challenge_edge_map.py` (C3, estimate split; check split gated by
  registered status and a ledger reveal); C3 pre-registration proposal + `docs/challenge/edge_map_registration.json`
  (`status: proposed`); per-bet risk threshold note.
- **Why:** next steps 1–3 of `docs/SESSION_MASTER_2026-12-18_CHALLENGE_C4.md`; owner: fees 1× only.
- **Measured:** `--all` gate passed (197 s). Median half-spread 0.5¢ in every band. C4: 2.2–4.1 P(pass) points per 1¢
  of edge; capped best 26.0% at zero edge. C3 estimate: 346,282 entries, 787 matches, 0 BH candidates, CIs ±5–20¢.
  No reveal spent.
- **Notes:** `docs/SESSION_MASTER_2026-12-19_C3_EDGE_MAP_AND_C4_SENSITIVITY.md`.

## 2026-12-19  stats_mc Monte Carlo gate and --with-stats

- **Changed:**
  - The planted-parameter Monte Carlo tests in `tests/data/test_edge_skill_bayes.py` and
    `tests/data/test_edge_skill_bayes_exact.py` carry the `stats_mc` marker.
  - `scripts/test_domains.sh` excludes `stats_mc` from `--all`, `--domain`, `--group`, `--module` and
    `--changed`, and from `--fast` runs.
  - `--slice edge-stats` includes it, and the new `--with-stats` flag includes it everywhere.
  - `--changed` runs an extra `-m stats_mc` pass when skill_bayes code or its tests change.
  - Each domain prints `== domain: <d> took <N>s`.
  - `TESTING.md` gets a "Monte Carlo gate (`stats_mc`)" section.
- **Why:** those tests took about 2,700 of the suite's 3,228 CPU-seconds. The target is `--all` in 300 s
  or less on 6 cores.
- **Measured:** `scripts/test_domains.sh --all --jobs auto` 1032 s → 195 s (data 112, frontend 35,
  api 21, tooling 18, engine 6, indicators 3), all green, e2e skipped. The `stats_mc` gate
  (`-m stats_mc -n auto`) 549 s, 5 passed + 3 xfailed. The full-grid 20k parity runs 2 × ~51 s.
  `skill_bayes` speedups (EM hoist and batched exact inits, bit-identical; linear-domain `_pi_ll_exact`, ≤ 6.6e-16
  relative, owner-approved with parity tests): the v1 coverage tests went 200–300 s → 117–138 s. Trimmed r4
  fixtures; FactorsPage test 2.5 s → 0.6 s (paste, not type). Session master:
  `docs/SESSION_MASTER_2026-12-19_TEST_SPEED.md`.
- **Notes:**
  - Run `scripts/test_domains.sh --slice edge-stats --jobs auto` or `--all --with-stats` before merging
    anything that touches skill_bayes or its tests.

---

## 2026-12-18  C4 policy search; books.py month window

- **Changed:**
  - `backend/data/challenge/optimiser.py` and `scripts/challenge_optimise.py` search kind × price × risk ×
    bets/day across the convention grid and pick the best worst-case P(pass).
  - The edge is a scenario input only.
  - `backend/data/books.py` now also reads the month after the event month.
- **Why:** this is C4 of the challenge plan. Separately, in-play book snapshots after a month end were missed.
- **Measured:**
  - The `challenge` group passes.
  - FP 10K zero-edge search, 96 candidates: the robust choice is fixed 30¢ at $150 risk, 1/day, with 27.0%
    worst-case P(pass), below the 40% ceiling.
  - See `docs/SESSION_MASTER_2026-12-18_CHALLENGE_C4.md`.
- **Notes:**
  - No staleness or quiet cap was added to books.py: staleness is enforced at `backend/engine/execution.py:715`.

## 2026-12-18  Test suite 2.7x faster; slices; watchdog with LLM diagnosis; g-model divergence flagged

- **Changed:**
  - `tests/conftest.py` pins BLAS, OMP and MKL threads to 1, and Polars too under xdist.
  - `--jobs` adds `--dist worksteal`.
  - `tests/slices.json` and `scripts/test_slices.py` partition every test file into 12 slices, run with
    `--slice` and listed with `--list-slices`.
  - `tests/_watchdog.py` adds per-test budgets and diagnosis bundles.
  - `scripts/diagnose_test_timeouts.py` and the runner's `--diagnose` add opt-in LLM diagnosis.
  - `skill_gmodel.fit_gmodel_exact` flags `diverged` (grid mass exactly 0) and never calls a diverged fit
    converged.
- **Why:**
  - The suite took 2,506 s on 6 cores. Each xdist worker ran OpenBLAS with one thread per core, and on small
    vectors that made the edge fits about 30× slower.
  - The owner asked for separately runnable slices and for automatic diagnosis of runaway tests.
  - Pinning threads exposed that the g-model's `share_above` depended on the BLAS thread count.
- **Measured:**
  - The full Python suite fell from 2,506 s to 922 s wall on 6 cores.
  - The distortion fit took 5.8 s single-threaded, against about 1,300 s per worker before.
  - g-model on the F1 fixture: `share_above` was 0.213, 0.194 and 0.165 at 1, 2 and 6 threads, against a truth
    of 0.149. Parameter norms reached 3e4–7e5, and 139–167 of 201 grid masses were exactly 0 on every fixture.
- **Notes:**
  - v4 g-model numbers are not estimates; see the banner in `docs/COPY_TRADE_EDGE_V4_RESULTS.md`.
  - Penalties (C0 from 0.001 to 1) remove the thread dependence but bias `share_above` to 0.39–0.48.
  - The free NPMLE failed on the tape before (learning 2026-12-17).

## 2026-12-18  FP 10K rules from archived first-party sources; owner conventions; risk-capped run

- **Changed:** The FP 10K file now cites the full FAQ, read from its JSON-LD, and the terms PDF. Both are
  archived with hashes in `docs/challenge/firms/sources/`. Added the 30-day limit and the conditional 15-day
  extension. Added an optional per-bet `max_risk_usd` to the policies. The default grid now uses the bid mark and
  the published fee only.
- **Why:** These are owner decisions: worst-case valuation of open positions, Polymarket's published fees, and
  Polymarket conventions where FP is silent. The earlier research had missed the hidden FAQ answers.
- **Measured:** At zero edge with a 1¢ half-spread, the all-in 84¢ path passes 34.2%, but FP bans it. Policies
  with per-bet risk of $100 or less pass 5–19%. The binding rules are the daily loss limit and the trailing
  EOD floor.
- **Notes:** FP gives no number for "all-in" sizing; asking FP for one is now the top open question. See
  `docs/SESSION_MASTER_2026-12-18_CHALLENGE_ENGINE.md` (follow-up).

## 2026-12-18  Challenge engine: FP 10K rules (C1), path simulator and convention grid (C2)

- **Changed:** Added `backend/data/challenge/`, a pure-Python engine with a sourced firm-rules loader, a path
  simulator, reference policies, closed forms and a convention grid. Added `scripts/challenge_grid.py`,
  `docs/challenge/firms/fundingpredicts_10k.json`, `docs/challenge/README.md`, and DRAFT C3 and C6
  pre-registrations.
- **Why:** These are the pivot plan's next steps 4 and 5. The owner confirmed the OFF-SPEC locations in chat.
- **Measured:** The frozen acceptance oracles pass: gambler's ruin on a lattice, the strict-breach shift and the
  optional-stopping identity. The `--all` run is green, with e2e skipped. In the FP 10K zero-edge grid, the
  target-capped 84¢ policy passes 33.7–34.2% and small even-money bets pass 18–21%, against a 40% ceiling.
- **Notes:** The tape has no fee column, so 1× against 2× is unsettled. The pivot doc's five-win illustration
  needs six wins. See `docs/SESSION_MASTER_2026-12-18_CHALLENGE_ENGINE.md`.

## 2026-12-18  Pivot: funded-challenge pass modelling (research and plan only)

- **Changed:** Added `docs/research/polymarket_prop_challenges/`, which holds the report and five research
  notes on Polymarket-priced prop firms, challenge maths, execution mechanics, reputation and sports edges.
  Added `docs/SESSION_MASTER_2026-12-18_CHALLENGE_PIVOT.md`, which holds the model design (C1–C6), the
  qualitative-read and research loop, and the OFF-SPEC declarations. No code changed.
- **Why:** The owner's end goal is to pass a funded challenge. Wallet-skill persistence is null, both in our
  data and in the outside literature.
- **Measured:** Not measured in the repo. The report's simulation was run in a scratchpad and is to be rebuilt
  with tests as C2.
- **Notes:** OFF-SPEC: the challenge engine is outside `docs/BRIEF.md`. The owner must confirm its location
  before code lands.

## 2026-12-18  Copy-trade edge v4: smooth skill distribution (g-model), Bayes-FDR selection, fit diagnostics

- **Changed:**
  - `skill_gmodel.fit_gmodel_exact`: Efron log-spline g on the δ grid (df 8, C0 0, BFGS), over the exact per-cell likelihood.
  - `skill_select.bayes_fdr_select`, plus a selection option in `events.build_events_month`.
  - R4 `--model gmodel` with `fit_summary_by_month`. R5 `--selection`.
  - `SKILL_PI_SCHEMA` gains `tau`, `fit_converged` and `fit_iter`.
  - R5/R6 v4 provenance checks. Contracts `edge.contracts.v4`.
  - Tooling: `test_domains.sh` no longer falsely BLOCKs the data domain (SIGPIPE under pipefail).
- **Why:** the v3 two-group model summed to 450–850 expected skilled wallets but named 4–6. Owner request; see
  `docs/SESSION_MASTER_2026-12-18_EDGE_V4_SKILL_GMODEL.md`.
- **Measured:**
  - Free NPMLE EM is infeasible at 120k wallets.
  - Smooth g with C0 > 0 leaks a 0.26–0.38 share on nulls.
  - R4 `r4_skill_v4_gmodel`: every 2026 test month has share 0 and an empty skilled set, with g collapsed to about −0.0015/share. 2025 months: 0.05–0.12 at μ ≈ 0.019.
  - R5/R6 not run (owner, 2026-12-18). Details: `docs/COPY_TRADE_EDGE_V4_RESULTS.md`.
- **Notes:** the registration edit re-keys R4 layer versions, as in v3. The df/C0 choice and the F1 fixture amendment were orchestrator calls.

## 2026-12-16  Copy-trade edge v3: exact skill likelihood, distortion recalibration, queue-aware maker bid

- **Changed:** `skill_bayes` exact per-cell Bernoulli likelihood (`fit_two_group_exact`, `lot_cells`) and a
  minimum-lot floor (≥ 20 lots, ≥ 3 matches); R4 `--likelihood exact --floor`. `distortion` fits a prior-mean scale
  β ≥ 0, κ grid to 21,600 s and flags κ at the grid edge; R5 records both. `book.bid_queue_asof` plus a
  back-of-queue maker rule in `response.simulate_actions`; R6 `--maker-mode queue`. Contracts `edge.contracts.v3`
  (`RESPONSE_SCHEMA` gains `fill_frac`).
- **Why:** v2 μ̂ 0.19–0.59 (Gaussian approximation on few longshot lots) made R5 predict a 0.37 gap against 0.022
  realised; the maker arm assumed a fill on any touch.
- **Measured:** exact coverage 19/20, 17/20, 19/20 (π = 0, 0.1, 0.3; acceptance ≥ 18/20 still missed at 0.1).
  2026 μ̂ 0.04; 4–6 wallets per month skilled. R5 skilled predicted gap 0.012–0.021 vs realised 0.009–0.014;
  placebo realised ≈ 0.015. Queue maker: 42% of skilled entries marketable; live fill rate 0.42; fill-weighted
  realised −0.019/share (touch rule had +0.028). See `docs/COPY_TRADE_EDGE_V3_RESULTS.md`.
- **Notes:** variants r4_skill_v3_exact, r4_skill_v3_floor, r5_recal, r6_maker_queue are counted reveals.

## 2026-12-15  Copy-trade edge v2: R4–R6 notes, quiet-book probe, programme results

- **Changed:** edge v2 package (`backend/data/copy_trade/edge/`: skill_bayes, fair_value, events, market_picture,
  distortion, response, fixed_instant, latency, attribution ledger; `edge.contracts.v2`), run drivers and CLIs
  (`scripts/edge_r4.py`, `edge_r5.py`, `edge_r6.py`, `edge_fixed_instant.py`, `edge_freshness.py`, `edge_latency.py`),
  registrations `docs/edge/R4–R6_registration.json`. Docs: `docs/edge/R4_note.md`, `R5_note.md`, `R6_note.md`,
  `QUIET_BOOK_PROBE.md`, and `docs/COPY_TRADE_EDGE_V2_RESULTS.md`.
- **Why:** `docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md` (phases A–E, fixed-instant hypothesis, latency and freshness).
- **Measured:** R4 `r4_skill_v2b` (`var/edge/r4/e527f685de02c47d/`): Gate A clear; known-answer coverage 15/20 and
  14/20, **acceptance not met**. R5 `r5_picture` (`var/edge/r5/r5_picture/`): skilled predicted gap ~0.37 vs realised
  ~0.022 per share, miscalibrated. R6 `r6_response` (`var/edge/r6/r6_response/results.json`): T0 **fail**
  −0.0163 [−0.0458, 0.0129]; T1 pass +0.0028; T2a pass +0.0054; T3 pass +0.0710 only against a worse placebo, and
  fails at every fixed delay. G4 not_available. Fixed instants, freshness and latency summarised from their
  `summary.json` artifacts. Quiet-book probe (`scratch/F5-R1-out.json`): in-play snapshots within 60 s of a print
  95–97%; pre-match sparse. R5 lag-12 variant pending.
- **Notes:** Owner instruction 2026-12-15: continue through stop gates; tripped gates recorded, not stopped on. Binning
  of the skill likelihood is opt-in (fails on real longshot tails). The quiet-book rule cannot price copy decisions
  right after a fill (0 such decisions). No profit claim: all results are exploratory on revealed months.

## 2026-12-15  Copy-trade edge programme: R2, R3 and results

- **Changed:** R2 skill run and R3 model run drivers (`edge/run_skill.py`, `edge/features.py`, `edge/run_models.py`, CLIs), memory bounds, the no_skilled_set path; results in `docs/COPY_TRADE_EDGE_PROGRAMME_RESULTS.md`, artifacts in `docs/edge/`.
- **Why:** plan §5 registrations R2/R3 with one reveal per test month.
- **Measured:** R2 → no_skilled_set (min BH q 0.275–0.337). R3 → T0 fails on base60 (−0.0032 [−0.0055, −0.0011]) and base60_dense (−0.0036 [−0.0051, −0.0022]); T1 passes (+0.0025) but the decision rule bought both sides of 2,786/2,799 conditions (degenerate), and T2b fails. Holdout ledger: 14 reveals, no repeat.
- **Notes:** training subsample capped at 1.0M rows per fold (hash, weight-corrected; 11 GB RAM). Stop rule G3: no Wave 4.

## 2026-12-15  Copy-trade edge programme: waves 0–3 code, G1 / R1

- **Changed:** new package `backend/data/copy_trade/edge/` (contracts, spine, book, match_events, harness, ledger, target, baselines, grid, state, skill, skill_flow, plays, attribution, play_model, q_model, feedback, evaluate, pipeline) with tests `tests/data/test_edge_*.py`; R1 registration `docs/edge/R1_registration.json` and training-month reference `docs/edge/R1_reference.json`.
- **Why:** docs/COPY_TRADE_EDGE_PROGRAMME_PLAN.md (owner objective 2026-12-15).
- **Measured:** `scripts/test_domains.sh --domain data --fast` green. Power: 933 test matches, MDE 0.0459 > 0.04 per share → underpowered; owner amended the effect size to 0.05 per share (5 ticks) before any reveal → G1 **powered**. R1 reference (training months, Conservative fallback, zero fee era): always-buy −0.0083 [−0.0210, 0.0019]; copy-all taker buys −0.0048 [−0.0073, −0.0023]; price-level +0.0090 [−0.0006, 0.0183]; momentum +0.0420 [0.0313, 0.0529] (likely a last-print fill artifact: no book before 2026).
- **Notes:** VAR goal netting off (data-backed); IRLS convergence fix; copied-trade cost split made additive.

## 2026-12-10  Copy-trade audit fixes, batch 2 (remaining A items)

- **Changed:** closed A8, A10, A11, A14–A23 (`4761cbc`…`21608f5`); A13 and A24 confirmed as
  pre-registered behaviour. New `backend/data/copy_trade/cohort_windows.py` applies the
  pre-registered Cohort A decision windows in five runners. Details: audit doc, "Batch 2".
- **Why:** `docs/COPY_TRADE_AUDIT_2026-12-10.md` open items; user decisions on A10 (training-mean
  OOS R² baseline), A15, A16, A17 (skip and count), A19 (decision windows), A23.
- **Measured:** `scripts/test_domains.sh --all` green except e2e (no built app). No report was
  re-run: 16 results docs carry a "not re-run" banner. The sizing-model "negative OOS R²" statement
  (entry below) used the old per-month baseline and is unverified until re-run.
- **Notes:** sharded review found three follow-ups, all fixed: the entry-filter grid runner dropped
  `exit_ts`, so the A11 gate would have silently selected nothing; wallet skill lost prior history
  when windowing; an unresolved remainder of a partial exit kept its stake as a loss.

## 2026-12-10  Copy-trade audit fixes and before/after re-run

- **Changed:** fixed audit items A1 (wallet-skill lookahead), A2 (bootstrap block start), A3
  (anticipation leakage, pre-registration v2), A5/A12 (conversion burn replay, tape double count),
  A6/A7 (rejected exit walks, partial-exit settlement stamp), B1/B2 (slow marker, real-clock sleeps);
  pinned A4 as intended and labelled A9's in-sample interval. `9ea61b8`…`ffc01d4`.
- **Why:** `docs/COPY_TRADE_AUDIT_2026-12-10.md` recommended order items 1–4.
- **Measured:** `scripts/test_domains.sh --all` green except e2e (no built app); wallet-fetch tests
  190.6 s → 5.5 s. Before/after re-run in `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`: A7 moves stop
  policy v1/v2, exit policy and sizing SL/TP materially (e.g. cohort A 10 s `max_positions`
  rejections 18,786 → 9,742); A6 alone moves nothing; feasibility and price band unchanged. First
  runs: anticipation v2 `predictable` (AUC 0.9033), direction `not_directional`, wallet skill
  `not_persistent`.
- **Notes:** four results docs carry a superseded banner. Other `sltp`-path runners (entry
  attribution, risk sizer, sizing model, portfolio, entry filters, volatility trend, wallet
  inventory, diagnostics, profile) were not re-run. Not a profitability claim.

## 2026-12-10  Copy-trade audit

- **Changed:** added `docs/COPY_TRADE_AUDIT_2026-12-10.md`, a read-only audit of the copy-trade
  code for incorrect results, development drag and runtime cost. No code changed.
- **Why:** user-requested review before further copy-trade work.
- **Measured:** copy-trade tests 240.6 s wall of 318.4 s for `--domain data --fast` (both green);
  no script run on real data; impact of the defects on published numbers not measured.
- **Notes:** five high-severity defects confirmed in code (wallet-skill lookahead, direction
  bootstrap, anticipation label leakage, unfilled stop-limit ignoring wallet sells, conversion
  burns not deducted); three affect studies not yet run.

## 2026-12-09  Event-level hedging measurement

- **Changed:** added the frozen event-level hedging pre-registration (v1, then v2 after review),
  the pure match-level hedge-state roll-up (`backend/data/copy_trade/event_hedging.py`), and
  `scripts/copy_trade_event_hedging.py` with tests and `--changed` routing; results:
  `docs/COPY_TRADE_EVENT_HEDGING_RESULTS_2026-12-09.md`.
- **Why:** the run order after the fee/ledger diagnostics names event-level hedging before the
  chain-ledger phases, and the wallet chain fetch is still unfinished, so the measurement uses
  only the existing tape and panel.
- **Measured:** after excluding Cohort B, same-second ties, zero-evidence signals and unreachable
  marks, 793,523 signals had an eligible pre-signal match book; 447,549 had a reachable 30 s mark.
  The event-hedged arm averaged +133.34 bp [+106.22, +162.93] against +66.71 bp [+45.07, +93.59]
  for the not-event-hedged arm; the match-clustered difference is +66.62 bp [+28.68, +103.54].
  Descriptive only: no fee, slippage, delay, sizing, causal or profitability claim.
- **Notes:** the first run's tie rule counted the signal's own fill as an ambiguous same-second
  event, leaving an empty primary table; fixed in `0c932cd`. A clean-context review then found the
  v1 text under-specified (own-fill carve-out, estimand, Cohort B, zero evidence, per-table
  exclusions, cluster unit), so v2 was frozen in `afa5c7d` before any corrected number was quoted;
  a second review found three prose inconsistencies, corrected in v3 (`9c65afd`) with no change to
  the semantics or the numbers. v1/v2 remain on disk and their artifacts under `var/` are
  superseded. `--domain data --fast` green.

## 2026-12-09  Fee re-score identity guard (F1G-001)

- **Changed:** `aggregate_trades` now publishes `identity_delta_usd` per group and the runner
  exports `trades_identity_mismatch_count`, `trades_identity_max_abs_delta_usd`,
  `trades_identity_tolerance_usd` and `trades_stored_slippage_mismatch_count`, failing closed on a
  membership split or arithmetic mismatch while tolerating the documented stored-slippage class;
  artifact `schema_version` 2 → 4.
- **Why:** the recovered F1G-001 latent major: `gross`/`slippage`/`net_excl` are summed on the
  `price_valid` set while `fees`/`net` are summed on the money-complete subset, so the documented
  identity was a property of the frozen tape, not of the code.
- **Measured:** the fee re-score was rerun on the real inputs; it writes schema 4 with zero
  identity mismatches, zero stored-slippage mismatches and a 9.1e-13 maximum residual in all four
  regimes. A synthetic membership split now raises before any artifact write.
- **Notes:** the guard intentionally refuses a run that would publish a broken net; the fee
  pre-registration text is corrected to the shipped schema 4 and field list.

## 2026-12-09  Fee regimes, clean-wallet and duplicate audit

- **Changed:** added the fee/rebate regime math and a gross/constant/historical re-score, a
  fill-level clean-wallet coverage audit, a full-set NegRisk conversion attribution module, and a
  duplicate-position skip audit; corrected the two pre-registrations to the shipped behaviour and
  fixed the review findings. Session master:
  `docs/SESSION_MASTER_2026-12-09_FEE_AND_LEDGER_DIAGNOSTICS.md`.
- **Why:** the fee assumption was stale, the only positive copy-trade evidence was the taker
  markout, and the ledger defect made the clean subset and the duplicate-rule cost unmeasured.
- **Measured:** maker panel fills pay zero fees; cohort A at 30 s moves from −7,591.25 USD gross to
  −13,106.73 USD at a constant 0.05 (5,389.09 fees) and −10,951.09 at 0.03; the taker panel
  markout is +72.55 bp gross, −85.58 bp net at 0.05 and +47.20 bp net under the historical
  schedule. Strict clean wallets are 0/304; covered taker fills are +74.92 bp [42.09, 123.07].
  The duplicate audit reproduces 1,558 fills and 58,195 skips, with 45,526 true duplicates and
  12,669 re-entries; filled-first 30 s markout is −3.68 bp against −6.66 bp for skipped signals.
- **Notes:** conversion attribution has no real-data run yet because the activity/snapshot files
  are absent. Fees are not a profitability claim. `scripts/test_domains.sh --all` is green except
  e2e (no built app).

## 2026-12-09  Role split, event panel and capture curve

- **Changed:** added `backend/data/copy_trade/roles.py` + `scripts/copy_trade_role_split.py`,
  `backend/data/copy_trade/panel.py` + `scripts/build_copy_trade_panel.py`, and
  `backend/data/copy_trade/capture.py` + `scripts/copy_trade_capture.py`, each with tests, plus two
  pre-registrations written before the runs. Results:
  `docs/COPY_TRADE_ROLE_CAPTURE_RESULTS_2026-12-09.md`. Also fixed two fetcher resume boundaries
  (activity→snapshots and snapshot date→date) so a retry no longer replays finished pages.
- **Why:** the role gate decides whether the copy programme is about taker or maker fills; the
  panel is the shared asset for delay, capture and anticipation work; the capture curve prices the
  delay for the first time.
- **Measured:** cohort A, 634,291 fills — taker markout at 30 s **+41.63 bp** [+24.97, +59.57],
  maker **−5.00 bp** [−14.82, +4.83]; verdict **taker**. Capture at 30 s: 5 s delay **0.358**
  [0.091, 0.534], 15 s **0.332** [0.186, 0.472]; no non-zero delay passes the pre-registered
  "half survives" rule. Panel: 1,361,013 rows, 44 columns, 11.85 s.
- **Notes:** the capture pre-registration's `d = 0` row is degenerate (ratio 1 by construction) —
  recorded as a registration defect, not repaired post hoc. The maker branch is not built: the
  cohort's maker fills show no measurable markout. Nothing position-based was used.

## 2026-12-08  Copy-trade exit boundary, net-exposure trigger and simulation performance

- **Changed:** stored the external code review
  (`docs/COPY_TRADE_CODE_REVIEW_2026-12-08.md`) and implemented its performance and
  correctness items: NumPy-masked stop/take scans (loop fallback for unsorted input),
  price paths built only for protective exits, an optional MFE/MAE scan, a single-pass
  portfolio report, one Parquet scan in the feasibility loader, a memoised volatility
  estimate, resolution-time bounds in both exit resolvers, a net-exposure reduction
  trigger beside the unchanged gross baseline, and `scripts/copy_trade_profile.py`
  writing a stage-timing JSON. Results and measurements:
  `docs/COPY_TRADE_PERFORMANCE_RESULTS_2026-12-08.md`.
- **Why:** the review's first three items were one exit-boundary bug, one signal-semantics
  bug and an unmeasured simulator; the sparse print reset it ranked fourth is refuted by
  measurement (full reset 3.61 ms vs +1.21 µs per consumed print and 11.89 ms per sparse
  reset), so it was not merged.
- **Measured:** profiler on `var/factors/trader_tape_events.parquet`: 7,780,757 prints,
  `load_events` 3.59 s, `print_index` 1.87 s, `sell_index` 0.80 s, sampled stages < 3 ms.
  `scripts/test_domains.sh --all` green (e2e skipped: no built app).
- **Notes:** no strategy result was produced and no stored artifact was regenerated.
  Re-running a resolved-market study will select different exits at or after resolution;
  the net-exposure trigger is not wired into any runner until a policy name and a frozen
  registration exist. The on-chain inventory ledger stays blocked on data provenance.

## 2026-12-08  Copy-trade programme review for external audit

- **Changed:** added `docs/COPY_TRADE_PROGRAMME_REVIEW_2026-12-08.md`, a
  self-contained review of the copy-trade line: data provenance and defects, simulation
  model, method discipline, every stage's findings, what works, what does not, code/artifact
  map, reproduction commands, and questions for an external reviewer.
- **Why:** the programme spans twelve stage documents and several negative results; an
  external AI needs one coherent account of what was tested and what the evidence supports.
- **Measured:** not applicable — synthesis of committed results, with the exact data versions
  and artifact hashes quoted.
- **Notes:** no new run and no profitability claim. The review records the missing
  conversion/merge ledger as the main validity threat and recommends a reconciled ledger plus
  new out-of-sample data over another grid or model variant.

## 2026-12-07  Full delay stack for the two-stage risk sizer

- **Changed:** added the full-delay registration
  `docs/copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json`
  (`sha256:296c3628…d6a5`), the full-delay registration note and
  `docs/COPY_TRADE_RISK_SIZER_FULL_DELAYS_RESULTS_2026-12-07.md`. The runner now accepts either
  pinned risk-sizer registration; Stage 1/2 definitions, controls and execution are unchanged.
- **Why:** the two-delay study (10 s and 30 s) was a scope choice, not a property of the data; the
  full stack is 0, 1, 5, 10, 15, 20, 30 s (0/1 identical by whole-second timestamps).
- **Measured:** Kelly-only returns +6.84 % (0/1 s), −17.67 % (5 s), −1.29 % (10 s), +24.71 %
  (15 s), +25.73 % (20 s), −2.80 % (30 s); Kelly + overlay is negative at four delays and never
  has the smallest drawdown. Fixed 1,000 USD is positive at every delay; fixed 2 % is best at
  15/20 s. Artifact `fd70a82c…c2fb`, note `e7d233a9…a9ad`; reruns byte-identical;
  `--group risk-sizer` 11 passed.
- **Notes:** every delay reported, none selected as best. Six OOS months, one tape, before fees;
  no profitability claim.

## 2026-12-07  Two-stage risk sizer: fractional Kelly + volatility/liquidity overlay

- **Changed:** added the frozen registration
  `docs/copy_trade_risk_sizer_preregistration_2026-12-07.json`
  (`sha256:20ea837c…76ce`), `backend/data/copy_trade/risk_sizer.py` (hierarchical
  wallet-win-rate q, fractional Kelly, fixed-horizon volatility × liquidity overlay),
  `scripts/copy_trade_risk_sizer.py`, `tests/data/test_copy_trade_risk_sizer.py`, the
  `risk-sizer` group, and `docs/COPY_TRADE_RISK_SIZER_RESULTS_2026-12-07.md`.
- **Why:** the ridge model had no out-of-sample return signal; this tests a risk-based
  Stage 1 (fractional Kelly from a wallet-calibrated probability) plus a Stage 2 risk overlay,
  as requested.
- **Measured:** six OOS months. Kelly-only: −1.29 % at 10 s and −2.80 % at 30 s; Kelly + overlay:
  −15.14 % / −30.75 %, drawdown up to 69,523.83. Fixed stake: +14.71 % / +27.93 %. Simple
  vol-only: +11.70 % / +16.16 %. The Kelly stage skipped 2,252 / 2,349 signals as no-edge;
  mean q ≈ 0.52; ~39 % of signals had no sigma and used overlay 1.0. Artifact
  `6b31a080…c57c`, note `949d4e2a…552e`; reruns byte-identical; `--group risk-sizer` 10 passed.
- **Notes:** `q` is a wallet win-rate proxy, not a calibrated settlement probability. The
  scheduled-end column is null for every row, so the overlay uses a fixed 60-minute horizon
  (the horizon cancels in the prior-median ratio) and omits the time component. Six OOS months,
  one tape, before fees; no profitability claim.

## 2026-12-07  Expanding-window ridge sizing model with the signal cap removed

- **Changed:** added the frozen registration
  `docs/copy_trade_sizing_model_preregistration_2026-12-07.json`
  (`sha256:878f8a93…88e3`), `backend/data/copy_trade/sizing_model.py` (point-in-time
  features, winsorised ridge fit, monthly expanding predictions, frozen fraction map),
  `scripts/copy_trade_sizing_model.py`, `tests/data/test_copy_trade_sizing_model.py`, the
  `sizing-model` group, and `docs/COPY_TRADE_SIZING_MODEL_RESULTS_2026-12-07.md`. The engine
  now accepts a per-signal fraction override and `signal_notional_fraction=None` (cap removed);
  defaults are unchanged.
- **Why:** the user asked to unfix the 5 % signal-notional cap and size dynamically from market
  conditions with a model trained on an expanding match window.
- **Measured:** six out-of-sample months (2026-01…05, 08). The ridge model's OOS R² is negative
  (−0.0090 at 10 s, −0.0115 at 30 s); it underperforms fixed stake (+8.88 % vs +14.71 % at 10 s;
  −2.36 % vs +27.93 % at 30 s) and fixed fraction at 30 s. Vol-only also underperforms. Cap
  removal raises average position from ~19 to 394–569 USD and turnover from ~1.7× to 7.8–9.1×.
  Artifact `bbd3dc5b…e6c1`, note `75308d8b…2197`; reruns byte-identical; `--group sizing-model`
  8 passed.
- **Notes:** one model family, one feature set, six OOS months, before fees; negative R² is the
  headline. No profitability claim. The cap removal is a capacity assumption, not a result.

## 2026-12-06  Stop-only v2: risk-to-stop sizing and the full metric set

- **Changed:** added the frozen v2 registration
  `docs/copy_trade_stop_policy_v2_preregistration_2026-12-06.json`
  (`sha256:8ad0dcdf…dda6`), extended `backend/data/copy_trade/stop_policy.py` with
  `risk_to_stop` sizing and the stop/take handoff §7 metrics,
  `scripts/copy_trade_stop_policy_v2.py`, `tests/data/test_copy_trade_stop_policy_v2.py`,
  the v2 registration note and `docs/COPY_TRADE_STOP_POLICY_V2_RESULTS_2026-12-06.md`.
  v1 stays frozen and is not rerun; v2 supersedes its scope only.
- **Why:** v1 ran fixed stake only and reported a narrower metric set. The handoff requires
  risk-to-stop sizing and gross/slippage/ROI/cost bps/turnover/holding/MFE-MAE/position/risk/
  concentration/monthly-path reporting before the stop study is complete.
- **Measured:** 14 policies x 2 delays x 2 cohorts, exit 0; artifact and note byte-identical on
  rerun. The risk arm is mostly neutralised by the frozen 5 % signal-notional cap: average
  position ~19.19 USD and average risk ~0.96 USD, not 500 USD. At 30 s risk vs fixed same stop:
  +101.53 USD net at 5 %, −280.38 at 10 %, −280.36 at 20 %; at 10 s the risk arm is materially
  worse (first_sell 5 % −9,461.50 vs −7,563.24 fixed). Fixed-stake stops reproduce v1. Full
  metrics: cost bps 26.6 no-stop → 34–36 with stops; turnover 1.70×; mean holding 20.5 h;
  top wallet share 25.87 %, top month 28.99 %.
- **Notes:** descriptive common-entry contrast, no hypothesis test, fees null, realised equity
  only, Cohort B hindsight-only. Artifact `90539f89…82a1`, note `29c64073…ee31`;
  `--group stop-policy` 16 passed.

## 2026-12-06  Copy-trade stop-only policies with portfolio drawdown

- **Changed:** added the frozen registration
  `docs/copy_trade_stop_policy_preregistration_2026-12-06.json`
  (`sha256:5b227e52…6154`), `backend/data/copy_trade/stop_policy.py` (stop-only policies,
  per-trade rows, common-entry intersection, portfolio mapping),
  `scripts/copy_trade_stop_policy.py` (pinned runner + note), `tests/data/test_copy_trade_stop_policy.py`,
  the `stop-policy` group, and `docs/COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md`. Stage 4 links it.
- **Why:** Stage 2 tested stop/take pairs and Stage 4 tested wallet exits without stops, so the
  portfolio diagnostic had no protective exit. This tests stop-only policies (no take) on both
  wallet anchors and reports realised drawdown/utilisation on common entries.
- **Measured:** eight policies x 2 delays x 2 cohorts; `first_sell_none` fills 10,597 at 30 s and
  `hold_none` 9,211, matching Stage 4's all-entry counts. Cohort A 30 s common entries 8,881:
  `first_sell` net −4,568.17 / DD 9,116.13 becomes −2,796.23 / 3,137.01 at the 5 % stop,
  −3,714.24 / 5,846.95 at 10 %, −2,993.72 / 5,267.72 at 20 %. At 10 s (8,906) stops cut DD by
  1,854–3,092 and are roughly net-neutral. `hold_stop_2000` at 30 s is −984.16 / 5,119.39 vs
  `hold_none` −888.32 / 7,988.06. Cohort B is mixed and hindsight-only. Artifact
  `325b9a94…bcb0`, note `69bc5945…657d`; reruns byte-identical. `--group stop-policy` 10 passed.
- **Notes:** descriptive common-entry contrast, no hypothesis test, no multiplicity correction,
  fees null, equity realised-only. Peak utilisation rises with stops because earlier exits free
  slots and the equity denominator falls; that is not a risk-reduction claim.

## 2026-12-06  Entry filters: grid-wide multiplicity and market-holdout replication

- **Changed:** added the frozen registration
  `docs/copy_trade_entry_filter_grid_preregistration_2026-12-06.json`
  (`sha256:0256dce2…8768`), `backend/data/copy_trade/entry_filter_grid.py` (family
  flattening, Holm/BH correction, deterministic condition split, frozen-cell replay),
  `scripts/copy_trade_entry_filter_grid.py` (pinned deterministic runner + note),
  `tests/data/test_copy_trade_entry_filter_grid.py`, the `entry-filter-grid` test group, and
  `docs/COPY_TRADE_ENTRY_FILTER_GRID_RESULTS_2026-12-06.md`. Stage 3 results link the follow-up.
- **Why:** Stage 3 Holm-corrected only inside each family × cohort × delay cell, so its two
  10 s `price_band` survivors were uncorrected for the 42-cell search and untested on held-out
  markets. The registration fixes both families and the replication rule before the corrected
  run.
- **Measured:** grid-wide Holm over 154 evaluable spec tests (231 listed; 77 cohort-B nulls
  excluded) rejects 0; cell-minima Holm rejects 0; BH q=0.05 rejects 0. The two survivors have
  grid Holm p 0.440716 and 0.575916, BH q 0.194498. On the condition-hash holdout (41,307 rows,
  1,993 conditions) both keep the sign but are not distinguishable from baseline: paired mean
  73.34 and 260.85 USD/month vs 905.32 and 1,028.06 full-sample, raw p 0.7776 and 0.2931,
  within-cell Holm 1.0 → `sign_only`. A rerun reproduced the artifact and note byte-for-byte;
  `--group entry-filter-grid` 13 passed.
- **Notes:** post-selection holdout, cohort membership reuses the tape, paired differences are
  relative to the same-cell baseline, and fees stay null. No profitability or tradeability
  claim. Artifact `d4c229b6…cdd7`, note `4aba63c3…3a64`.

## 2026-12-06  Portfolio membership provenance matches the frozen Stage 1 pin

- **Changed:** `scripts/copy_trade_portfolio.py` now asserts the membership artifact's
  `data_version` against the frozen Experiment C version pinned in
  `docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json`
  (`sha256:044734f0…`) instead of `factor_data_version()`. The artifact records
  `membership_expected_data_version`, and the note states that the panel version
  (`walk_forward_cohorts_v3`) deliberately differs from the factor-input version
  (`trader_factors_v2`). `docs/COPY_TRADE_PORTFOLIO_RESULTS_2026-12-06.md` and the runner's
  reproduction command are updated; `tests/data/test_copy_trade_portfolio_runner.py` pins the
  Stage 1 value and adds a drift test.
- **Why:** the previous guard compared two different version namespaces. The artifact
  `sha256:044734f0…` was already the frozen, byte-identical membership file
  (`b47d4999…`); a rebuild would reproduce the same panel version, so the default run could
  never pass and the "rebuild" advice was wrong. Stage 1 states Cohort A is frozen and never
  recomputed.
- **Measured:** `scripts/test_domains.sh --group portfolio` 70 passed; default
  `uv run python scripts/copy_trade_portfolio.py` exit 0 with `membership_stale: false`;
  a second run reproduced JSON, note and trades byte-for-byte. Metrics are unchanged (cohort A
  `fixed_stake` final 92,962.22 USD, −7.04 %, drawdown 9,070.19 USD; cohort B
  `fixed_stake` 100,910.75 USD, +0.91 %); 24,368 trade rows. New JSON
  `60308616…92f4`, note `c87a596e…27b6`; trades parquet unchanged `6f2fa989…8592`.
- **Notes:** a membership artifact that is not the frozen Cohort A file still fails closed;
  `--allow-stale-membership` remains the explicit opt-in that records `membership_stale: true`.
  No engine, data or registration file changed.

## 2026-12-06  Sharded review with per-shard fixes

- **Changed:** the `/parallel` review is split into a semantics shard (registrations/contracts),
  a docs shard, and one shard per feature (`scripts/review_shards.mjs plan`). Each reviewer
  writes findings JSONL; a validated `blocker`/`major` starts a fix atom for that shard while the
  other shards keep reviewing. `review_shards.mjs findings` validates, dedupes by `path:line`, and
  prints the routing. The tooling domain now runs every skill `test_*.mjs`.
- **Why:** a whole-diff reviewer returns once, so every fix waited for the slowest full read;
  the 1206-1507 run spent roughly 50–70 of 164 minutes in review/fix cycles.
- **Measured:** 13 new node tests; tooling 53 tests; `scripts/test_domains.sh --all` green (one
  timing-sensitive frontend run failed once and passed on rerun; no code change touched it).
- **Notes:** `trail check` reports four keyword conflicts on the skill docs; they are false
  positives (the diff keeps briefs/reports out of reviewer context and explicitly does not wait
  for a stalled executor).

## 2026-12-06  Feature test groups for the fast inner loop

- **Changed:** `tests/groups.json` binds a leaf feature to the exact test files that cover it;
  `scripts/test_domains.sh --group <name>` runs only those files, and `--changed` / `--module`
  prefer a group while still mapping every ungrouped path to its domain. `scripts/test_groups.py`
  validates the manifest; `TESTING.md` documents the rules.
- **Why:** a leaf change ran the whole 73-file data domain (164 s) for a three-file feature.
  Groups cut the inner loop to seconds without weakening the `--all` gate.
- **Measured:** `scripts/test_domains.sh --all` green (e2e skipped as unconfigured); tooling suite
  53 tests. `--group entry-filters` 3.6 s, `--group portfolio` 1.8 s versus `--domain data --fast`
  164 s. `--changed` on a mixed change selected `group:entry-filters tooling`.
- **Notes:** shared modules (`sltp.py`, `model.py`, `backend/engine/`) stay ungrouped so their
  changes still run the domain. An unknown group, a missing test file, a duplicate path, or a path
  outside the repo exits `2`, never a silent pass.

## 2026-12-06  Copy-trade portfolio reporting / realised equity, drawdown and utilisation

- **Changed:** added `backend/data/copy_trade/portfolio.py` (realised equity path, max drawdown
  against base and running peak, event-tick utilisation, concurrency, daily returns),
  `scripts/copy_trade_portfolio.py` (registration-pinned runner, atomic JSON + trade parquet +
  note, `--allow-stale-membership`, `--note-only`), the frozen registration
  `docs/copy_trade_portfolio_preregistration_2026-12-06.json` (`sha256:7bb227c6…31c2d`), and
  `docs/COPY_TRADE_PORTFOLIO_RESULTS_2026-12-06.md`. No engine path changed.
- **Why:** after Stages 1–4 the matrix had per-trade nets but no portfolio path: no equity curve,
  drawdown denominators, utilisation, concurrency or daily returns. The registration fixes those
  definitions before the first run.
- **Measured:** full run exit 0 in ~12–22 s; 4 evaluable cells plus 2 `risk_to_stop`
  `not_applicable` (`no_stop_in_exit_policy`); 24,368 trade rows; JSON, parquet and note
  byte-identical on repeated runs. Cohort A `fixed_stake`: final 92,962.22 USD, −7.04 % of base,
  max drawdown 9,070.19 USD (9.07 % of base / 8.90 % of peak), peak utilisation 11.12 % at all
  event ticks, time-weighted mean 0.90 %, peak concurrency 100. Cohort B `fixed_stake`
  (hindsight): final 100,910.75 USD, +0.91 %, max drawdown 5,837.86 USD, peak utilisation
  15.11 %. No profitability claim; fees null.
- **Notes:** membership `var/factors/walkforward_consistency.json` is the frozen Experiment C
  artifact (`sha256:044734f0…`, file `b47d4999…`). That version uses the
  `walk_forward_cohorts_v3` panel namespace and is deliberately different from factor data
  version `sha256:73c737…` (`trader_factors_v2`); the Stage 1 registration records the
  difference. The first implementation misread that difference as staleness and used
  `--allow-stale-membership`; corrected by the membership-provenance entry above. Equity is
  realised only; open positions are never marked. Deterministic artifacts:
  `copy_trade_portfolio.json`
  `226b4cd84620305a17ea7ce0b25106e24d00fd7a5c648f2ec493b0b1169f6beb`, note
  `ffd65d4f985e7f4771a6e0296a652e721c4612e5350f6b4f479b984660460a2e`, trades parquet
  `6f2fa9896a96a1a4c80e32c916dcca3a3a3a13608133268c2ca3870b97318592`. Review 1 BLOCKed
  exit-only utilisation, unchecked membership and claimed-but-absent sizing pins; review 2
  BLOCKed incomplete cap/bankroll pinning; final review PASS. Commits `5d93067`, `7d16238`,
  `d319aed`, `580e599`, `3612c78`, `f42908f`.

---

## 2026-12-06  Copy-trade entry filters / Stage 3 one-at-a-time bands

- **Changed:** added `backend/data/copy_trade/entry_filters.py` (band matrix, expanding and
  full-sample selection, Newey–West paired test, condition-clustered interval),
  `backend/data/copy_trade/entry_filter_contracts.py` (frozen bands and display labels),
  `scripts/copy_trade_entry_filters.py` (registration-pinned runner, atomic artifact + note,
  `--note-only`), the frozen registration
  `docs/copy_trade_entry_filter_preregistration_2026-12-06.json` (`sha256:be0d9f5d…d5ae3`), and
  `docs/COPY_TRADE_ENTRY_FILTER_RESULTS_2026-12-06.md`. No engine path changed.
- **Why:** Stage 3 of the 2026-12-04 research note asks whether one pre-signal band changes the
  Stage 1 per-trade outcome distribution. Only `signal_price` and point-in-time
  `wallet_settlement_roi` may be filtered; post-delay fields such as `copy_entry_vwap` are
  leakage.
- **Measured:** full run exit 0 in ~11 s; 42 cells; 85,057 Stage 1 rows; artifact and note
  byte-identical on repeated runs. Cohort A at 30 s has no Holm-adjusted p below 0.05 in either
  view (full-sample minima 0.1119 for `price_band`, 0.6314 for `wallet_roi`). Correcting the
  expanding test changes the conclusion: five full-sample values are below 0.05, only two survive
  after pairing selected months, both `price_band` at 10 s (`0.00 <= p < 0.10` 0.01717,
  `0.90 <= p <= 1.00` 0.01894); `0.75 <= p < 0.90` at 10 s moves from 0.04897 to 0.9464. No
  profitability claim; fees null.
- **Notes:** Cohort B is a fixed hindsight wallet set with no chronological dimension, so it is
  full-sample only and never pooled with A. `full_sample` is an in-sample upper bound; Holm
  covers one family × cohort × delay, not the 42-cell grid. The largest band (`wallet_roi`
  `0% <= ROI < 20%`) carries about 85 % of cohort A rows, and `price_band`
  `0.50 <= p < 0.75` is negative at every delay. Deterministic artifacts:
  `copy_trade_entry_filters.json`
  `6080bf48ed194489dd7a04c3fdac8425f2b4142b159eb2be1768333ecc006a1c`, note
  `6a6707990bcf8cb3bd37861b7b61fcad330b9d53ddb60b255f67169722a93e14` at `f42908f`; the artifact
  is deterministic and the results doc quotes this master-rerun hash. Commits `6d613ff`, `73e3acd`, `5c38d12`,
  `1016c94`, `7a98020`.

---

## 2026-12-05  Copy-trade exit-policy comparison / Stage 4

- **Changed:** added the Stage 4 engine (wallet-exit policies `first_sell`, `reduction_full`,
  `reduction_proportional`, `hold_to_settlement`; `SellIndex.sells_between`;
  `select_reduction_trigger`; `inventory.signal_side_holdings`), the frozen registration
  `docs/copy_trade_exit_policy_preregistration_2026-12-05.json`, the runner
  `scripts/copy_trade_exit_policy.py` with a deterministic artifact/parquet/note, and
  `docs/COPY_TRADE_EXIT_POLICY_RESULTS_2026-12-05.md`.
- **Why:** Stage 4 of the 2026-12-04 research note: the Stage 2 diagnostic showed the copy's PnL
  separated by what the wallet did after the signal, but it could not say whether mirroring a
  reduction survives delay, slippage and partial fills (`docs/COPY_TRADE_WALLET_INVENTORY_RESULTS_2026-12-05.md`
  §10). Stage 4 tests that with a new registration.
- **Measured:** full run exit 0 in ~104 s, 386,849 trade rows, 0 join mismatches, canonical
  JSON/parquet/note byte-identical on repeated runs and `--note-only` reproduces the note. On the
  common-entry sample at 30 s, Cohort A net: any sell −$3,260.28, 50 % full −$729.49, 50 %
  proportional −$878.14, 100 % full −$1,697.96, hold −$257.01; Cohort B (hindsight): any sell
  −$2,185.13, 50 % full −$1,940.74, 50 % proportional −$1,690.48, 100 % full −$1,258.28, hold
  −$650.26. Holding is least negative at every delay; the 50–99 % trigger bucket is positive in
  Cohort A (+$579.09, n=547) but the non-triggered majority still carries the settlement loss. No
  profitability claim.
- **Notes:** review 1 BLOCKed the first artifact because policies had different entry samples while
  the note claimed identical trades; the fix wave added `entry_sample` and a `common_entry`
  intersection, split designed proportional remainders from liquidity shortfalls
  (`shares_target`, `fill_shortfall_shares`, `liquidity_partial`), and amended the registration to
  the new canonical hash `sha256:e03767e0…ee35`. Review 2 PASSed. All-entry operational numbers and
  the common-entry comparison are reported separately because they answer different questions; the
  Cohort B all-entry sign flips against the common-entry sign. `5aa62cb`, `4f0502c`, `c2bb5f3`,
  `6dd3234`, `86ea821`, `8c745e5`.

---

## 2026-12-05  Copy-trade wallet inventory / Stage 2 diagnostic

- **Changed:** added `backend/data/copy_trade/inventory.py` (YES/NO average-cost inventory,
  hedges, reductions, unmatched-sell counter), `scripts/copy_trade_wallet_inventory.py`
  (behaviour diagnostic, trade parquet, artifact, note), a frozen registration and
  `docs/COPY_TRADE_WALLET_INVENTORY_RESULTS_2026-12-05.md`. No engine path changed.
- **Why:** Stage 2 of the 2026-12-04 research note: a complement purchase is a hedge, not an
  exit, and the copy should know how much of the original wallet position is actually closed.
- **Measured:** full run exit 0 in ~50 s; byte-identical JSON/parquet/note across two runs;
  30 s totals unchanged (Cohort A −$7,591.25, Cohort B +$618.73). At 30 s the copy loses
  −$13,231.82 on trades where the wallet added, held or only hedged, and makes +$5,640.57 on
  trades where it reduced, closed or reversed. The 50–99 % reduction bucket is still negative
  (−$745.31), so a simple “exit on any sell” rule is not enough. No profitability claim.
- **Notes:** unmatched sells are explicit (2,183 Cohort A signals, 4.39 M shares) because the
  tape omits some acquisition paths; inventory is a lower bound. Post-signal behaviour is a
  diagnostic label, never an entry filter.

---

## 2026-12-04  Copy-trade entry attribution / expanding-window wallet history

- **Changed:** added `backend/data/copy_trade/attribution.py` (logit/bps
  deterioration, deciles, bucket summaries), `backend/data/copy_trade/wallet_history.py`
  (point-in-time wallet ROI/Brier/calibration/holding/sell edge on an expanding window),
  `scripts/copy_trade_entry_attribution.py` (cohort × delay trade dataset, artifact, note),
  and `docs/COPY_TRADE_ENTRY_ATTRIBUTION_RESULTS_2026-12-04.md`, with a frozen registration
  and tests. No engine path changed.
- **Why:** the 2026-12-04 research note asks whether copied trades lose because the wallet
  chose badly or because the copy entered late, and requires wallet scoring on earlier data
  only. This is Stage 1 (descriptive attribution); inventory, entry filters and holding
  policy remain separate registrations.
- **Measured:** full run exit 0 in ~45 s, byte-identical JSON/parquet/note across two runs.
  Cohort A 30 s reproduces the prior wallet-only benchmark exactly (−$7,591.25; settlement
  6,893 / −$12,642.52, wallet-sell 3,701 / +$5,051.27). Entry deterioration is non-monotone;
  the 0.50–0.75 price bucket carries 99 % of the loss; the expanding wallet-ROI buckets are
  not monotone. No profitability claim.
- **Notes:** no scheduled match-end source exists, so `time_to_scheduled_end_s` is null with
  `no_scheduled_end_source`; no nominal duration was substituted. Fees stay null. Cohort B
  is labelled hindsight and not pooled.

---

## 2026-12-04  Copy-trade price-band / 0–30 second study

- **Changed:** added a separate price-band registration
  (`docs/copy_trade_price_band_preregistration_2026-12-04.json` plus its
  note), `backend/data/copy_trade/bands.py` (rolling/expanding/full-sample
  selection), `scripts/copy_trade_price_band.py`, and
  `tests/data/test_copy_trade_price_band.py`; the fill walk now accepts an
  optional absolute price band on entry and exit. The result note is rendered
  from `var/factors/copy_trade_price_band.json` (gitignored).
- **Why:** the owner considers the earlier 5-minute/1-hour ladder stale and
  wants a 0–30 second ladder with a price band around the copied wallet’s fill,
  selected month by month.
- **Measured:** `uv run python scripts/copy_trade_price_band.py` on the current
  event frame, exit 0, deterministic artifact across two runs. Cohort A is
  negative under rolling, expanding and full-sample selection at every delay;
  rolling 1 m at 30 s is −$7,455.00. Cohort B rolling 1 m is positive only at
  30 s (+$1,880.49), is negative at 0–20 s, and the 30 s result is carried by
  2026-05 (+$7,560.37, larger than the total); the full-sample +$3,564.91 is
  in-sample. 0 s and 1 s coincide because the tape is second-granular.
- **Notes:** this is a new study, not an edit to v2. The band is absolute
  probability (`0.25¢ … 10¢`) and applies to entry and exit; out-of-band prints
  are skipped without consuming liquidity. Fees remain unavailable.

---

## 2026-12-03  Copy-trader feasibility for the consistency cohort and the hindsight top five

- **Changed:** added the frozen copy-trade registration
  (`docs/copy_trade_feasibility_preregistration_2026-12-03.json` plus the
  human note), `backend/data/copy_trade/` (delay ladder, next-print fill walk,
  caps, mirrored exits, settlement, five execution profiles, monthly/gate
  metrics), `scripts/copy_trade_feasibility.py`, and
  `tests/data/test_copy_trade_feasibility.py`; mapped the runner and test to the
  `data` domain. The result note is rendered from
  `var/factors/copy_trade_feasibility.json` (gitignored).
- **Why:** the Experiment C handoff asks whether either the consistency cohort
  or the five hindsight wallets can be copied at all after realistic delay,
  caps and capacity, and to report the answer honestly when it is not feasible.
- **Measured:** `uv run python scripts/copy_trade_feasibility.py` on the
  rebuilt event frame (`15,582,910` rows, current `factor_data_version`), exit
  0, deterministic artifact across two runs. Both cohorts fail the pre-declared
  5-minute gate under Conservative/Stress. Cohort A: 10,636 filled of 284,938
  signals, `net_excl_fees` −$6,151.00, ROI −0.0615, max DD $7,916.52; the delay
  ladder is non-monotonic (1 h positive, 30 s and next bar strongly negative).
  Cohort B (hindsight, not a selector): 1,558 filled of 60,177, `net_excl_fees`
  −$126.61, ROI −0.00127; the 0 s, 30 s and 1 h cuts are positive while 5 min and next
  bar are negative. Fees are not
  available in the tape and are never assumed zero; every net figure is
  `net_excl_fees`.
- **Notes:** prints are a shared pool depleted by every copy fill and exit;
  a wallet sell at or before the copy's own delayed entry is not an exit;
  missed closes and unfillable sells are counted. v2 of the registration
  (`sha256:f748…`) supersedes the v1 draft after the shared-liquidity and
  exit-timing review fixes; v1 remains in the tree as history. The existing event cache was
  stale (`88d9…`, 15,527,630 rows); the run rebuilds it to `73c7…`,
  15,582,910 rows. The membership panel is frozen at `044734…` and is not
  recomputed; that version difference is recorded in the artifact and note. The
  first registration draft was superseded before the reported run by a frozen
  same-timestamp tie-break (new hash) needed for byte-identical reruns.

---

## 2026-12-03  Experiment B adaptive-q: post-hoc 1/3/5 fragility check

- **Changed:** added `scripts/adaptive_q_fragility.py` (with
  `tests/data/test_adaptive_q_fragility.py`) implementing the frozen
  `docs/EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_SPEC_2026-12-03.md` §3–§10, and
  wrote `docs/EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_2026-12-03.md` from the
  resulting `var/factors/adaptive_q_fragility_135.json` (gitignored). Both size
  cuts now carry a raw and a winsorized summary from the same four pooled
  bounds, the reproduction gate checks every per-month raw paired difference
  (not only the aggregate), and `scripts/test_domains.sh` owns the script and
  its test under the `data` domain.
- **Why:** the 1/3/5 adaptive-q headline (mean `32.20` pp over 12 months) was
  reported without a check of how much of it sits in one month or in small
  cohorts; the spec fixed the cuts, bounds and tolerances before the numbers
  were produced.
- **Measured:** `timeout 900 uv run python scripts/adaptive_q_fragility.py` on
  data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
  — exit 0, 144.9 s wall, 7.13 GiB peak RSS, 18 reproduced membership sizes and
  12 per-month raw differences within `0.10` pp, reproduction gate passed
  (mean/sd/t within `0.10` pp / `0.10` pp / `0.05`). Raw primary mean `32.20`
  pp, winsorized `18.04` pp; `cohort_size >= 20` `9.02` pp raw / `8.55` pp
  winsorized over 6 months; dropping `2026-01` (`214.31` pp) leaves `15.65`
  pp. The note separates the 18-month median (`14.5`) from the primary-set
  median (`19.5`).
- **Notes:** post-hoc, in-sample arithmetic on existing data; no p-value or
  recommendation, and no change to the frozen registrations, runner, panel or
  cache. `scripts/test_domains.sh --domain data` and `--domain tooling` pass.

## 2026-12-03  Experiment B adaptive-q: exploratory 1/3/5 results

- **Changed:** ran the frozen exploratory 1/3/5 adaptive-q variant and added
  `docs/EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md` with the q path,
  full monthly table, paired summary, data-coverage caveats and a post-hoc
  sensitivity excluding the partial `2026-08` window. Documentation only; no
  code, script or registration changed.
- **Why:** the exploratory registration
  (`sha256:64260c61…1581c3`) must be executed once as frozen and its output
  recorded descriptively, after the 1/3/5 grid and 6-month warm-up were chosen
  from earlier results on the same panel.
- **Measured:** `uv run python scripts/rolling_cohort_adaptive.py --q 0.01 0.03
  0.05 --metric shrunk_roi --min-notional-usd 10000 --min-resolved-markets 20
  --horizon-months 2 --decision-delay-days 7 --warmup-months 6
  --min-closed-months 6` on the reused panel (129,546 rows / 14,051 wallets /
  27 months), data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`,
  code `6effdca`. Wall clock 222.2 s, peak RSS 7.34 GiB. 18 evaluation months,
  q path `{0.01: 11, 0.03: 0, 0.05: 7}`; 12 months with a non-null paired
  difference: mean `32.20` pp, sd `60.50` pp, Newey–West lag-1 t `1.98`,
  power `0.36`, MDE `53.73` pp at α = 0.05. Artifact
  `var/factors/rolling_cohort_adaptive_q_135.json` (gitignored).
- **Notes:** exploratory only; no verdict, p-value or recommendation is added
  and the sensitivity replaces nothing. Six months are gaps/not-yet-realised
  and stay `null`; `2026-08` is a partial window and the 1% cohorts are tiny
  (11–24 members). Comparators are descriptive-only, not independent evidence.

## 2026-12-03  Experiment B adaptive-q: data-coverage disclosure, comparator identity, pinned window boundaries

- **Changed:** `scripts/rolling_cohort_adaptive.py` now records the resolved
  settlement/lifecycle paths in `provenance` (the same paths it hands to
  `forward_returns`), derives the cohort label and the `q_counts` key from one
  rounding, and applies the duplicate `(wallet, month_index, cohort)` guard to
  the adaptive forward frame as well as the fixed-cohort one; `_window_ends`
  states that closure is nominal, not a coverage rule. The results note gains a
  **Data coverage** section (tape max `2026-10-04T23:59:28Z`; `2026-08` marked
  partial), a post-hoc descriptive sensitivity over the ten complete windows,
  and an explicit statement that the adaptive series is the same cohort as the
  pilot's fixed `q = 0.05` series, not independent corroboration. Tests pin the
  gap-month/nominal-omission closure, the single-rounding labels, the resolved
  provenance and the adaptive duplicate guard.
- **Why:** wave review found the note presented the partially realised `2026-08`
  window as realised without naming the tape cutoff, implied independence from
  the pilot comparator, and contradicted itself on which month was the last
  non-null one.
- **Measured:** re-ran the frozen command (panel reused, data version
  `sha256:044734f0…808c5a`). Primary `summary` unchanged: `n_months` 11, mean
  `26.304485650162412` pp, sd `56.72315732081679`, Newey–West lag-1 t
  `1.7143020631048829`, power `0.24514681491856843`, MDE `53.14137633214931` pp;
  `q_counts` `{0.05: 15, 0.10: 0, 0.20: 0}`. Wall clock 201.7 s, peak RSS
  7.24 GiB. Descriptive sensitivity excluding `2026-08`: n 10, mean `29.47` pp,
  sd `58.76` pp, t `1.81`, power `0.25`, MDE `58.45` pp.
  `scripts/test_domains.sh --domain data` green.
- **Notes:** descriptive only; no verdict, p-value or significance is added and
  the sensitivity replaces nothing. Accepted risks, unchanged: the tests' fake
  `forward_returns` does not exercise `outcome_months` numerics; `_gap_mapping`
  falls back to a contiguous window when a year lacks Aug/Sep (inherited from
  the frozen pilot); `_monthly_means` excludes null-ROI members from its
  denominator (pilot behaviour). Monthly means come from a parallel
  aggregation, so regeneration can shift float last bits; the note reports
  values, not a bit-identical artifact.

## 2026-12-03  Experiment B adaptive-q: registered procedure run, descriptive results note

- **Changed:** ran the frozen adaptive-q procedure and added
  `docs/EXPERIMENT_B_ADAPTIVE_Q_RESULTS_2026-12-03.md`, which transcribes the
  artifact (q path, monthly table, paired summary) plus a labelled fixed-q pilot
  comparator. Documentation only; no code, script or registration changed.
- **Why:** the adaptive-q registration
  (`sha256:4a20f387…b51a211`) must be executed once as frozen and its output
  recorded descriptively, before anything is said about the procedure.
- **Measured:** `uv run python scripts/rolling_cohort_adaptive.py --q 0.05 0.10
  0.20 --metric shrunk_roi --min-notional-usd 10000 --min-resolved-markets 20
  --horizon-months 2 --decision-delay-days 7 --warmup-months 12
  --min-closed-months 6` on the reused panel (129,546 rows / 14,051 wallets / 27
  months), data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`,
  code `c43dead`. Wall clock 276.7 s, peak RSS 7.51 GiB. 15 evaluation months,
  q path `{0.05: 15, 0.10: 0, 0.20: 0}`; 11 months with a non-null paired
  difference: mean `26.30` pp, sd `56.72` pp, Newey–West lag-1 t `1.71`,
  power `0.25`, MDE `53.14` pp at α = 0.05. Artifact
  `var/factors/rolling_cohort_adaptive_q.json` (gitignored).
- **Notes:** descriptive only, no verdict; no p-value, rejection or significance
  is reported, and no q is promoted. Four months are gaps/not-yet-realised and
  stay `null`. The pilot comparator rows are a fixed-q descriptive benchmark
  that informed no frozen parameter.

## 2026-12-03  Experiment B rolling-cohort pilot: runner, selector, frozen protocol, descriptive results

- **Changed:** the rolling top-q% cohort selector
  (`backend/data/factors/rolling.py`, custom cohort names in
  `backend/data/factors/walkforward.py`), the pilot CLI
  (`scripts/rolling_cohort_pilot.py`) and the frozen protocol
  (`docs/EXPERIMENT_B_PILOT_2026-12-03.md`) landed, and
  `docs/EXPERIMENT_B_PILOT_RESULTS_2026-12-03.md` transcribes the pilot
  artifact into tables. The note is descriptive only and carries no verdict.
- **Why:** Experiment B needs a monthly re-derived cohort, a same-month
  `active_10k` baseline and a matched hash-random control before any verdict
  specification is worth freezing.
- **Measured:** the frozen command in the protocol (q `0.05 0.10 0.20`,
  `shrunk_roi`, 2-month horizon, 7-day delay, 12-month burn-in, seed
  `20261201`) on panel `129,546` rows / `14,051` wallets / 27 months
  (`2024-08`…`2026-10`), data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`,
  code `7e587fc`. Over 11 months with a non-null paired difference the rolling
  series' mean difference vs `active_10k` is `26.30` / `22.93` / `22.24` pp and
  the random control's `11.98` / `13.74` / `16.46` pp at q `0.05` / `0.10` /
  `0.20`; implied power `0.07`–`0.25`, MDE `49.22`–`53.14` pp; four evaluation
  months have a null difference. Artifact `var/factors/rolling_cohort_pilot.json`
  (gitignored).
- **Notes:** the largest month is `2026-01` in all six series
  (`174.25`–`188.36` pp), so the means rest on one month; the three `q` values
  are a multiplicity statement, not three tests. No p-value is quoted and no
  `q` is promoted.

## 2026-12-02  P0-b v2: 2024 EPL undated markets, 17-month gap-aware holdout, HAC power

- **Changed:** the sibling builder (`/root/FundedBetBacktesting`, branch
  `fix/epl-undated-2024`, commit `66970bd`) resolves the 69 legacy
  `epl-<home>-vs-<away>` events (207 markets, 27,640 fills) to dated match keys
  from `big4_matches`, moves `EPL_START` to 2024-08-01, and adds the markets to
  the tape and `polymarket_markets.parquet` (414 selection rows, all
  `settlement_match = true`; 0 mismatches). The tape's event-date coverage now
  starts 2024-08-16 (first fill 2024-08-13T19:19Z) and the panel has 129,546
  rows / 14,051 wallets / 27 months (2024-08…2026-10).
  In this repo, power/MDE now use the same Newey–West lag-1 standard error as
  the verdict; `partial_window_months` flags a window that outruns the tape; the
  contiguous forward path has a frozen golden fixture; the data register is
  re-measured and `verify` is clean (14 OK, 0 drift).
- **Why:** the handoff asked for one upstream 2024 check and the v2 holdout.
  The check found the August–September markets were excluded by an undated-slug
  bug, not absent; the May→August pair is still impossible (0 May 2024
  markets). The v2 registration freezes 17 decision months and a gap-aware
  2026-05 → 2026-08/09 window.
- **Measured:** artifact data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`,
  code `6ea56da`, builder `walk_forward_cohorts_v3`, canonical registration
  `sha256:a0fa58c9b90fd227ee8b14b401e58d1c93d170a661633d480f36247b756994c8`.
  Verdict: `rejected = 2`, `failed = 0`, `not_evaluable = 0`; A2 `n = 17`,
  `mean_diff_pp = 53.410`, `p_adjusted = 0.03891`, `power = 0.4117`,
  `mde_pp = 79.24`; A3 `n = 16`, `mean_diff_pp = 70.809`,
  `p_adjusted = 0.03861`, `power = 0.5518`, `mde_pp = 90.70`. A3's 2024-11 is
  dropped (its lone member has no realised forward fill, so the month's A3 mean
  is null); `partial_window_months = ["2026-08"]` (four UTC days of October
  enter that window). Sensitivity on the pre-extension tape (7,763,815 fills,
  panel 127,290 rows)
  also rejects: A2 `p_adjusted = 0.03456`, A3 `0.02702`. Panel 6m52s at
  6,130 MiB; forward 69s at 7,196 MiB.
- **Notes:** 2024-08/09 are in the panel but both primary cohorts are empty
  there (0 A2/A3), so the v2 holdout stays 2024-11…2026-08. Both rejections are
  evidence against the null for this design, not a profitability claim; the
  power is still below 0.80 and the test is a pre-registered temporal
  replication, not a true out-of-sample test of the thresholds. The 2025-04
  window covers May plus the empty June, so its ROI uses one trading month.
  The artifact is `var/factors/trader_walkforward.json`.

## 2026-12-02  Pre-registered P0-b walk-forward: decision delay, corrected verdict, seasonal windows

- **Changed:** `scripts/build_trader_walkforward.py` accepts
  `--preregistration docs/p0b_preregistration.json` and `--decision-delay-days`;
  each forward row now carries `forward_window_start` (month end + delay); the
  artifact gains `preregistration` (id, path, SHA-256, spec), `verdict` (Holm
  over the two registered hypotheses, Student-t `df = n − 1`, Newey–West lag 1)
  and `seasonal_windows` (four summer month-ends, per-cohort empty/thin lists).
  `docs/RESEARCH_WS1_STATISTICAL_VALIDATION.md` is rewritten to this run and the
  implementation plan marks P0-b delivered.
- **Why:** the previous A3 result did not survive any multiple-testing
  correction and the thresholds were developed in-sample on the same tape; the
  next test had to fix cohorts, horizon and delay in writing before it ran.
- **Measured:** canonical run at `--horizon-months 2 --decision-delay-days 7`:
  panel 127,290 rows / 13,965 wallets / 25 months, forward 29,325 rows /
  5,416 wallets, 2,314,326 naked sells excluded. Panel phase 3m32s at 3,753 MiB
  peak RSS; forward phase 56s at 6,388 MiB (logged warning: over the 6,144 MiB
  budget). Verdict `rejected = 0`, `failed = 0`, `not_evaluable = 2`,
  `n_evaluable = 0`: both hypotheses have 5 shared holdout months against a floor
  of 6, and 2026-06 / 2026-07 have no forward rows. All six cohorts are empty in
  all four summer month-ends.
- **Notes:** the 2026 window is pre-committed, not data unseen by the cohort
  thresholds, so this is a pre-registered evaluation, not a true out-of-sample
  test. No pre-registered hypothesis was tested; the descriptive full-panel
  numbers are not evidence for or against persistence. Artifact
  `var/factors/trader_walkforward.json`, data version
  `sha256:69ddb21627a3eb85be982017255321ab444536a60af3c598e497dc38df8c2c06`,
  pre-registration `sha256:0262a30190704bbbdc1f158df0fd9de22a6d4e7e361125f5a3b45e4286f9c5c0`,
  the canonical-form registration hash (`preregistration_hash` over the JSON's
  semantic content, not the SHA-256 of the file bytes).
  Code `382ca08`..`02554d5`.

## 2026-12-01  Orchestrator supervision: per-atom budgets, watchdog, bounded steering

- **Changed:** `plan.tsv` takes an optional sixth field `budget_s` (validated by
  `plan_check.mjs`); new `watch_run.mjs` reports `HOLD|INTERVENE` from `ledger.json` and
  report-file mtimes; `SKILL.md`, `protocol.md` (Phase 3.5), all brief templates, and the
  `defer` clause in `AGENTS.md` now define a STEER → NARROW → SPLIT → ABANDON ladder, a
  `PROGRESS` checkpoint line, and per-attempt model escalation.
- **Why:** a dispatched executor can run for an hour at 8 GB without the master noticing, and
  the only remedy left was reading its transcript — which re-imports the drift. Supervision
  needed bounded on-disk state and a rule that keeps child context on the child.
- **Measured:** `node scripts/test_plan_check.mjs` 27/27, `node scripts/test_watch_run.mjs`
  10/10. No behavioural change to factor code; docs and skill scripts only.
- **Notes:** the watchdog reads ledger fields and `stat()` only — never a subagent transcript.
  Intervening on an overdue atom is explicitly orchestration, so it is allowed under `defer`.

## 2026-12-01  Materialise the 18-factor panel, fit and v2 leaderboards

- **Changed:** The factor build now assembles the regression design matrix
  column-wise (a Polars join for the factor block and a `_Rows` view over
  float64 columns) instead of one Python dict per observation and a per-row
  fit loop. `trader_monthly_leaderboards` reads the wallet-event cache directly
  in DuckDB. The artifacts are now on disk: panel 1,251 rows / 26 checkpoints /
  308 wallets (366,099 bytes), fit 20,819 bytes, v2 leaderboards 5,497,080
  bytes (25 months, 1,227 rows per metric, 3,681 total, 491 wallets), event
  cache 15,527,630 rows (876,745,439 bytes). The register records the fit as
  its own derived entry and the panel/leaderboard sizes and row counts.
- **Why:** The eager 15.5M-row Polars frame and the 1.49M-entry dict/loop
  regression path were SIGKILLed at ~9.2 GB on the 11 GB box, so the panel and
  fit had never been produced. The v2 board also needed one DuckDB pass over
  the cache rather than re-reading 15.5M events per month.
- **Measured:** Production build 2m36s at 3.68 GiB peak RSS (down from the
  OOM/>9.2 GB path; isolated observation+fit benchmark 156 s / 3.86 GiB with a
  byte-identical frame). Fit: 1,485,536 raw observations, 293 right-censored
  excluded, 1,485,243 fitted (1,364,035 train / 121,208 holdout); train
  r²=0.0028, holdout r²=−0.0626; Spearman IC −0.186 train / −0.381 holdout.
  Largest Ridge weights: `liquidity_adjusted_return` β=−0.1599 (t=−2.96),
  `leg_alpha` β=+0.1327 (t=4.02), `league_alpha` β=−0.0440 (t=−4.67),
  `risk_adjusted_return` β=+0.0337 (t=3.95), `net_clv` β=+0.0211 (t=7.70);
  strongest t-stat `calibration_brier_skill` +11.02. v2 medians over 2,983
  unique wallet-months: `shrunk_roi` 7.32% vs `notional_shrunk_roi` 5.10%,
  `pre_kickoff_roi` 15.97% vs `in_play_roi` 4.47%, `no_buy_notional_share`
  30.23%, `mid_band_notional_share` 37.21%, `clv_coverage_ratio` 93.87%. ROI
  board: 169 A2 / 93 A3 wallet-months (82 / 44 wallets). `scripts/test_domains.sh
  --domain data|api|frontend|tooling --fast` and `trail check` pass.
- **Notes:** The holdout r² and IC are negative; the fit is a descriptive
  decomposition, not evidence that the factors predict returns. No value is
  invented: 293 censored rows are excluded, 37,794 missing cells are imputed to
  the training mean and counted, and timing ROIs stay `null` when no resolved
  fill has a known kickoff. `data_version` remains
  `sha256:a40267d9…` because only upstream parquet inputs are hashed.

## 2026-11-30  Notional-aware v2 leaderboards and a streaming factor build

- **Changed:** `trader_monthly_leaderboards` moves to schema v2 with
  `notional_shrunk_roi`, `days_since_last_trade`, `active_within_31d`,
  `active_in_month`, `pre_kickoff_roi`, `in_play_roi`, `no_buy_notional_share`,
  `mid_band_notional_share`, `clv_coverage_ratio`, `is_a2_scalable_sharp` and
  `is_a3_whale_sharp` on every row; `GET /api/factors/top-traders/monthly`
  gains `active_only` and `cohort`; the Factors page gains the cohort selector,
  the active filter and the A2/A3 badges. A fill whose `match_lifecycle` row is
  absent (`pre_kickoff IS NULL`) is now excluded from both timing buckets
  instead of being counted as in-play, and the monthly query filters the stored
  board before slicing `top_k`. The factor build streams one projected,
  time-cut snapshot at a time and replaces the two per-group Python window
  passes with vectorised numpy segments plus a DuckDB ordered clamp.
- **Why:** the v1 board ranked thin samples on raw ROI and could not separate
  pre-kickoff from in-play skill; the factor builder held the whole 15.5M-row
  event table (and a sort copy) in memory and was OOM-killed on the 11 GB box.
- **Measured:** leaderboard rebuild — 25 months, 1,227 rows per metric, 3,681
  total, 293 distinct wallets, 169 A2 / 93 A3 wallet-months, 5,499,162 bytes,
  peak RSS 6.85 GiB, 6m41s. `scripts/test_domains.sh --domain data|api|engine|
  indicators|tooling` pass; `trail check` clean.
- **Notes:** no value is invented: the timing ROIs stay `null` when a wallet has
  no resolved fill with a known kickoff in the bucket. The event cache is on
  disk (15,527,630 rows); the panel and model fit were not materialised because
  the rebuild lost the memory race to a concurrent 7 GB job on the same box.

## 2026-11-30  Interrogate the expanded factor model and correct the register

- **Changed:** Interrogated the 25-month cumulative leaderboard artifact across
  six theories (multi-metric alignment, shrinkage/lottery tail, maker vs taker,
  CLV-to-ROI disconnect, cumulative dormancy, and the factor-build OOM). Updated
  the session master with the findings and fixed `trader_monthly_leaderboards`
  in the data register from 0 B to its measured 3,544,189 bytes; the
  `trader_factor_panel` entry now records that the builder OOMs.
- **Why:** the three boards turned out to be near-orthogonal populations and
  roughly half of every board is dormant legacy; the factor panel and model fit
  are absent because `tape.py::_as_frame` reads the tape eagerly.
- **Measured:** 3,681 rows / 491 wallets; cross-metric overlap 10–14 of 50 with
  rank correlation 0.06–0.13; 21.1% of CLV-board rows have negative PnL; 46–59%
  of rows added no fill in their ranking month; Polars read 2.09 GB RSS and the
  builder is SIGKILLed at ~9.19 GB. `test_domains.sh --domain data|tooling
  --fast` passed; `trail check` clean.
- **Notes:** full tables live in the session interrogation report; no production
  code changed.

## 2026-11-30  Cumulative month-end top-50 trader leaderboards

- **Changed:** Added a monthly cumulative leaderboard artifact and
  `GET /api/factors/top-traders/monthly`. For every month end from the first
  fill through the last, it ranks the top 50 by `shrunk_roi`, `net_pnl_usd` or
  `shrunk_clv`, using all fills and resolved markets from the start of the tape.
  The Factors page renders the series and links a row to that month-end profile.
- **Why:** the existing top-trader endpoint ranks one `as_of` instant; the
  requested range view did not exist, and re-running the old ranking per month
  rescans 15.5M wallet events and OOMs.
- **Measured:** `uv run python scripts/build_trader_leaderboards.py` built 25
  month ends (2024-10..2026-10) against the real 7.76M-fill tape in 3m35s,
  peak RSS 8.4 GiB, writing 3.4 MiB. Fixture tests compare every month-end
  metric against `rank_top_traders_as_of` with matching wallet order and
  values. `scripts/test_domains.sh --changed` is run before the push.
- **Notes:** the builder stores all three metrics so the UI toggle needs no
  rebuild. A stale data version or a different floor rebuilds on first read.
  The artifact lives under `var/` and is registered as a derived dataset.

## 2026-11-29  Live experiment status and variant labels

- **Changed:** The workspace rail's Experiment mode now shows the recent
  experiments with their status and `completed / total` progress, using the
  same live hook as the Runs page. Both surfaces poll the experiment list only
  while a sweep is queued/running and stop once every child is terminal; a
  newly created sweep refreshes them immediately and an expanded sweep's variant
  table refreshes as child runs finish. Each child run now persists the axis
  values that produced it (`variant_json`), and `GET /api/experiments/{id}`
  backfills older children from the stored axis order. The variant table reads
  those values, so a built-in sweep shows `trend period 10 · filter period 20`
  instead of `not available`.
- **Why:** The workspace could create a sweep but not show whether it was
  running or done, and both tabs required a manual refresh. Resolving a built-in
  into indicators/rules clears `builtin_params`, so the prepared child config no
  longer contained the swept value the results table was reading.
- **Measured:** `scripts/test_domains.sh --changed --fast` passed (api,
  frontend, tooling); frontend 246 tests and `uv run pytest tests/api tests/data`
  pass. The existing `exp_27372fb41ae0` now resolves trend periods 10–15 and
  filter period 20 through the backfill path.
- **Notes:** The new `runs.variant_json` column is added in place by `init_db`;
  no rebuild or artifact migration is required. The list poll is a 3 s slow
  poll while work is active, with no tight loop and no poll once terminal.

## 2026-11-29  Workspace score chip, data-to-chart link and in-rail experiments

- **Changed:** The workspace OHLC legend now shows the match score at the
  hovered/last bar instead of a goal count. The lifecycle API adds a `score`
  series derived from each goal's observed `is_home` side (ESPN credits own
  goals to the beneficiary), and an unknown side makes the whole series
  unavailable rather than guessing. The Data tab's Coverage and quality panel
  links to the workspace with the instrument and its coverage window. The
  experiment setup from Runs is available as the rail's third authoring mode
  (Quick / Experiment / Advanced); it reuses the same sweep form and posts to
  `POST /api/experiments`.
- **Why:** The score is the actual moneyline signal; a bare goal count discards
  which side scored. The data tab already links each row to the chart, but the
  inspected coverage window is only useful if it can be opened without
  retyping dates. Experimentation should not require leaving the workspace.
- **Measured:** `npx vitest run` (28 files, 242 tests) and
  `uv run pytest tests/data tests/api` pass. A real 2026 Bundesliga lifecycle
  (`bun-aug-b04-2026-09-12`) yields 0–1, 1–1, 2–1, 2–2 matching the ESPN goal
  text.
- **Notes:** The score is cumulative and as-of-bar; it is never inferred from
  prices. The workspace sweep keeps the Runs form's Conservative/fixed-stake
  defaults and does not promote a winner.

## 2026-11-28  Spec audit, prediction-market indicators and portfolio optimisation

- **Changed:** A full-codebase audit against `docs/BRIEF.md` and `AGENTS.md`
  fixed engine, data, API and frontend regressions: post-bar hold-to-expiry
  settlement is appended to `build_equity`, partial exits deduct only their
  entry-fee share, a missing `settled_ts_ns` stays `unsettled`, rule `not`
  uses three-valued logic during warm-up, the split embargo is validated and
  excluded from `in_sample`, `max_trades` is enforced, `load_bars` pages past
  200k rows, signal-plan rows keep exact USD volume/trade count, Book fails
  closed on `decision_ts <= 0` and walks the traded YES/NO token's book,
  signal plans span the full series, and artifacts are written atomically.
  Cross-tape EPL duplicate fills dedupe via `min(tape_source)`; missing-file
  version hashes use checkout-relative paths (`VERSION_SCHEMA = "relpath-1"`);
  the SPA rejects path traversal and returns `503 dataset_missing`; terminal
  run status is immutable; holdout `variant_index` is stable; indicator
  previews cache the full series then slice; preflight returns a `sizing`
  preview and timeframe-scaled `warmup_bars`; `summary.json` honours the OOS
  redaction; experiments validate every variant before creating rows.
  Frontend fixes remove the `StrategyRail` warning TDZ crash, reset
  acknowledgement on warning/instrument changes, preserve advanced JSON
  `direction`/`execution`, keep `risk`/`execution`/`split` across preset
  round-trips, allow single-day ranges, clear stale `useApiResource` data,
  keep the run poll alive after an SSE error, read `APP_TOKEN` from runtime
  storage only, add the `MarketBar` YES/NO sibling toggle, `RunsPage`
  Cancel/Delete and the saved-rules loader/saver.
- **Changed (port):** Added six prediction-market/flow indicators (`logit`,
  `prob_change`, `prob_vol`, `extreme_dist`, `rolling_volume`,
  `flow_imbalance`) with first-principles reference parity; five ported
  strategy templates (`flow_momentum`, `large_trade_follow`,
  `short_horizon_reversion`, `logit_reversion`, `prob_vol_breakout`,
  `CATALOGUE_VERSION = "2"`, 15 total); and a portfolio optimiser
  (`backend/engine/portfolio.py`) with LCB fractional Kelly, five weighting
  rules and a three-stage correlation-penalised allocator, exposed by
  `POST /api/portfolio/optimize` and rendered in `PortfolioPanel.tsx` on
  `RunsPage.tsx`.
- **Why:** the audit found contract-level regressions that produced
  disagreeing P&L, future book leakage, double-counted fills and stale frontend
  data; the port brings the sibling's probability/flow research into the
  dashboard's 0–1 `BinaryOption` model without inventing odds conversion or
  back/lay execution. The odds-based `betting_signals` catalogue was not
  ported wholesale for that reason.
- **Measured:** `scripts/test_domains.sh --domain tooling --fast` passes
  (tooling 2). Backend collection: data 87, indicators 105 (16 specs), engine
  216 (28 portfolio, 27 built-in, 22 analytics, 35 rule strategy), api 43
  (13 portfolio), tooling 2. Frontend 27 files / 238 tests pass. Playwright e2e
  was not run (`HTF_E2E=1`); live promotion was not run.
- **Notes:** Production still serves the 2026-11-27 cut; `ba0bddb` is ready for
  `deploy/promote.sh`. Portfolio output is a historical simulation, not
  investment advice. The full writeup is
  `docs/SESSION_MASTER_2026-11-28_AUDIT_AND_PORTFOLIO_PORT.md`.

---

## 2026-11-27  Frontend clarity, 2026 coverage and in-play backtests

- **Changed:** Cursor-following OHLC legend; per-output indicator colours,
  labels and one pane per separate indicator (no overlay dependency); market
  labels with match context; all-column data-table sorting; selectable page
  size (100–5,000); lifecycle/totals in the chart header with the data hash in
  the footer; Reset view restores zoom; pinned application footer; halftime,
  goal gap lines and team/time popups with a goals toggle; live goals metric
  next to OHLC; a Match range preset and a five-minute time ruler; registered
  match events, ESPN goal clocks and corners; and a backtest fix that expires
  match markets at the observed end instead of the scheduled kickoff. A 2026
  bar pre-build covers all 5,874 instruments.
- **Why:** user-reported frontend/data gaps; the Racing 19 Sep record showed a
  real no-second-half-trade market, not a construction bug; the match-market
  `end_date` is kickoff, which made every backtest pre-match.
- **Measured:** full domain suite green (frontend 212 tests); 2,439,296 1m bars
  for 5,874 2026 instruments; 2,977 goals with 0 outside their match window;
  rerun of the West Ham–Arsenal config has 2 in-play entries and 3 exits;
  production healthy at `891d87c`.
- **Notes:** 80 lifecycle rows remain unknown and 50 late-2026 matches have no
  in-play fills because the tape stops at 2026-10-05. Racing YES/NO will still
  backtest pre-match by data. The full writeup is
  `docs/SESSION_MASTER_2026-11-27_V1_FRONTEND_DATA.md`.

---

## 2026-11-19  Production/build split and v1 handoff

- **Changed:** Production now runs from `/opt/hermit/prod` with
  `HTF_VAR=/opt/hermit/var`; the build checkout remains
  `/root/HermitTradingFrontend` with `var-dev`. Added
  `deploy/promote.sh` (fetch, checkout, frozen sync, frontend build, restart,
  health check, rollback line), a dev unit on 8788, and this session handoff.
- **Why:** keep production serving while features are developed and tested in
  the build tree, without sharing `app.db` or run artifacts.
- **Measured:** production promoted to `98fb081`; `/api/health` green; frontend
  23 files / 145 tests pass; backend suite green. Data: lifecycle 1,880 rows
  (874 pre-2026 of 948 spine fixtures).
- **Notes:** Tailscale Serve still needs the one-time admin-console enable; no
  public listener exists. Production `var/` is outside the checkout and is never
  overwritten by a promotion.

---

## 2026-11-19  Lifecycle backfill: concurrency, global pacing and staging

- **Changed:** Added `--concurrency` (default 1, cap 8) to the ESPN lifecycle
  backfill, with a shared request-start limiter, in-run URL coalescing, atomic
  cache writes, and `--stage` (`<out>.next` then replace). Cache gzip headers
  and filesystem mtimes are pinned so identical payloads keep the same data
  version.
- **Why:** serial 0.25 s pacing made the remaining pre-2026 Big-4 backfill slow;
  it must be safe to run in the background while the frontend is deployed.
- **Measured:** `uv run pytest tests/data` (63 passed, 1 skipped). Real EPL
  2024-11-01..30 slice: serial 46 requests / 26.69 s; concurrency 4 46 requests /
  24.33 s, both with 36 matched, 28 rows and 8 incomplete. Global delay still
  dominates and scoreboard dates remain serial.
- **Notes:** `--stage` writes `<out>.next` and replaces the real artifact only
  after success. Duplicate summary URLs are coalesced to one request; one failed
  summary records an error and does not abort the run.

## 2026-11-18  Run provenance: per-fill sources, entry context, position windows

- **Changed:** `GET /api/backtests/{id}` trade rows now keep the artifact
  direction (`direction`/`intent`) beside the entry order `side`, carry the
  actual entry/exit `execution_source` and `fallback_reason`, derive per-leg
  `slippage_usd` from reference vs fill prices when known, and attach
  `entry_context` from the nearest signal at or before entry for the same
  instrument and entry action. Run detail also exposes `positions` windows
  (closed/settled) and `open_positions` (unsettled only, no invented exit).
  Zero-trade runs return empty lists. The trade inspector shows entry and exit
  provenance, slippage or "not available", and the condition/indicator snapshot;
  the chart shades only these API windows. Signal artifacts persist the
  indicator snapshot so the inspector has a source for it.
- **Why:** Audit found trade rows reported the entry side as the only side and
  omitted fill-level provenance and entry context because those lived in the
  engine rather than the trade artifact (trail learning
  `l-b0ed23a6`). Acceptance criteria 5, 11 and 13 require traceable numbers,
  per-trade fallback reporting and the actual side/token.
- **Measured:** `uv run pytest tests/api tests/engine -q` and
  `cd frontend && npm test -- --run && npm run build` pass. New API tests cover
  nearest-signal matching, direction preservation, open/settled windows and
  empty artifacts; engine tests cover per-leg slippage and settlement
  provenance.
- **Notes:** Older artifacts without per-leg fields or an indicator snapshot
  show null/not available rather than a reconstructed value; `slippage_usd` is
  null when no reference price was stored.

## 2026-11-18  Signals: persistent plan store so workers share plans

- **Changed:** The signal cache gained a disk tier under `var/cache/signals/`.
  Each plan is one `<signal_spec_hash>.parquet` plus a metadata JSON written
  last with temp-file + `os.replace`; lookups go memory → disk and promote a
  disk hit into the memory LRU. Eviction is LRU by metadata mtime, capped at
  128 plans and 256 MiB. The runner manifest and `log.txt` record
  `hit`/`source` (`memory|disk|none`); `/api/cache/stats` reports memory and
  disk entries/bytes/hits/misses.
- **Why:** API-triggered runs execute in separate worker processes, so the
  in-process LRU could never satisfy acceptance criterion 19 in the real path.
- **Measured:** `uv run pytest tests/engine tests/api -q` and the full suite
  pass. `tests/engine/test_signal_store.py` proves a second, memory-empty cache
  instance and a real subprocess load the persisted plan with the same
  `plan_hash`; a profile-only change hits disk; corrupt/partial files are
  deleted and missed; eviction removes the LRU entry, not the newest.
- **Notes:** lifecycle-version mismatch is a miss but keeps the entry (the
  plan is still valid for its data version); malformed or content-hash
  mismatched entries are deleted. Writes are best-effort: a failed cache write
  never fails a backtest. Cross-process eviction relies on atomic rename and
  the metadata commit marker, not on a cross-process file lock.

## 2026-11-18  Signals: execution-independent plan cache (criterion 19)

- **Changed:** Added `backend/engine/signals.py` — a per-bar `SignalPlan` of
  condition truths plus indicator snapshots, an LRU `SignalCache`, and runner
  integration. `RuleStrategy` consumes a plan when supplied and still owns the
  entry/exit state machine; the runtime-evaluation path is unchanged when no
  plan is given.
- **Why:** re-running one strategy under another execution profile must reuse
  the same signals (`docs/BRIEF.md` §8.6 and acceptance criterion 19); only net
  costs may move.
- **Measured:** `uv run pytest tests/engine tests/api -q` passes, including
  plan/runtime parity over crosses and warm-up nulls, profile-only cache hits,
  miss on every key component, runner manifest hit/miss and identical
  `signals` across a conservative and frictionless run with different net PnL.
- **Notes:** key is `(data_version, bar_type, strategy_hash, warmup_bars,
  indicator_impl_version)`; the instrument is covered by `strategy_hash`.
  `lifecycle_version` is stored and checked, not keyed, because
  `run_data_version()` already fingerprints the lifecycle parquet. Plans are
  built from `bar_to_dict(bars_p)` so indicator and comparison inputs carry the
  same venue price precision as the runtime path. The cache is in-process;
  cross-process reuse would need a persisted plan store.

## 2026-11-18  v1: data layer, versions and bar builders

- **Changed:** Added read-only source adapters, content-derived data versions,
  the 1-minute fill→OHLCV builder, 5m/15m/1h/1d aggregation and tick/volume/
  value/Renko bars. Added the ESPN lifecycle builder, settlement index,
  instrument catalogue/quality and the bar cache.
- **Why:** every chart value and backtest needs one traceable series with no
  fabricated bars and a stable data version (`docs/BRIEF.md` §4, §6).
- **Measured:** `uv run pytest tests/data` covers bucketing, YES/NO
  complementing, alias parsing, no empty buckets, half-open ranges, cache
  metadata and lifecycle omissions. Performance targets were not measured.
- **Notes:** canonical `data_version` is SHA-256 over ordered
  `(path, size, mtime_ns, rows, min_ts, max_ts)` plus the builder version. A
  missing lifecycle row is `unknown`; it is never replaced by a nominal
  duration. `c05be6b`, `2e5241a`.

## 2026-11-18  Indicators: registry, Nautilus compute, cache and parity

- **Changed:** Added the ten v1 indicator specs, a single Python/Nautilus
  computation path used by chart and backtest, a thread-safe LRU series cache,
  and parity/expected-value fixtures.
- **Why:** one implementation prevents a JavaScript chart series from drifting
  away from the backtest series (`docs/BRIEF.md` §7).
- **Measured:** `uv run pytest tests/indicators` exercises every indicator
  against a golden fixture plus cache-key and cache-stats behaviour. Latency
  targets were not measured.
- **Notes:** warm-up returns `null`, never `0`. The cache key is
  `(data_version, bar_type, spec_hash, indicator_impl_version)`; a parameter
  change is a new entry. `69dfaad`.

## 2026-11-18  Engine: BinaryOption pair, five execution profiles, rc9 adapter

- **Changed:** Added the YES/NO `BinaryOption` pair, rule evaluator, built-in
  catalogue, five execution profiles, book-walk fill model, fee model, next-bar
  open replay and analytics/artifacts. Added composite and non-time bar replay.
- **Why:** the backtest must be deterministic, token-faithful and explicit
  about costs (`docs/BRIEF.md` §5, §8.3–8.5).
- **Measured:** `uv run pytest tests/engine` covers the profile table, the fill
  formula and clamps, book walks/partial depth/future-snapshot rejection,
  Conservative fallback, long/short round trips, fees and settlement. Runtime
  was not measured.
- **Notes:** rc9 silently drops quantities with the wrong size precision; all
  quantities use `instrument.make_qty`. Composite/non-time bars are replayed as
  EXTERNAL; only 1m sets `bar_execution=True`. Next-open fills use one
  zero-spread quote per bar. `ac2c273`, `d18c71f`, `eaa789f`.

## 2026-11-18  API and queue: process isolation, SSE, cancellation, orphans

- **Changed:** Added the `/api` surface, SQLite run/preset/strategy state,
  process-per-run queue, SSE progress, SIGTERM cancellation, startup orphan
  reap and error shape. Added cache stats and preset deletion.
- **Why:** Nautilus engines are not thread-safe and a stale worker must not
  block the dashboard (`docs/BRIEF.md` §9).
- **Measured:** `uv run pytest tests/api` covers health/meta, error shapes,
  run lifecycle, reveal ledger, presets/strategies and orphan termination. Load
  and concurrency were not measured; concurrency is 1.
- **Notes:** a completed run whose data version no longer matches is reported
  as `orphaned`, not re-run. `ac2c273`, `e0b6969`.

## 2026-11-18  Workspace: chart, URL state and shared run links

- **Changed:** Added the React workspace (instrument search, candles, indicator
  chips, strategy rail, results drawer) and URL/default state for instrument,
  bar type, range, indicators, strategy, profile, run id and comparison ids.
  Fixed first-paint handling of shared run URLs.
- **Why:** a view must be shareable and reproducible, and the chart must render
  server-computed series only (`docs/BRIEF.md` §11, `AGENTS.md` §9).
- **Measured:** `npm test -- --run src/lib/urlState.test.ts
  src/pages/WorkspacePage.test.tsx` covers round-trip, invalid-value fallbacks
  and rendering without fabricated data. Browser performance was not measured.
- **Notes:** reset returns remembered defaults but never restores a run id or
  comparison. `c05be6b`, `628c7b3`, `379557d`.

## 2026-11-18  Experiments and bounded sweeps

- **Changed:** Added experiment parent/child runs, one- or two-axis grids with a
  default cap of 50 and a hard cap of 200, retained variants and parent
  cancellation. Added a one-axis sweep panel with progress.
- **Why:** parameter sweeps must be bounded, inspectable and stoppable
  (`docs/BRIEF.md` §16 milestone 4).
- **Measured:** `uv run pytest tests/api` covers experiment state and child
  cancellation. No heatmap or two-axis UI test exists; the UI is one-axis.
- **Notes:** the API accepts two axes, but `SweepsPanel` exposes one axis and a
  table, not a heatmap. Acceptance criterion 18 is therefore partial.
  `3f4672a`.

## 2026-11-18  Holdout hiding and the reveal ledger

- **Changed:** Hid out-of-sample and overall metrics until an explicit reveal;
  added the append-only ledger keyed by `(universe, strategy_hash, split_hash)`,
  a second-reveal warning and a variant counter.
- **Why:** repeated peeking contaminates the test window (`docs/BRIEF.md` §8.5).
- **Measured:** `uv run pytest tests/api/test_state.py -k 'reveal or variant'`
  covers the second-reveal warning and strategy-hash variant indexing.
- **Notes:** execution/sizing changes do not reset the count. Unrevealed
  responses report the in-sample slice with `oos_hidden: true`. `3f4672a`.

## 2026-11-18  Correct currency to USD, not GBP

- **Changed:** Sized and reported stake, bankroll and P&L in USD; renamed the
  label-bearing fields to `_usd`; kept `bankroll_gbp` only as an input alias.
- **Why:** the tape stores `usd_amount` and no verified GBP conversion exists.
  A £ label would be an invented number (`docs/IMPLEMENTATION.md`, trail
  learning "USD, not GBP").
- **Measured:** `uv run pytest tests/engine/test_instruments.py -k currency`
  asserts the instrument currency is USD. No FX conversion was measured or
  added.
- **Notes:** this corrects the £ wording in the brief; do not add an exchange
  rate to make the old label true. `a376302`, `379557d`, `eaa789f`.

## 2026-11-18  Deployment: tailnet unit, Serve script, operations runbook

- **Changed:** Added the checked-in systemd unit, `tailscale-serve.sh`, the
  deployment guide and the operations runbook for start/stop, logs, data-version
  checks, orphan behaviour and `var/` backup.
- **Why:** the dashboard must be reachable only on the tailnet and restart
  without leaving workers behind (`docs/BRIEF.md` §13).
- **Measured:** not measured. The unit and script were not started under
  systemd in this session; `docs/OPERATIONS.md` lists the checks.
- **Notes:** bind `127.0.0.1`, expose with `tailscale serve`; never use Funnel
  and never bind `0.0.0.0`. `e0b6969`.

## 2026-11-18  Record the GitHub remote and push workflow

- **Changed:** `AGENTS.md` names `origin`
  (`Malik10113/HermitTradingFrontend`), makes `master` the mainline, and
  requires pushing each discrete change after tests and `trail check`.
- **Why:** the repo gained a remote; the contract still read as local-only.
- **Measured:** not measured (documentation only).
- **Notes:** `first-pass` tracks the same commit but is not the mainline;
  `var/`, credentials and sibling data stay off the remote.
