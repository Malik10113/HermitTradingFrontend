# Copy-trade entry-filter grid-wide multiplicity and holdout results (2026-12-06)

> **Not re-measured (2026-12-11).** The re-run on code 0cbd4c6 stopped at the runner's frozen-input guard: the upstream entry-filter output changed after the audit fixes (Stage 3 artifact SHA-256 `62cd2159…` vs pinned `6080bf48…`; F3-compare §11). The figures below predate the audit fixes and may move. Re-measuring needs an amended registration with the new input hash (owner decision).

Follow-up to the Stage 3 entry-filter study. Historical simulation output only:
this document reports what the registered correction and replication measured,
makes no claim of gain and is not a recommendation. No order was placed, no
venue credential was used and no fund moved.

Registration: `docs/copy_trade_entry_filter_grid_preregistration_2026-12-06.json`,
canonical SHA-256
`sha256:0256dce270030db9512864cd5a2cd9823305c8a9dce1d42be5ab9f307fc18768`.
Written before the corrected run. Artifact:
`var/factors/copy_trade_entry_filter_grid.json` (SHA-256
`d4c229b61c0c8cd08db90bf44bdbe446572b393f01aec882423094f362b0cdd7`);
note: `var/factors/copy_trade_entry_filter_grid_note.md` (SHA-256
`4aba63c3acbdcce31d02fa4596e77d1076b023aec81630589f52a9847d743a64`).
Code version of the observed run: `96ca14c42740f1317de4c267f0f7950e05be769f`.
Both files are generated and untracked; a rerun from the same commit
reproduced them byte-for-byte.

## Inputs (checked before any number)

| Input | Value |
| --- | --- |
| Stage 3 artifact | `var/factors/copy_trade_entry_filters.json`, SHA-256 `6080bf48ed194489dd7a04c3fdac8425f2b4142b159eb2be1768333ecc006a1c` |
| Stage 1 trade rows | `var/factors/copy_trade_entry_attribution_trades.parquet`, SHA-256 `d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1`, 85,057 rows |
| Factor data version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` |
| Stage 3 registration | `sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3` |

Any mismatch fails closed. The correction reads the p-values already stored in
the Stage 3 artifact; no test is recomputed for it.

## Grid-wide correction

The 42 cells list 231 spec tests. Of those, the 77 cohort-B tests carry no
stored p-value (no evaluable paired months), so the step procedure sees **154**
values. The 42 cell minima include 28 non-null values.

| Family | Method | Listed | Evaluable | Rejections |
| --- | --- | --- | --- | --- |
| All spec tests (primary) | Holm, alpha 0.05 | 231 | 154 | 0 |
| Cell minima (sensitivity) | Holm, alpha 0.05 | 42 | 28 | 0 |
| All spec tests (descriptive) | Benjamini–Hochberg, q 0.05 | 231 | 154 | 0 |

The two Stage 3 primary-mode survivors:

| Cell | Band | Raw p | Within-cell p | Grid Holm p | Holm reject | BH q-value |
| --- | --- | --- | --- | --- | --- | --- |
| A / 10 s / `price_band` / expanding | `p000_010` | 0.002862 | 0.017171 | 0.440716 | no | 0.194498 |
| A / 10 s / `price_band` / expanding | `p090_100` | 0.003789 | 0.018945 | 0.575916 | no | 0.194498 |

**No spec survives the grid-wide correction under either procedure.** The
smallest raw p in the family (`p000_010`, 0.002862) becomes 0.4407 under Holm
across 154 evaluable tests; the Benjamini–Hochberg q-value is 0.1945. The
cell-minima sensitivity also rejects nothing.

## Holdout replication

Markets were split by `sha256(condition_id)[0:2]`: first byte below 128 is the
selection half, the rest the holdout half. The split uses no outcome.

| Half | Trade rows | Conditions |
| --- | --- | --- |
| Selection | 43,750 | 2,001 |
| Holdout | 41,307 | 1,993 |

Each frozen cell was recomputed inside each half with the Stage 3 library:
baseline = every cohort-A row at 10 s in that half; band and baseline monthly
nets paired by month (Newey–West lag 0); expanding selection with the frozen
10-trade floor; 1,000 bootstrap draws, seed 0. No band was added, dropped or
re-edged.

| Band | Full-sample paired mean (USD/month) | Selection-half mean | Holdout mean | Holdout months | Holdout raw p | Holdout within-cell Holm p | Outcome |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `p000_010` | 905.32 | 751.34 | 73.34 | 7 | 0.777587 | 1.000000 | `sign_only` |
| `p090_100` | 1,028.06 | 811.13 | 260.85 | 12 | 0.293055 | 1.000000 | `sign_only` |

The selection half keeps most of the full-sample difference (raw p 0.0174 and
0.0126; within-cell Holm 0.0753 for both). The holdout half keeps the sign but
loses most of the size and is not distinguishable from the baseline at the
registered threshold. Per the pre-registered rule both outcomes are
`sign_only`, not `replicated`.

Absolute evaluated means remain small and mixed (full sample −0.44 and +0.10
USD per trade; holdout −0.61 and +0.33), so even a replicated paired
difference would not have implied a positive absolute return.

## What this answers

1. **Grid-wide multiplicity.** The two 10 s `price_band` values that survived
   the within-cell correction do not survive the 42-cell family. The earlier
   Stage 3 statement "nothing is Holm-significant" holds at the grid level as
   well: zero of 154 evaluable tests are rejected by Holm or by BH.
2. **Held-out markets.** Both candidates keep the positive sign on held-out
   markets but fall well short of the registered threshold; the effect is
   concentrated in the selection half. There is no evidence of a stable
   across-market difference at this delay.
3. **Standing caveat removed.** Stage 3 could only say the two values were
   uncorrected across the grid and unreplicated at a neighbouring delay. Both
   gaps are now tested: neither candidate is supported.

These are statements about this historical matrix. They do not say the bands
are impossible signals, only that this data does not support them once the
search is accounted for and a held-out market half is required.

## Limitations

- **Post-selection holdout.** The bands were chosen from the full matrix, so
  the split is a stability check, not a clean prospective holdout. It can
  weaken a selection-based claim; it cannot restore a prospective one.
- **Cohort leakage.** Cohort A membership is a point-in-time wallet selection
  over the same tape, so the condition split removes market-level reuse from
  the band estimate, not wallet-level reuse from the cohort definition.
- **Relative test.** The paired test compares each band with the same cohort
  and delay's unfiltered months. A paired difference is not an absolute return;
  the absolute means above can be negative.
- **Fees.** The tape has no fee column. Every figure is before fees and no fee
  is assumed zero.
- **Nulls are not zeros.** The 77 cohort-B tests and 14 cohort-B cell minima
  are excluded from the families, never counted as non-rejections or as zero
  p-values.

## Reproduce

```bash
uv run python scripts/copy_trade_entry_filter_grid.py
uv run python scripts/copy_trade_entry_filter_grid.py --note-only
uv run pytest tests/data/test_copy_trade_entry_filter_grid.py -q
scripts/test_domains.sh --group entry-filter-grid
```

The runner pins the registration, the Stage 3 artifact bytes, the trade-row
file and the factor data version; it fails closed on any mismatch. The note is
rendered from the artifact only; `--note-only` rejects a foreign registration
digest or an incomplete artifact.
