# Entry-filter grid — amended registration v2 (2026-12-11)

> Status: **frozen before the amended run.** Amends
> `docs/COPY_TRADE_ENTRY_FILTER_GRID_PREREGISTRATION_2026-12-06.md` (v1).
> Machine-readable form: `docs/copy_trade_entry_filter_grid_preregistration_v2_2026-12-11.json`.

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

## Unchanged from v1

Every hypothesis, the 231-test primary family and the 42-cell minima family,
Holm and BH corrections (alpha 0.05, BH q 0.05 descriptive only), the expanding
survivor rule on `p_adj < 0.05`, the expected survivors
(`A`, 10 s, `price_band`, `p000_010` and `p090_100`), the condition-level
holdout split (`sha256(condition_id)[0]` < 128 selection, otherwise holdout),
the replication test and outcome rules, forbidden claims and `fees:
null_not_available`. No value in this study is interpolated, estimated or
hard-coded as a plausible number; a missing value is reported as not available.

## Scope

Diagnostic only. This is historical simulation output. It makes no
profitability, significance, effectiveness, tradeability or "should be traded"
claim.
