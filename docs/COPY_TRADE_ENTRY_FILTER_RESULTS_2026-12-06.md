# Copy-trade entry filters — Stage 3 results (2026-12-06)

> Historical simulation output. This is **not evidence of profitability** and not a trading
> recommendation. No order was placed, no venue credential was used and no fund moved. Fees are
> unavailable in the tape and stay `null`; every money figure is **excluding fees**.

Study: `docs/copy_trade_entry_filter_preregistration_2026-12-06.json`
(`sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3`).
Library: `backend/data/copy_trade/entry_filters.py`. Runner:
`scripts/copy_trade_entry_filters.py`. Artifacts (not committed):
`var/factors/copy_trade_entry_filters.json` and the generated note
`var/factors/copy_trade_entry_filters_note.md`.

Source: the Stage 1 attribution artifact `var/factors/copy_trade_entry_attribution.json`
(Stage 1 registration `sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206`)
and its trade rows `var/factors/copy_trade_entry_attribution_trades.parquet`.
Runner data version: `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`.

This is a diagnostic comparison with no profitability claim.

## 1. What was built

One filter family at a time — never a combination — is applied to the Stage 1 copy-trade
sample. Each family splits the rows into registered bands and the same rows form the
per-cohort/delay baseline. Every cell is `family × cohort × delay × mode`:

- **Bands.** `price_band` on `signal_price` (pre-decision):
  `p000_010` `[0.00, 0.10)`, `p010_025` `[0.10, 0.25)`, `p025_050` `[0.25, 0.50)`,
  `p050_075` `[0.50, 0.75)`, `p075_090` `[0.75, 0.90)`, `p090_100` `[0.90, 1.00]`.
  `wallet_roi` on the point-in-time wallet `wallet_settlement_roi`:
  `roi_le_m20` `(-inf, -0.20)`, `roi_m20_000` `[-0.20, 0.00)`, `roi_000_020` `[0.00, 0.20)`,
  `roi_020_050` `[0.20, 0.50)`, `roi_gt_050` `[0.50, inf)`.
- **Modes.** `full_sample` nets every row of the band in sample (an in-sample upper bound).
  `expanding` decides a month on months strictly before it: a month is selected when those
  prior months hold at least 10 rows and a positive cumulative net; the first month is always
  `insufficient_prior`.
- **Matching.** A row with a missing/non-finite filter value is `unknown_feature`; a row whose
  `wallet_insufficient_history` flag is set is `insufficient_history`. Both are excluded and
  counted. Unresolved outcomes are counted and excluded from net, never zeroed.
- **Test.** Each band's monthly net is paired with the baseline's monthly net over months
  present on both sides, lag 0 (Newey-West); raw p-values are Holm-adjusted **within the cell**
  (family × cohort × delay), which is the registered multiplicity family.
- **Interval.** The clustered bootstrap interval resamples whole `condition_id` markets at the
  registered 30 s delay, 1000 draws, seed 0.

Cohort B is a fixed hindsight wallet set: every row has `decision_month == "all"`, so it has
no chronological dimension. Only `full_sample` is registered for cohort B; requesting
`expanding` for it is rejected with `no_month_dimension` and no artifact is written.

## 2. Validation

- The runner recomputes the Stage 1 registration hash from the Stage 1 registration document
  and compares it with the Stage 1 artifact; a mismatch, a missing artifact or missing trade
  rows exits non-zero and names `uv run python scripts/copy_trade_entry_attribution.py`.
- 42 matrix cells written (2 families × {A: 2 modes, B: 1 mode} × 7 delays).
- Two full runs produced byte-identical artifacts:
  `copy_trade_entry_filters.json` → `6410895e2a95767b6ace85ff17ec729388fa6013d3d496c3024627f1138e4684`,
  `copy_trade_entry_filters_note.md` → `e838b12edc13409cc17bb652dab03bc349deb3565ddc04cf0de22faed16e1b3f`.
  The full run takes about 12 s.
