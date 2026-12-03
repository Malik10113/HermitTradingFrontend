# Placebo result — matched random selection vs A2/A3

> Run 2026-12-03 against the pre-registration in
> [`PLACEBO_PREREGISTRATION_2026-12-03.md`](PLACEBO_PREREGISTRATION_2026-12-03.md).
> This is a descriptive randomization check, not a new primary hypothesis.

## Run

- artifact: `var/factors/trader_walkforward.json` (v2)
- data version: `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
- registration: `docs/p0b_v2_preregistration.json`
- pool: `active_10k`; sample without replacement; `k` per month = the cohort's
  non-null forward-ROI members; 1,000 draws; seed 20261203; Newey–West lag 1
- script: `scripts/placebo_walkforward.py`
- output: `var/factors/trader_walkforward_placebo.json` (gitignored)

## Results

| Hypothesis | Observed mean | Observed t | Placebo q50 | Placebo q95 | Placebo q97.5 | p (upper) | p (two-sided) | Decision |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `p0b-a2` | **+53.41 pp** | 2.250 | +34.35 pp | **+45.34 pp** | +47.35 pp | **0.009** | 0.018 | beyond random selection |
| `p0b-a3` | **+70.81 pp** | 2.620 | +38.17 pp | **+49.77 pp** | +52.32 pp | **0.006** | 0.012 | beyond random selection |

The placebo distribution is heavy-tailed, not centered tightly on zero:

- A2 placebo: mean +1.61 pp, sd 126.35 pp, 2.5th percentile −290.55 pp,
  97.5th +47.35 pp.
- A3 placebo: mean +11.27 pp, sd 147.53 pp, 2.5th percentile −223.79 pp,
  97.5th +52.32 pp.

## What this says

- Both observed selections are in the **top 1% of matched random same-size
  selections** from the same active pool, in the same months. The specific
  A2/A3 selection is not merely a size/activity artefact in this sample.
- The typical random subset is already **+34 / +38 pp** above the full
  `active_10k` mean, because a small subset of a heavy-tailed pool usually
  avoids some extreme losers. So the observed A2/A3 edge is about **+19 pp**
  and **+33 pp** above that typical random subset, not +53/+71 pp above zero.
- The A3 result is the stronger of the two: observed +70.81 pp vs a q95 of
  +49.77 pp, with p(upper) = 0.006. A2 is closer to its null: +53.41 pp vs
  +45.34 pp, p(upper) = 0.009.
- The extreme negative tail (rare subsets containing very large losers) is why
  the mean placebo is near zero while the median is positive. The one-sided
  upper-tail test is the relevant one for a positive-edge hypothesis.

## What this does not say

- It is not a profitability claim. The absolute cohort ROI confidence intervals
  still include zero.
- It does not remove threshold-discovery bias: the A2/A3 definitions were
  developed on the same tape. It only rules out “random subset of the same size”
  as a sufficient explanation.
- It does not replace a true future-month out-of-sample test. The tape’s last
  fill is 2026-10-04; a genuine OOS test needs later data.
- The A3 monthly cohorts are small (1–12 non-null members), so individual
  placebo months are noisy; the result is a distributional statement, not a
  precise effect size.

## Reproduction

```bash
uv run python scripts/placebo_walkforward.py
```

The script rebuilds the forward frame from the panel cache (~1 min, ~7 GiB),
recomputes the observed statistic, aborts if it does not match the artifact,
then writes the placebo JSON.
