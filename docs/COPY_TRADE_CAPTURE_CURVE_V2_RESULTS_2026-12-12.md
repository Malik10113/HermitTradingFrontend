# Copy-trade — capture curve v2, split-sample result (2026-12-13 run, finalized registration)

> Descriptive execution measurement under the finalized v2 registration, not a strategy test. Historical
> simulation output only. **Not a profitability, tradeability or significance claim.** No order was placed,
> no venue credential was used and no fund moved.

Code: `aaa8205279d795c120af9dd7bf3e0b27df773656` (run checkout, from the run record; the artifact does not
record a code sha). Registration: `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md`, finalized
2026-12-13, sha256 `d6824a05849e767944506d67c66703d101ff00ae7fcbf6d1551b39a7ede02690`. Every figure below is
read from the artifact `var/rerun_1213/capture_v2/copy_trade_capture_curve_v2.json`; the Key column gives its
key path. Figures are not rounded except where the artifact stores them rounded. The earlier run of
2026-12-12 used the draft registration and is superseded; it is kept below as the record.

## Summary

- Candidate delays on CHOOSE months: **5 s and 15 s**. 30 s is registered but not evaluable: a (30 s, 30 s)
  cell needs h > d, so it is not a candidate.
- Chosen execution delay: **5 s** (higher lower bound of the CHOOSE-month interval; see Delay choice).
- Primary line, cohort A, taker fills, 30 s horizon, REPORT months only: ratio **0.139**, 5% interval
  **[−0.022059, 0.277901]**, n 2,758.
- Usable: **false**. The whole interval lies below 0.5. Verdict: **no usable delay**. No portfolio work
  follows, as the registration requires.
- Secondary maker line: ratio 0.260779, interval [0.160103, 0.351611], n 97,455, usable false. It is a
  secondary table only: it does not choose the delay and does not change the verdict. Read the note under
  "Secondary line" before reading its positive ratio.
- The report-month cells and the chosen delay are the same as in the 2026-12-12 run (see Comparison).

## Registration and inputs

| Item | Value | Key |
|---|---|---|
| Registration | `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md`, sha256 `d6824a05849e767944506d67c66703d101ff00ae7fcbf6d1551b39a7ede02690` | `inputs.preregistration.path`, `inputs.preregistration.sha256` |
| Schema / spec | `copy_trade_capture_curve_v2` / `v2` | `schema`, `spec` |
| Copy-trade panel | `var/rerun_1211b/research/copy_trade_panel.parquet`, 1,361,013 rows, sha256 `64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` | `inputs.panel.path`, `inputs.panel.rows`, `inputs.panel.sha256` |
| Cohort membership | `var/factors/walkforward_consistency.json`, sha256 `b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` | `inputs.membership.path`, `inputs.membership.sha256` |
| Trader tape events | Not an input of this run. The capture command takes `--panel` and `--membership` only (`scripts/copy_trade_capture.py:646-647`). | — |
| Artifact | `var/rerun_1213/capture_v2/copy_trade_capture_curve_v2.json`, sha256 `98610452bb431c6c2947f2fccb282cb8d9c1d7a85c722dac1d37765f2fa734b4` | file hash |
| Note | `var/rerun_1213/capture_v2/copy_trade_capture_curve_v2_note.md`, sha256 `01f2e0dc3aaa42f832393f6be1db959bc4878c3657cbccff2851334e76fafcd0` | file hash |
| Command | `uv run python scripts/copy_trade_capture.py --spec v2 --panel var/rerun_1211b/research/copy_trade_panel.parquet --out var/rerun_1213/capture_v2/copy_trade_capture_curve_v2.json --note var/rerun_1213/capture_v2/copy_trade_capture_curve_v2_note.md` | run record |
| Run cost | wall 1:07.49, peak RSS 0.70 GiB, exit 0 | run record |

The artifact has no `generated_from` or code sha field. The code sha above is the run's checkout.

## Month split

Distinct UTC months in the sample, numbered ascending from 1 over the months present (registration decision
2, 2026-12-13). Even positions choose the execution delay; odd positions report it. Twenty-two months, eleven of
each.

- REPORT (odd positions), `report.months`: 2024-08, 2024-10, 2024-12, 2025-02, 2025-04, 2025-08, 2025-10,
  2025-12, 2026-02, 2026-04, 2026-08.
