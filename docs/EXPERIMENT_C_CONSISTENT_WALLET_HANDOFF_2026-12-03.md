# Handoff — Experiment C: consistent-wallet expanding-window walk-forward (2026-12-03)

> **For an agent starting fresh. Read this whole note, then start at §9.**
> This is a new question, not a continuation of the adaptive-q result and not
> the old "C — strategy backtest". Nothing here is a verdict, a significance
> claim or a profitability claim.

## 1. One sentence

Test whether a **consistency-first wallet selector** — many active months,
frequent small positive months, bounded bad months — survives an
**expanding-window walk-forward** that starts after a **six-month startup
period**, using `active_10k` at the same decision month as the baseline.

## 2. Decision already made by the user

The user has explicitly accepted this protocol for the next phase:

- **Startup:** the first six usable panel months, **2024-10 … 2025-03**, are
  used only to build history. They are **not** evaluation months.
- **Expanding window:** from **2025-04** onward, every decision month uses **all
  available history from 2024-10 through that month**. The window does not
  shrink and is not reset.
- **Evaluation through 2026-08**, the last decision month whose forward window
  is realised or partially observable on this tape.
- **2026 is accepted as the evaluation region.** It is already-seen data, so
  call the result **quasi-out-of-sample / pre-committed walk-forward**, not a
  clean holdout. Do **not** gate this phase on 2026-11+ data. The user has
  accepted that limitation.
- **Live testing is deferred** until there is a functioning strategy. This
  phase ends at a reproducible walk-forward result, not at orders.

Do not re-open the "we need future data" debate in a status update, note or
handoff. It is a labelled limitation, not a blocker.

## 3. Why this direction exists

The A2/A3 and adaptive-q work showed that the large PnL is carried by a few
wallets in a few months. In the current v2 forward frame, the top five wallets
by forward PnL are the same five addresses in A2 and A3, and their PnL is
clustered:

- January 2026: **+66.8%** of their combined PnL
- March 2026: **+29.6%**
- May 2026: **−28.9%**
- One wallet, `0xdc876e68…`, contributes **$1.56M** from a **single membership
  month** (2026-01).

That is a poor template for a copy strategy: long idle periods, sudden
concentration, and one month giving back a large part of the gain.

An exploratory consistency screen found a different population:

- **90 wallets** with at least 10 active months, at least 60% positive months
  and a positive median monthly ROI.
- Median monthly ROI about **1.8%**; median lifetime PnL about **$3.6k**;
  median lifetime notional about **$243k**.
- 56 have at least **$100k** notional; 22 have at least **$1M**.
- The clearest example is `0x71cd52a9…` (the one spread-out wallet from the
  earlier top-five analysis): **15/15 positive active months**, median monthly
  ROI about **30.4%**, **$41k** PnL on **$133k** notional.

A point-in-time top-20 selector using a risk-adjusted consistency score gave,
descriptively, about **+28 pp** mean vs `active_10k` over 14 months — but
January 2026 contributed about **+176 pp**. Excluding that month, the mean was
about **+16.5 pp**, sd about **19.6 pp**, t about **3.1**, power about **0.8**.
These numbers are **exploratory, in-sample, and already seen**. They motivate
the experiment; they are not evidence.

## 4. What must be frozen before the run

Write a separate frozen spec note (and machine-readable JSON if practical)
before running. It must pin:

1. **Universe and eligibility.** `active_10k` at decision month `t`; the
   panel's existing floors (active within 31 days, at least $10k cumulative
   resolved notional, at least 20 resolved markets). Do not widen the universe
   after seeing results.
2. **Monthly wallet return.** Derive a wallet's realised monthly return from
   the panel's cumulative fields, or reuse the canonical
   `wallet_month_returns` path. A month with no trades is **not observed**; it
   is skipped, never a zero. State the exact source.
