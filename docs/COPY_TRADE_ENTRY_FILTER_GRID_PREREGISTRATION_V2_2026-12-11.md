# Entry-filter grid — amended registration v2 (2026-12-11)

> Status: **frozen before the amended run.** Amends
> `docs/COPY_TRADE_ENTRY_FILTER_GRID_PREREGISTRATION_2026-12-06.md` (v1).
> Machine-readable form: `docs/copy_trade_entry_filter_grid_preregistration_v2_2026-12-11.json`.
> Survivor set amended on 2026-12-12 (owner decision), before any v2 grid run;
> v2 preregistration hash `sha256:a85a754007a56726b8181182387d28eccc211a2b42e4e1369945c022688ed52a`.

## Supersedes

- **Supersedes:** `copy-trade-entry-filter-grid-2026-12-06`
- **v1 preregistration hash:** `sha256:0256dce270030db9512864cd5a2cd9823305c8a9dce1d42be5ab9f307fc18768`
- **Reason:** audit batch-3 fixes changed the stage-1 trades (85,057 → 87,404
  rows). The Stage 3 entry-filter matrix is re-derived from them, so the
  stage-3 artifact hash and the stage-1 trades hash and row count are re-pinned
  to the `var/rerun_1211b/` outputs. The stage-3 registration hash and the
  factor data version are unchanged.

## Pinned inputs (v2)

| input | v2 value |
|---|---|
| stage-3 artifact | `var/rerun_1211b/entry_filters/copy_trade_entry_filters.json`, `sha256:880399a63c73790eb5ca2ca2ce1a040b6b3fb71c0509a159323fd110871498f0` |
| stage-1 trades | `var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet`, `sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19`, 87,404 rows |
| stage-3 registration | `sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3` (unchanged) |
| factor data version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` (unchanged) |

## Changed from v1: the expected Stage 3 survivor set (data-driven)

The expected survivors are the **output of the unchanged Stage 3 survivor
rule** (expanding mode, `p_adj < 0.05`, over all 231 specs) on the rebuilt
Stage 3 artifact above. This is a data-driven change to the pinned set, not a
new hypothesis. It was fixed before any v2 grid run.

- **`p075_090` newly survives.** Cohort A, 10 s, `price_band`, `expanding`:
  `p_adj` = `0.0012049078` at artifact key path `cells[6].specs[4].p_adj`
  (`p_raw` = `0.0003012269` at `cells[6].specs[4].p_raw`).
- `p000_010` and `p090_100` at A/10 s still survive (`p_adj` = `0.0011979569`
  each, at `cells[6].specs[0]` and `cells[6].specs[5]`).
- **Thirteen further survivors** appear in the same rule output on the rebuilt
  artifact. They lie in cells the v1 expected list did not name: A/0 s and A/1 s
  (`price_band p010_025`, `wallet_roi roi_gt_050`), A/5 s (`price_band
  p000_010`, `p090_100`; `wallet_roi roi_020_050`, `roi_gt_050`), A/10 s
  (`wallet_roi roi_020_050`, `roi_gt_050`), and A/15 s, A/20 s, A/30 s
  (`price_band p010_025`). They are pinned so the guard matches the rule's
  actual output. **They are not replicated.** The replication cells below are
  unchanged.

The full pinned list is `survivor_rule.expected` in the JSON. The
`amendment_note` object there records the same facts.

## Replication cells (unchanged)

Replication still covers only cohort A, 10 s, `price_band`, `expanding`, labels
`p000_010` and `p090_100`. `p075_090` and the thirteen further survivors are not
added to the holdout replication. Adding them would be a new hypothesis, which
this amendment does not make.

## Unchanged from v1

Every hypothesis, the 231-test primary family and the 42-cell minima family,
Holm and BH corrections (alpha 0.05, BH q 0.05 descriptive only), the expanding
survivor rule on `p_adj < 0.05`, the condition-level holdout split
(`sha256(condition_id)[0]` < 128 selection, otherwise holdout), the replication
cells, the replication test and outcome rules, forbidden claims and `fees:
null_not_available`. No value in this study is interpolated, estimated or
hard-coded as a plausible number; a missing value is reported as not available.

## Scope

Diagnostic only. This is historical simulation output. It makes no
profitability, significance, effectiveness, tradeability or "should be traded"
claim.
