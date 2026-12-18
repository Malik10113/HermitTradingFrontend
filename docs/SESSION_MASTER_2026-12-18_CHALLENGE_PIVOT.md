# Session master — 2026-12-18 — Pivot to funded-challenge pass modelling

> Research and planning only. No code changed in this session. Nothing here says a strategy, wallet or
> challenge is or will be profitable. Numbers marked (CALC) are arithmetic on cited inputs, not backtests.

## Goal

The owner set out the end goal of the whole project: pass a funded prediction-market challenge, using
Polymarket data. The route is either a Polymarket-priced prop firm or, later, a bookmaker using Polymarket as
the sharp reference. For now the scope is **Polymarket data and Polymarket-priced firms only**. Customer
eligibility and location are out of scope until we know there is a chance at all.

The session did four things:
1. Diagnosed why the copy-trade skill programme kept failing.
2. Researched the firms and the mathematics of passing their challenges.
3. Defined the model to build.
4. Defined the working loop the next sessions must follow.

## Why the programme pivoted (findings, in plain English)

- **Ranking wallets by settled profit cannot find skill here.** Most wallets have 2–3 bets, so profit is mostly
  luck. Outside studies find profit is 75–300× noisier than closing-line value (the price move after the
  bet). Every skill model so far (v2–v4) scored wallets on outcomes, and the crowd of small wallets swamped
  the few heavy ones. In 2026 the v4 g-model collapsed to a point and named nobody
  (`docs/COPY_TRADE_EDGE_V4_RESULTS.md`).
- **History is already cumulative.** Each month's fit uses every lot settled before the month start
  (`backend/data/copy_trade/edge/skill_bayes.py:591-609`), and every bet counts equally. The owner confirmed
  that equal weighting is wanted.
- **Top wallets mean-revert, and outside evidence agrees.**
  - The mulysan quintile matrix: the top fifth falls to the bottom 34% of the time, and the middle fifth
    stays put 48% of the time.
  - edgeormyth: rank correlation between periods is +0.118, and a copy filled 1¢ late loses the gain.
  - The "consistent middle" is mostly low-variance, near-zero-return wallets. What persists is how risky a
    wallet's style is, not its skill. This hypothesis is still untested on our tape.
- **There is no consistent taker edge, so the target changed.** A challenge is an option: the fee is the
  maximum loss. An EV-positive strategy is not required to pass, but the edge always enters the pass
  probability.

## Research output (committed this session)

- **Report:** `docs/research/polymarket_prop_challenges/REPORT.md`. It synthesises five research tracks run on
  `claude-agent/haiku#high`.
- **Notes:** `docs/research/polymarket_prop_challenges/notes/`:
  - `firm_census_rulebooks.md`
  - `execution_mechanics.md`
  - `reputation_payouts.md`
  - `challenge_math_strategies.md`
  - `polymarket_sports_edges.md`

The headline findings, each with its source tier in the report:
1. **Eight firms publish rules for Polymarket-priced (or mixed) challenges.** None publishes a pass rate or
   a verified payout total, and all are under a year old.
   - Funding Predicts (FP) has the fullest rulebook. At 10K it costs $85, targets 6% and uses a 4% trailing
     end-of-day drawdown that locks at the start. Other 10K terms: 2% daily loss, 45 days, ≤85¢ entry (one
     third party says 10–90¢), and 750 shares per event.
   - PolyFundr may have closed on 1 Dec 2026. Only one affiliate source says so.
2. **No firm names football or states an in-play rule.** No firm says how open positions are marked (bid,
   mid or last) or how voided or postponed matches settle. FP is the only firm that describes fills; it pays
   a 30% maker rebate against Polymarket's 15%.
3. **The zero-edge ceiling is L/(T+L).** That is 40% at FP 10K. A simple fair-price simulation with fees
   reached about 30%. Changing only the breach inequality moved one cell from 42.6% to 29.3%. **Conventions
   move results as much as edges do.**
4. **Pre-match Polymarket soccer prices sit about 0.7¢ from sharp closing lines.** The taker fee is
   0.05·p·(1−p) per share (1.25¢ at 50¢), and the spread is about 2¢. No costed, out-of-sample football edge
   is published.
