# Copy-trade entry-filter grid-wide multiplicity and holdout results (2026-12-06)

> **Re-measured 2026-12-12 under the amended v2 registration:** see [Re-measured 2026-12-12 (v2 registration)](#re-measured-2026-12-12-v2-registration) at the end of this document. The body below is the 2026-12-06 record and is kept unchanged. The 16-cell survivor set in that section is post-selection, and its holdout half is not independent of it; the reveal count and caveats are at the start of the section.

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

> Superseded for the v2 registration by [the 2026-12-12 section](#re-measured-2026-12-12-v2-registration); the figures here are the 2026-12-06 record.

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

> Superseded for the v2 registration by [the 2026-12-12 section](#re-measured-2026-12-12-v2-registration); this is the 2026-12-06 reveal, the first of two recorded reveals of this holdout half.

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

> Superseded for the v2 registration by [the 2026-12-12 section](#re-measured-2026-12-12-v2-registration); the statements below describe the 2026-12-06 record.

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

## Re-measured 2026-12-12 (v2 registration)

> Historical simulation output only. This section records what the amended
> registered correction and replication measured on the post-fix inputs. It
> makes no claim of gain and is not a recommendation. No order was placed, no
> venue credential was used and no fund moved.

### Caveats (read first)

- **Post-selection survivor set.** The expected Stage 3 survivor set was changed from 2 cells (2026-12-06 text) to 16 on 2026-12-12, after the rebuilt Stage 3 artifact existed. The 16 cells are the output of the unchanged survivor rule (expanding, `p_adj` < 0.05) on that artifact (`survivor_rule.expected`; `amendment_note.date` 2026-12-12, `amendment_note.expected_count` 16). The survivor check therefore confirms the rule's output on this data; it is not an independent prediction. The holdout half below was part of the data that produced those 16 cells, so the replication is not independent of that selection. The Holm and BH counts are computed on this data-derived family.
- **Holdout reveal count: 2 recorded; the 2026-12-12 reveal is a repeat.** Holdout figures for the condition-hash split were reported in two results sections: 2026-12-06 (`Holdout replication`) and this section. The 2026-12-11 run was stopped by the frozen-input guard and wrote no results section, so it is not counted. The second reveal for the same universe, strategy and split warns (AGENTS.md §8).
- **No ledger entry.** No copy-trade holdout ledger exists. The reveal ledger (`record_reveal`, table `holdout_ledger`, `backend/jobs/state.py:376`) covers backtest runs only. Neither `scripts/copy_trade_entry_filter_grid.py` nor `backend/data/copy_trade/entry_filter_grid.py` writes a reveal record. These reveals are therefore recorded only here. The 2026-12-13 rerun recomputed the same holdout figures; it is not counted above, and the count would be 3 if it were.

### Why and what changed

The 2026-12-11 re-run stopped at the frozen-input guard because the Stage 3
artifact had changed after the audit fixes. The amended registration
`docs/copy_trade_entry_filter_grid_preregistration_v2_2026-12-11.json` re-pins
the inputs and supersedes the 2026-12-06 registration. Hypotheses, correction
method and survivor rule are unchanged. On 2026-12-12 the owner fixed the
expected Stage 3 survivor set to the output of the unchanged rule (expanding,
`p_adj` < 0.05) on the rebuilt artifact: 16 cells, where the 2026-12-06 text
named 2 (`survivor_rule.expected`, `amendment_note.expected_count`).

### Inputs (checked before any number)

| Input | Value | Key |
| --- | --- | --- |
| Registration (v2), file | SHA-256 `24be1370d13a4557c27ff1333b6714ae16951fe5d63971f3555ce302685a21d0` | file `sha256sum` |
| Registration, canonical identity | `sha256:a85a754007a56726b8181182387d28eccc211a2b42e4e1369945c022688ed52a` | `registration_sha256` |
| Stage 3 artifact | `sha256:880399a63c73790eb5ca2ca2ce1a040b6b3fb71c0509a159323fd110871498f0` | `inputs.stage3_artifact_sha256` |
| Stage 1 trade rows | `sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19`, 87,404 rows | `inputs.trades_sha256`, `inputs.trades_rows` |
| Factor data version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` | `inputs.factor_data_version` |
| Code version | `b0708df2069296ac90ed4f50f0986ced5046a77e` | `generated_from.code_version` |
| Grid artifact | `var/rerun_1211b/entry_filter_grid/copy_trade_entry_filter_grid.json`, SHA-256 `1328386278c1976a514fa2cf5698fcfc7eaf52cbaf8812d50588ec80f738daed` | file `sha256sum` |
| Grid note | `var/rerun_1211b/entry_filter_grid/copy_trade_entry_filter_grid_note.md`, SHA-256 `459b8ed593fc08575737ab936b0920fb0b73abc109580185591a78d7a6b6646b` | file `sha256sum` |

The artifact's `inputs.stage3_artifact` and `inputs.trades` record the strings
`var/factors/copy_trade_entry_filters.json` and
`var/factors/copy_trade_entry_attribution_trades.parquet`. These are the
runner's default path constants, not the files read. The files read were
`var/rerun_1211b/entry_filters/copy_trade_entry_filters.json` and
`var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet`.
Their SHA-256 values equal the recorded `inputs.*_sha256` values above, so the
pins match the bytes read.

### Grid-wide correction

| Family | Method | Listed | Evaluable (null) | Rejections | Key |
| --- | --- | --- | --- | --- | --- |
| All spec tests (primary) | Holm, alpha 0.05 | 231 | 147 (84) | 3 | `grid.primary.n_reject`, `grid.primary.family_size` |
| Cell minima (secondary) | Holm, alpha 0.05 | 42 | 28 (14) | 12 | `grid.secondary_cell_minima.n_reject`, `.family_size` |
| All spec tests (descriptive) | Benjamini–Hochberg, q 0.05 | 231 | 147 (84) | 15 | `grid.descriptive_fdr.n_reject`, `.family_size` |

The 231 listed tests cover 42 cells. Of the 84 tests with no p-value, 7 are
cohort A and 77 are cohort B (`grid.primary.tests[*].p_raw` null). Nulls are
excluded from every family, never counted as non-rejections or as zero
p-values.

Against the 2026-12-06 record (body above, line 42 and line 44):

| Figure | 2026-12-06 | Re-measured 2026-12-12 | Key |
| --- | --- | --- | --- |
| Holm primary rejections | 0 of 154 | 3 of 147 | `grid.primary.n_reject` |
| Holm cell-minima rejections | 0 of 28 | 12 of 28 | `grid.secondary_cell_minima.n_reject` |
| BH rejections | 0 of 154 | 15 of 147 | `grid.descriptive_fdr.n_reject` |
| Stage 3 survivor cells | 2 | 16 | `grid.stage3_survivors` (length) |

Survivors remaining after each correction: primary Holm 3
(`grid.survivors_after_primary`), BH 13 (`grid.survivors_after_fdr`), cell
minima 10 (`grid.survivors_after_secondary`).

The three Holm rejections are all cohort A, 10 s, `price_band`, expanding:

| Band | Raw p | Within-cell p (`p_adj`) | Grid Holm p | Grid BH q | Key |
| --- | --- | --- | --- | --- | --- |
| `p000_010` | 0.0001996595 | 0.0011979569 | 0.0293499465 | 0.0123512445 | `grid.survivors_after_primary[0]` |
| `p075_090` | 0.0003012269 | 0.0012049078 | 0.0436779005 | 0.0123512445 | `grid.survivors_after_primary[1]` |
| `p090_100` | 0.0002214865 | 0.0011979569 | 0.0323370290 | 0.0123512445 | `grid.survivors_after_primary[2]` |

### Stage 3 survivor set (16 cells, `grid.stage3_survivors`)

All use the expanding mode. Holm and BH columns are the grid-wide flags.

| Cohort | Delay (s) | Family | Band | Raw p | Within-cell p | Grid Holm p | Holm reject | BH reject |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 0 | price_band | `p010_025` | 0.0005881545 | 0.0035289269 | 0.083517939 | no | yes |
| A | 0 | wallet_roi | `roi_gt_050` | 0.0023380307 | 0.0093521228 | 0.3132961138 | no | yes |
| A | 1 | price_band | `p010_025` | 0.0005881545 | 0.0035289269 | 0.083517939 | no | yes |
| A | 1 | wallet_roi | `roi_gt_050` | 0.0023380307 | 0.0093521228 | 0.3132961138 | no | yes |
| A | 5 | price_band | `p000_010` | 0.0012077245 | 0.0065899714 | 0.1654582565 | no | yes |
| A | 5 | price_band | `p090_100` | 0.0010983286 | 0.0065899714 | 0.1515693468 | no | yes |
| A | 5 | wallet_roi | `roi_020_050` | 0.0129327085 | 0.0387981255 | 1.0 | no | no |
| A | 5 | wallet_roi | `roi_gt_050` | 0.0066800776 | 0.0267203104 | 0.8750901656 | no | no |
| A | 10 | price_band | `p000_010` | 0.0001996595 | 0.0011979569 | 0.0293499465 | yes | yes |
| A | 10 | price_band | `p075_090` | 0.0003012269 | 0.0012049078 | 0.0436779005 | yes | yes |
| A | 10 | price_band | `p090_100` | 0.0002214865 | 0.0011979569 | 0.032337029 | yes | yes |
| A | 10 | wallet_roi | `roi_020_050` | 0.0069717677 | 0.020915303 | 0.906329801 | no | no |
| A | 10 | wallet_roi | `roi_gt_050` | 0.0003558974 | 0.0014235894 | 0.0512492256 | no | yes |
| A | 15 | price_band | `p010_025` | 0.0004321166 | 0.0025926998 | 0.0617926738 | no | yes |
| A | 20 | price_band | `p010_025` | 0.0006791768 | 0.0040750605 | 0.095084752 | no | yes |
| A | 30 | price_band | `p010_025` | 0.0016782267 | 0.0100693600 | 0.2265606045 | no | yes |

The 16 cells match the `survivor_rule.expected` list in the v2 registration
one for one. Delays 0 s and 1 s carry identical p-values for the same band;
this is recorded as observed and was not investigated.

### Holdout replication (cohort A, 10 s, `price_band`, expanding)

The split is by `condition_id` (`sha256(condition_id)[0:2]`; first byte below
128 is selection). Selection: 45,026 trade rows, 2,009 conditions. Holdout:
42,378 trade rows, 2,003 conditions (`replication.split`). Only the two bands
named in `replication.cells[0].labels` were replicated.

| Band | Full-sample paired mean, USD/month (months) | Full-sample raw p | Selection mean (months) | Holdout mean (months) | Holdout raw p | Holdout within-cell p | Outcome |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `p000_010` | 1,299.35 (5) | 0.0001996595 | 1,456.74 (3) | 208.31 (6) | 0.6907118799 | 1.0 | `sign_only` |
| `p090_100` | 1,152.91 (11) | 0.0002214865 | 818.76 (7) | 207.98 (11) | 0.4795487968 | 1.0 | `sign_only` |

Keys: `replication.cells[0].outcomes[i].full_sample.paired.mean` (`.n`); the
full-sample raw p-value is `replication.cells[0].outcomes[i].full_sample.p_raw`
(not under `.paired`; 0.0001996595 for `p000_010`); selection `replication.cells[0].halves.selection.specs[i].paired.mean`
(`.n`); holdout `replication.cells[0].outcomes[i].holdout.paired.mean` (`.n`,
`.p_raw`, `.p_adj`); outcome `replication.cells[0].outcomes[i].outcome`.

Absolute evaluated means, USD per trade, are small and mixed in sign. Full
sample: −0.448188 (`p000_010`) and +0.099933 (`p090_100`), at
`outcomes[i].full_sample.evaluated.mean_pnl_usd`. Holdout: −0.625967 and
+0.33655, at `outcomes[i].holdout.evaluated.mean_pnl_usd`. A paired difference
is not an absolute return.

Both bands keep a positive paired mean in the holdout half, but neither reaches
significance there, and the registered rule classes both as `sign_only`, not
`replicated`.

### Multiple-testing caveat

147 tests are evaluable out of 231 listed, across 42 cells. Holm is the
registered primary correction and rejects 3 of them, all at 10 s. BH rejects
15 but is descriptive only. The 16-cell survivor set was enlarged on
2026-12-12 from data, under an unchanged rule; it is a post-selection set, not
a new prospective test. Only 2 of the 16 cells have any holdout check
(`p000_010` and `p090_100`, both `sign_only`); 14 have none. The earlier
limitations still apply: post-selection holdout, cohort membership leakage,
relative (paired) test, and no fee data (`fees` = `null_not_available`).

These are statements about this historical matrix. They do not say any band
works, is profitable or should be traded.

### Reproduce

```bash
uv run python scripts/copy_trade_entry_filter_grid.py --registration docs/copy_trade_entry_filter_grid_preregistration_v2_2026-12-11.json --stage3-artifact var/rerun_1211b/entry_filters/copy_trade_entry_filters.json --trades var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet --output var/rerun_1211b/entry_filter_grid/copy_trade_entry_filter_grid.json --note var/rerun_1211b/entry_filter_grid/copy_trade_entry_filter_grid_note.md
```

### Reproduction check (2026-12-13)

The rerun at code `aaa8205279d795c120af9dd7bf3e0b27df773656` (`var/rerun_1213/entry_filter_grid/copy_trade_entry_filter_grid.json`, SHA-256 `96df4b735d70aa1d95c07e040d5a737c35c87e1d373589ba6e9f514206060a45`) reproduced every headline figure in this section; of 19,066 leaves, only `generated_from.code_version` and the two input-path strings (`inputs.stage3_artifact`, `inputs.trades`) differ.
