# Experiment B — adaptive-q rolling cohort (descriptive results, 2026-12-03)

> **Descriptive only; no verdict.** This note transcribes one stored run of the
> frozen procedure. It reports no p-value, no rejection, no significance claim
> and no profitability claim, and it does not say that anything works or should
> be traded.

Procedure, parameters and the no-lookahead rule were frozen before this run in
[`docs/EXPERIMENT_B_ADAPTIVE_Q_PREREGISTRATION_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_PREREGISTRATION_2026-12-03.md),
whose canonical registration hash is
`sha256:4a20f387f1bc8580583e888cb88e6b10452f243e464ab704e3ab88e84b51a211`
(SHA-256 over the sorted-key, whitespace-free JSON of
[`docs/experiment_b_adaptive_q_preregistration.json`](experiment_b_adaptive_q_preregistration.json)).
The registration names no verdict key and no p-value; none is reported here.

## Run

Command, exactly as executed (from a clean tree at `c43dead`):

```
/usr/bin/time -v uv run python scripts/rolling_cohort_adaptive.py \
  --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 \
  --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 \
  --warmup-months 12 --min-closed-months 6 \
  --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_adaptive_q.json
```

| field | value |
|---|---|
| `code_version` | `c43dead92c4ac97641007c6bd6017eded6a3198b` |
| `data_version` | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` |
| panel cache | reused (`var/factors/rolling_cohort_panel.parquet` already present; not rebuilt) |
| panel `rows` | 129,546 |
| panel `wallets` | 14,051 |
| panel `months` | 27 (`2024-08` … `2026-10`) |
| wall clock | 276.7 s (`Elapsed (wall clock) time: 4:36.73`) |
| peak RSS | 7,869,840 kB ≈ 7.51 GiB |
| exit status | 0 |
| artifact | `var/factors/rolling_cohort_adaptive_q.json` (gitignored) |

The panel is the same cached panel the fixed-q pilot used; this run read it
directly and did not rebuild it.

## q path disclosure

The procedure chose `q` at every evaluation month-end from the frozen grid
`{0.05, 0.10, 0.20}` by `highest_mean_past_paired_diff`, tie-break `smallest_q`,
using only closed forward windows.

Counts per `q` (`summary.q_counts`): **`0.05` = 15, `0.10` = 0, `0.20` = 0**.
`q = 0.05` was selected in all 15 evaluation months; `0.10` and `0.20` were
never selected. The monthly selections, with the number of closed months the
choice rested on (`n_closed`):

| month | q | n_closed |
|---|---|---|
| `2025-08` | `0.05` | 9 |
| `2025-09` | `0.05` | 9 |
| `2025-10` | `0.05` | 10 |
| `2025-11` | `0.05` | 11 |
| `2025-12` | `0.05` | 12 |
| `2026-01` | `0.05` | 13 |
| `2026-02` | `0.05` | 14 |
| `2026-03` | `0.05` | 15 |
| `2026-04` | `0.05` | 16 |
| `2026-05` | `0.05` | 17 |
| `2026-06` | `0.05` | 18 |
| `2026-07` | `0.05` | 19 |
| `2026-08` | `0.05` | 19 |
| `2026-09` | `0.05` | 19 |
| `2026-10` | `0.05` | 20 |

## Monthly table

Rows exactly as emitted by the artifact (`months`). Null money fields are
shown as `null` — a gap, never a zero.

| month | q | cohort_size | mean_forward_roi | mean_diff_vs_baseline_pp | turnover |
|---|---|---|---|---|---|
| `2025-08` | `0.05` | 13 | 0.5366253955823971 | 51.908053770258135 | null |
| `2025-09` | `0.05` | 22 | 0.38145113000893116 | 37.43630026497469 | 0.6923076923076923 |
| `2025-10` | `0.05` | 28 | 0.002460634432725322 | -2.1450731384597823 | 0.40909090909090906 |
| `2025-11` | `0.05` | 35 | 0.04731703627210836 | 8.772981402415892 | 0.3214285714285714 |
| `2025-12` | `0.05` | 55 | 0.04746924313049815 | 5.85712630565015 | 0.37142857142857144 |
| `2026-01` | `0.05` | 77 | 0.10111230609302278 | 188.35578420742613 | 0.49090909090909096 |
| `2026-02` | `0.05` | 94 | -0.027498699933226484 | 2.226469380437144 | 0.5584415584415585 |
| `2026-03` | `0.05` | 102 | 0.01626169415517671 | 6.2047440747566105 | 0.43617021276595747 |
| `2026-04` | `0.05` | 107 | -0.10441686716510452 | -4.852792069239443 | 0.5588235294117647 |
| `2026-05` | `0.05` | 121 | -0.05690406872561876 | 0.9477454807452906 | 0.5420560747663552 |
| `2026-06` | `0.05` | 0 | null | null | 1.0 |
| `2026-07` | `0.05` | 0 | null | null | null |
| `2026-08` | `0.05` | 68 | -0.13693888549729427 | -5.361997527178302 | null |
| `2026-09` | `0.05` | 92 | null | null | 0.36764705882352944 |
| `2026-10` | `0.05` | 3 | null | null | 0.9782608695652174 |

`turnover` is `1 − retained / previous` between consecutive monthly cohorts;
the first evaluation month (`2025-08`) has no previous cohort, and `2026-08`
has none because `2026-07` admitted no members.

## Summary

Eleven of the fifteen evaluation months realise a paired difference; the
artifact's `summary` covers exactly those eleven months whose
`mean_diff_vs_baseline_pp` is non-null:

| statistic | value |
|---|---|
| `n_months` (months with a non-null paired difference) | 11 |
| `mean_diff_pp` | 26.304485650162412 |
| `sd_diff_pp` | 56.72315732081679 |
| `t_stat` (Newey–West, lag 1) | 1.7143020631048829 |
| `power` at α = 0.05 (Student-t reference, df = n − 1) | 0.24514681491856843 |
| `mde_pp` at α = 0.05 | 53.14137633214931 |

`power` and `mde_pp` are design quantities computed from the observed spread
and the eleven non-null months, not test results. The registration names no
verdict and no p-value; **none is reported**, and the `t_stat` above is not
interpreted here.

## Nulls and gaps

- **Zero-pool months:** `2026-06` and `2026-07` have `cohort_size` 0 and a null
  mean forward ROI and null paired difference — the eligible pool was empty, so
  there is no cohort to measure. These are gaps, not zeros.
- **Unrealised months:** `2026-09` (cohort 92) and `2026-10` (cohort 3) carry a
  null `mean_forward_roi` and a null paired difference because their forward
  window has not closed in the stored panel. `2026-10`'s cohort of 3 is a
  partial pool, not a result.
- **Gap-aware months:** the `-05` decision months `2025-05` and `2026-05` map to
  the same year's August + September window, skipping the structurally empty
  June/July rather than filling them. `2026-05` is the last month whose paired
  difference is non-null (`0.9477454807452906` pp).
- No value is imputed: an empty window stays `null`, and no unrealised month
  enters the summary.

## Comparator (pilot, fixed q, descriptive benchmark only)

The fixed-q pilot rows below are copied from
[`docs/EXPERIMENT_B_PILOT_RESULTS_2026-12-03.md`](EXPERIMENT_B_PILOT_RESULTS_2026-12-03.md)
(protocol: [`docs/EXPERIMENT_B_PILOT_2026-12-03.md`](EXPERIMENT_B_PILOT_2026-12-03.md)).
They are a **descriptive benchmark only**: the pilot did not inform any frozen
parameter of this registration — not the grid, the warm-up, the criterion, the
window or the metric — and it is not an input to the adaptive procedure.

Rolling cohort, fixed q, 11 months with a non-null paired difference:

| series | q | `n_months` | `mean_diff_vs_baseline_pp` | `sd_diff_pp` | `power` | `mde_pp` | `mean_cohort_size` | `mean_turnover` |
|---|---|---|---|---|---|---|---|---|
| pilot rolling | 0.05 | 11 | 26.30 | 56.72 | 0.25 | 53.14 | 54.47 | 0.56 |
| pilot rolling | 0.10 | 11 | 22.93 | 55.36 | 0.20 | 51.87 | 109.13 | 0.51 |
| pilot rolling | 0.20 | 11 | 22.24 | 53.65 | 0.20 | 50.26 | 218.07 | 0.47 |
| pilot random | 0.05 | 11 | 11.98 | 55.94 | 0.07 | 52.40 | 54.47 | 0.97 |
| pilot random | 0.10 | 11 | 13.74 | 55.07 | 0.08 | 51.60 | 109.13 | 0.93 |
| pilot random | 0.20 | 11 | 16.46 | 52.53 | 0.12 | 49.22 | 218.07 | 0.87 |

Pilot values are rounded to two decimals in the source note; the adaptive run
below is reported at full artifact precision. `mean_cohort_size` is a pilot-only
column and is not emitted by the adaptive runner.

## Reproduce

```
/usr/bin/time -v uv run python scripts/rolling_cohort_adaptive.py \
  --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 \
  --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 \
  --warmup-months 12 --min-closed-months 6 \
  --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_adaptive_q.json
```

Both the artifact and the panel cache live under `var/` and are gitignored;
nothing under `var/` is committed. Same data version, same config and same code
give the same artifact.