- `--note-only` re-renders the note from the artifact alone (same bytes) and reads no tape data.
- Tests: `tests/data/test_copy_trade_entry_filters_runner.py` (offline, synthetic parquet;
  fail-closed inputs, the cohort-B guard, byte-identical reruns and the note wording).

## 3. Full-sample band nets

`$` net excluding fees; the number in brackets is the band's kept row count. The baseline is
the same cohort and delay, unfiltered. Every figure is a subset of the same baseline, so the
band nets are not additive across a row.

### price_band

Cohort A

| Delay s | Baseline net | p000_010 | p010_025 | p025_050 | p050_075 | p075_090 | p090_100 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | -5,971.65 | -324.85 (709) | -1,923.75 (1114) | 1,895.99 (2803) | -4,574.21 (3452) | -1,064.32 (1563) | 20.45 (874) |
| 1 | -5,971.65 | -324.85 (709) | -1,923.75 (1114) | 1,895.99 (2803) | -4,574.21 (3452) | -1,064.32 (1563) | 20.45 (874) |
| 5 | -11,125.91 | -314.47 (704) | -1,975.33 (1110) | -834.18 (2807) | -7,238.34 (3447) | -802.37 (1570) | 39.74 (873) |
| 10 | -12,143.69 | -313.76 (707) | -2,124.00 (1114) | -1,714.74 (2814) | -7,116.56 (3459) | -964.49 (1591) | 90.85 (872) |
| 15 | -7,940.97 | -321.79 (703) | -1,648.52 (1109) | 856.02 (2828) | -5,718.20 (3473) | -1,175.75 (1598) | 68.24 (870) |
| 20 | -7,981.19 | -332.52 (696) | -1,902.92 (1118) | 1,690.61 (2837) | -6,417.95 (3490) | -1,088.33 (1601) | 70.90 (875) |
| 30 | -7,591.25 | -304.28 (692) | -1,856.02 (1115) | 2,793.31 (2836) | -7,054.74 (3483) | -1,227.58 (1597) | 59.01 (870) |

Cohort B (hindsight, not a selector)

| Delay s | Baseline net | p000_010 | p010_025 | p025_050 | p050_075 | p075_090 | p090_100 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 1,296.25 | -38.83 (183) | 2,640.89 (177) | 4,378.78 (614) | -5,025.07 (431) | -660.26 (116) | 99.44 (39) |
| 1 | 1,296.25 | -38.83 (183) | 2,640.89 (177) | 4,378.78 (614) | -5,025.07 (431) | -660.26 (116) | 99.44 (39) |
| 5 | -583.35 | -29.35 (183) | 2,811.22 (177) | 3,048.16 (614) | -5,803.98 (429) | -609.70 (116) | 99.22 (39) |
| 10 | -5,024.81 | -30.05 (182) | -229.91 (177) | 2,238.61 (614) | -6,455.85 (428) | -619.59 (116) | 99.22 (39) |
| 15 | -1,277.29 | -60.39 (181) | -226.03 (177) | 5,196.47 (614) | -5,678.08 (428) | -582.04 (116) | 99.46 (39) |
| 20 | -1,340.01 | -73.43 (180) | -139.80 (177) | 5,213.52 (614) | -5,804.78 (428) | -578.64 (116) | 98.16 (39) |
| 30 | 618.73 | -80.75 (179) | -6.36 (176) | 5,392.82 (614) | -4,099.56 (428) | -583.08 (116) | 101.65 (39) |

### wallet_roi

Cohort A