3. **Consistency statistics over the expanding history.** At month `t`, use all
   months from 2024-10 through `t`:
   - number of active months,
   - positive-month share,
   - median monthly ROI,
   - mean monthly ROI,
   - standard deviation,
   - downside deviation (standard deviation of negative monthly returns).
4. **Minimum history.** At least **4 active months** for a wallet to enter the
   ranking; a sensitivity at **6 active months** is secondary. This is a
   history floor, not a performance filter.
5. **Primary score and cohort size.** Freeze **one** primary variant. Recommended:
   - score = **median monthly ROI / downside deviation**, with a small floor on
     downside deviation to avoid division blow-ups;
   - require positive-month share **≥ 0.60** and median monthly ROI **> 0**;
   - select the **top 20** wallets by score, tie-break wallet ascending.
   Secondary descriptive variants: median ROI; mean − 0.5 × sd; top 10 and top
   50. Do not choose the primary after seeing the walk-forward output.
6. **Forward window.** Next **2 trading months**, **7-day decision delay**,
   gap-aware:
   - `2025-05 → 2025-08, 2025-09`
   - `2026-05 → 2026-08, 2026-09`
   - all other months use the contiguous next two months.
   Reuse the runner's `_forward_with_gaps` semantics, not a re-implementation.
7. **Baseline and control.** Baseline = all `active_10k` wallets at the same
   `t`, same window. Control = a deterministic random same-size subset of
   `active_10k` at the same `t`, with a frozen seed; a 1,000-draw matched
   placebo is the reporting standard, not a one-off draw.
8. **Evaluation months.** Decision months **2025-04 … 2026-08**, excluding the
   zero-pool summer months (`2025-06`, `2025-07`, `2026-06`, `2026-07`) and
   excluding `2026-09`/`2026-10` (unrealised tail). `2026-08` is a partial
   window: keep it in the primary and report an explicit sensitivity without
   it. Do not pre-exclude a month because its cohort is thin; report a null when
   no wallet has a measured forward return, and report the cohort size.
9. **Metrics.** Per month: cohort size, measured count, cohort mean forward
   ROI, baseline mean, paired difference in pp, random-control difference.
   Aggregate: `n_months`, mean, sd, Newey–West lag-1 t, power at α = 0.05,
   MDE, and the full monthly path.
10. **Robustness, fixed in advance.** Drop-largest month; top-wallet
    concentration; equal- vs notional-weighted cohort mean; K = 10/50 and the
    two secondary scores; exclude `2026-08`; report turnover of selected
    wallets month to month. Every cut is reported, not just the best.
11. **What counts as "holds".** Write this before the run. Suggested scoping
    gate, not a verdict:
    - positive primary mean after the stated aggregation;
    - survives dropping the largest month;
    - not explained by the matched random control;
    - no single wallet or single month carries most of the total;
    - enough measured months to report power, with a non-rejection explicitly
      labelled **inconclusive**.
    Do not call a pass "effective" or "profitable". A pass justifies the
    copy-trade feasibility test, not live orders.

## 5. Evaluation protocol

For each decision month `t` from 2025-04 through 2026-08:

1. Compute every wallet's consistency statistics using only data from 2024-10
   through `t`.
2. Keep `active_10k` wallets that clear the history floor and the
   positive-share / positive-median conditions.
3. Rank by the frozen primary score and take the top 20.
4. Measure those wallets' forward ROI over the next two trading months, 7-day
   delay, gap-aware.
5. Measure all `active_10k` at the same `t` and the matched random subset.
6. Record the monthly paired difference and the wallet list.

Then aggregate the monthly differences with the existing
`summarise_adaptive` helper (Newey–West lag-1 t, power, MDE). Report the monthly
path, not just the mean.

## 6. Data boundary and known gaps

- Tape last fill `2026-10-04T23:59:28Z`; panel months through `2026-10`.
- First usable month `2024-10`; it is partial and is startup only.
- Zero-pool months: `2025-06`, `2025-07`, `2026-06`, `2026-07` — no cohorts,
  no forward rows; null, never zero.
