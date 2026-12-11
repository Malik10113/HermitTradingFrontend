# Capture curve — pre-registration v2 (2026-12-11)

> **DRAFT — written before any v2 number is produced; not yet registered.** The master fills the
> `PINNED BEFORE RUN` lines, fixes the month-parity rule and commits the registration before the run.
> Descriptive execution measurement, not a strategy test. Results will be historical simulation output
> only. Not a profitability, tradeability or significance claim.

## Supersedes

- Predecessor: [`COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md`](COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md)
  (git blob sha `dd7837b885c3c4ad2f6f4407acd0aab6ca55ef65`).
- Reason: the audit's open item 4 (`docs/SESSION_MASTER_2026-12-10_AUDIT_FIXES.md`, Open §4) recommended a
  v2 that excludes `d = 0` from the choice of execution delay and separates the choice sample from the
  reporting sample. v1 selected the delay on the full sample, which is the winner's-curse path the audit
  labelled `in_sample_selected_max_ci_lo` (commit `dfd44f5`).
- v1 is not edited. Its artifact `var/factors/copy_trade_capture_curve.json` is not overwritten.

## The change (only this)

1. **Candidate set excludes `d = 0`.** The execution delay is chosen only among `d ∈ {5, 15, 30}` s.
   `d = 0` stays in the measurement: it is the anchor of `raw(t, h) = m(t + h) − fill(t + 0)` and is still
   reported as a row of the table. It is not a candidate for the execution delay.
   (Context: the batch-2 audit recorded that v1 defines `d = 0` as same-second inclusive, which was judged
   pre-registered behaviour, not a defect. This v2 is a change of registration, not a fix.)
2. **Choose on even months, report on odd months.** The execution delay is chosen from signals whose
   month is even. Every reported cell, interval and the usable flag for the chosen delay is computed on
   signals whose month is odd.
   
   `MONTH PARITY: distinct UTC calendar months in the sample, ascending, numbered from 1; even positions choose the delay, odd positions report it (owner decision 2026-12-11).`

Everything else is unchanged from v1 (see below).

## Definition (unchanged)

For a signal at `t` with entry VWAP `fill(t + d)` (the print walk at that delay) and horizon `h`:

```
raw(t, h)     = m(t + h) − fill(t + 0)
capture(t, d) = m(t + h) − fill(t + d)
ratio(d, h)   = mean(capture) / mean(raw)      # reported only when mean(raw) > 0 and non-trivial
```

`m` is the last traded price of the token, marks in basis points of `fill(t + 0)`. `ratio` is accompanied
by a stationary block bootstrap interval (2,000 resamples, block 20 signals, seed `20261209`). A ratio
above 1 is reported as measured, not clipped.

## Data and universe (unchanged)

- Event panel built by `scripts/build_copy_trade_panel.py` from `var/factors/trader_tape_events.parquet`
  (schema `copy_trade_panel.v1`). No network.
- Cohorts as in the role-split pre-registration: consistency-cohort wallets (point-in-time) and the hindsight
  cohort, reported separately.
- Delays: `d ∈ {0, 5, 15, 30}` s. `d = 1` is excluded because the tape is whole-second.
- Horizons: `h ∈ {5, 15, 30, 60, 300}` s, with `h > d` enforced.
- Segmentation: cohort, month, league, and price band at signal (`<0.2`, `0.2–0.8`, `>0.8`).
- 2025 has no book, so `fill(t + d)` is a print walk there; the 2026 book-backed VWAP is a separate column
  and a separate comparison, not pooled.

## Acceptance and stop rule (unchanged wording, applied to the split above)

- The **execution delay** is the `d ∈ {5, 15, 30}` with the highest lower bound of the 5% bootstrap interval
  for `ratio(d, 30 s)` within the primary cohort, **computed on even-month signals**. Ties resolve to the
  smaller `d`.
- A delay is **usable** only if its ratio interval is entirely above 0.5, i.e. at least half the information
  survives; otherwise the capture curve reports "no usable delay" and no portfolio work follows. The usable
  test is evaluated on the **odd-month** interval of the chosen delay.
- Cells with fewer than 200 signals are `null`, never estimated.
- No delay or horizon outside the frozen sets may be added after seeing results.

## Inputs

| Input | Path | sha256 |
|---|---|---|
| Copy-trade panel (rebuilt at the post-batch-4 code) | `var/rerun_1211b/research/copy_trade_panel.parquet` (rebuilt at code `aa476b2553f0366c3ef325609396fe4112f3f7e4`; byte-identical to the published panel) | `sha256:64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` (1,361,013 rows) |
| Trader tape events | `var/factors/trader_tape_events.parquet` | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` (15,582,910 rows; 496,159,439 bytes) |
| Cohort membership | `var/factors/walkforward_consistency.json` | `sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` (JSON, 121,549 bytes) |
| Predecessor (v1) registration, for the record | `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md` | `dd7837b885c3c4ad2f6f4407acd0aab6ca55ef65` (git blob) |
| This registration | `docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md` | not available: self-referential (a file cannot hash its own pinned value); identified by the commit that contains it |

The panel is rebuilt by `scripts/build_copy_trade_panel.py` into a scratch path that the master records in the
table above before the run. The published `var/research/copy_trade_panel.parquet` is not written by this
registration. The runner records the sha256 of each input and of this file in its artifact.

## Outputs

- Artifact: `var/factors/copy_trade_capture_curve_v2.json` (new path; v1 artifact not overwritten).
- Note: `var/factors/copy_trade_capture_curve_v2_note.md`, rendered from the artifact alone.
- Schema: `copy_trade_capture_curve_v2`.
- The artifact records the even-month choice table and the odd-month report table separately, and the
  `MONTH PARITY` rule as written above.

## Limitations stated now

- `raw` is measured against the zero-delay walk; a signal whose zero-delay walk is impossible is excluded
  from numerator and denominator, not imputed.
- Whole-second resolution means `d = 0` includes fills from the same second as the signal. `d = 5` is the
  first "after x seconds" number.
- Because the delay is chosen on even months and reported on odd months, the odd-month interval is not
  selection-biased by that choice. The even-month interval is not reported as a result.
- Results are historical simulation output only.

## Open items for the master before the run

1. Fill `MONTH PARITY` (the rule that maps a signal to even or odd month, and what happens to the month
   boundary). Until it is filled the registration is not runnable.
2. Confirm that the usable test (interval above 0.5) is read on the odd-month interval of the even-month-chosen
   delay. This is the drafter's reading of "report on odd months"; the owner's decision did not state it.
3. `scripts/copy_trade_capture.py` hard-codes the v1 schema (`SCHEMA = "copy_trade_capture_curve_v1"`), the
   v1 default `--out`/`--note`, and the all-months choice in `pick_delay`/`capture.choose_delay`. A v2 run
   needs code changes for the candidate set, the month split and the schema, or the run would not match this
   registration. This registration does not change code.
   (Note: `pick_delay` in `scripts/copy_trade_capture.py` calls `capture.choose_delay` on the table; the v2
   choice/report split is not implemented there.)