| Delay s | Baseline net | roi_le_m20 | roi_m20_000 | roi_000_020 | roi_020_050 | roi_gt_050 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | -5,971.65 | 20.53 (22) | 425.83 (509) | -6,812.71 (8936) | 135.65 (754) | 260.02 (294) |
| 1 | -5,971.65 | 20.53 (22) | 425.83 (509) | -6,812.71 (8936) | 135.65 (754) | 260.02 (294) |
| 5 | -11,125.91 | 20.06 (22) | -106.45 (507) | -10,268.96 (8937) | -1,043.63 (751) | 274.04 (294) |
| 10 | -12,143.69 | 20.07 (22) | -144.64 (511) | -12,119.86 (8984) | -182.62 (748) | 284.32 (292) |
| 15 | -7,940.97 | 20.36 (23) | -125.12 (510) | -8,146.91 (9008) | 13.21 (749) | 298.45 (291) |
| 20 | -7,981.19 | 28.87 (24) | -85.07 (510) | -8,005.07 (9045) | -185.37 (747) | 266.45 (291) |
| 30 | -7,591.25 | 28.90 (24) | -85.12 (509) | -6,401.17 (9021) | -1,382.06 (748) | 249.14 (291) |

Cohort B (hindsight, not a selector)

| Delay s | Baseline net | roi_le_m20 | roi_m20_000 | roi_000_020 | roi_020_050 | roi_gt_050 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 1,296.25 | 343.50 (37) | -879.04 (35) | -1,204.10 (740) | 2,231.90 (474) | 902.69 (274) |
| 1 | 1,296.25 | 343.50 (37) | -879.04 (35) | -1,204.10 (740) | 2,231.90 (474) | 902.69 (274) |
| 5 | -583.35 | 342.16 (36) | -879.04 (35) | -3,580.14 (739) | 2,719.29 (474) | 913.29 (274) |
| 10 | -5,024.81 | 319.46 (36) | -881.92 (34) | -8,093.85 (739) | 2,741.42 (474) | 917.31 (273) |
| 15 | -1,277.29 | 338.32 (36) | -880.64 (34) | -4,024.41 (739) | 2,432.78 (474) | 883.33 (272) |
| 20 | -1,340.01 | 264.00 (36) | -880.64 (34) | -3,466.87 (739) | 1,941.74 (474) | 856.78 (271) |
| 30 | 618.73 | 289.37 (36) | -880.89 (34) | -3,166.25 (738) | 3,636.48 (474) | 846.01 (270) |

## 4. Expanding walk-forward selected net (cohort A)

`$` net of the rows in months the expanding rule selected, with the selected row count in
brackets. The 0 s and 1 s rows are identical because no print moves the entry inside one
second. Cohort B has no expanding mode.

### price_band

| Delay s | p000_010 | p010_025 | p025_050 | p050_075 | p075_090 | p090_100 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | -48.85 (254) | -54.49 (224) | 1,101.57 (1653) | -462.51 (2382) | -764.80 (746) | -48.30 (802) |
| 1 | -48.85 (254) | -54.49 (224) | 1,101.57 (1653) | -462.51 (2382) | -764.80 (746) | -48.30 (802) |
| 5 | -87.89 (361) | -1,167.47 (447) | -1,689.38 (1439) | -466.40 (1464) | -773.98 (745) | -31.94 (801) |
| 10 | -81.98 (363) | -51.50 (225) | -3,202.83 (1118) | -518.39 (1461) | -758.40 (747) | 71.80 (844) |
| 15 | -89.81 (362) | -52.49 (159) | 236.32 (2202) | -725.32 (1462) | -45.57 (611) | 48.41 (842) |
| 20 | -45.79 (136) | -50.24 (159) | -350.69 (1654) | -410.96 (1460) | -43.91 (612) | 51.22 (847) |
| 30 | -115.54 (269) | -60.91 (159) | 1,685.31 (1650) | -398.65 (1459) | -158.98 (610) | 39.71 (842) |

### wallet_roi

