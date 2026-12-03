# Experiment B — adaptive-q 1/3/5 variant pre-registration (frozen 2026-12-03, exploratory)

Machine contract: [`docs/experiment_b_adaptive_q_135_preregistration.json`](experiment_b_adaptive_q_135_preregistration.json).
Canonical hash:

`sha256:64260c61630c66dd43d86d9a2f8921dc212598f070245a81319f5a8fc71581c3`

The hash is SHA-256 over the sorted-key, whitespace-free JSON of that file
(`sort_keys=True`, separators `(",", ":")`, no trailing space, non-ASCII kept
verbatim). Any semantic edit to the registration changes the hash; an unchanged
file always hashes to the value above.

## This registration is exploratory

**This is an exploratory registration, not a confirmation.** Its smaller
quantile grid (`0.01, 0.03, 0.05`) and its shorter warm-up (6 panel month-ends
instead of 12) were chosen **after** the first adaptive-q run and after the
fixed-q pilot were seen. It was written down before its own run, so it can
prevent tuning *within this run*, but it was selected with knowledge of earlier
results on the same panel. It therefore cannot confirm anything, cannot be
quoted as independent corroboration, and does not upgrade any earlier finding.

## What this registers

One procedure, not one quantile: at each decision month-end `t` the procedure
chooses `q_t` from the grid using only realised history whose forward window has
already closed, then holds the top-`q_t` cohort for the next two-trading-month
window and compares it with the `active_10k` baseline at the same decision
month. Only the grid and the warm-up differ from the first registration; every
other frozen value is carried over unchanged.

## Frozen parameters

| Parameter | Value |
|---|---|
| schema version | `adaptive_q_preregistration_v1` |
| registration id | `experiment-b-adaptive-q-135-2026-12-03` |
| registered (UTC) | `2026-12-03` |
| mode | `exploratory` |
| procedure name | `adaptive_q_rolling_cohort` |
| `q` grid | `0.01, 0.03, 0.05` |
| selection criterion | `highest_mean_past_paired_diff` |
| tie-break | `smallest_q` |
| warm-up | `6` panel month-ends before the first selection |
| minimum closed history | `6` months |
| window | `next_trading_2` (next two trading months) |
| decision delay | `7` days |
| eligibility — activity | `31` days |
| eligibility — resolved markets | `≥ 20` |
| eligibility — resolved notional | `≥ $10,000` |
| ranking metric | `shrunk_roi` (ROI-only) |
| baseline | `active_10k` |
| gap rule | `may_to_same_year_aug_sep` |
| test metric | `paired_month_mean_roi_diff` |
| test sidedness | `two_sided` |
| degrees of freedom | `n_minus_1` |
| alpha | `0.05` |
| multiplicity family | `primary` |
| multiplicity method | `none` |
| family size | `1` |
| overlap correction | `newey_west`, lag `1` |
| reference null | `student_t`, `df = n_minus_1` |
| comparators | `fixed_q_pilot_and_first_adaptive_run_descriptive_only` |

## No lookahead

History for the choice at decision month-end `t` consists only of prior
decision months `m < t` whose forward window closed before `t`
(`window_end(m) < month_end(t)`) and whose paired difference is non-null; null
differences are skipped, never zero-filled. A gap-aware May decision enters the
history only once its same-year August + September window has closed. The
outcome of the window chosen at `t` is never an input to `q_t`.

## No verdict

The registration names no p-value, reject or verdict key. The artifact this
procedure produces stays descriptive: monthly paired differences, their mean,
sample standard deviation, Newey–West lag-1 t statistic, power and MDE at
α = 0.05, plus the `q_t` path, cohort size and turnover. No key asserts that the
procedure "works".

## Data thinness (disclosed, not corrected)

The smallest grid points cut very deep. On this panel the top 1% of eligible
wallets is roughly **1–24 wallets per month (median ~3)**; top 3% is still small.
Monthly paired differences at these sizes are correspondingly noisy, and the
Newey–West lag-1 t statistic over ~11 non-null months is not a stable estimate
of anything. This is a property of the sample and is disclosed here; it is not
corrected by pooling, smoothing, dropping small months, or widening the grid
after the fact.

## Comparators

The fixed-q pilot and the first adaptive-q run are **descriptive-only
benchmarks**. They are never inputs to this procedure: they did not choose the
grid, the warm-up, the criterion, the window, the metric or the eligibility
rules, and they are not consulted when `q_t` is selected. Their numbers may be
printed side by side with the result of this registration for orientation only.
