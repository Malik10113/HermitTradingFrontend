# Frozen spec — post-hoc 1/3/5 adaptive-q fragility

## Status

**Post-hoc, not registered.** Written on 2026-12-03 *before* the fragility
analysis was run, but *after* the 1/3/5 results
([`EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md))
and the first adaptive run were seen. It carries no registration hash, adds no
out-of-sample claim and is not a second evaluation. Its job is only to freeze
the shape of one descriptive check so the check cannot be re-specified after
its numbers appear. Nothing here was pre-registered; nothing here is a verdict,
a p-value or a statement that any cohort works.

## 1. Scope and what counts as in-sample

Everything defined below is **in-sample and descriptive**: it re-expresses the
same stored panel, the same frozen membership and the same realised forward
windows that produced the 1/3/5 artifact. There is no holdout, no future-data
gate, no new data version and no claim about any period the tape does not
cover. A later reader must treat every number this spec produces as arithmetic
on existing data, not as confirmation of anything.

Out of scope, explicitly: a new adaptive-`q` run, a different `q` grid, a
different warm-up, any edit to the two frozen registrations
(`docs/experiment_b_adaptive_q_preregistration.json`,
`docs/experiment_b_adaptive_q_135_preregistration.json`) or to
`scripts/rolling_cohort_adaptive.py`.

## 2. Inputs (frozen)

- Artifact: `var/factors/rolling_cohort_adaptive_q_135.json`, schema
  `rolling_cohort_adaptive_q_v1`, `data_version`
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`.
- Panel: `var/factors/rolling_cohort_panel.parquet` (27 months,
  `2024-08` … `2026-10`).
- Forward-frame sources: exactly the paths named in the artifact's
  `provenance` (`tape`, `settlement`, `lifecycle`, `markets`), which are the
  resolved defaults of `backend/config.py` (`FOOTBALL_TAPE`,
  `SETTLEMENT_PATH`, `LIFECYCLE_PATH`, `MARKETS`). No other source is read.

The artifact's `settings` block is used as stored: `metric = shrunk_roi`,
`min_notional_usd = 10000.0`, `min_resolved_markets = 20`,
`window = next_trading_2`, `delay_days = 7`, `q_grid = [0.01, 0.03, 0.05]`,
`warmup_months = 6`, `min_closed_months = 6`, `alpha = 0.05`. `q_path` is used
verbatim; `q` and the warm-up are never re-picked.

## 3. Membership reproduction (hard equality)

Build `q_by_month: {month_index: q}` from the artifact `q_path`, mapping each
`YYYY-MM` label to the panel `month_index` exactly as
`scripts/rolling_cohort_adaptive.py:556-560` does, then call
`select_rolling_cohort_by_month(panel, q_by_month=..., metric="shrunk_roi",
min_notional_usd=10000.0, min_resolved_markets=20,
out_column="adaptive_member")` (`backend/data/factors/rolling.py:299-330`).
The baseline column is `active_10k` (already present in the panel).

Assert `cohort_size` per month (sum of the boolean column, as at
`rolling_cohort_adaptive.py:581-586`) equals the artifact
`months[].cohort_size` for **all 18 months**. A mismatch is a hard failure —
abort, do not emit an artifact, and do not fall back to a tolerance.

## 4. Forward frame (mirror the runner exactly)

Call the runner's own `_forward_with_gaps` behaviour
(`scripts/rolling_cohort_adaptive.py:418-459`), not a re-implementation of gap
semantics:

- normal months: `forward_returns(panel, tape_path=provenance.tape,
  horizon_months=2, decision_delay_days=7, settlement_path=...,
  lifecycle_path=..., markets_path=...,
  window_mode="contiguous", cohort_names=("active_10k", "adaptive_member"))`;
- the two gap months only: `window_mode="next_trading"` with
  `outcome_months={"2025-05": ["2025-08", "2025-09"],
  "2026-05": ["2026-08", "2026-09"]}`, same other arguments;
- result = contiguous rows minus the gap months' `month_index`, concatenated
  vertically with the next-trading rows for those months.

Reuse may be either the importlib load of the runner (as the runner's tests do,
`tests/data/test_rolling_cohort_adaptive.py:44-58`) or a literal copy of the
40-line helper; the semantics above are the contract. `FORWARD_COLUMNS`
(`backend/data/factors/walkforward.py:145-163`) and `forward_roi` = pnl /
notional when notional > 0 (`:1957-1962`) are unchanged. A
`(wallet, month_index, cohort)` duplicate is a hard failure. `forward_roi`
null means *not measured*; it is skipped, never zeroed, and the measured count
is reported next to every statistic.

## 5. Evaluation months

The 18 `q_path` months (`2025-05` … `2026-10`) are the analysis frame. The
**primary paired set** is the months whose `mean_diff_vs_baseline_pp` is
non-null (expected 12); nulls are gaps, never zeros. `2026-08` is a partial
window and **stays** in the primary set. `2026-09` and `2026-10` are
unrealised and stay null. The four zero-pool months (`2025-06`, `2025-07`,
`2026-06`, `2026-07`) contribute no paired value but **stay visible** in the
size distribution of §6.

## 6. Cohort-size distribution

Over all 18 months report: `count` (18), `min`, `median`, `max`,
`n_below_10` (`cohort_size < 10`), `n_below_20` (`< 20`) and `n_above_0`
(`> 0`). Zero-size months are included in these counts and in min/median. A
median over an even count is the mean of the two middle values (documented
convention); no other percentile definition is used anywhere in this spec.

## 7. Size cuts

Recompute the primary summary of §5 within the primary paired set restricted
to months with `cohort_size >= 10` and with `cohort_size >= 20` (two cuts, from
the same frozen membership). For each cut report `n`, `mean_diff_pp`,
`sd_diff_pp`, Newey–West lag-1 `t_stat` and `power` at `alpha = 0.05`, plus
`mde_pp` because the existing helper returns it. Compute them through
`summarise_adaptive` (`backend/data/factors/adaptive.py:244-309`), passing
differences in ROI fraction units, so the shared helpers
(`newey_west_paired_t`, `paired_power`, `paired_mde_pp`) are the only
statistics used. Every undefined value is JSON `null`, never 0; `n < 2`
yields null mean/sd/t/power/MDE.

## 8. Winsorization

Compute **one** lower and one upper bound per cohort (`adaptive_member`,
`active_10k`) as the pooled 1st and 99th percentile of `forward_roi` over all
non-null forward rows in the 18 `q_path` months for that cohort (nearest-rank
on the sorted pooled vector; ties do not change the bound). Clip every
wallet-month ROI to its cohort's bounds, then take the monthly mean and the
paired difference in percentage points. The **same four bounds** are used in
the primary summary and in both size cuts; bounds are never recomputed per cut.
All four bounds are reported in the output.

## 9. Drop-largest month

Identify at runtime the month in the primary paired set with the largest
absolute `mean_diff_vs_baseline_pp` (do **not** hardcode `2026-01`), record it
(with its signed diff), drop that single month and recompute the primary
summary of §5. Winsorization plays no part in this step: it uses the
unwinsorized primary series.

## 10. Output artifact

Write `var/factors/adaptive_q_fragility_135.json` (gitignored) with
`schema = adaptive_q_fragility_v1` and exactly these top-level keys:

| key | content |
|---|---|
| `data_version` | the artifact's data version (unchanged) |
| `settings` | the frozen settings of §2 plus the analysis conventions |
| `cohort_size_distribution` | §6 object |
| `bounds` | four winsorization bounds, per cohort, with percentile rule |
| `months` | per-month rows: label, `q`, `cohort_size`, `n_measured` per cohort, raw means, paired diff, winsorized means, winsorized paired diff |
| `cuts` | the `>=10` and `>=20` summaries |
| `dropped_month` | month label, its diff, and the recomputed summary |
| `summary` | the primary summary of §5 |
| `provenance` | input paths, panel cache, code version, helper names |

No key anywhere in the document (at any depth) may be named `verdict`,
`p_value`, `reject`, `significant`, `profitable` or `works`. There is no
`n_months` label change: `summarise_adaptive`'s own keys are kept as returned.

## 11. Determinism

Fixed sorts before every aggregation (months by index, wallets by ascending
`wallet`), no randomness, no wall-clock or time-of-day input, no environment
dependence. Determinism holds **only up to floating-point reduction order**:
monthly means come from a parallel aggregation, so the last bits of a float may
differ between runs and the artifact is not claimed to be bit-identical.

## 12. Acceptance

- This spec document: `scripts/test_domains.sh --domain tooling` exits 0.
- The future analysis atom must, in order: reproduce all 18 `cohort_size`
  values (§3) or abort; emit an 18-row `months` list; emit no forbidden key;
  leave `var/factors/rolling_cohort_adaptive_q_135.json`,
  `var/factors/rolling_cohort_panel.parquet` and both registrations unmodified.
- A change to any choice in §2–§10 after output exists is a **new spec with a
  new hash**, never an edit to this file.
