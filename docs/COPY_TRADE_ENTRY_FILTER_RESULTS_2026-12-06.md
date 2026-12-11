# Copy-trade entry filters — Stage 3 results (2026-12-06)

## Re-run 2026-12-11 (code 0cbd4c6)

Method: the same runner, `scripts/copy_trade_entry_filters.py`, on code 0cbd4c6, reading the Stage 1 attribution re-run on the same code (`var/rerun_1211/entry_attribution/`, 87,404 trade rows); factor data version unchanged (`sha256:73c737dd…`); artifacts under `var/rerun_1211/entry_filters/`, stage-3 artifact SHA-256 `62cd2159…`.

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A, 0 s, baseline n (`cells[0].baseline.n`) | 10,519 | 10,912 |
| Cohort A, 0 s, baseline net, USD excl. fees (`cells[0].baseline.net_pnl_usd`) | −5,971.65 | −4,877.57 |
| Cohort A, 0 s, `0.00 <= p < 0.10` evaluated n (`cells[0].specs[0].evaluated.n`) | 709 | 732 |
| Trade rows (Stage 1) | 85,057 | 87,404 |
| Stage 3 artifact SHA-256 | `6080bf48…` | `62cd2159…` |
| Factor data version | `73c737dd…` | unchanged |

Partial exits with unknown settlement: 0 (0.00 USD)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

### Superseded statements (re-run 2026-12-11)

- §1 Source (l.18–21): "85,057 rows, `sha256:d6802c45…`" → 87,404 rows, trade-row SHA-256 `6cfa4f8f…` (F3-compare §9).
- §2 (l.73–75): "row count (85,057)" → 87,404.
- §2 (l.82): artifact `6080bf48…` → `62cd2159…`; note SHA-256 not available.
- §3 Cohort A tables (l.108–116, l.132–142): every Cohort A row superseded. Re-run baseline net by delay 0/1/5/10/15/20/30 s: −4,877.57 / −4,877.57 / −11,503.35 / −11,447.39 / −6,283.30 / −6,540.85 / −6,496.99. Cohort B tables (l.118–128, l.144–154) reproduce exactly on the re-run.
- §4 Cohort A expanding selected tables (l.166–184): every Cohort A cell superseded. E.g. `0.25 <= p < 0.50` selected net 0 s −870.75 (1,039 rows) and 30 s −358.93 (1,036 rows), was +1,101.57 (1,653) and +1,685.31.
- §5 Holm tables, Cohort A (l.198–240): superseded. Re-run 30 s full-sample p by band: price 1.0000 / 1.0000 / 0.0705 / 1.0000 / 1.0000 / 1.0000; ROI 1.0000 ×5. Re-run 30 s expanding p: price 1.0000 / 0.0101 / 0.2066 / 1.0000 / 0.2066 / 0.5060; ROI `ROI >= 50%` 0.1272.
- §5 paragraph (l.242–254): "five adjusted values below 0.05 … only two survive" → re-run: eight full-sample values below 0.05 (5 s: price `0.90–1.00` 0.0443, ROI `20–50%` 0.0081; 10 s: price `0.00–0.10` 0.0404, `0.10–0.25` 0.0498, `0.25–0.50` 0.0498, `0.75–0.90` 0.0498, `0.90–1.00` 0.0330, ROI `20–50%` 0.0054); 16 expanding entries below 0.05 across 0–30 s (0 s and 1 s rows identical).
- §6 Cohort A rows (l.263–273) superseded; re-run 30 s percentile CI (low, high) per trade: price `0.00–0.10` (−1.02, 0.05); `0.10–0.25` (−4.05, 1.06); `0.25–0.50` (−2.63, 4.40); `0.50–0.75` (−3.89, 0.61); `0.75–0.90` (−2.81, 1.03); `0.90–1.00` (−0.26, 0.31); ROI `<−20%` (−0.91, 3.27); `−20–0%` (−3.19, 2.63); `0–20%` (−1.81, 0.71); `20–50%` (−8.11, 4.94); `≥50%` (−0.96, 3.41).
- §6 (l.286–289): "the only cohort-A interval that excludes zero is `0.50 <= p < 0.75`" → no Cohort A 30 s interval excludes zero on the re-run.
- §7 Cohort A rows (l.295–301): baseline n 0 s 10,912; 1 s 10,912; 5 s 10,896; 10 s 10,899; 15 s 10,890; 20 s 10,883; 30 s 10,872. Unresolved stays 3 at every delay.
- §8 bullet 1: "−6,401.17 of −7,591.25 at 30 s and −12,119.86 of −12,143.69 at 10 s" → −5,551.01 of −6,496.99 (30 s) and −11,356.51 of −11,447.39 (10 s).
- §8 bullet 2: "between −4,574.21 and −7,238.34, and −7,054.74 at 30 s" → between −3,574.35 and −6,404.44; −5,861.69 at 30 s.
- §8 bullet 2: `0.90 <= p <= 1.00` "+20.45 to +90.85 … [-0.23, 0.32]" → +14.12 to +90.04; 30 s interval [−0.26, 0.31] (still straddles zero).
- §8 bullet 3: `0.25 <= p < 0.50` positive at 0 s/1 s (1,901.84), 15 s (1,379.99), 20 s (2,257.88), 30 s (2,738.16); negative at 5 s (−1,927.73) and 10 s (−1,812.30). Expanding selected: 0 s −870.75; 10 s −1,855.92; 30 s −358.93 (sign pattern changed at 0 s and 30 s).
- §8 bullet 4: ROI `≥ 50%` full-sample +249.44 to +299.76; expanding +245.56 to +293.98; 294 kept rows at 30 s; 30 s interval [−0.96, 3.41]; Holm p at 30 s 1.0000 (full) and 0.1272 (expanding). (The "only band positive at every delay" wording was already contradicted by the published ROI `<−20%` row and is unchanged here.) Superseded: "the only band positive at every delay" is false on both runs; `ROI < -20%` is positive at every delay (published 20.06–28.90; re-run 28.54–29.01).
- §8 bullet 5: "every expanding selected net … between −3,202.83 and +1,685.31 and none is significant" → between −3,888.11 and +980.60; expanding paired p below 0.05 do occur (§5 above).
- §8 bullet 6: "Correcting the expanding p changes the conclusion … only two … remain" → superseded by the §5 paragraph above. The grid-wide statement (grid Holm p 0.4407 / 0.5759, holdout p 0.7776 / 0.2931) cites `COPY_TRADE_ENTRY_FILTER_GRID_RESULTS_2026-12-06.md`, which was not re-measured.
- Not re-checked on the re-run: §9 paired-month ranges; §10 reproduction hashes (l.388–393) other than the stage-3 artifact hash above.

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
and its trade rows `var/factors/copy_trade_entry_attribution_trades.parquet`
(85,057 rows, `sha256:d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1`).
Stage 1 and current factor data version: `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`
(the runner verifies the two match before reading rows).

