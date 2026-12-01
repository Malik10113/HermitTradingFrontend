# Trader-alpha research: consolidated implementation plan

> Consolidation of the three §10 research workstreams (statistical validation,
> microstructure/execution, portfolio & factor research), produced by the orchestrating
> agent from the three evidence reports. It is a research plan, not a trading
> recommendation, and no claim is made that any cohort or strategy "works".
>
> Evidence reports: `docs/RESEARCH_WS1_STATISTICAL_VALIDATION.md` (walk-forward),
> `docs/RESEARCH_WS2_MICROSTRUCTURE_EXECUTION.md` (microstructure + simulator spec),
> `docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md` (portfolio/factor). Every figure cited below is
> reproduced from those documents and their artifacts; producers:
> `scripts/build_trader_walkforward.py`, `scripts/build_trader_microstructure.py`,
> `scripts/build_trader_research_ws3.py`.

## 1. Verdict on the four hypotheses

| Hypothesis | Spec's prior belief | What the falsification-first runs found |
|---|---|---|
| **H1** skilled-trader persistence (A2/A3) | "promising preliminary evidence" | **Weakened, not validated.** Dollar-weighted forward edge survives whale ablation (A2 9.62 % → 8.10 % pooled ROI dropping the top 10; A3 9.91 % → 8.50 %), and the paired monthly t favours A3 (t = 2.43, p = 0.0151, 17 transitions, 76 % hit rate). But no equal-weighted bootstrap interval excludes zero, A2's paired t is 1.71, A3's p fails any multiple-testing correction, `roi_only` alone matches the dual-skill pooled level (10.77 %), and 5 wallets hold 85 % of A2's forward PnL. CLV adds nothing. |
| **H2** maker edge = selective liquidity provision | "strongest microstructure finding" | **Split.** Pre-match mid-band 60 s markout ≈ +3 bps with 11 % adverse prints (spread-capture-like), but the settlement edge is +1.89 pp — 60× the next-print edge, so the realised return is directional, not spread. In play the first print is adverse (−0.20 pp) — a naive maker model overstates in-play returns. |
| **H3** NO bias ≠ market selection; conditional on flow | "interesting conditional evidence" | **Confirmed, conditionally.** Maker-NO settlement edge collapses from +1.77 pp (mid-flow) to −0.01 pp when the previous hour's flow is YES-heavy, and the NO−YES spread flips sign with flow. The static "NO always wins" reading is falsified; flow is the explanatory variable. Residual confound: no play-by-play join, so flow vs game state is unresolved. |
| **H4** price-band calibration anomaly | "needs substantially more validation" | **Not addressed as a standalone strategy** — no settlement-calibration table was in scope of the three workstreams; the band *reconciliation* finding below is the related result. Calibration remains an open, unbuilt hypothesis. |

Additional falsifications the runs produced that the spec did not anticipate:

- **Band narrowing is destructive (WS2 §6).** On a like-for-like `exec_price` key, the
  0.35–0.65 band keeps 89.3 % of 0.30–0.65 notional but gives up 45.3 % of maker PnL; the
  discarded `[0.30,0.35]` strip is itself the most profitable slice (+13.95 % maker ROI,
  $56.2 M). The P0 band decision: **use 0.30–0.65**; the narrowed band throws away signal.
- **Token side is the first-order regime driver (WS2 §3.3).** Inside the mid band the
  NO/YES split (maker pre-match +6.36 % NO vs −1.81 % YES) exceeds any band- or
  phase-level average, and the in-play taker trap is confirmed (taker NO in play −7.72 %).
- **Time concentration, not wallet concentration (WS3 §2).** Wallet HHI is 0.0043; one
  month carries 27.2 % of absolute PnL. Portfolio risk here is temporal, and 56 % of
  top-25 wallet pairs cannot be measured at monthly overlap (169 of 300).
- **The data-construction defect that changes everything downstream (WS3 §7).** 68.6 % of
  (wallet, token) pairs sell more tokens than the tape records them buying, and 30,084
  forward fills carry unmatched sell quantity. The tape's fill record does not capture
  conversions, so any position-based PnL is biased low for affected wallets. Two earlier
  code paths (the wave-1 `targets.py` and the pre-fix `walkforward.py` forward path) had
  the mirror-image bug — they *fabricated* profit on unmatched sells — and both were caught
  and clamped. This is the single most important finding for the whole programme.

## 2. Priority-ordered implementation plan

### P0-a — Data construction (do first; blocks everything)

1. **Conversion/naked-sell reconciliation.** Determine how positions appear without a
   recorded BUY (Polymarket conversions, merges, NegRisk). Book them explicitly or cap the
   affected wallets' factors; today every position-clamped PnL is biased low for them.
   Escalation: `docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md` §7 finding 1.
2. **123 resolved-but-unsettled conditions** (2.13 % of markets, $324.9k notional): decide
   whether the settlement mapping has a gap before any factor consumes `resolved_ts` alone.
3. **Phase `unknown` coverage** (1.87 % of rows, 81 tape matches without lifecycle):
   keep the explicit-unknown contract; never impute a phase.