- CHOOSE (even positions), `choose.months`: 2024-09, 2024-11, 2025-01, 2025-03, 2025-05, 2025-09, 2025-11,
  2026-01, 2026-03, 2026-05, 2026-09.

The numbering is in `month_assignment` (position, month, role). The sequence skips 2025-06, 2025-07, 2026-06
and 2026-07. The registration gives no number to a calendar month with no tagged rows, and the artifact's
month list omits them, which is consistent with that rule.

## Delay choice

| Item | Value | Key |
|---|---|---|
| Candidate delays | 5 s, 15 s | `choose.primary.candidate_delays_s` |
| Registered, not evaluable | 30 s, reason: a (30 s, 30 s) cell needs h > d | `choose.primary.not_evaluable_delays` |
| Excluded | 0 s (anchor of `raw`; not a candidate) | `choose.primary.excluded_delays_s` |
| Rule | Highest lower bound of the 5% interval for ratio(d, 30 s), taker, cohort A, on CHOOSE months | registration, Delay choice |
| Chosen delay | **5 s** | `choose.primary.chosen_delay_s` |

Choice inputs, pooled over all leagues and price bands, taker, cohort A, 30 s, CHOOSE months. These are the
inputs to the choice; the registration does not report them as a result:

| Delay | Ratio | 5% interval | n | Key |
|---|---:|---|---:|---|
| 5 s | 0.397894 | [0.087862, 0.646032] | 3,627 | `choose.cells` (delay 5, month `all`, league `all`, price band `all`, role `taker`) |
| 15 s | 0.379961 | [0.055313, 0.630737] | 3,626 | `choose.cells` (delay 15, same filter) |

5 s has the higher lower bound (0.087862 against 0.055313), so 5 s is chosen.

## Result — primary line, cohort A, taker fills

REPORT months only. Delay 5 s, horizon 30 s. `ratio = mean(capture) / mean(raw)`.

| Figure | Value | Key |
|---|---:|---|
| Ratio | 0.139 | `report.primary.ratio` (stored rounded to three decimals) |
| 5% interval, lower | −0.022059 | `report.primary.ci_lo` |
| 5% interval, upper | 0.277901 | `report.primary.ci_hi` |
| Signals (n) | 2,758 | `report.primary.n` |
| Mean capture | 215.006248 bp | `report.primary.mean_capture_bp` |
| Mean raw move | 1,546.802269 bp | `report.primary.mean_raw_bp` |
| Usable | false | `report.primary.usable` |
| Interval selection | report months, odd positions, not selected | `report.primary.ci_selection` |

The two stored means give 0.13900 (215.006248 / 1546.802269). The stored ratio 0.139 is the value to quote.

### What "usable false" means

The registration's usable rule: a delay is usable only if its ratio interval is entirely above 0.5, i.e. at
least half the information survives. It is read on the REPORT-month (odd-position) interval of the delay
chosen on CHOOSE months (decision 1, 2026-12-13). A "usable" delay is a delay whose lower bound is strictly
above 0.5. "Usable false" is not a finding of an edge or of no edge: it means the interval does not clear the
0.5 bar. The 5 s interval [−0.022059, 0.277901] has an upper end of 0.277901, so it lies entirely below 0.5.
The artifact reports "no usable delay: delay 5 s is not above 0.5 on REPORT months".

## Secondary line — cohort A, maker fills

Same definitions: delay 5 s, horizon 30 s, REPORT months.

| Figure | Value | Key |
|---|---:|---|
| Ratio | 0.260779 | `report.secondary_maker.ratio` |
| 5% interval | [0.160103, 0.351611] | `report.secondary_maker.ci_lo`, `ci_hi` |
| Signals (n) | 97,455 | `report.secondary_maker.n` |
| Mean capture | 128.923451 bp | `report.secondary_maker.mean_capture_bp` |
| Mean raw move | 494.378112 bp | `report.secondary_maker.mean_raw_bp` |
| Usable | false | `report.secondary_maker.usable` |

