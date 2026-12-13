# Capture curve — pre-registration v2 (2026-12-11)

> **Registered 2026-12-13.** Finalized text; the owner's decisions of 2026-12-13 are recorded in
> [Decisions recorded](#decisions-recorded-2026-12-13). A run on the earlier text of 2026-12-12
> (artifact `var/rerun_1211b/capture_v2/`) is superseded by the run on this finalized text.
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

1. **Candidate set excludes `d = 0`.** The execution delay is chosen only among `d ∈ {5, 15}` s (see
   Acceptance and stop rule for the precise set).
   `d = 0` stays in the measurement: it is the anchor of `raw(t, h) = m(t + h) − fill(t + 0)` and is still
   reported as a row of the table. It is not a candidate for the execution delay.
   (Context: the batch-2 audit recorded that v1 defines `d = 0` as same-second inclusive, which was judged
   pre-registered behaviour, not a defect. This v2 is a change of registration, not a fix.)
2. **Choose on even months, report on odd months.** The execution delay is chosen from signals whose
   month is even. Every reported cell, interval and the usable flag for the chosen delay is computed on
   signals whose month is odd.
   
   `MONTH PARITY: distinct UTC months present in the tagged sample (cohort A or cohort B rows), ascending, numbered from 1; a calendar month with no tagged rows takes no number and a partial month counts as a month; even positions choose the delay, odd positions report it (owner decision 2026-12-11; numbering rule confirmed 2026-12-13).`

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

- The **candidate set** is the delays strictly below the 30 s report horizon among the v1 delays
  `{0, 5, 15, 30}` excluding `0`, so **`{5, 15}`**. `30` is not a candidate: `h > d` is enforced and no
  `(30 s, 30 s)` cell exists. The artifact lists the evaluated candidates and, separately, every registered
  delay that was not evaluable with its reason. This states the rule of 2026-12-11 precisely; it is not a new
  parameter (decision 2026-12-13).
- The **execution delay** is the candidate with the highest lower bound of the 5% bootstrap interval
  for `ratio(d, 30 s)` within the primary cohort, **computed on even-month signals**. Ties resolve to the
  smaller `d`.
- A delay is **usable** only if its ratio interval is entirely above 0.5, i.e. at least half the information
  survives; otherwise the capture curve reports "no usable delay" and no portfolio work follows. The usable
  test is evaluated on the **odd-month** (REPORT-month) interval of the delay chosen on CHOOSE months
  (decision 2026-12-13).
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

## Decisions recorded 2026-12-13

1. **Usable test (confirmed).** The usable test (interval lower bound strictly above 0.5) is read on the
   REPORT-month (odd-position) interval of the delay chosen on CHOOSE-month (even-position) signals.
2. **Month numbering (decided).** Months are numbered over the distinct UTC months present in the tagged
   sample, ascending from 1. Calendar gaps take no number, so the parity of later months does not depend on
   them; a partial month counts as a month. Example: a sample with 2025-05, 2025-08 and a partial 2026-10 is
   numbered 1 (report), 2 (choose), 3 (report).
3. **Superseded draft.** A run on the earlier text of 2026-12-12 (artifact `var/rerun_1211b/capture_v2/`) is
   superseded by the run on this finalized text. Its output is not reported as a v2 result.
