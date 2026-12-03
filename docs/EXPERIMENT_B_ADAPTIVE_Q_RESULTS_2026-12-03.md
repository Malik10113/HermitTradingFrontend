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

Command, exactly as executed (from `a46bd65` with the review-fix working tree;
the `/usr/bin/time -v` wrapper and a `timeout 1200` guard were part of the
invocation, and stdout/stderr were captured to a log):

```
/usr/bin/time -v timeout 1200 uv run python scripts/rolling_cohort_adaptive.py \
  --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 \
  --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 \
  --warmup-months 12 --min-closed-months 6 \
  --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_adaptive_q.json
```

| field | value |
|---|---|
| `code_version` | `a46bd6525ac16cba887ff9d6162440625655e449` |
| `data_version` | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` |
| panel cache | reused (`var/factors/rolling_cohort_panel.parquet` already present; not rebuilt) |
| panel `rows` | 129,546 |
| panel `wallets` | 14,051 |
| panel `months` | 27 (`2024-08` … `2026-10`) |
| wall clock | 201.7 s (`Elapsed (wall clock) time: 3:21.72`) |
| peak RSS | 7,589,456 kB ≈ 7.24 GiB |
| exit status | 0 |
| artifact | `var/factors/rolling_cohort_adaptive_q.json` (gitignored) |

`code_version` is the base commit: the run executed the review-fix working
tree (Data coverage disclosure, resolved source paths in `provenance`, the
adaptive duplicate-row guard and the single-rounding q labels) that this note's
commit lands on top of `a46bd65`. The panel is the same cached panel the
fixed-q pilot used; this run read it directly and did not rebuild it.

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
| `2025-10` | `0.05` | 28 | 0.0024606344327253215 | -2.145073138459782 | 0.40909090909090906 |
| `2025-11` | `0.05` | 35 | 0.04731703627210836 | 8.772981402415894 | 0.3214285714285714 |
| `2025-12` | `0.05` | 55 | 0.04746924313049815 | 5.857126305650148 | 0.37142857142857144 |
| `2026-01` | `0.05` | 77 | 0.10111230609302278 | 188.35578420742613 | 0.49090909090909096 |
| `2026-02` | `0.05` | 94 | -0.027498699933226477 | 2.2264693804371447 | 0.5584415584415585 |
| `2026-03` | `0.05` | 102 | 0.01626169415517671 | 6.2047440747566105 | 0.43617021276595747 |
| `2026-04` | `0.05` | 107 | -0.10441686716510452 | -4.852792069239443 | 0.5588235294117647 |
| `2026-05` | `0.05` | 121 | -0.05690406872561877 | 0.9477454807452885 | 0.5420560747663552 |
| `2026-06` | `0.05` | 0 | null | null | 1.0 |
| `2026-07` | `0.05` | 0 | null | null | null |
| `2026-08` | `0.05` | 68 | -0.13693888549729427 | -5.361997527178305 | null |
| `2026-09` | `0.05` | 92 | null | null | 0.36764705882352944 |
| `2026-10` | `0.05` | 3 | null | null | 0.9782608695652174 |

`turnover` is `1 − retained / previous` between consecutive monthly cohorts;
the first evaluation month (`2025-08`) has no previous cohort, and `2026-08`
has none because `2026-07` admitted no members.

## Summary

Eleven of the fifteen evaluation months realise a paired difference (one of
them, `2026-08`, only partially — see [Data coverage](#data-coverage)); the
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

## Data coverage

The stored tape is not a complete sample of the evaluation period. Its last
event is **2026-10-04T23:59:28Z** (epoch `1791158368`, one read-only
`max(timestamp)` scan of
`polymarket/football/football_moneyline_tape.parquet`), so the tape stops 27
days before the panel's last month (`2026-10`).

Closure is nominal, not realised. The `2026-08` decision month is scored over
the registered contiguous window (2026-09-07 → 2026-10-31) because that is the
frozen horizon; its `-5.36` pp is measured over the fills the tape actually
holds inside that window, i.e. through the tape's last event. The procedure
does not shorten or drop a window because the tape ends inside it, so
**`2026-08` is a partial window** and its value enters the primary `summary`
above unchanged. `2026-09` and `2026-10` stay `null`: their windows start after
the tape's last event.

### Descriptive sensitivity (post-hoc, not registered)

For transparency only, the same `summarise_adaptive` aggregation over the ten
months with a non-null paired difference, **excluding the partial `2026-08`
window**:

| statistic | primary (n = 11) | sensitivity (n = 10) |
|---|---|---|
| `n_months` | 11 | 10 |
| `mean_diff_pp` | 26.304485650162412 | 29.471133967896478 |
| `sd_diff_pp` | 56.72315732081679 | 58.757621720191835 |
| `t_stat` (Newey–West, lag 1) | 1.7143020631048829 | 1.811319564378996 |
| `power` at α = 0.05 | 0.24514681491856843 | 0.2495640579471453 |
| `mde_pp` at α = 0.05 | 53.14137633214931 | 58.44701336157757 |

The sensitivity was computed after seeing the primary result, changes no
registered parameter, replaces nothing and is not a second evaluation: it is
descriptive arithmetic on the ten complete windows, shown so a reader can see
how much the partial month moves the aggregate.

## Nulls and gaps

- **Zero-pool months:** `2026-06` and `2026-07` have `cohort_size` 0 and a null
  mean forward ROI and null paired difference — the eligible pool was empty, so
  there is no cohort to measure. These are gaps, not zeros.
- **Unrealised months:** `2026-09` (cohort 92) and `2026-10` (cohort 3) carry a
  null `mean_forward_roi` and a null paired difference because the stored tape
  holds no fill after their forward window opens. `2026-10`'s cohort of 3 is a
  partial pool, not a result.
- **Gap-aware months:** the `-05` decision months `2025-05` and `2026-05` map to
  the same year's August + September window, skipping the structurally empty
  June/July rather than filling them. `2026-05` is the last gap-aware month
  whose paired difference is non-null (`0.9477454807452885` pp).
- No value is imputed: an empty window stays `null`, and a month with a null
  paired difference never enters the summary.

## Comparator (pilot, fixed q, descriptive benchmark only)

**Same cohort, not corroboration.** The path selected `q = 0.05` in all fifteen
evaluation months (`summary.q_counts` = `{0.05: 15, 0.10: 0, 0.20: 0}`), so
the adaptive series above is the **same cohort** as the pilot's fixed
`q = 0.05` rolling series, month for month; the two summaries agree to
numerical precision (n = 11, mean `26.30` pp, sd `56.72` pp, power `0.25`,
MDE `53.14` pp). It is therefore **not independent corroboration** — it is the
identical cohort computed by a second runner. The series could diverge only in
a month where the path chose another `q`, and no such month occurred.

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
above is reported at full artifact precision. `mean_cohort_size` is a pilot-only
column and is not emitted by the adaptive runner.

## Reproduce

```
/usr/bin/time -v timeout 1200 uv run python scripts/rolling_cohort_adaptive.py \
  --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 \
  --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 \
  --warmup-months 12 --min-closed-months 6 \
  --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_adaptive_q.json
```

Both the artifact and the panel cache live under `var/` and are gitignored;
nothing under `var/` is committed. Same data version, same config and same code
reproduce the values up to floating-point reduction order (monthly means come
from a parallel aggregation, so the last bits of a float can differ between
runs); the artifact is not claimed to be bit-identical run to run.
