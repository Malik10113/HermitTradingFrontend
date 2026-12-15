# Copy-trade edge v2: programme results (R4–R6)

> Historical simulation research only. Nothing here says a strategy, wallet or market is or will be profitable.
> Net figures are under the stated execution profile. Every number is copied from an artifact named beside it.
> Months 2026-01..05, 08 and 09 were revealed; every run is a counted variant in the holdout ledger, and results on
> them are exploratory. Roadmap: `docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md`. Previous programme: `docs/COPY_TRADE_EDGE_PROGRAMME_RESULTS.md`.

## Outcome in one paragraph

The v2 roadmap was built and run through R4 (skill), R5 (market picture) and R6 (response policy), plus the
measurements the roadmap asked for (fixed instants, freshness, latency, quiet-book probe). **No measured positive
edge.** The response policy's primary test T0 fails (−0.0163 per share, CI [−0.0458, 0.0129]). Two tests pass, but
only by small margins or because the comparator is worse. The skill model **fails its own coverage acceptance**
(15/20 and 14/20 against ≥ 18/20). The distortion model is miscalibrated for skilled events, and the decision rule
reduces to "copy the skilled buy". Gate A is clear; G4 (confirmatory) has no unseen data yet.

## 1. What was built

- Package `backend/data/copy_trade/edge/`: `skill_bayes.py` (two-group skill model), `fair_value.py`,
  `events.py`, `market_picture.py`, `distortion.py`, `response.py`, `fixed_instant.py`, `latency.py`, extended
  `book.py` (quiet state, micro-price, freshness), `attribution.py` (ledger with identity check), run drivers
  `run_r4.py`, `run_r5.py`, `run_r6.py`, and CLIs `scripts/edge_r4.py`, `edge_r5.py`, `edge_r6.py`,
  `edge_fixed_instant.py`, `edge_freshness.py`, `edge_latency.py`.
- Contracts `edge.contracts.v2` (`CONTRACTS_V2_VERSION`) added beside `edge.contracts.v1`; existing names unchanged.
- Registrations `docs/edge/R4_registration.json`, `R5_registration.json`, `R6_registration.json`.

## 2. Gates and verdicts

| Item | Source | Outcome |
|---|---|---|
| Gate A (skill π near zero in every month) | `var/edge/r4/e527f685de02c47d/manifest.json` → `gate` | **clear** (near zero in 9 of 19 skill months) |
| R4 known-answer coverage (planted π, 90% HPD) | `tests/data/test_edge_skill_bayes.py` (xfail reason) | **not met**: 15/20 at π=0.1, 14/20 at π=0.3, required ≥ 18/20 |
| R5 calibration | `var/edge/r5/r5_picture/calibration.json` | evaluated; **miscalibrated for skilled events** (predicted ~0.37, realised ~0.022 per share) |
| T0 (take-and-hold) | `var/edge/r6/r6_response/results.json` | **fail**: −0.0163 [−0.0458, 0.0129], 590 decisions, 346 matches |
| T1 (skilled vs matched random) | same | **pass**: +0.0028 [0.0005, 0.0056] |
| T2a (skilled vs copy-all at 5 s) | same | **pass**: +0.0054 [0.0037, 0.0072] |
| T3 (skilled vs placebo, fresh-only) | same | **pass**: +0.0710 [0.0107, 0.1291]; the skilled mean −0.0163 and placebo mean −0.0604 are both negative |
| T3 per fixed delay (1, 5, 15, 30, 60 s) | `results.json` → `per_delay` and `R6_note.md` §3 | **fail** at every delay |
| Fixed instants T0 | `var/edge/fixed_instant/summary.json` | kickoff **fail**; ko_minus_1h underpowered; ko_plus_15m **fail**; half_time not available |
| G4 (confirmatory) | `results.json` → `g4` | **not_available**: 0 settled matches after the test months |

Verdict words are those of `contracts.VERDICTS`. R6 verdicts are exploratory on revealed months.

## 3. Key findings

1. **The skill model does not meet its acceptance.** The corrected model (common τ, μ ≥ 0.01 per share) still covers
   the planted π in 15/20 and 14/20 synthetic runs. The 2026 posterior means of μ (0.19–0.59) are implausibly large;
   the working hypothesis is that a Gaussian approximation fails for wallets with few longshot lots. Not yet tested.
   The first variant had a dispersion-group bug (μ̂ = 1e-6 in every month); it is kept as a counted variant.