| Delay s | roi_le_m20 | roi_m20_000 | roi_000_020 | roi_020_050 | roi_gt_050 |
|---:|---:|---:|---:|---:|---:|
| 0 | 9.15 (5) | -0.37 (243) | -1,561.50 (3884) | -979.38 (376) | 244.78 (279) |
| 1 | 9.15 (5) | -0.37 (243) | -1,561.50 (3884) | -979.38 (376) | 244.78 (279) |
| 5 | 8.60 (5) | -34.37 (225) | -415.22 (2800) | -60.19 (332) | 258.40 (279) |
| 10 | 8.63 (5) | -36.18 (225) | -53.47 (2146) | -996.29 (373) | 268.18 (277) |
| 15 | 8.60 (5) | -36.13 (225) | -2,387.45 (3221) | -1,026.51 (374) | 281.60 (276) |
| 20 | 8.60 (5) | -36.12 (225) | -2,477.62 (3222) | -1,024.39 (371) | 249.59 (276) |
| 30 | 8.60 (5) | -41.34 (225) | -2,398.41 (3214) | -65.40 (330) | 230.57 (276) |

## 5. Holm-adjusted p values (cohort A)

Adjusted within each cell across that family's bands; `n/a` is never a zero. Cohort B has a
single month, so the paired month test has one observation and reports no p value; the artifact
shows it as `null`.

### price_band

| Delay s | p000_010 | p010_025 | p025_050 | p050_075 | p075_090 | p090_100 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 0.8699 | 0.8699 | 0.3351 | 0.8699 | 0.8699 | 0.8699 |
| 1 | 0.8699 | 0.8699 | 0.3351 | 0.8699 | 0.8699 | 0.8699 |
| 5 | 0.1110 | 0.1328 | 0.1110 | 0.3194 | 0.1110 | 0.1089 |
| 10 | 0.0369 | 0.0538 | 0.0538 | 0.1882 | 0.0490 | 0.0324 |
| 15 | 0.3649 | 0.4780 | 0.1066 | 0.6269 | 0.4780 | 0.3649 |
| 20 | 0.5403 | 0.5596 | 0.1683 | 0.7542 | 0.5596 | 0.5403 |
| 30 | 0.8224 | 0.8224 | 0.1119 | 0.9255 | 0.8224 | 0.8224 |

### wallet_roi

| Delay s | roi_le_m20 | roi_m20_000 | roi_000_020 | roi_020_050 | roi_gt_050 |
|---:|---:|---:|---:|---:|---:|
| 0 | 1.0000 | 1.0000 | 1.0000 | 0.6529 | 0.6529 |
| 1 | 1.0000 | 1.0000 | 1.0000 | 0.6529 | 0.6529 |
| 5 | 0.4699 | 0.4699 | 0.4827 | 0.0456 | 0.4699 |
| 10 | 0.1791 | 0.1791 | 0.9878 | 0.0160 | 0.1791 |
| 15 | 0.9654 | 0.9654 | 0.9654 | 0.2676 | 0.8315 |
| 20 | 1.0000 | 1.0000 | 1.0000 | 0.4324 | 1.0000 |
| 30 | 1.0000 | 1.0000 | 1.0000 | 0.7090 | 0.6314 |

Five adjusted p values fall below 0.05 anywhere in cohort A, all in the 5 s or 10 s rows and
none repeated at a neighbouring delay: `price_band` `p090_100` at 10 s (0.0324), `p000_010` at
10 s (0.0369) and `p075_090` at 10 s (0.0490); `wallet_roi` `roi_020_050` at 5 s (0.0456) and
10 s (0.0160). At 30 s nothing is below 0.05 in either
family (minimum 0.1119 for `price_band`, 0.6314 for `wallet_roi`). The paired month count
differs by band for `wallet_roi` because a narrow band is absent from some months: at 30 s
`roi_le_m20` has 5 shared months, `roi_m20_000` 11, `roi_gt_050` 9, and the two mid bands 13.

## 6. Clustered interval at 30 s

Full-sample cell, percentile cluster bootstrap over `condition_id` (1000 draws, seed 0), mean
net per resolved trade. The interval is `null` when fewer than two markets are usable.