### P0-d — Development loop and storage (build **before** P0-b)

0d. **Build the dev-loop and storage spec first:** `docs/DEV_LOOP_SPEC.md`. Iteration on
    factor work is limited by a 2m00s data+api test loop, per-test artifact rebuilds, and
    all-or-nothing builder stages — not by build time. Rung 1 (zstd writer, session-scoped
    fixtures, pytest-xdist, a working `--changed`) and rung 2 (sample profile, persisted
    observations, golden contract test, `dev_check.sh`) land before P0-b so the
    pre-registered test can be iterated on cheaply. Storage: zstd + pruned cache columns
    take `var/factors` from 837 MB to ~310 MB with unchanged semantics.

### P0-b — Statistical validation (WS1 follow-ups; gated on P0-d)

4. **Pre-register the next test before running it.** The current A3 p = 0.0151 does not
   survive a 6-way correction and the thresholds were developed in-sample on the same
   tape. The next cycle should fix thresholds, cohorts and horizon in writing, then run on
   the held-out months; consider 2–3 month horizons and a decision delay.
5. **Compute the multiple-testing-corrected verdict explicitly** in the next walk-forward
   revision and report seasonal windows (four summer month-ends are empty).

### P0-c — Execution realism (WS2's simulator spec)

6. **Build the maker/queue simulator per `RESEARCH_WS2` §8** for the 2026-01…05 and
   2026-08…10 windows only, as a bounded estimate: queue position is unobservable, quote and
   cancel events do not exist in the tape, book cadence is minutes. The shipped five
   execution profiles already record partial fills; the gaps are queue position, cancels
   and fees (the venue fee schedule is currently assumed zero).
7. **Interim benchmark discipline.** Until the simulator lands, the taker-side numbers are
   the honest comparison; do not quote maker-side settlement ROI as an executable return.

### P1 — Strategies (each gated on its P0 item)

8. **Strategy A (consensus/copy):** gated on P0-b. The evidence says the *dollar-weighted*
   edge is real but concentrated in 5 wallets and carried by the ROI component alone; a
   consensus strategy must therefore test whether breadth of agreement adds anything over
   `roi_only` selection, with the whale ablation as a standing robustness check.
9. **Strategy B (passive NO liquidity provision):** gated on P0-c. The in-play maker
   adverse first print (−0.20 pp) and the flow-conditional NO edge make this a *flow
   strategy, not a resting-quote strategy*: post NO passively when the previous hour's
   flow is NO-heavy (the maker-NO edge peaks at mid/q3 flow, +1.77 pp, and dies in the
   YES-heavy tail). The +0.85 pp edge at extreme one-sided flow is *worse* — informed
   takers arrive in the same direction; do not chase I = −1.
10. **Strategy C (in-play maker):** only with the simulator; the first-print adverse
    selection must be modelled, not assumed away.
11. **Strategy D (calibration):** unbuilt; requires the ≥ 200-condition independent holdout
    the spec named. No evidence was produced for it in this cycle.

### P2 — Portfolio construction

12. **Weekly return grid before any optimisation.** Monthly overlap is the binding limit
    (169 of 300 pairs unmeasurable); a weekly grid changes the booking convention and needs
    its own validation. Equal-weight and inverse-vol are the sanctioned starting points;
    capped rank ≈ equal weight empirically; mean-variance stays forbidden until strategy
    return histories exist (WS3 §2–3).
13. **Exposure limits should be temporal first** (one month carries 27 % of absolute PnL),
    then correlated-outcome (the spec's three-way football warning), then per-wallet caps.

### P3 — Factor model

14. **Do not fit 18 factors on the new (wallet, snapshot) panel.** It has 400 non-null
    30-day ROI rows from 229 wallets (34 with ≥ 3 rows). It supports pooled/shrunk
    estimation or stage-2 validation of a selection rule, not a per-wallet regression. The
    existing 18-factor fit (holdout R² −0.0626, IC −0.3811) must not drive selection.
15. **Build the factors the tape already supports** (WS3 §5's "yes" rows): rolling ROI,
    consistency, win-rate stability, maker/taker share, BUY-NO share, phase ROI split,
    capacity decay, HHI, expected shortfall, cross-wallet correlation. The two families
    with real data gaps (execution quality beyond role share, depth-at-fill) wait on an
    order-book source.
16. **Two-stage architecture as specified** (`RESEARCH_WS3` §6): transparent stage-1
    thresholds, conditional stage-2 prediction, chronological validation only, A2/A3 and
    factor-rank baselines.

## 3. Success conditions for the next cycle (unchanged from the spec, now measurable)

- A2/A3 selection adds measurable forward value over the simpler active/notional baseline
  in a **pre-registered** out-of-sample test with multiple-testing correction applied.
- At least one execution strategy retains positive net returns under the conservative
  simulator (queue, partial fills, adverse selection, fees).
- The portfolio's risk-adjusted return beats its components **without** the 5 wallets that
  dominate forward PnL.

## 4. Explicit non-goals carried forward

No live trading, no strategy claims, no unconstrained mean-variance optimisation, no
adding factors to the broken regression target, no quoting maker settlement ROI as an
executable return.