2. **Binning is not safe.** Equal-width likelihood-ratio binning moved π by up to 0.010, flipped the near-zero flag in
   5 of 19 months and moved 634 wallets across P(skilled) = 0.5. Binning is opt-in; the exact fit is the default.
3. **No positive mean for copying the skilled buy on these months.** T0 is negative and its interval includes zero.
   The per-delay T0 is negative at every delay (−0.0148 to −0.0311).
4. **The chosen-delay T3 pass does not survive per-delay checks.** It is a difference of two negative means, and
   no single fixed delay reaches significance.
5. **The decision rule is effectively "copy the skilled buy".** Predicted gaps (0.27–0.37 per share at 1–900 s) are
   far above every θ (0.017–0.050), so θ never separates events (`docs/edge/R6_note.md` §4).
6. **The distortion model's κ sits at its grid maximum (3600 s)** and γ is numerically zero, so absorption is not
   identified inside the grid (`docs/edge/R5_note.md` §2).
7. **Maker-bid arm (exploratory, optimistic):** fill rate 0.74, mean realised +0.028 per share on filled bids, and
   the artifact's adverse-selection measure is +0.031 (filled bids did better than unfilled). The model has no queue
   position, so fills are overstated (`docs/edge/R6_note.md` §6).
8. **Unconditional fixed-instant buys cost about the crossing cost** (−0.009 to −0.011 per share), which is the
   baseline any state rule has to beat.

## 4. Quiet-book rule and probe

A quiet book (older than 60 s, no taker print since the snapshot, up to 6 h) is priced as valid. R6 priced **zero**
skilled copy decisions as quiet: a skilled buy is itself a print after the last snapshot, so the rule cannot apply
right after a fill. The probe in `docs/edge/QUIET_BOOK_PROBE.md` shows in-play snapshots follow a print within
60 s 95–97% of the time (median 2–3 s), while pre-match snapshots are sparse (median 21–27 s, p90 15–20 min).

## 5. Freshness and latency

- **Freshness** (`var/edge/freshness/freshness_summary.json`): median snapshot gap 15 s, p90 3,199.7 s, p99
  33,950.98 s; 37.2% of gaps exceed 60 s; 1.6% of token-seconds are within 60 s of a snapshot. The phase is `unknown`
  for every row because the store has no match key.
- **Latency** (`var/edge/latency/summary.json`, `docs/EVENT_SOURCE_LATENCY.md`): 2,977 goals, 625 without a measurable
  jump. Median −1 s, p95 12 s against ESPN wallclock. This measures market reaction against wallclock, **not** the
  publication delay of a live source. No live capture was run.

## 6. Decisions on record

- **Owner (2026-12-15):** continue through stop gates; any gate that would stop is recorded as tripped and the run
  continues as exploratory. Delegated defaults: P(skilled) floor 0.5; Gate A near-zero as π 90% upper < 0.01 in
  every month; delays {1, 5, 15, 30, 60, 300, 900 s, kickoff}; maker wait 300 s; freshness ≤ 60 s; Kyle as a
  registered variant; quiet books labelled `book_quiet` (vs `book_fresh`) and kept.
- **Orchestrator (`ledger.orchestrator_decisions`):** π interval is the 90% HPD (boundary-correct at π = 0); μ grid
  floor 0.01 per share; fixed-instant unconditional rule as the crossing-cost baseline; `book_partial` stays
  non-executable; R4 acceptance recorded as not met and the programme continued.
- **Orchestrator defaults:** θ quantile 0.95 of the placebo null; uniform Beta(1, 1) prior on π; wash window 60 s;
  crowd intensity ratio 3.0 against the trailing hour.

## 7. Limitations

- R4 acceptance not met; all skilled-set-dependent results inherit that.
- R5 lag-12 variant: pending (`docs/edge/R5_note.md` §6).
- Red cards are not modelled in fair value.
- Fills have no queue position; maker results are optimistic.
- Seven revealed test months are the only data for the verdicts; the sample is small (590 decisions,
  346 matches for T0).
- Latency is measured on past recordings only.

## 8. Next steps

1. Exact binomial or beta-binomial skill likelihood, or a minimum lot count per wallet, to test the μ̂ hypothesis.
2. A recalibrated distortion prior once R4 meets its coverage acceptance; re-run R5 and R6 as new counted variants.
3. Queue-aware maker-bid simulation before any maker result is read as evidence.
4. Live ESPN (or another source) capture to measure publication latency, per `docs/EVENT_SOURCE_LATENCY.md`.
5. Confirmatory window when 2026-10 and later matches settle: G4 with a registration written before the reveal.
