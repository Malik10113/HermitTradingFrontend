# Experiment B — adaptive-q 1/3/5 variant (descriptive results, 2026-12-03)

> **EXPLORATORY ONLY — cannot confirm anything.** This note transcribes one
> stored run of an exploratory procedure. Its grid (`0.01, 0.03, 0.05`) and
> shorter warm-up (6 months) were chosen **after** the first adaptive-q run and
> the fixed-q pilot had been seen, so this run cannot corroborate, confirm or
> upgrade any earlier result. The note reports no verdict and no p-value, and
> makes no profitability, significance or recommendation claim.

Registration:
[`docs/EXPERIMENT_B_ADAPTIVE_Q_135_PREREGISTRATION_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_135_PREREGISTRATION_2026-12-03.md),
machine contract
[`docs/experiment_b_adaptive_q_135_preregistration.json`](experiment_b_adaptive_q_135_preregistration.json),
canonical hash
`sha256:64260c61630c66dd43d86d9a2f8921dc212598f070245a81319f5a8fc71581c3`.
The procedure, grid and gates were frozen before this run; only this note and
the artifact were produced after it.

## Run

Exact invocation (from a clean `6effdca` tree; `/usr/bin/time -v` and
`timeout 1200` were part of the invocation, stdout/stderr captured to a log
outside the repository):

```bash
/usr/bin/time -v timeout 1200 uv run python scripts/rolling_cohort_adaptive.py \
  --q 0.01 0.03 0.05 --metric shrunk_roi --min-notional-usd 10000 \
  --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 \
  --warmup-months 6 --min-closed-months 6 \
  --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_adaptive_q_135.json
```

| field | value |
|---|---|
| `code_version` (at run time) | `6effdca0b0c6b557c6efb86ec764f42b3052ce36` |
| `data_version` | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` |
| panel cache | reused (`var/factors/rolling_cohort_panel.parquet`; not rebuilt) |
| panel `rows` | 129,546 |
| panel `wallets` | 14,051 |
| panel `months` | 27 (`2024-08` … `2026-10`) |
| wall clock | 222.2 s (`Elapsed (wall clock) time: 3:42.18`) |
| peak RSS | 7,698,136 kB ≈ 7.34 GiB |
| exit status | 0 |
| artifact | `var/factors/rolling_cohort_adaptive_q_135.json` (gitignored) |

The artifact records `schema = rolling_cohort_adaptive_q_v1`,
`q_grid = [0.01, 0.03, 0.05]`, `warmup_months = 6`,
`min_closed_months = 6`, `window = next_trading_2`, `metric = shrunk_roi` and
`alpha = 0.05`, matching the registration.

## q path disclosure

The procedure chose `q` at each evaluation month-end from `{0.01, 0.03, 0.05}`
by `highest_mean_past_paired_diff`, tie-break `smallest_q`, using only closed
forward windows.

Counts per `q` (`summary.q_counts`): **`0.01` = 11, `0.03` = 0, `0.05` = 7**.
`q = 0.05` was selected for the first seven evaluation months (`2025-05` …
`2025-11`); `q = 0.01` for the following eleven (`2025-12` … `2026-10`);
`q = 0.03` was never selected. The path, with the number of closed history
months each choice rested on:

| month | q | n_closed |
|---|---|---|
| `2025-05` | `0.05` | 6 |
| `2025-06` | `0.05` | 7 |
| `2025-07` | `0.05` | 8 |
| `2025-08` | `0.05` | 8 |
| `2025-09` | `0.05` | 8 |
| `2025-10` | `0.05` | 9 |
| `2025-11` | `0.05` | 10 |
| `2025-12` | `0.01` | 11 |
| `2026-01` | `0.01` | 12 |
| `2026-02` | `0.01` | 13 |
| `2026-03` | `0.01` | 14 |
| `2026-04` | `0.01` | 15 |
| `2026-05` | `0.01` | 16 |
| `2026-06` | `0.01` | 17 |
| `2026-07` | `0.01` | 18 |
| `2026-08` | `0.01` | 18 |
| `2026-09` | `0.01` | 18 |
| `2026-10` | `0.01` | 19 |

Because the selection rule is backward-looking, the switch to `0.01` reflects
only differences realised before each decision month; it is not an evaluation
of the later `0.01` windows.

## Monthly table

Rows exactly as emitted by the artifact (`months`). Null money fields are shown
as `null` — a gap, never a zero.

| month | q | cohort_size | mean_forward_roi | mean_diff_vs_baseline_pp | turnover |
|---|---|---|---|---|---|
| `2025-05` | `0.05` | 12 | 0.4251210893175738 | 44.499023133092635 | null |
| `2025-06` | `0.05` | 0 | null | null | 1.0 |
| `2025-07` | `0.05` | 0 | null | null | null |
| `2025-08` | `0.05` | 13 | 0.5366253955823971 | 51.908053770258135 | null |
| `2025-09` | `0.05` | 22 | 0.38145113000893116 | 37.43630026497469 | 0.6923076923076923 |
| `2025-10` | `0.05` | 28 | 0.0024606344327253215 | -2.145073138459782 | 0.40909090909090906 |
| `2025-11` | `0.05` | 35 | 0.04731703627210838 | 8.772981402415894 | 0.3214285714285714 |
| `2025-12` | `0.01` | 11 | 0.17707426988236158 | 18.817628980836492 | 0.8285714285714285 |
| `2026-01` | `0.01` | 15 | 0.3606987298667814 | 214.314426584802 | 0.6363636363636364 |
| `2026-02` | `0.01` | 19 | 0.027766371438769196 | 7.752976517636713 | 0.6666666666666667 |
| `2026-03` | `0.01` | 20 | 0.0356336235398036 | 8.1419370132193 | 0.5263157894736843 |
| `2026-04` | `0.01` | 21 | -0.12057547218910931 | -6.468652571639922 | 0.5 |
| `2026-05` | `0.01` | 24 | 0.017625838613875868 | 8.400736214694755 | 0.6666666666666667 |
| `2026-06` | `0.01` | 0 | null | null | 1.0 |
| `2026-07` | `0.01` | 0 | null | null | null |
| `2026-08` | `0.01` | 14 | -0.13319070031969993 | -4.987179009418867 | null |
| `2026-09` | `0.01` | 18 | null | null | 0.6428571428571428 |
| `2026-10` | `0.01` | 1 | null | null | 0.9444444444444444 |

`turnover` is `1 − retained / previous` between consecutive monthly cohorts,
where `previous` is the prior month's cohort. It is undefined (`null`) in five
months, from two causes. `2025-05`, the first evaluation month, has no
predecessor. `2025-07`, `2025-08`, `2026-07` and `2026-08` each follow a month
that admitted no members (`2025-06`, `2025-07`, `2026-06`, `2026-07`
respectively), so there is no denominator. A zero-cohort month itself still has
a defined turnover (`1.0`: none of the prior members retained), which is why the
`null` appears in the month after it. The `0.01` cohorts are **tiny**: 11–24
members across the realised months, and 1 member in the partial `2026-10` pool.
Paired differences from cohorts that small are correspondingly noisy; this is
disclosed, not corrected. The `q`-selection history itself also rested on `0.01`
cohorts of 1–2 wallets in the earliest months (the registration discloses that
top-1% cohorts are roughly 1–24 wallets per month, median ~3, at
[`…_PREREGISTRATION_2026-12-03.md:84-85`](EXPERIMENT_B_ADAPTIVE_Q_135_PREREGISTRATION_2026-12-03.md#L84-L85)),
so the path itself is noisy, not just the evaluated cohorts.

## Summary

Twelve of the eighteen evaluation months realise a paired difference (one,
`2026-08`, only partially — see [Data coverage](#data-coverage)); the artifact's
`summary` covers exactly those twelve months whose
`mean_diff_vs_baseline_pp` is non-null:

| statistic | value |
|---|---|
| `n_months` (months with a non-null paired difference) | 12 |
| `mean_diff_pp` | 32.203596596867676 |
| `sd_diff_pp` | 60.49887812278574 |
| `t_stat` (Newey–West, lag 1) | 1.9829465191239508 |
| `power` at α = 0.05 (Student-t reference, df = n − 1) | 0.36055658939369795 |
| `mde_pp` at α = 0.05 | 53.729865652159745 |

`power` and `mde_pp` are design quantities computed from the observed spread
and the twelve non-null months, not test results. The registration names no
verdict and no p-value; **none is registered or reported here**, and the
`t_stat` above is not interpreted.

## Data coverage

The stored tape is not a complete sample of the evaluation period. Its last
event is **2026-10-04T23:59:28Z** (epoch `1791158368`, one read-only
`max(timestamp)` scan of
`polymarket/football/football_moneyline_tape.parquet`), so the tape stops 27
days before the panel's last month (`2026-10`).

Closure is nominal, not realised. The `2026-08` decision month is scored over
the registered contiguous window (2026-09-07 → 2026-10-31); its `-4.99` pp is
measured only over the fills the tape actually holds inside that window, i.e.
through the tape's last event. The procedure does not shorten or drop a window
because the tape ends inside it, so **`2026-08` is a partial window** and its
value enters the primary `summary` unchanged. `2026-09` and `2026-10` stay
`null`: their windows start after the tape's last event.

### Descriptive sensitivity (post-hoc, not registered)

For transparency only, the same `summarise_adaptive` aggregation over the
eleven months with a non-null paired difference, **excluding the partial
`2026-08` window**:

| statistic | primary (n = 12) | sensitivity (n = 11) |
|---|---|---|
| `n_months` | 12 | 11 |
| `mean_diff_pp` | 32.203596596867676 | 35.584576197439176 |
| `sd_diff_pp` | 60.49887812278574 | 62.25139496543115 |
| `t_stat` (Newey–West, lag 1) | 1.9829465191239508 | 2.080156150696551 |
| `power` at α = 0.05 | 0.36055658939369795 | 0.36986256644847965 |
| `mde_pp` at α = 0.05 | 53.729865652159745 | 58.32053368166788 |

The sensitivity was computed after seeing the primary result, changes no
registered parameter, replaces nothing and is not a second evaluation: it is
descriptive arithmetic on the eleven complete windows.

## Nulls and gaps

- **Zero-pool months:** `2025-06`, `2025-07`, `2026-06` and `2026-07` have
  `cohort_size` 0 and null mean forward ROI and null paired difference — the
  eligible pool was empty. These are gaps, not zeros.
- **Unrealised months:** `2026-09` (cohort 18) and `2026-10` (cohort 1) carry a
  null mean forward ROI and null paired difference because the stored tape holds
  no fill after their forward window opens. `2026-10`'s cohort of 1 is a
  partial pool, not a result.
- **Gap-aware months:** the `-05` decision months `2025-05` and `2026-05` map to
  the same year's August + September window, skipping the structurally empty
  June/July rather than filling them. Both carry a non-null paired difference
  (`44.50` pp and `8.40` pp respectively).
- No value is imputed: an empty window stays `null`, and a month with a null
  paired difference never enters the summary.

## Comparators (descriptive only, not independent evidence)

Both comparators below are **descriptive-only benchmarks**. Neither informed
this registration's grid or warm-up, but the grid and warm-up were chosen with
knowledge of their results, so agreement with them is **not** independent
corroboration and cannot confirm anything.

**First adaptive run** (grid `0.05/0.10/0.20`, warm-up 12): `q_counts`
`{0.05: 15, 0.10: 0, 0.20: 0}`, `n_months` 11, mean `26.304485650162412` pp,
sd `56.72315732081679` pp, Newey–West lag-1 t `1.7143020631048829`, power
`0.24514681491856843`, MDE `53.14137633214931` pp. Its selected series was the
same cohort as the fixed pilot's `q = 0.05` series, month for month.

**Fixed-q pilot** (rolling cohorts, 11 months with a non-null paired
difference; values as published in
[`docs/EXPERIMENT_B_PILOT_RESULTS_2026-12-03.md`](EXPERIMENT_B_PILOT_RESULTS_2026-12-03.md)):

| series | q | `n_months` | `mean_diff_vs_baseline_pp` | `sd_diff_pp` | `power` | `mde_pp` |
|---|---|---|---|---|---|---|
| pilot rolling | 0.05 | 11 | 26.30 | 56.72 | 0.25 | 53.14 |
| pilot rolling | 0.10 | 11 | 22.93 | 55.36 | 0.20 | 51.87 |
| pilot rolling | 0.20 | 11 | 22.24 | 53.65 | 0.20 | 50.26 |

The 1/3/5 run differs in the grid, warm-up and selected path, so its rows are
not a re-measurement of any single pilot series; the numbers are shown side by
side for orientation only.

## Reproduce

```bash
/usr/bin/time -v timeout 1200 uv run python scripts/rolling_cohort_adaptive.py \
  --q 0.01 0.03 0.05 --metric shrunk_roi --min-notional-usd 10000 \
  --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 \
  --warmup-months 6 --min-closed-months 6 \
  --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_adaptive_q_135.json
```

Both the artifact and the panel cache live under `var/` and are gitignored;
nothing under `var/` is committed. Same data version, same config and same code
reproduce the values up to floating-point reduction order (monthly means come
from a parallel aggregation, so the last bits of a float can differ between
runs); the artifact is not claimed to be bit-identical run to run.