5. **Payout prior.** The only comparable figure comes from futures and CFD firms: 45% of passers paid (FPFX,
   Finance Magnates 2024). Use it as a sensitivity range only.

## The model (agreed design)

### Core identity

Equity is a martingale plus edge. Optional stopping at the target T or the floor (L below start) gives:

> **P(pass) ≈ (L + O + e·S) ÷ (T + L + O)**

| Symbol | Meaning |
|---|---|
| O | Expected overshoot below the floor on failure |
| S | Expected total dollars staked |
| e | Edge per dollar staked, net of fee and half-spread, usually negative |

This gives three levers:
1. **Never overshoot the target.** Size the last winning bet to land on T.
2. **Maximise the overshoot on failure.** A loss bigger than the remaining cushion costs nothing extra.
3. **Minimise total stake when e < 0** (bold play). **Maximise it when e > 0.**

Firm rules exist to cap levers 2 and 3: per-event share caps, risk-per-trade caps, entry bands, "all-or-nothing"
and "unrealistic sizing" void clauses, consistency rules and minimum days.

**Illustration (CALC, FP 10K, not a backtest).** Five fair 84¢ wins of about 715 shares each reach $600, and
any loss fails the challenge.
- Fair prices: 0.84⁵ ≈ 42%.
- After fee (about 0.7¢) and half-spread (about 0.5¢): about 39%.
- With Melbo's −0.9 pt favourite bias as well: about 37%.
- Each +1 pt of real edge in that band adds about 2.5 pts of pass rate.

### Components

| ID | Component | Content | Acceptance |
|---|---|---|---|
| C1 | Firm rules as data | One dated JSON per firm and plan, with the source URL and read date for every field; ND where not disclosed. Start with FP, then PropMarket, RZR and Lux. | Every field traceable to a URL and date; unresolved conflicts encoded as convention parameters |
| C2 | Challenge engine | Path simulator: drawdown reference and lock, breach inequality, monitoring clock and reset timezone, open-position mark, fill model and fees (1× and 2×), entry band, exposure caps, consistency, time and activity, settlement and LFMP, live-sports hold | Zero-edge runs reproduce L/(T+L) under continuous monitoring and gambler's-ruin closed forms; ceiling test; convention grid output |
| C3 | Edge map | From the football tape, by bucket (price band, minutes to kickoff, in-play minute and score state, league, liquidity): realised win rate minus price, net of fee and half-spread, with intervals and month-to-month stability | Estimated on 2025 and checked on later months; stability is reported, not only the mean |
| C4 | Optimiser | Policy search, plus dynamic programming where tractable, over (bucket, shares, concurrency) given state (distance to T and floor, day, bets, best-day share). Scored against the edge **posterior**, not a point. Objective: P(pass) × P(paid given pass) proxy | Reported across the convention grid; robust choice stated |
| C5 | Funded stage and EV | Split, gates, caps, buffers, P(firm pays); EV = −F + P·q·s·G; portfolio of attempts with an offsetting-position guard (never designs around firm rules) | Break-even fee and q reported per firm |
| C6 | Middle-decile CLV test | Rank wallets by closing-line value (CLV: price at kickoff, or at fixed in-play horizons, minus entry); check which deciles keep stable, low-variance CLV the next month | Pre-registered; one counted reveal |

## Working loop (owner instruction, binding for every session on this programme)

After every model run:

1. **Qualitative read.** Write a short "what the model is saying" note covering:
   - which lever drives P(pass);
   - which rule binds;
   - the failure mix (breach, daily limit, time-out, consistency);
   - sensitivity to conventions;
   - whether the result is plausible against the literature and the zero-edge ceiling;
   - what would have to be true for it to be wrong.
2. **Research in sync.** Turn that read into targeted research questions, run on `claude-agent/haiku#high`
   subagents. Triggers:
   - a rule binds → find the firm's exact wording and dated changes;
   - the result hinges on a convention → look for first-party docs or user reports, and list the question for
     the owner to put to the firm;
   - a bucket shows edge → look for a structural reason and prior studies, and check whether a firm rule bans
     trading it;
   - the result exceeds the ceiling → look for a simulator bug before anything else.
