# Copy-trade — capture curve v2, split-sample result (2026-12-12)

> Descriptive execution measurement under the amended v2 registration, not a strategy test. Historical
> simulation output only. **Not a profitability, tradeability or significance claim.** No order was placed,
> no venue credential was used and no fund moved.

Code: `b0708df2069296ac90ed4f50f0986ced5046a77e` (master). Registration:
`docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md`. Every figure below is read from the
artifact `var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2.json`; the key path is given in the
Key column. Figures are not rounded except where the artifact stores them rounded.

## Summary

- Execution delay chosen on even-position (CHOOSE) months: **5 s** from the candidates 5, 15 and 30 s.
- Primary line, cohort A, taker fills, 30 s horizon, REPORT months only: ratio **0.139**, 5% interval
  **[−0.022, 0.278]**, n 2,758.
- Usable: **False**. The interval lies entirely below 0.5, so the registered verdict is **no usable
  delay**. No portfolio work follows from this result, as the registration requires.
- Secondary maker line, same definitions: ratio 0.261, interval [0.160, 0.352], usable False.

## Registration and inputs

| Item | Value | Key |
|---|---|---|
| Registration | `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md`, sha256 `efba187309c1b4e528b8b1bf17012a18931aff5348d27106483506a9bcd10c57` | `preregistration.path`, `preregistration.sha256` |
| Schema / spec | `copy_trade_capture_curve_v2` / `v2` | `schema`, `spec` |
| Copy-trade panel | `var/rerun_1211b/research/copy_trade_panel.parquet`, 1,361,013 rows, sha256 `64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` | `panel.path`, `panel.rows`, `panel.sha256_16` |
| Trader tape events | sha256 `9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` (pin, as recorded by the run) | registration inputs table |
| Cohort membership | `var/factors/walkforward_consistency.json`, sha256 `b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` | registration inputs table |
| Artifact | `var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2.json`, sha256 `aa7e72bcb426ada91860c6c198a7a5c9558a564a3f7d6cdad3c3c95100c9c2e1` | file hash |
| Note | `var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2_note.md`, sha256 `481d90927be0521692d0d1b4da291c041aa2b6b216639aa96163c56132567ba4` | file hash |
| Command | `uv run python scripts/copy_trade_capture.py --spec v2 --panel var/rerun_1211b/research/copy_trade_panel.parquet --out var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2.json --note var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2_note.md` | run log |
| Run cost | wall 1:13.71, peak RSS 0.66 GiB | run log |

The artifact does not record a code sha; the code sha above is the run's checkout (`git status` clean).

## Month split

Distinct UTC months in the sample, ascending, numbered from 1. Even positions choose the execution delay;
odd positions report it. Twenty-two months, eleven of each.

| Position | Month | Role | Key |
|---:|---|---|---|
| 1 | 2024-08 | report | `month_assignment[0]` |
| 2 | 2024-09 | choose | `month_assignment[1]` |
| 3 | 2024-10 | report | `month_assignment[2]` |
| 4 | 2024-11 | choose | `month_assignment[3]` |
| 5 | 2024-12 | report | `month_assignment[4]` |
| 6 | 2025-01 | choose | `month_assignment[5]` |
| 7 | 2025-02 | report | `month_assignment[6]` |
| 8 | 2025-03 | choose | `month_assignment[7]` |
| 9 | 2025-04 | report | `month_assignment[8]` |
| 10 | 2025-05 | choose | `month_assignment[9]` |
| 11 | 2025-08 | report | `month_assignment[10]` |
| 12 | 2025-09 | choose | `month_assignment[11]` |
| 13 | 2025-10 | report | `month_assignment[12]` |
| 14 | 2025-11 | choose | `month_assignment[13]` |
| 15 | 2025-12 | report | `month_assignment[14]` |
| 16 | 2026-01 | choose | `month_assignment[15]` |
| 17 | 2026-02 | report | `month_assignment[16]` |
| 18 | 2026-03 | choose | `month_assignment[17]` |
| 19 | 2026-04 | report | `month_assignment[18]` |
| 20 | 2026-05 | choose | `month_assignment[19]` |
| 21 | 2026-08 | report | `month_assignment[20]` |
| 22 | 2026-09 | choose | `month_assignment[21]` |

CHOOSE months (`choose.months`): 2024-09, 2024-11, 2025-01, 2025-03, 2025-05, 2025-09, 2025-11, 2026-01,
2026-03, 2026-05, 2026-09. REPORT months (`report.months`): 2024-08, 2024-10, 2024-12, 2025-02, 2025-04,
2025-08, 2025-10, 2025-12, 2026-02, 2026-04, 2026-08. The sequence skips 2025-06 and 2025-07, and 2026-06
and 2026-07; the artifact's month list does not include them, and this doc does not explain why.

## Delay choice