This is a diagnostic comparison with no profitability claim.

## 1. What was built

One filter family at a time — never a combination — is applied to the Stage 1 copy-trade
sample. Each family splits the rows into registered bands and the same rows form the
per-cohort/delay baseline. Every cell is `family × cohort × delay × mode`:

- **Bands.** The frozen ids are stable keys; the labels below restate the implemented
  membership, `low <= x < high` (the final price band is closed right).
  `price_band` on `signal_price` (pre-decision):
  `p000_010` `0.00 <= p < 0.10`, `p010_025` `0.10 <= p < 0.25`,
  `p025_050` `0.25 <= p < 0.50`, `p050_075` `0.50 <= p < 0.75`,
  `p075_090` `0.75 <= p < 0.90`, `p090_100` `0.90 <= p <= 1.00`.
  `wallet_roi` on the point-in-time wallet `wallet_settlement_roi`:
  `roi_le_m20` `ROI < -20%`, `roi_m20_000` `-20% <= ROI < 0%`,
  `roi_000_020` `0% <= ROI < 20%`, `roi_020_050` `20% <= ROI < 50%`,
  `roi_gt_050` `ROI >= 50%`.
- **Modes.** `full_sample` nets every row of the band in sample (an in-sample upper bound).
  `expanding` decides a month on months strictly before it: a month is selected when those
  prior months hold at least 10 rows and a positive cumulative net; the first month is always
  `insufficient_prior`. A `(cohort, mode)` pair that the registration does not list is rejected
  by the library, not only by the runner.
