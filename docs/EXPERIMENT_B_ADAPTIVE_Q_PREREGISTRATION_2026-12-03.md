# Experiment B — adaptive-q pre-registration (frozen 2026-12-03)

Machine contract: [`docs/experiment_b_adaptive_q_preregistration.json`](experiment_b_adaptive_q_preregistration.json).
Frozen before the first run. Canonical hash:

`sha256:4a20f387f1bc8580583e888cb88e6b10452f243e464ab704e3ab88e84b51a211`

The hash is SHA-256 over the sorted-key, whitespace-free JSON of that file
(`sort_keys=True`, separators `(",", ":")`, no trailing space, non-ASCII kept
verbatim). Any semantic edit to the registration changes the hash; an unchanged
file always hashes to the value above.

## What this registers

One procedure, not one quantile: at each decision month-end `t` the procedure
chooses `q_t` from a small grid using only realised history whose forward
window has already closed, then holds the top-`q_t` cohort for the next
two-trading-month window and compares it with the `active_10k` baseline at the
same decision month.

## Frozen parameters

| Parameter | Value |
|---|---|
| schema version | `adaptive_q_preregistration_v1` |
| registration id | `experiment-b-adaptive-q-2026-12-03` |
| registered (UTC) | `2026-12-03` |
| procedure name | `adaptive_q_rolling_cohort` |
| `Q` grid | `0.05, 0.10, 0.20` |
| selection criterion | `highest_mean_past_paired_diff` |
| tie-break | `smallest_q` |
| warm-up | `12` panel month-ends before the first selection |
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
| comparators | `fixed_q_pilot_descriptive_only` |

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
α = 0.05, plus the `q_t` path, cohort size and turnover. No key asserts that
the procedure "works".

## Comparators

The fixed-q pilot is a labelled descriptive benchmark only; it is never an
input to this procedure and never used to pick the grid, the warm-up, the
criterion, the window or the metric.