| Cohort | Family | Band | n resolved | Mean net | CI low | CI high | Clusters | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|---:|
| A | `price_band` | `p000_010` | 692 | -0.44 | -1.05 | 0.07 | 612 | 0 |
| A | `price_band` | `p010_025` | 1115 | -1.66 | -4.19 | 0.73 | 922 | 0 |
| A | `price_band` | `p025_050` | 2835 | 0.99 | -2.76 | 4.48 | 1844 | 1 |
| A | `price_band` | `p050_075` | 3481 | -2.03 | -4.17 | -0.04 | 2105 | 2 |
| A | `price_band` | `p075_090` | 1597 | -0.77 | -2.83 | 1.04 | 1221 | 0 |
| A | `price_band` | `p090_100` | 870 | 0.07 | -0.23 | 0.32 | 710 | 0 |
| A | `wallet_roi` | `roi_le_m20` | 24 | 1.20 | -0.91 | 3.27 | 22 | 0 |
| A | `wallet_roi` | `roi_m20_000` | 509 | -0.17 | -3.24 | 2.44 | 453 | 0 |
| A | `wallet_roi` | `roi_000_020` | 9018 | -0.71 | -1.92 | 0.54 | 3578 | 3 |
| A | `wallet_roi` | `roi_020_050` | 748 | -1.85 | -8.63 | 4.70 | 639 | 0 |
| A | `wallet_roi` | `roi_gt_050` | 291 | 0.86 | -1.05 | 3.39 | 243 | 0 |
| B | `price_band` | `p000_010` | 179 | -0.45 | -2.40 | 0.87 | 174 | 0 |
| B | `price_band` | `p010_025` | 176 | -0.04 | -14.86 | 15.84 | 150 | 0 |
| B | `price_band` | `p025_050` | 614 | 8.78 | -9.46 | 28.63 | 450 | 0 |
| B | `price_band` | `p050_075` | 428 | -9.58 | -31.35 | 12.02 | 378 | 0 |
| B | `price_band` | `p075_090` | 116 | -5.03 | -24.97 | 9.32 | 113 | 0 |
| B | `price_band` | `p090_100` | 39 | 2.61 | 0.72 | 4.98 | 39 | 0 |
| B | `wallet_roi` | `roi_le_m20` | 36 | 8.04 | -33.42 | 57.78 | 35 | 0 |
| B | `wallet_roi` | `roi_m20_000` | 34 | -25.91 | -94.94 | 16.08 | 33 | 0 |
| B | `wallet_roi` | `roi_000_020` | 738 | -4.29 | -18.93 | 10.74 | 532 | 0 |
| B | `wallet_roi` | `roi_020_050` | 474 | 7.67 | -7.84 | 23.74 | 365 | 0 |
| B | `wallet_roi` | `roi_gt_050` | 270 | 3.13 | -6.24 | 13.57 | 222 | 0 |

At 30 s the only cohort-A interval that excludes zero is `price_band` `p050_075`, and it is
negative (`[-4.17, -0.04]` per trade). Cohort B's `p090_100` interval also excludes zero
(`[0.72, 4.98]`) but rests on 39 resolved trades in a hindsight set; it is not a finding.

## 7. Unresolved rows

| Cohort | Delay s | Baseline n | Baseline resolved | Baseline unresolved |
|---|---:|---:|---:|---:|
| A | 0 | 10519 | 10516 | 3 |
| A | 1 | 10519 | 10516 | 3 |
| A | 5 | 10515 | 10512 | 3 |
| A | 10 | 10561 | 10558 | 3 |
| A | 15 | 10585 | 10582 | 3 |
| A | 20 | 10621 | 10618 | 3 |
| A | 30 | 10597 | 10594 | 3 |
| B | 0 | 1595 | 1595 | 0 |
| B | 1 | 1595 | 1595 | 0 |
| B | 5 | 1593 | 1593 | 0 |
| B | 10 | 1591 | 1591 | 0 |
| B | 15 | 1590 | 1590 | 0 |
| B | 20 | 1589 | 1589 | 0 |
| B | 30 | 1587 | 1587 | 0 |