| Item | Value | Key |
|---|---|---|
| Candidate delays | 5 s, 15 s, 30 s | `candidate_delays_s`, `choose.primary.candidate_delays_s` |
| Excluded | 0 s (anchor of `raw`; kept in the measurement, not a candidate) | `excluded_delays_s`, `choose.primary.excluded_delays_s` |
| Chosen delay | **5 s** | `choose.primary.chosen_delay_s` |
| Horizon | 30 s | `choose.primary.horizon_s` |
| Sample | even-position months | `choose.sample` |

The CHOOSE-month cells are the inputs to the choice. Their intervals are not reported as a result, as the
registration states.

## Result — primary line, cohort A, taker fills

REPORT months only. Delay 5 s, horizon 30 s. `ratio = mean(capture) / mean(raw)`.

| Figure | Value | Key |
|---|---:|---|
| Ratio | 0.139 | `report.primary.ratio` |
| 5% interval, lower | −0.022059 | `report.primary.ci_lo` |
| 5% interval, upper | 0.277901 | `report.primary.ci_hi` |
| Signals (n) | 2,758 | `report.primary.n` |
| Mean capture | 215.006248 bp | `report.primary.mean_capture_bp` |
| Mean raw move | 1,546.802269 bp | `report.primary.mean_raw_bp` |
| Usable | false | `report.primary.usable` |
| Interval selection | report months, odd positions, not selected | `report.primary.ci_selection` |

The stored ratio is 0.139. The ratio of the two stored means is 0.13901, so the artifact stores the ratio
rounded to three decimals.

### What "usable false" means

The registration's usable rule: "A delay is **usable** only if its ratio interval is entirely above 0.5,
i.e. at least half the information survives; otherwise the capture curve reports 'no usable delay' and no
portfolio work follows. The usable test is evaluated on the **odd-month** interval of the chosen delay."

The 5 s interval is [−0.022, 0.278]. Its upper end, 0.278, is below 0.5, so the whole interval lies below
the 0.5 bar, not above it. The usable flag is therefore false. The artifact's limitation text gives the same
reading: "The usable flag is the interval of the chosen delay on REPORT months."

## Secondary line — cohort A, maker fills

Same definitions, delay 5 s, horizon 30 s, REPORT months.

| Figure | Value | Key |
|---|---:|---|
| Ratio | 0.260779 | `report.secondary_maker.ratio` |
| 5% interval | [0.160103, 0.351611] | `report.secondary_maker.ci_lo`, `ci_hi` |
| Signals (n) | 97,455 | `report.secondary_maker.n` |
| Mean capture | 128.923451 bp | `report.secondary_maker.mean_capture_bp` |
| Mean raw move | 494.378112 bp | `report.secondary_maker.mean_raw_bp` |
| Usable | false | `report.secondary_maker.usable` |

The artifact's note on this line: "maker fills show no measurable edge at 30 s; secondary table only, same
definitions as the primary line". The maker ratio is reported as measured. It is not used to choose a delay
and does not change the verdict.

## Verdict under the registration

- Primary line: **no usable delay** at the 30 s horizon, on REPORT months.
- The registration then stops: no portfolio work follows from this run.
- Cohort B (the hindsight wallet set) is in the artifact but is not out of sample, and is not reported here.

## Limitations (from the artifact and registration)

- The tape is whole-second: d = 0 includes fills from the same second as the signal; d = 5 is the first
  "after x seconds" number.
- 2025 signals have no order book, so `fill(t+d)` is the print walk (taker execution) there. The 2026
  book-backed VWAP is a separate column and is not pooled with it.
- A signal whose zero-delay walk has no print is excluded from numerator and denominator, not imputed.
- Cells with fewer than 200 usable signals are null; a cell whose mean raw move is not strictly positive is
  null.
- The interval is a seeded stationary block bootstrap of signal pairs (2,000 resamples, block 20). It is a
  sampling interval for the measured ratio, not a forecast.
- The tape has no fee column. Fees, rebates and realised PnL are out of scope; no cost is added to either leg.

## Open items

1. The registration file still carries its "DRAFT — written before any v2 number is produced; not yet
   registered" banner and the "Open items for the master before the run" section. The `MONTH PARITY` rule
   and the pins are filled in, and the artifact records the registration hash above. The banner and the
   open items were not edited here, because this change is limited to this results doc.
2. The artifact paths differ from the registration's stated outputs (`var/factors/copy_trade_capture_curve_v2.json`).
   The run wrote to `var/rerun_1211b/capture_v2/`. The note's header also names the `var/factors/` path. The
   numbers in this doc come from the `var/rerun_1211b/` artifact.
3. The artifact does not record a code sha. The code sha in the header comes from the run record.

## Provenance

- Pre-registration `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md`, sha256 `efba187309c1b4e528b8b1bf17012a18931aff5348d27106483506a9bcd10c57`.
- Panel `var/rerun_1211b/research/copy_trade_panel.parquet`, sha256 `64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf`.
- Membership `var/factors/walkforward_consistency.json`, sha256 `b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63`.
- Artifact `var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2.json`, sha256 `aa7e72bcb426ada91860c6c198a7a5c9558a564a3f7d6cdad3c3c95100c9c2e1`.
- Schema `copy_trade_capture_curve_v2`.
