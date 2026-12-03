# Experiment C — consistent-wallet expanding-window preregistration (2026-12-03)

> **Frozen before the run.** The machine-readable authoritative copy is
> [`docs/experiment_c_consistency_preregistration.json`](experiment_c_consistency_preregistration.json).
> Its canonical SHA-256 is
> `d799e4c53f8782f822385393044e41b3fa4271622b12e51c7589dbd05c23617d`.
> Any change to a number, month, score or gate below is a **new** registration
> with a new hash, never an edit to this one.

## 1. Question

Does a consistency-first selector of `active_10k` wallets beat the
`active_10k` baseline over an expanding-window walk-forward from **2025-04**
through **2026-08**? The result is a **quasi-out-of-sample, pre-committed
walk-forward**: 2026 is already-seen data and the user has accepted that
limitation. Nothing here is a verdict, a significance claim, or a profitability
claim.

## 2. Universe

- Cohort: `active_10k` in the point-in-time panel
  `var/cache/walkforward/panel.parquet`.
- The panel's existing floors apply unchanged: active within 31 days, at least
  **$10,000** cumulative resolved notional, at least **20** resolved markets.
- The universe is not widened after the output is seen.

## 3. Monthly wallet return

- Source: the **panel cumulative fields** `cum_pnl_usd` and `cum_notional_usd`
  in `var/cache/walkforward/panel.parquet`. This is the panel-derived branch the
  handoff permits, and it reproduces the exploratory screen in the handoff.
- For a wallet observed in consecutive panel months `t-1` and `t`:

  ```
  roi(t) = (cum_pnl_usd(t) - cum_pnl_usd(t-1))
         / (cum_notional_usd(t) - cum_notional_usd(t-1))
  ```

  only when the month indexes are consecutive and the notional delta is
  positive. The `t-1` cumulative is known before `t`, so this is
  point-in-time; it never reads a value from `t` or later.
- A wallet's first observed month and the first month after any gap are
  **skipped**: one month cannot be isolated from a multi-month cumulative
  delta. A month with no resolution, a null `roi`, or a zero notional delta is
  **skipped**, never a zero.
- History window: `2024-10` through decision month `t`, inclusive. A return
  row for `2024-10` uses the `2024-09` cumulative, which is prior data.

## 4. Consistency statistics at month `t`

For each wallet, over its **active months** (months with a non-null `roi`) in
`2024-10 .. t`:

| Statistic | Definition |
|---|---|
| `active_months` | count of active months |
| `positive_months` | count of active months with `roi > 0` |
| `positive_share` | `positive_months / active_months` |
| `median_monthly_roi` | median of the active months' `roi` |
| `mean_monthly_roi` | arithmetic mean of the active months' `roi` |
| `sd_monthly_roi` | sample standard deviation (`ddof=1`); null when `active_months < 2` |
| `downside_deviation` | `sqrt(mean(min(roi, 0)^2))` over all active months |
| `downside_floor` | `0.01` (one percentage point of monthly ROI) |

## 5. Eligibility and primary selection

A wallet enters the ranking at `t` when it is in `active_10k` at `t` and:

- `active_months >= 4`;
- `positive_share >= 0.60`;
- `median_monthly_roi > 0`.

Primary score:

```
consistency_score = median_monthly_roi / max(downside_deviation, 0.01)
```

Select the **top 20** wallets by `consistency_score` descending, tie-break
`wallet` ascending. The primary variant is fixed here and is not chosen after
the walk-forward output.

## 6. Secondary variants (descriptive only)

Reported alongside, never used to replace the primary after the output:

- minimum history `6` active months (primary score);
- cohort sizes `10` and `50` (primary score);
- score = `median_monthly_roi`;
- score = `mean_monthly_roi - 0.5 * sd_monthly_roi` (null when `sd` is null).

## 7. Forward window

Next **2 trading months**, **7-day** decision delay, gap-aware:

- `2025-05 -> 2025-08, 2025-09`
- `2026-05 -> 2026-08, 2026-09`
- every other month uses the contiguous next two calendar months.

This is the same contiguous + `next_trading` merge the adaptive runner uses via
`_forward_with_gaps`. No re-derived window rule.

## 8. Baseline and control

- Baseline: **all** `active_10k` wallets at the same `t` and the same window.
- Control: a deterministic matched random subset of `active_10k` at the same
  `t`, **1,000 draws**, seed `20261203`, size equal to the number of selected
  wallets with a measured (non-null) forward ROI that month. The reporting
  standard is the distribution over all 1,000 draws, not one draw.

## 9. Evaluation months

Decision months:

`2025-04`, `2025-05`, `2025-08`, `2025-09`, `2025-10`, `2025-11`, `2025-12`,
`2026-01`, `2026-02`, `2026-03`, `2026-04`, `2026-05`, `2026-08`.

Excluded by rule:

- `2025-06`, `2025-07`, `2026-06`, `2026-07` — no forward rows;
- `2026-09`, `2026-10` — outside the realised tape.

`2026-08` is a partial forward window. It stays in the primary and an explicit
sensitivity without it is reported. A thin cohort is **not** pre-excluded: when
no wallet has a measured forward return, the month is null and its cohort size
is reported.

## 10. Metrics

Per month: cohort size, measured count, cohort mean forward ROI, baseline mean,
paired difference in percentage points, random-control mean and 2.5/97.5
quantiles, and the observed percentile in the placebo distribution.

Aggregate: `n_months`, mean, sample sd, Newey–West lag-1 paired `t`, power at
`alpha = 0.05`, MDE, and the full monthly path. Aggregation uses
`backend.data.factors.adaptive.summarise_adaptive`.

## 11. Fixed robustness cuts

Every cut is reported, not only the best:

- drop the largest-difference month;
- top-wallet and top-month concentration (share of total absolute forward PnL);
- equal- vs notional-weighted cohort mean (`forward_notional_usd` weights);
- cohort sizes 10 and 50;
- the two secondary scores;
- minimum history 6 active months;
- exclude `2026-08`;
- month-to-month turnover of the selected wallets.

## 12. What counts as “holds”

This is a scoping gate, not a verdict. All of the following must hold:

1. primary mean paired difference > 0;
2. the mean survives dropping the largest-difference month;
3. the observed aggregate mean is beyond the matched random control
   (two-sided placebo share `<= 0.05`);
4. no single wallet or single month carries more than 50% of the cohort's total
   absolute forward PnL;
5. at least 6 evaluated months, so power/MDE can be reported.

Otherwise the result is labelled **inconclusive**. A pass is never described as
“effective”, “profitable”, “working”, “tradeable” or “significant”; it would
only justify a later copy-trade feasibility test with delay, fees, slippage,
position caps and capacity.

## 13. Change control

The run records this document's path and the canonical JSON hash in its
artifact. A different score, month list, window, seed, floor or gate is a new
registration with a new hash. The primary variant is run once; secondary
variants are reported descriptively and do not change the primary.