Cohort A carries 3 unresolved positions at every delay (the `roi_000_020` band holds them at
30 s); cohort B has none. Unresolved rows are counted in `n`, excluded from net and win rate,
and never zeroed.

## 8. What the matrix shows

- **The largest band carries the baseline.** `wallet_roi` `roi_000_020` holds about 85 % of
  cohort A's rows and its full-sample net tracks the baseline: −6,401.17 of −7,591.25 at 30 s
  and −12,119.86 of −12,143.69 at 10 s. Excluding it removes the sample, not just the loss.
- **The mid-price band is the single largest drag.** `price_band` `p050_075` is negative at
  every delay, between −4,574.21 and −7,238.34, and −7,054.74 at 30 s. `p090_100` is small
  and positive at every delay (+20.45 to +90.85 in sample) but its 30 s interval
  (`[-0.23, 0.32]`) straddles zero.
- **`p025_050` is not stable across delays.** Full-sample net is positive at 0 s and 1 s
  (both 1,895.99), 15 s (856.02), 20 s (1,690.61) and 30 s (2,793.31), and negative at 5 s
  (−834.18) and 10 s (−1,714.74). Expanding selected net swings from +1,101.57 at 0 s to −3,202.83 at 10 s and
  +1,685.31 at 30 s.
- **`wallet_roi` `roi_gt_050` is the only band positive at every delay** in both views:
  full-sample +249.14 to +298.45, expanding +230.57 to +281.60; it is small (291 kept rows at
  30 s), its 30 s interval is `[-1.05, 3.39]` per trade, and its Holm p at 30 s is 0.6314.
- **Expanding selection shrinks the sample and never rescues the sign.** Every expanding
  selected net in cohort A lies between −3,202.83 and +1,685.31 and none is significant; the
  rule selects nothing in the first months and small slices afterwards.
- **Nothing survives multiplicity at 30 s.** The five sub-0.05 Holm values are all at 5 s or
  10 s and do not repeat at a neighbouring delay; Holm is applied inside a cell, not across
  the 42-cell grid, so even those four are not corrected for the grid-wide search.
- **Cohort B is hindsight.** `p025_050` is positive at every delay (2,238.61 to 5,392.82) and
  `p050_075` negative at every delay, but the wallet set was chosen on full-period outcomes and
  the single month gives no honest paired test. It is shown as a descriptive probe only.

## 9. Limits

- **Fees are null.** Every net figure excludes fees; `net_pnl_excl_fees_usd` is not net of
  fees.
- **Cohort B is a hindsight wallet set.** It has no chronological dimension, so no expanding
  estimate and no paired month test exist for it.
- **`full_sample` is an in-sample upper bound**, not a selector that was available in real
  time; only `expanding` is a chronological decision rule, and it reads a coarse monthly
  aggregate.
- **One family at a time.** No combination of bands is tested; a filter that looks flat alone
  may still interact with another.
- **Coarse bands, one execution profile.** The bands are registered ranges on the
  Conservative-profile entry, and the Stage 1 sample is one execution configuration with a
  permanent position policy.
- **Unresolved rows** are counted and excluded from net, never zeroed; unresolved counts per
  band are in the artifact and in the 30 s table.
- **Multiplicity.** Holm covers the bands of one family within one cohort × delay cell; the 42
  cells are not jointly corrected, and the clustered intervals are not multiplicity-adjusted.
- Trades inside one market are correlated; the interval clusters by `condition_id`, but the
  paired month test treats months as the observation.

## 10. Reproduction

```bash
uv run python scripts/copy_trade_entry_filters.py
uv run python scripts/copy_trade_entry_filters.py --cohort A --delay 30
uv run python scripts/copy_trade_entry_filters.py --note-only
uv run pytest tests/data/test_copy_trade_entry_filters_runner.py -q
scripts/test_domains.sh --domain data --fast
```

The full run takes about 12 s on the current tape. Artifact data version:
`sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`.