3. **Plan update.** Append a dated row to the plan log below: what changed, why, and the evidence.
4. **Off-spec flag.** Before starting any change outside this plan or outside `docs/BRIEF.md`, say so in the
   chat with a line beginning `OFF-SPEC:` and log it below. Examples: a new module, a new data source, a new
   counted reveal, or a change to the rules contract.

### OFF-SPEC already declared

- **OFF-SPEC (declared 2026-12-18): the challenge engine and firm-rule files are outside `docs/BRIEF.md`.** The
  brief covers the OHLC dashboard, indicators and Nautilus backtests. Proposed home:
  - engine: `backend/data/challenge/`, pure Python, no Nautilus import;
  - firm rules: `docs/challenge/firms/`;
  - outputs: `var/challenge/`.

  Firm rules are external facts. Record source URL and read date per field, in the same spirit as
  `docs/DATA_REGISTER.md`. The owner should confirm the location before C1 lands.
- **OFF-SPEC (declared 2026-12-18): the target metric changes.** It moves from long-run edge to challenge
  P(pass) and EV per attempt. `AGENTS.md` §2 still holds: backtests only, no profit claims, no live orders.

### Plan log

| Date | Change | Why | Evidence |
|---|---|---|---|
| 2026-12-18 | Programme pivots from wallet skill to challenge pass modelling | Null persistence; challenge is an option | This file; research report |
| 2026-12-18 | Skill measured by price (CLV), not settled profit | Profit is 75–300× noisier | Sackfield 2026; football-data.co.uk |
| 2026-12-18 | Simulator reports a convention grid, not one pass rate | Breach inequality alone moved 13 pts | REPORT.md §4 |

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Polymarket data and Polymarket-priced firms only (owner) | Test whether there is any chance before adding sources | Bookmaker route (needs a new odds dataset) |
| Ignore eligibility for now (owner) | Feasibility first | Filtering firms by location |
| Every bet counts equally; no decay (owner) | Owner preference | Exponential fade |
| Subagents run on `claude-agent/haiku#high` (owner) | Owner instruction | Default model |
| Never model cross-account hedging or ways around firm rules | Firm terms ban it; payouts are forfeited | — |

## What was measured

- No repository code was run or changed.
- The report writer ran a pure-Python Monte Carlo of FP 10K in its scratchpad. Its results are in
  `REPORT.md` §4. The script was not committed; rebuild it as C2 with tests.
- The repo's existing results were read: v4 results, R4 note, and learnings on maker queue fills (−0.019/share
  queue-aware) and pre-2026 momentum (an artefact of last-print pricing).

## Open questions (resolve before trusting outputs or spending money)

1. FP entry cap: 85¢ (first-party FAQ) or 10–90¢ (third party)?
2. Is in-play trading allowed, at any firm?
3. Is a match's 1X2 one "event" or three, for caps?
4. Are open positions marked at bid, mid or last? Do resting orders fill on touch or on cross?
5. Is the realised Polymarket taker fee the published formula or about 2×? **Check whether our tape carries
   fees first.**
6. Is FP's sports fee 1.25% or 0.75% of payout at 50¢? FP's own table is inconsistent.
7. Breach inequality, monitoring clock and daily reset timezone, per firm.
8. FP backing (MyFundedFutures or not); PolyFundr closure; PropMarket's liability cap.
9. Does our L2 book coverage include football kickoff and in-play windows? Check against `DATA_REGISTER.md`.
10. Would FP void "bold" sizing (the 750-share favourite path) under its "unrealistic sizing" clause?

Questions 1–4, 6–8 and 10 are for the owner to put to the firms in writing, with the replies archived.

## Next step

1. Owner confirms the OFF-SPEC locations.
2. Check whether the football tape stores fees.
3. Write the pre-registration for C3 (edge map) and C6 (middle-decile CLV).
4. Then build C1 (FP rules) and C2 (engine with the zero-edge ceiling tests).
5. Run the first qualitative-read loop on FP 10K at zero edge across the convention grid.