- **Matching.** A row with a missing/non-finite filter value is `unknown_feature`; a row whose
  `wallet_insufficient_history` flag is set is `insufficient_history`. Both are excluded and
  counted. Unresolved outcomes are counted and excluded from net, never zeroed; a month or band
  with no resolved row reports `null`, never `0.00`.
- **Test.** Each band's monthly net is paired with the baseline's monthly net, lag 0
  (Newey-West); raw p-values are Holm-adjusted **within the cell** (family × cohort × delay),
  which is the registered multiplicity family. `full_sample` pairs every month present on both
  sides; `expanding` pairs **only the months its walk-forward path selected** — the correction
  this revision makes. The baseline is always every row of the same cohort and delay.
- **Interval.** The clustered bootstrap interval resamples whole `condition_id` markets at the
  registered 30 s delay, 1000 draws, seed 0. Its `n_boot`, `seed` and `alpha` are passed from
  the frozen `BOOTSTRAP` constant, not defaulted at the call site.

Cohort B is a fixed hindsight wallet set: every row has `decision_month == "all"`, so it has
no chronological dimension. Only `full_sample` is registered for cohort B; requesting
`expanding` for it is rejected with `no_month_dimension` and no artifact is written.

## 2. Validation

- The runner pins the Stage 3 registration hash at runtime and fails closed, naming
  `docs/copy_trade_entry_filter_preregistration_2026-12-06.json`, if the document differs from
  the frozen study.
- The runner recomputes the Stage 1 registration hash from the Stage 1 registration document
  and compares it with the Stage 1 artifact; a mismatch, a missing artifact or missing trade
  rows exits non-zero and names `uv run python scripts/copy_trade_entry_attribution.py`.
