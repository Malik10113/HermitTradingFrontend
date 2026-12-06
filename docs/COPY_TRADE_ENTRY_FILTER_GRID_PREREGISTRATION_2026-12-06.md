# Copy-trade entry-filter grid-wide multiplicity and holdout replication

> Status: **frozen before the grid-wide run**. This document and its JSON
> sibling fix every choice below in writing. It is a diagnostic study: no
> profitability, significance, effectiveness or tradeability claim is made, and
> no order is placed.

## Question

Stage 3 tested entry filters one band at a time and Holm-adjusted only within
each `family × cohort × delay × mode` cell. Two cells survived the primary
(expanding) within-cell correction at 10 s: the lowest and highest price bands.
They do not repeat at a neighbouring delay. Two questions follow:

1. **Grid-wide multiplicity.** Do either of the two survivors remain
   significant when the correction family is the whole 42-cell grid rather
   than one cell?
2. **Held-out markets.** Do the same two bands show the same signed
   band-minus-baseline difference on markets that did not enter the
   replication estimate?

These are the two answers the Stage 3 results note named as missing. The study
does not re-select bands, does not add a delay to the Stage 3 grid, and does not
edit the Stage 3 registration or artifact.

## Inputs (pinned)

| Input | Pin |
| --- | --- |
| Stage 3 registration | `sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3` |
| Stage 3 artifact | `var/factors/copy_trade_entry_filters.json`, SHA-256 `6080bf48ed194489dd7a04c3fdac8425f2b4142b159eb2be1768333ecc006a1c` |
| Stage 1 trade rows | `var/factors/copy_trade_entry_attribution_trades.parquet`, SHA-256 `d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1`, 85,057 rows |
| Factor data version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` |

Any pin mismatch is a hard failure. Nothing falls back to another artifact,
another row file or a rebuilt grid.

## Grid-wide correction

**Primary family — `grid_all_spec_tests`.** Every spec-level paired-month
p-value in the Stage 3 artifact: 42 cells, 231 listed tests (84 cohort-A
`price_band`, 70 cohort-A `wallet_roi`, 42 cohort-B `price_band`, 35 cohort-B
`wallet_roi`). Method: Holm, `alpha = 0.05`, step-down over the non-null
values. This is the exact test family that produced the two survivors;
correcting across it answers "does either survive the whole grid?".

*Implementation note (recorded while wiring the runner, before the artifact
was accepted):* of the 231 listed tests, the 77 cohort-B tests carry no stored
p-value (no evaluable paired months in that cohort) and are excluded by the
step procedure, so the effective family size is 154. The artifact records both
`family_size` and `n_missing`; no null is counted as a test and no p-value is
imputed.

**Secondary family — `grid_cell_minima`.** One value per cell: the smallest
`p_raw` among that cell's bands, 42 values (28 non-null; the 14 cohort-B cell
minima are null). Method: Holm, `alpha = 0.05`. This is a sensitivity for the
coarser reading "one test per cell" and cannot rescue a band that fails the
primary family; it is reported, not substituted.

**Descriptive FDR.** Benjamini–Hochberg at `q = 0.05` over the same 231 tests.
It is reported as a second lens, never as the primary verdict.

All three use the p-values already stored in the Stage 3 artifact; nothing is
recomputed from the rows for the correction. The two survivors are read from
the artifact's own `p_adj` under the primary mode (`expanding`, `p_adj < 0.05`)
and must be exactly `p000_010` and `p090_100` in cohort A, `price_band`, 10 s.
A different survivor set means the artifact is not the frozen one: hard fail.

## Holdout replication

**Unit and split.** Markets (`condition_id`) are the natural dependence unit.
A condition belongs to `selection` when the first byte of
`sha256(condition_id.encode("utf-8"))` is less than 128, else to `holdout`.
The rule is deterministic, uses no outcome, and is fixed now. Half sizes are
reported; both halves are computed so the reader can see the half-to-half
spread, but only `holdout` is the replication.

**Replicated cells.** The two primary survivors, unchanged:
cohort A, delay 10 s, `price_band`, `expanding`, labels `p000_010` and
`p090_100`. The cell is recomputed on each half with the frozen library
(`run_matrix`: baseline = every row of the same cohort and delay in that half;
band and baseline monthly nets paired by month; Newey–West lag 0; expanding
selection with `min_selection_trades = 10`; bootstrap 1,000 draws, seed 0).
No band is added, dropped or re-edged.

**Outcome rule (fixed before the run).**

| Condition | Label |
| --- | --- |
| fewer than 2 paired months | `not_evaluable` |
| holdout paired mean has the same sign as the full-sample paired mean **and** holdout within-cell Holm `p_adj < 0.05` | `replicated` |
| same sign, but `p_adj >= 0.05` | `sign_only` |
| opposite sign | `not_replicated` |

Effect sizes (mean paired difference, standard error, t, n months, n trades,
clustered interval) are reported for both halves. The full-sample value is
quoted from the Stage 3 artifact; it is not recomputed.

## Interpretation and limits

- The bands were chosen after seeing the full matrix, so the holdout split is a
  post-selection check, not a clean prospective holdout. It estimates whether
  the signed difference transfers to other markets; it cannot undo the original
  selection.
- Cohort A membership is itself a point-in-time wallet selection over the same
  tape. The holdout removes condition-level reuse from the band estimate, not
  wallet-level reuse from the cohort definition.
- Paired tests compare each band's monthly net with the same cohort and delay's
  unfiltered monthly net. A significant paired difference is relative to that
  baseline, not evidence of a positive absolute return; the Stage 3 absolute
  means can be negative while the paired difference is positive.
- Fees are unavailable on the tape. Every figure is before fees; no fee is
  assumed zero.
- A `replicated` label is a stability statement about a historical simulation
  under this split. It is not a profitability claim, a live signal or a
  recommendation.
- No bootstrap or p-value is invented: corrections use stored p-values and the
  replication uses the frozen library's own test.

## Reproduction

```bash
uv run python scripts/copy_trade_entry_filter_grid.py
uv run python scripts/copy_trade_entry_filter_grid.py --note-only
uv run pytest tests/data/test_copy_trade_entry_filter_grid.py -q
```

Artifacts: `var/factors/copy_trade_entry_filter_grid.json` and a note rendered
from that artifact only. Both are deterministic for the same inputs and commit.