- `2025-05` is gap-aware and may be thin; include if it has measured wallets,
  otherwise report null.
- `2026-08` is the last decision month; its window is partially observable.
- `2026-09`/`2026-10` decisions are outside the realised tape and are excluded.
- Do not write to `/root/FundedBetBacktesting/`; `var/` is the only generated
  state.

## 7. What to reuse (do not re-derive)

| Concern | Path |
|---|---|
| Panel cache and cohort flags | `var/cache/walkforward/panel.parquet` (`a2_scalable_sharp`, `a3_whale_sharp`, `active_10k`, …) |
| Forward frame and gap-aware windows | `backend/data/factors/walkforward.py` (`forward_returns`, `_forward_windows`) |
| Gap helper used by the adaptive runner | `scripts/rolling_cohort_adaptive.py` (`_forward_with_gaps`, `_gap_mapping`, `_month_maps`) |
| Summary statistics | `backend/data/factors/adaptive.py` (`summarise_adaptive`) |
| Monthly realised wallet returns | `backend/data/factors/returns.py` (`wallet_month_returns`) |
| Matched-random placebo pattern | `scripts/placebo_walkforward.py` |
| A2/A3 definitions (secondary benchmark only) | `backend/data/factors/__init__.py` (`classify_sharp_cohorts`) |
| Frozen v2 window rules | `docs/p0b_v2_preregistration.json` |
| Prior fragility result (do not re-run) | `docs/EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_2026-12-03.md` |

Suggested new files, not created yet:

- `backend/data/factors/consistency.py` — consistency statistics, selector, and
  walk-forward orchestration.
- `scripts/walkforward_consistency.py` — CLI, artifact writer, note generator.
- `tests/data/test_factors_consistency.py` and
  `tests/data/test_walkforward_consistency.py`.
- `docs/EXPERIMENT_C_CONSISTENT_WALLET_PREREGISTRATION_2026-12-03.md` and
  `docs/EXPERIMENT_C_CONSISTENT_WALLET_RESULTS_2026-12-03.md`.
- Artifact `var/factors/walkforward_consistency.json` (gitignored).

## 8. What "done" means for this phase

- A frozen spec with a hash, written before the run.
- One reproducible walk-forward artifact with the exact settings.
- A short result note with the monthly table, aggregate summary, random control,
  robustness cuts, and power/MDE.
- Tests for: expanding-window point-in-time behaviour (no future data), null
  months skipped not zeroed, deterministic selection, eligibility floors,
  score arithmetic on a hand-computed fixture, and artifact schema.
- A clean-context review.
- `scripts/test_domains.sh --all` green before merge.

This phase does **not** produce a live strategy. If the result holds, the next
phase is a copy-trade feasibility test with delay, fees, slippage, position
caps and capacity. If that holds, live testing can be discussed.

## 9. First action

1. Write the frozen spec from §4, including the exact primary variant, the
   candidate-family list, the evaluation months, the robustness cuts and the
   "holds" gate. Compute and record its hash.
2. Implement the module and tests against that spec.
3. Run the primary variant once; report secondary variants descriptively.
4. Do not tune anything after seeing the output. A change is a new spec with a
   new hash.

## 10. Do not

- Do not run another A2/A3 or adaptive-q variant; those are frozen.
- Do not gate this phase on 2026-11+ data; the user has accepted the 2026
  quasi-OOS limitation.
- Do not choose the best variant after seeing the walk-forward output.
- Do not pre-exclude a bad month; report the monthly path and the pre-declared
  robustness cuts.
- Do not fill a zero for an empty month, a dormant wallet or an unsettled
  market.
- Do not place orders, use venue credentials, or describe any result as
  profitable, significant, working or tradeable.
- Do not modify `/root/FundedBetBacktesting/`, the frozen registrations, the
  A2/A3 path, or the adaptive-q runner.