The artifact note says: "maker fills show no measurable edge at 30 s; secondary table only, same definitions as
the primary line". That is the artifact's own wording. The only threshold the registration sets is the usable
test: the interval must lie entirely above 0.5. The maker interval [0.160103, 0.351611] lies above zero, but
it also lies below 0.5, so it fails the usable test. The ratio is captured move divided by raw move. A positive
ratio interval here is not an edge claim; it is a share of the raw move, and the bar the registration sets for
"at least half the information survives" is 0.5. The maker line does not choose the delay and does not change
the verdict.

## Verdict under the registration

- Primary line: **no usable delay** at the 30 s horizon, on REPORT months.
- The registration then stops: no portfolio work follows from this run.
- Cohort B (the hindsight wallet set) is in the artifact but is not out of sample, and is not reported here.

## Comparison with the 2026-12-12 run

Compared leaf by leaf with `var/rerun_1211b/capture_v2/copy_trade_capture_curve_v2.json` (RUN-C comparison
record): 22 leaves differ, all in the candidate, registered and not-evaluable fields, the second limitation text,
and the input and registration identity fields. Every choose cell, the choose table and the report table are
equal. The earlier run listed 30 s as a candidate; the finalized registration does not.

## Limitations (from the artifact and registration)

- Split sample: distinct UTC months are numbered ascending from 1; even positions choose the delay, odd positions
  report it.
- The delay is chosen only among the candidates d = 5 and 15 s on CHOOSE months. d = 0 is the anchor of `raw`
  and is never a candidate. d = 30 s has no cell at the 30 s horizon.
- The usable flag is the interval of the chosen delay on REPORT months. The CHOOSE-month cells are the choice's
  inputs, not a result.
- 2025 signals have no order book, so `fill(t+d)` is the print walk (taker execution) there. The 2026
  book-backed VWAP is a separate column and is not pooled with it.
- The tape is whole-second: d = 0 includes fills from the same second as the signal; d = 5 is the first
  "after x seconds" number.
- `raw` is measured against the zero-delay walk. A signal whose zero-delay walk has no print is excluded from
  numerator and denominator, not imputed.
- Cells with fewer than 200 usable signals are null. A cell whose mean raw move is not strictly positive is null.
- The interval is a seeded stationary block bootstrap of signal pairs (2,000 resamples, block 20). It is a
  sampling interval for the measured ratio, not a forecast.
- The tape has no fee column. Fees, rebates and realised PnL are out of scope; no cost is added to either leg.

## Open items

1. The registration is finalized (header "Registered 2026-12-13"; no DRAFT banner). This run used the finalized text.
2. The registration names `var/factors/` as its output path. This run wrote to `var/rerun_1213/capture_v2/`, as
   the run instructions named. The figures in this section come from `var/rerun_1213/`.
3. The artifact does not record a code sha. The code sha in the header is from the run record.

## Provenance

- Pre-registration `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md`, sha256 `d6824a05849e767944506d67c66703d101ff00ae7fcbf6d1551b39a7ede02690`.
- Panel `var/rerun_1211b/research/copy_trade_panel.parquet`, sha256 `64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` (1,361,013 rows).
- Membership `var/factors/walkforward_consistency.json`, sha256 `b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63`.
- Artifact `var/rerun_1213/capture_v2/copy_trade_capture_curve_v2.json`, sha256 `98610452bb431c6c2947f2fccb282cb8d9c1d7a85c722dac1d37765f2fa734b4`.
- Note `var/rerun_1213/capture_v2/copy_trade_capture_curve_v2_note.md`, sha256 `01f2e0dc3aaa42f832393f6be1db959bc4878c3657cbccff2851334e76fafcd0`.
- Schema `copy_trade_capture_curve_v2`.

---

# Superseded run — 2026-12-12 (draft registration)

> **Superseded by the 2026-12-13 run above.** This run used the draft text of the registration (sha256
> `efba187309c1b4e528b8b1bf17012a18931aff5348d27106483506a9bcd10c57`), which listed 30 s as a candidate; no
> (30 s, 30 s) cell exists. Its artifact is `var/rerun_1211b/capture_v2/`. Its verdict (no usable delay) and its
> report-month figures match the 2026-12-13 run. The earlier delay choice (candidates 5, 15, 30 s) is not the
> current one. The stored ratio 0.139 is unchanged; the "0.13901" quoted below is a rounding error, and the two
> stored means give 0.13900. Kept as the record below.

Open item 1 below (the DRAFT banner) is resolved by the finalized registration.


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
