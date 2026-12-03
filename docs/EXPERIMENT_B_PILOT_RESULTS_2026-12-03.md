# Experiment B — rolling top-q% cohort pilot (descriptive results, 2026-12-03)

> **Descriptive pilot, no verdict.** This note reports stored simulation output
> only; it contains no p-value, no significance claim and no profitability claim.

## Run

The frozen command from
[`docs/EXPERIMENT_B_PILOT_2026-12-03.md`](EXPERIMENT_B_PILOT_2026-12-03.md),
unchanged:

```
uv run python scripts/rolling_cohort_pilot.py --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 --burn-in-months 12 --seed 20261201 --panel-cache var/factors/rolling_cohort_panel.parquet --output var/factors/rolling_cohort_pilot.json
```

| field | value |
|---|---|
| `code_version` | `a4c6903a560ce60733ad7e91ad631802ab689ee8` |
| `data_version` | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` |
| `builder_version` | `rolling_cohort_pilot_v1` |
| panel `rows` | 129,546 |
| panel `wallets` | 14,051 |
| panel `months` | 27 |
| panel `first_month` | `2024-08` |
| panel `last_month` | `2026-10` |

The artifact was regenerated after the source-provenance correction
(`a4c6903`); every reported figure is unchanged at the displayed precision
(the largest series difference before rounding was below 1e-12 pp).

Artifact: `var/factors/rolling_cohort_pilot.json`. The artifact is gitignored
under `var/factors/`, as is the panel cache
`var/factors/rolling_cohort_panel.parquet`; nothing under `var/` is committed.
Every figure in this note is read from that artifact.

## Procedure

A wallet is eligible at decision month `m` when it traded within the last 31
days, has at least 20 resolved markets and at least $10,000 of cumulative
resolved notional at `m`. Ranking uses `shrunk_roi` only, over the diagnostic
grid `q ∈ {0.05, 0.10, 0.20}`, with cohort size `k_m = max(1, int(round(q · n)))`
over the eligible pool of size `n`. Each cohort is compared with `active_10k`
selected at the same decision month and with a deterministic hash-random
top-q% control of the same size, same pool and same month (seed `20261201`,
ordered by `blake2b` over `(seed, month_index, wallet)`). The forward window is
the next 2 trading months after a 7-day decision delay, gap-aware — a May
decision maps to August and September, skipping the structurally empty June and
July rather than filling them. The first 12 panel month-ends (`2024-08` …
`2025-07`) are burn-in and excluded from every reported evaluation statistic;
the evaluated months are the 15 listed in the artifact, `2025-08` … `2026-10`.

## Results

**q = 0.05**

| series | `n_months` | `mean_diff_vs_baseline_pp` | `sd_diff_pp` | `power` | `mde_pp` | `mean_cohort_size` | `mean_turnover` |
|---|---|---|---|---|---|---|---|
| rolling | 11 | 26.30 | 56.72 | 0.25 | 53.14 | 54.47 | 0.56 |
| random | 11 | 11.98 | 55.94 | 0.07 | 52.40 | 54.47 | 0.97 |

**q = 0.10**

| series | `n_months` | `mean_diff_vs_baseline_pp` | `sd_diff_pp` | `power` | `mde_pp` | `mean_cohort_size` | `mean_turnover` |
|---|---|---|---|---|---|---|---|
| rolling | 11 | 22.93 | 55.36 | 0.20 | 51.87 | 109.13 | 0.51 |
| random | 11 | 13.74 | 55.07 | 0.08 | 51.60 | 109.13 | 0.93 |

**q = 0.20**

| series | `n_months` | `mean_diff_vs_baseline_pp` | `sd_diff_pp` | `power` | `mde_pp` | `mean_cohort_size` | `mean_turnover` |
|---|---|---|---|---|---|---|---|
| rolling | 11 | 22.24 | 53.65 | 0.20 | 50.26 | 218.07 | 0.47 |
| random | 11 | 16.46 | 52.53 | 0.12 | 49.22 | 218.07 | 0.87 |

Displayed numbers are rounded to 2 decimal places from the artifact; `power` is
the implied power at α = 0.05 and `mde_pp` the implied minimum detectable
effect in percentage points.

- q = 0.05: the largest monthly `mean_diff_vs_baseline_pp` is 188.36 (`2026-01`)
  in the rolling series and 179.85 (`2026-01`) in the random series; the smallest
  is -5.36 (`2026-08`) rolling and -12.07 (`2026-05`) random.
- q = 0.10: the largest monthly `mean_diff_vs_baseline_pp` is 186.52 (`2026-01`)
  in the rolling series and 179.46 (`2026-01`) in the random series; the smallest
  is -3.44 (`2026-08`) rolling and -7.74 (`2026-08`) random.
- q = 0.20: the largest monthly `mean_diff_vs_baseline_pp` is 183.12 (`2026-01`)
  in the rolling series and 174.25 (`2026-01`) in the random series; the smallest
  is -0.00 (`2026-05`, -0.00026 before rounding) rolling and -4.85 (`2025-10`)
  random.

4 of the 15 evaluation months carry a null monthly paired difference:
`2026-06`, `2026-07`, `2026-09`, `2026-10`. In this sample `2026-06` and
`2026-07` have an empty eligible cohort (`cohort_size` 0 at every q) and the
last two have no realised forward window in the stored panel.

## What this says

Observed only in this sample: the rolling cohort's mean monthly difference
versus `active_10k` is 26.30 pp at q = 0.05, 22.93 pp at q = 0.10 and 22.24 pp
at q = 0.20, while the hash-random control's mean difference is 11.98 pp,
13.74 pp and 16.46 pp at the same q. The paired spread between the two series is
14.33 pp, 9.19 pp and 5.78 pp respectively. All three series take their single
largest month at `2026-01` (174.25–188.36 pp), so the means are dominated by one
month and describe the whole sample only thinly.

The monthly paired differences are wide: the standard deviation of the
difference is 56.72 / 55.94 / 55.36 / 55.07 / 53.65 / 52.53 pp across the six
series. Treating that spread with a Student-t reference at α = 0.05, the design
implies a power of 0.07–0.25 and a minimum detectable effect of 49.22–53.14 pp
over 11 months with a non-null difference. This is a design quantity computed
from the observed spread, not a test result and not a statement about any future
sample.

Descriptively, the eligible pool grows across the evaluation months: the mean
cohort size is 54.47 wallets at q = 0.05, 109.13 at q = 0.10 and 218.07 at
q = 0.20, with the monthly cohort rising from 13 to 121 wallets at q = 0.05
between `2025-08` and `2026-05`. Month-to-month turnover is lower for the
rolling cohorts (mean 0.47–0.56) than for the random controls (mean 0.87–0.97),
which is expected from a score-ranked selection that changes slowly.

## What this does not say

- This is not a verdict on the selection rule or on any `q`.
- The pilot was not a pre-registered confirmatory test; it registers nothing and
  produces no registration hash.
- Three `q` values were examined, so the three tables are a multiplicity
  statement, not three independent attempts; no `q` is promoted by this note.
- The burn-in months are design-only and contribute no evaluation statistic.
- A future-month out-of-sample run is still required before any statement about
  the rule outside this panel.
- If a later registered test does not reject, that outcome would be
  inconclusive rather than a demonstration that the rule fails.

## Reproduction

```
uv run python scripts/rolling_cohort_pilot.py --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 --burn-in-months 12 --seed 20261201 --panel-cache var/factors/rolling_cohort_panel.parquet --output var/factors/rolling_cohort_pilot.json
```

The output is `var/factors/rolling_cohort_pilot.json`, keyed to `code_version`
`7e587fc35d426a31614bca4250fabbee2e28b643` and `data_version`
`sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`.
Both the artifact and the panel cache live under `var/` and are gitignored.
