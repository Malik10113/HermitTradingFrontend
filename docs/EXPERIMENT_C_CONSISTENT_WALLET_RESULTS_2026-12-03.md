# Experiment C — consistent-wallet expanding-window walk-forward (2026-12-03)

> **Generated from the artifact.** This note is rendered by `scripts/walkforward_consistency.py` from `var/factors/walkforward_consistency.json`; every number below comes from that artifact. Nothing here is a verdict, a significance claim or a profitability claim.

## 1. Frozen registration

- Registration: `docs/experiment_c_consistency_preregistration.json`
- Canonical hash: `d799e4c53f8782f822385393044e41b3fa4271622b12e51c7589dbd05c23617d`
- Data version: `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
- Universe: `active_10k`; history from `2024-10`; min 4 active months; positive share ≥ 0.60; top 20; downside floor 0.01.
- Forward: next 2 trading months, 7-day delay, gap-aware.
- Control: 1000 matched random draws, seed 20261203.

## 2. Monthly path

| Month | Cohort | Measured | Cohort mean | Baseline mean | Paired diff | Placebo mean | Percentile |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2025-04 | 20 | 15 | 37.21 pp | -2.73 pp | 39.94 pp | -0.61 pp | 99.9% |
| 2025-05 | 20 | 16 | 12.98 pp | -1.99 pp | 14.97 pp | -0.24 pp | 90.9% |
| 2025-08 | 20 | 18 | 31.94 pp | 1.75 pp | 30.19 pp | -0.03 pp | 99.7% |
| 2025-09 | 20 | 16 | 47.36 pp | 0.71 pp | 46.65 pp | 0.26 pp | 99.8% |
| 2025-10 | 20 | 18 | 3.95 pp | 2.39 pp | 1.56 pp | 0.04 pp | 59.7% |
| 2025-11 | 20 | 18 | 3.79 pp | -4.04 pp | 7.83 pp | 0.26 pp | 81.6% |
| 2025-12 | 20 | 17 | -13.41 pp | -1.11 pp | -12.30 pp | 0.93 pp | 17.9% |
| 2026-01 | 20 | 18 | 1.47 pp | -178.24 pp | 179.71 pp | 0.04 pp | 65.9% |
| 2026-02 | 20 | 14 | 30.23 pp | -4.98 pp | 35.21 pp | 0.39 pp | 99.5% |
| 2026-03 | 20 | 12 | 23.05 pp | -4.58 pp | 27.62 pp | -1.25 pp | 96.8% |
| 2026-04 | 20 | 14 | -17.44 pp | -5.59 pp | -11.85 pp | -0.04 pp | 20.0% |
| 2026-05 | 20 | 10 | 41.34 pp | -6.64 pp | 47.98 pp | 0.40 pp | 96.7% |
| 2026-08 | 20 | 11 | -17.13 pp | -8.33 pp | -8.79 pp | 0.16 pp | 31.7% |

The selected wallet list for every month and variant is recorded in the artifact under `memberships`; the primary list is `memberships.consistency_primary`.

## 3. Aggregate

| Statistic | Value |
|---|---:|
| Months | 13 |
| Mean paired difference | 30.67 pp |
| Sample sd | 49.76 pp |
| Newey–West lag-1 t | 2.589 |
| Power at α = 0.05 | 0.517 |
| MDE | 42.11 pp |

## 4. Matched random control

1000 draws, seed 20261203, 13 usable months.

| Statistic | Value |
|---|---:|
| Observed aggregate mean | 30.67 pp |
| Placebo mean | 0.02 pp |
| Placebo sd | 102.34 pp |
| Placebo q2.5 | 4.96 pp |
| Placebo q97.5 | 23.64 pp |
| Two-sided share | 0.0060 |

## 5. Pre-declared robustness cuts

| Cut | Months | Mean paired difference |
|---|---:|---:|
| Drop largest month | 12 | 18.25 pp |
| Exclude 2026-08 | 12 | 33.96 pp |
| Notional-weighted | 13 | 5.50 pp |
| `consistency_k10` | 13 | 40.76 pp |
| `consistency_k50` | 13 | 21.83 pp |
| `consistency_mean_minus_half_sd` | 13 | 27.83 pp |
| `consistency_median` | 13 | 30.95 pp |
| `consistency_min6` | 13 | 27.07 pp |

| Concentration | Value |
|---|---:|
| Top wallet share | 30.2% |
| Top month share | 35.8% |

### Turnover

| Month | Members | Turnover |
|---|---:|---:|
| 2025-04 | 20 | not available |
| 2025-05 | 20 | 40.0% |
| 2025-08 | 20 | 45.0% |
| 2025-09 | 20 | 40.0% |
| 2025-10 | 20 | 35.0% |
| 2025-11 | 20 | 45.0% |
| 2025-12 | 20 | 60.0% |
| 2026-01 | 20 | 45.0% |
| 2026-02 | 20 | 45.0% |
| 2026-03 | 20 | 60.0% |
| 2026-04 | 20 | 45.0% |
| 2026-05 | 20 | 70.0% |
| 2026-08 | 20 | 80.0% |

## 6. Pre-declared scoping gate

| Check | Met |
|---|---|
| positive_primary_mean | yes |
| survives_drop_largest_month | yes |
| beyond_matched_random_control | yes |
| not_concentrated | yes |
| enough_months | yes |

**Result:** `meets_scoping_gate`

This is the pre-declared scoping gate, not a verdict. `inconclusive` is an explicit result, not a failure to be re-tuned.

## 7. Limitations

- 2026 is already-seen data; this is a quasi-out-of-sample, pre-committed walk-forward, not a clean holdout. The user accepted that limitation before the run.
- The result is a historical simulation over stored fills. It is not a live strategy, a profitability claim, a significance claim or a tradeability claim.
- A pass of the scoping gate would only justify a later copy-trade feasibility test with delay, fees, slippage, position caps and capacity.

## 8. Reproduce

```bash
uv run python scripts/walkforward_consistency.py
```

The artifact is regenerated at `var/factors/walkforward_consistency.json`; the note is rewritten from it.