- It also records the trade parquet's SHA-256 and row count (85,057) and fails closed when the
  parquet's row count differs from the count the Stage 1 artifact reports for the same cohort
  set (85,057, summed from each cohort's per-delay `filled`).
- It recomputes `factor_data_version()` and fails closed when the Stage 1 artifact's
  `factor_data_version` differs, naming
  `uv run python scripts/copy_trade_entry_attribution.py`; both values are recorded in the
  artifact's `source` as `stage1_factor_data_version` and `current_factor_data_version`.
- 42 matrix cells written (2 families × {A: 2 modes, B: 1 mode} × 7 delays).
- Two full runs produced byte-identical artifacts:
  `copy_trade_entry_filters.json` → `6080bf48ed194489dd7a04c3fdac8425f2b4142b159eb2be1768333ecc006a1c`,
  `copy_trade_entry_filters_note.md` → `6a6707990bcf8cb3bd37861b7b61fcad330b9d53ddb60b255f67169722a93e14`.
  The full run takes about 11 s.
- P-values are stored at ten decimal places, so a small p is not silently rounded to `0.0`;
  other floats keep six.
- `--note-only` re-renders the note from the artifact plus the frozen registration (no tape
  read; same bytes).
- Tests: `tests/data/test_copy_trade_entry_filters.py` (the expanding p ignores an unselected
  month while the full-sample p moves; zero-resolved nets and a zero-resolved baseline are
  `null`; the cohort-mode gate; bootstrap forwarding),
  `tests/data/test_copy_trade_entry_filters_runner.py` (offline, synthetic parquet;
  fail-closed inputs, the frozen hash pin, the Stage 1 data-version check, the row-count check,
  byte-identical reruns, an unresolved baseline printed as `n/a` and display-label note
  wording) and `tests/data/test_copy_trade_entry_filter_contract.py` (display labels and the
  frozen bands).

## 3. Full-sample band nets

`$` net excluding fees; the number in brackets is the band's kept row count. The baseline is
the same cohort and delay, unfiltered. Every figure is a subset of the same baseline, so the
band nets are not additive across a row.

### price_band

Cohort A

| Delay s | Baseline net | 0.00 <= p < 0.10 | 0.10 <= p < 0.25 | 0.25 <= p < 0.50 | 0.50 <= p < 0.75 | 0.75 <= p < 0.90 | 0.90 <= p <= 1.00 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | -5,971.65 | -324.85 (709) | -1,923.75 (1114) | 1,895.99 (2803) | -4,574.21 (3452) | -1,064.32 (1563) | 20.45 (874) |
| 1 | -5,971.65 | -324.85 (709) | -1,923.75 (1114) | 1,895.99 (2803) | -4,574.21 (3452) | -1,064.32 (1563) | 20.45 (874) |
| 5 | -11,125.91 | -314.47 (704) | -1,975.33 (1110) | -834.18 (2807) | -7,238.34 (3447) | -802.37 (1570) | 39.74 (873) |
| 10 | -12,143.69 | -313.76 (707) | -2,124.00 (1114) | -1,714.74 (2814) | -7,116.56 (3459) | -964.49 (1591) | 90.85 (872) |
| 15 | -7,940.97 | -321.79 (703) | -1,648.52 (1109) | 856.02 (2828) | -5,718.20 (3473) | -1,175.75 (1598) | 68.24 (870) |
| 20 | -7,981.19 | -332.52 (696) | -1,902.92 (1118) | 1,690.61 (2837) | -6,417.95 (3490) | -1,088.33 (1601) | 70.90 (875) |
| 30 | -7,591.25 | -304.28 (692) | -1,856.02 (1115) | 2,793.31 (2836) | -7,054.74 (3483) | -1,227.58 (1597) | 59.01 (870) |

Cohort B (hindsight, not a selector)

| Delay s | Baseline net | 0.00 <= p < 0.10 | 0.10 <= p < 0.25 | 0.25 <= p < 0.50 | 0.50 <= p < 0.75 | 0.75 <= p < 0.90 | 0.90 <= p <= 1.00 |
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

| Delay s | Baseline net | ROI < -20% | -20% <= ROI < 0% | 0% <= ROI < 20% | 20% <= ROI < 50% | ROI >= 50% |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | -5,971.65 | 20.53 (22) | 425.83 (509) | -6,812.71 (8936) | 135.65 (754) | 260.02 (294) |
| 1 | -5,971.65 | 20.53 (22) | 425.83 (509) | -6,812.71 (8936) | 135.65 (754) | 260.02 (294) |
| 5 | -11,125.91 | 20.06 (22) | -106.45 (507) | -10,268.96 (8937) | -1,043.63 (751) | 274.04 (294) |
| 10 | -12,143.69 | 20.07 (22) | -144.64 (511) | -12,119.86 (8984) | -182.62 (748) | 284.32 (292) |
| 15 | -7,940.97 | 20.36 (23) | -125.12 (510) | -8,146.91 (9008) | 13.21 (749) | 298.45 (291) |
| 20 | -7,981.19 | 28.87 (24) | -85.07 (510) | -8,005.07 (9045) | -185.37 (747) | 266.45 (291) |
| 30 | -7,591.25 | 28.90 (24) | -85.12 (509) | -6,401.17 (9021) | -1,382.06 (748) | 249.14 (291) |

Cohort B (hindsight, not a selector)

| Delay s | Baseline net | ROI < -20% | -20% <= ROI < 0% | 0% <= ROI < 20% | 20% <= ROI < 50% | ROI >= 50% |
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
second. Cohort B has no expanding mode. A selection with no resolved row would print `n/a`.

### price_band

| Delay s | 0.00 <= p < 0.10 | 0.10 <= p < 0.25 | 0.25 <= p < 0.50 | 0.50 <= p < 0.75 | 0.75 <= p < 0.90 | 0.90 <= p <= 1.00 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | -48.85 (254) | -54.49 (224) | 1,101.57 (1653) | -462.51 (2382) | -764.80 (746) | -48.30 (802) |
| 1 | -48.85 (254) | -54.49 (224) | 1,101.57 (1653) | -462.51 (2382) | -764.80 (746) | -48.30 (802) |
| 5 | -87.89 (361) | -1,167.47 (447) | -1,689.38 (1439) | -466.40 (1464) | -773.98 (745) | -31.94 (801) |
| 10 | -81.98 (363) | -51.50 (225) | -3,202.83 (1118) | -518.39 (1461) | -758.40 (747) | 71.80 (844) |
| 15 | -89.81 (362) | -52.49 (159) | 236.32 (2202) | -725.32 (1462) | -45.57 (611) | 48.41 (842) |
| 20 | -45.79 (136) | -50.24 (159) | -350.69 (1654) | -410.96 (1460) | -43.91 (612) | 51.22 (847) |
| 30 | -115.54 (269) | -60.91 (159) | 1,685.31 (1650) | -398.65 (1459) | -158.98 (610) | 39.71 (842) |

### wallet_roi

| Delay s | ROI < -20% | -20% <= ROI < 0% | 0% <= ROI < 20% | 20% <= ROI < 50% | ROI >= 50% |
|---:|---:|---:|---:|---:|---:|
| 0 | 9.15 (5) | -0.37 (243) | -1,561.50 (3884) | -979.38 (376) | 244.78 (279) |
| 1 | 9.15 (5) | -0.37 (243) | -1,561.50 (3884) | -979.38 (376) | 244.78 (279) |
| 5 | 8.60 (5) | -34.37 (225) | -415.22 (2800) | -60.19 (332) | 258.40 (279) |
| 10 | 8.63 (5) | -36.18 (225) | -53.47 (2146) | -996.29 (373) | 268.18 (277) |
| 15 | 8.60 (5) | -36.13 (225) | -2,387.45 (3221) | -1,026.51 (374) | 281.60 (276) |
| 20 | 8.60 (5) | -36.12 (225) | -2,477.62 (3222) | -1,024.39 (371) | 249.59 (276) |
| 30 | 8.60 (5) | -41.34 (225) | -2,398.41 (3214) | -65.40 (330) | 230.57 (276) |

## 5. Holm-adjusted paired p values (cohort A)

Adjusted within each cell across that family's bands; `n/a` is never a zero. Each table cell
is `full-sample p (Holm)` for the first matrix and `expanding p (Holm), with the number of
months the expanding test paired in brackets` for the second. The baseline is the same
all-rows cohort/delay series in both. Cohort B has a single month, so its paired test has one
observation and reports no p value; the artifact shows `null`.

### price_band — full sample

| Delay s | 0.00 <= p < 0.10 | 0.10 <= p < 0.25 | 0.25 <= p < 0.50 | 0.50 <= p < 0.75 | 0.75 <= p < 0.90 | 0.90 <= p <= 1.00 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 0.8699 | 0.8699 | 0.3351 | 0.8699 | 0.8699 | 0.8699 |
| 1 | 0.8699 | 0.8699 | 0.3351 | 0.8699 | 0.8699 | 0.8699 |
| 5 | 0.1110 | 0.1328 | 0.1110 | 0.3194 | 0.1110 | 0.1089 |
| 10 | 0.03694 | 0.05379 | 0.05379 | 0.1882 | 0.04897 | 0.03238 |
| 15 | 0.3649 | 0.4780 | 0.1066 | 0.6269 | 0.4780 | 0.3649 |
| 20 | 0.5403 | 0.5596 | 0.1683 | 0.7542 | 0.5596 | 0.5403 |
| 30 | 0.8224 | 0.8224 | 0.1119 | 0.9255 | 0.8224 | 0.8224 |

### price_band — expanding (selected months)

| Delay s | 0.00 <= p < 0.10 | 0.10 <= p < 0.25 | 0.25 <= p < 0.50 | 0.50 <= p < 0.75 | 0.75 <= p < 0.90 | 0.90 <= p <= 1.00 |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 1.000 (5) | 1.000 (3) | 1.000 (8) | 1.000 (7) | 1.000 (5) | 1.000 (10) |
| 1 | 1.000 (5) | 1.000 (3) | 1.000 (8) | 1.000 (7) | 1.000 (5) | 1.000 (10) |
| 5 | 0.2328 (6) | 0.5242 (4) | 0.4902 (6) | 0.2960 (5) | 0.5242 (5) | 0.1384 (10) |
| 10 | 0.01717 (6) | 0.9464 (3) | 0.9464 (5) | 0.1831 (5) | 0.9464 (5) | 0.01894 (12) |
| 15 | 1.000 (6) | 1.000 (2) | 0.3638 (9) | 1.000 (5) | 1.000 (4) | 0.3638 (12) |
| 20 | 1.000 (3) | 0.8618 (2) | 0.5015 (8) | 0.2229 (5) | 1.000 (4) | 0.5015 (12) |
| 30 | 0.9961 (5) | 0.8796 (2) | 0.5710 (8) | 0.1811 (5) | 0.9961 (4) | 0.6204 (12) |

### wallet_roi — full sample

| Delay s | ROI < -20% | -20% <= ROI < 0% | 0% <= ROI < 20% | 20% <= ROI < 50% | ROI >= 50% |
|---:|---:|---:|---:|---:|---:|
| 0 | 1.0000 | 1.0000 | 1.0000 | 0.6529 | 0.6529 |
| 1 | 1.0000 | 1.0000 | 1.0000 | 0.6529 | 0.6529 |
| 5 | 0.4699 | 0.4699 | 0.4827 | 0.04557 | 0.4699 |
| 10 | 0.1791 | 0.1791 | 0.9878 | 0.01605 | 0.1791 |
| 15 | 0.9654 | 0.9654 | 0.9654 | 0.2676 | 0.8315 |
| 20 | 1.0000 | 1.0000 | 1.0000 | 0.4324 | 1.0000 |
| 30 | 1.0000 | 1.0000 | 1.0000 | 0.7090 | 0.6314 |

### wallet_roi — expanding (selected months)

| Delay s | ROI < -20% | -20% <= ROI < 0% | 0% <= ROI < 20% | 20% <= ROI < 50% | ROI >= 50% |
|---:|---:|---:|---:|---:|---:|
| 0 | 1.000 (2) | 1.000 (7) | 1.000 (5) | 0.6239 (6) | 0.6239 (8) |
| 1 | 1.000 (2) | 1.000 (7) | 1.000 (5) | 0.6239 (6) | 0.6239 (8) |
| 5 | 0.5505 (2) | 0.6814 (2) | 0.6852 (4) | 0.5505 (5) | 0.5505 (8) |
| 10 | 0.6380 (2) | 0.7089 (2) | 0.7089 (3) | 0.2103 (6) | 0.1715 (8) |
| 15 | 1.000 (2) | 1.000 (2) | 1.000 (4) | 0.5411 (6) | 0.7353 (8) |
| 20 | 1.000 (2) | 1.000 (2) | 1.000 (4) | 0.2076 (6) | 1.000 (8) |
| 30 | 1.000 (2) | 1.000 (2) | 1.000 (4) | 0.2379 (5) | 0.4203 (8) |

The correction matters. The full-sample test finds five adjusted values below 0.05 anywhere
in cohort A, all at 5 s or 10 s: `price_band` `0.00 <= p < 0.10` at 10 s (0.03694),
`0.75 <= p < 0.90` at 10 s (0.04897) and `0.90 <= p <= 1.00` at 10 s (0.03238);
`wallet_roi` `20% <= ROI < 50%` at 5 s (0.04557) and 10 s (0.01605). Under the expanding
test only two survive: `price_band` `0.00 <= p < 0.10` at 10 s (0.01717) and
`0.90 <= p <= 1.00` at 10 s (0.01894); `0.75 <= p < 0.90` at 10 s becomes 0.9464 and both
`20% <= ROI < 50%` values become 0.5505 (5 s) and 0.2103 (10 s). At 30 s nothing is below
0.05 in either view (full-sample minima 0.1119 for `price_band` and 0.6314 for `wallet_roi`;
expanding minima 0.1811 and 0.2379). The paired month count differs by band because a narrow
band is absent from some months and because the expanding path selects only a subset: at 30 s
the full-sample test pairs 13 months for the mid `wallet_roi` bands, 11 for
`-20% <= ROI < 0%`, 9 for `ROI >= 50%` and 5 for `ROI < -20%`, while the expanding test pairs
between 2 and 12 months across the price bands and 2 and 8 across the ROI bands.

## 6. Clustered interval at 30 s

Full-sample cell, percentile cluster bootstrap over `condition_id` (1000 draws, seed 0), mean
net per resolved trade. The interval is `null` when fewer than two markets are usable.

| Cohort | Family | Band | n resolved | Mean net | CI low | CI high | Clusters | Unresolved |
|---|---|---|---:|---:|---:|---:|---:|---:|
| A | `price_band` | `0.00 <= p < 0.10` | 692 | -0.44 | -1.05 | 0.07 | 612 | 0 |
| A | `price_band` | `0.10 <= p < 0.25` | 1115 | -1.66 | -4.19 | 0.73 | 922 | 0 |
| A | `price_band` | `0.25 <= p < 0.50` | 2835 | 0.99 | -2.76 | 4.48 | 1844 | 1 |
| A | `price_band` | `0.50 <= p < 0.75` | 3481 | -2.03 | -4.17 | -0.04 | 2105 | 2 |
| A | `price_band` | `0.75 <= p < 0.90` | 1597 | -0.77 | -2.83 | 1.04 | 1221 | 0 |
| A | `price_band` | `0.90 <= p <= 1.00` | 870 | 0.07 | -0.23 | 0.32 | 710 | 0 |
| A | `wallet_roi` | `ROI < -20%` | 24 | 1.20 | -0.91 | 3.27 | 22 | 0 |
| A | `wallet_roi` | `-20% <= ROI < 0%` | 509 | -0.17 | -3.24 | 2.44 | 453 | 0 |
| A | `wallet_roi` | `0% <= ROI < 20%` | 9018 | -0.71 | -1.92 | 0.54 | 3578 | 3 |
| A | `wallet_roi` | `20% <= ROI < 50%` | 748 | -1.85 | -8.63 | 4.70 | 639 | 0 |
| A | `wallet_roi` | `ROI >= 50%` | 291 | 0.86 | -1.05 | 3.39 | 243 | 0 |
| B | `price_band` | `0.00 <= p < 0.10` | 179 | -0.45 | -2.40 | 0.87 | 174 | 0 |
| B | `price_band` | `0.10 <= p < 0.25` | 176 | -0.04 | -14.86 | 15.84 | 150 | 0 |
| B | `price_band` | `0.25 <= p < 0.50` | 614 | 8.78 | -9.46 | 28.63 | 450 | 0 |
| B | `price_band` | `0.50 <= p < 0.75` | 428 | -9.58 | -31.35 | 12.02 | 378 | 0 |
| B | `price_band` | `0.75 <= p < 0.90` | 116 | -5.03 | -24.97 | 9.32 | 113 | 0 |
| B | `price_band` | `0.90 <= p <= 1.00` | 39 | 2.61 | 0.72 | 4.98 | 39 | 0 |
| B | `wallet_roi` | `ROI < -20%` | 36 | 8.04 | -33.42 | 57.78 | 35 | 0 |
| B | `wallet_roi` | `-20% <= ROI < 0%` | 34 | -25.91 | -94.94 | 16.08 | 33 | 0 |
| B | `wallet_roi` | `0% <= ROI < 20%` | 738 | -4.29 | -18.93 | 10.74 | 532 | 0 |
| B | `wallet_roi` | `20% <= ROI < 50%` | 474 | 7.67 | -7.84 | 23.74 | 365 | 0 |
| B | `wallet_roi` | `ROI >= 50%` | 270 | 3.13 | -6.24 | 13.57 | 222 | 0 |

At 30 s the only cohort-A interval that excludes zero is `price_band` `0.50 <= p < 0.75`,
and it is negative (`[-4.17, -0.04]` per trade). Cohort B's `0.90 <= p <= 1.00` interval also
excludes zero (`[0.72, 4.98]`) but rests on 39 resolved trades in a hindsight set; it is not a
finding.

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

Cohort A carries 3 unresolved positions at every delay (the `0% <= ROI < 20%` band holds them
at 30 s); cohort B has none. Unresolved rows are counted in `n`, excluded from net and win
rate, and never zeroed. A band, month or baseline group with no resolved row prints `n/a` in
this note and stores `null` in the artifact; the baseline block also carries `n_resolved`.

## 8. What the matrix shows

- **The largest band carries the baseline.** `wallet_roi` `0% <= ROI < 20%` holds about 85 %
  of cohort A's rows and its full-sample net tracks the baseline: −6,401.17 of −7,591.25 at
  30 s and −12,119.86 of −12,143.69 at 10 s. Excluding it removes the sample, not just the
  loss.
- **The mid-price band is the single largest drag.** `price_band` `0.50 <= p < 0.75` is
  negative at every delay, between −4,574.21 and −7,238.34, and −7,054.74 at 30 s.
  `0.90 <= p <= 1.00` is small and positive at every delay (+20.45 to +90.85 in sample) but
  its 30 s interval (`[-0.23, 0.32]`) straddles zero.
- **`0.25 <= p < 0.50` is not stable across delays.** Full-sample net is positive at 0 s and
  1 s (both 1,895.99), 15 s (856.02), 20 s (1,690.61) and 30 s (2,793.31), and negative at 5 s
  (−834.18) and 10 s (−1,714.74). Expanding selected net swings from +1,101.57 at 0 s to
  −3,202.83 at 10 s and +1,685.31 at 30 s.
- **`wallet_roi` `ROI >= 50%` is the only band positive at every delay** in both views:
  full-sample +249.14 to +298.45, expanding +230.57 to +281.60; it is small (291 kept rows at
  30 s), its 30 s interval is `[-1.05, 3.39]` per trade, and its full-sample Holm p at 30 s is
  0.6314 (expanding 0.4203).
- **Expanding selection shrinks the sample and never rescues the sign.** Every expanding
  selected net in cohort A lies between −3,202.83 and +1,685.31 and none is significant; the
  rule selects nothing in the first months and small slices afterwards.
- **Correcting the expanding p changes the conclusion.** The earlier note labelled the
  full-sample p as the expanding p. With the expanding test restricted to selected months, only
  two of the five full-sample sub-0.05 values remain below 0.05 — both `price_band` at 10 s
  (`0.00 <= p < 0.10` 0.01717, `0.90 <= p <= 1.00` 0.01894) — and neither repeats at a
  neighbouring delay. Holm is applied inside a cell, not across the 42-cell grid, so even
  those two are not corrected for the grid-wide search. A registered follow-up
  (`docs/COPY_TRADE_ENTRY_FILTER_GRID_RESULTS_2026-12-06.md`) corrects the whole grid: neither
  survives (grid Holm p 0.4407 and 0.5759; BH q 0.1945), and neither reaches the within-cell
  threshold on held-out markets (holdout p 0.7776 and 0.2931).
- **Zero-resolved groups are `null`, not zero.** No cohort-A band or baseline at these delays
  has zero resolved rows, but the library and note now represent that case explicitly rather
  than summing an empty list to `0.00`; a zero-resolved baseline reports `n_resolved: 0` and
  `net_pnl_usd: null`, printed as `n/a`.
- **Cohort B is hindsight.** `0.25 <= p < 0.50` is positive at every delay (2,238.61 to
  5,392.82) and `0.50 <= p < 0.75` negative at every delay, but the wallet set was chosen on
  full-period outcomes and the single month gives no honest paired test. It is shown as a
  descriptive probe only.

## 9. Limits

- **Fees are null.** Every net figure excludes fees; `net_pnl_excl_fees_usd` is not net of
  fees.
- **Cohort B is a hindsight wallet set.** It has no chronological dimension, so no expanding
  estimate and no paired month test exist for it.
- **`full_sample` is an in-sample upper bound**, not a selector that was available in real
  time; only `expanding` is a chronological decision rule, and it reads a coarse monthly
  aggregate.
- **The expanding paired test is thin.** It pairs only the months the path selected (2–12 of
  the 13 shared months, depending on band and delay), so its p-value rests on a small,
  selection-dependent set; the full-sample p uses every shared month. Both are reported.
- **One family at a time.** No combination of bands is tested; a filter that looks flat alone
  may still interact with another.
- **Coarse bands, one execution profile.** The bands are registered ranges on the
  Conservative-profile entry, and the Stage 1 sample is one execution configuration with a
  permanent position policy.
- **Unresolved rows** are counted and excluded from net, never zeroed; a group with no resolved
  row reports `n/a`/`null`, not `0.00`.
- **Multiplicity.** Holm covers the bands of one family within one cohort × delay cell; the 42
  cells are not jointly corrected, and the clustered intervals are not multiplicity-adjusted.
- Trades inside one market are correlated; the interval clusters by `condition_id`, but the
  paired month test treats months as the observation.

## 10. Reproduction

```bash
uv run python scripts/copy_trade_entry_filters.py
uv run python scripts/copy_trade_entry_filters.py --cohort A --delay 30
uv run python scripts/copy_trade_entry_filters.py --note-only
uv run pytest tests/data/test_copy_trade_entry_filter_contract.py tests/data/test_copy_trade_entry_filters.py tests/data/test_copy_trade_entry_filters_runner.py -q
scripts/test_domains.sh --domain data --fast
```

The full run takes about 11 s on the current tape. Artifact SHA-256:
`6080bf48ed194489dd7a04c3fdac8425f2b4142b159eb2be1768333ecc006a1c`; note SHA-256:
`6a6707990bcf8cb3bd37861b7b61fcad330b9d53ddb60b255f67169722a93e14`;
trade rows `sha256:d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1`;
Stage 1 and current factor data version
`sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`.
