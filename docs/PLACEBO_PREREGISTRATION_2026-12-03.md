# Placebo pre-registration — matched random selection vs A2/A3

> Written 2026-12-03 **before** the placebo was run. Frozen for the run; do not
> change the pool, months, sizes, draws, seed or statistic after seeing the
> result.

## Question

Does the A2/A3 selection add forward-ROI value beyond choosing a random subset
of the same size from the same active-wallet pool, in the same months?

This is a **descriptive randomization check**, not a new primary hypothesis. It
does not change the v2 registration, α, the six-month floor, the metric or the
holdout. It cannot turn a non-rejection into a claim of profitability.

## Data

- Artifact: `var/factors/trader_walkforward.json` (v2), data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`.
- Registration: `docs/p0b_v2_preregistration.json` (id `p0b-v2-2026-12-02`).
- Panel: `var/cache/walkforward/panel.parquet`; forward frame rebuilt with the
  same `horizon_months = 2`, `decision_delay_days = 7`, `next_trading` window
  and `2026-05 → [2026-08, 2026-09]` mapping the artifact used.
- The comparison is the registered one: A2/A3 vs `active_10k`, on each
  hypothesis's registered `paired_month_ends` (A2 17 months, A3 16 months).

## Procedure (frozen)

For each hypothesis `h ∈ {p0b-a2, p0b-a3}`:

1. Take `months` = the hypothesis's `paired_month_ends` from the artifact.
2. For each month `m`:
   - pool = every `active_10k` wallet-month in the forward frame with a
     non-null `forward_roi`;
   - baseline mean = mean of the pool;
   - `k_m` = number of `h`'s cohort members in the forward frame for `m` with a
     non-null `forward_roi` (the same rows the observed month mean uses).
3. Draw `K = 1000` placebos. Each placebo samples `k_m` wallets **without
   replacement** from the pool for every month, computes the subset mean minus
   the baseline mean for that month, and takes the mean of those monthly
   differences as its statistic. It also records the Newey–West lag-1
   t-statistic of the monthly differences.
4. Seed: `20261203`, one fresh `random.Random(seed)` stream per hypothesis.
5. Observed statistic: `mean_diff_pp` and `t_stat` from the artifact. The
   script recomputes them from the same forward frame and aborts if they do not
   match the artifact, so the placebo and the verdict cannot silently use
   different months or cohorts.
6. Report, per hypothesis: observed mean and t; placebo mean, sd, 2.5/5/50/95/
   97.5 percentiles; the fraction of placebos at or below the observed mean
   (`p_left`), at or above it (`p_right`), and
   `p_two_sided = min(1, 2 × min(p_left, p_right))` with the `+1/(K+1)`
   correction.

## Decision rule (frozen)

- The observed selection is **beyond random selection** if its mean difference
  is at or above the **95th percentile** of the matched placebo distribution
  (one-sided upper tail ≤ 0.05).
- Otherwise it is **consistent with selection variance**.
- Report the two-sided p and the percentiles regardless; do not select a
  different statistic, pool, month set, `k`, lag or seed after the run.
- A positive placebo verdict is still not a profitability claim; a negative one
  is a warning that the A2/A3 edge may be size/activity selection rather than
  skill.

## What this does not do

- It does not test a new cohort rule, threshold, horizon or metric.
- It does not replace the true out-of-sample test on future months.
- It does not use the `random_active` cohort as a substitute; that cohort is a
  different construction and is reported separately.
