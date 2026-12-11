# Anticipation model — pre-registration v3 (2026-12-11)

> **DRAFT — written before any v3 number is produced; not yet registered.** The master fills the
> `PINNED BEFORE RUN` lines and commits the registration before the run. Results will be historical
> simulation output only. Not a profitability, tradeability or significance claim.

## Supersedes

- Predecessor: [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md)
  (git blob sha `89c172c9e54fe279422d569f23137e6c57d72dbd`).
- Reason: the v2 measurement ran on the copy-trade panel built before the 2026-12-10 audit fixes
  (`docs/SESSION_MASTER_2026-12-10_AUDIT_FIXES.md`, batches 1 and 2). v3 re-measures the same question
  on the panel rebuilt at the post-batch-4 code. The predecessor stays on disk unedited as history.
- v2 is not edited. Its artifact `var/factors/copy_trade_anticipation.json` is not overwritten.

## What changes: nothing in the question or the rule

- Prediction instant, feature list and definitions, model (L2 logistic, `C = 1.0`, 200 iterations),
  matched-positive rule (v2 §"The one change"), negative ratio (1:4) and seed (`20261209`),
  walk-forward split (last 6 months with ≥ 2,000 positives, counted after matching), reported
  statistics, and the acceptance rule (pooled AUC ≥ 0.60 **and** Brier skill > 0 **and** ≥ 4 of 6
  test months with AUC ≥ 0.55) are **all unchanged from v2**.
- The only change is the input: the frozen event panel is rebuilt at the post-batch-4 code.

## Candidate change considered and NOT adopted

The audit's open item 3 (`docs/SESSION_MASTER_2026-12-10_AUDIT_FIXES.md`, Open §3) proposed dropping
the 60 s negative exclusion so that the AUC could be tested without it. The owner decided on
2026-12-11 **not** to adopt it. Under v3 the negative rule stays exactly as in v2: a negative bucket must
be at least `EXCLUSION_SECONDS = 60` s from any cohort fill on its token **both before and after** it
(`backend/data/copy_trade/anticipate.py` `_negative_buckets`, the `distance_back` / `distance_forward`
condition). Dropping it would be a different question and needs its own registration.

## Why v2's measurement is not yet read as a result

The v2 audit (`docs/COPY_TRADE_AUDIT_2026-12-10.md`, item A3) fixed the positive side of the sampling. v3
exists only to repeat that measurement on post-fix inputs; it does not reopen the design. Predictability
claims continue to be read only from the walk-forward statistics and the acceptance rule above.

## Inputs

| Input | Path | sha256 |
|---|---|---|
| Copy-trade panel (rebuilt, scratch) | `var/scratch/anticipation_v3/copy_trade_panel.parquet` | `sha256:64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` (1,361,013 rows; byte-identical to the rebuild at code `aa476b2`; the rebuilt copy is at `var/rerun_1211b/research/copy_trade_panel.parquet`, and the published `var/research/copy_trade_panel.parquet` has the same hash) |
| Code commit used for the rebuild | git SHA of post-batch-4 `master` | `aa476b2553f0366c3ef325609396fe4112f3f7e4` (git SHA, not sha256) |
| Trader tape events | `var/factors/trader_tape_events.parquet` | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` (15,582,910 rows; 496,159,439 bytes) |
| Cohort membership | `var/factors/walkforward_consistency.json` | `sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` (JSON, 121,549 bytes) |
| This registration | `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V3_2026-12-11.md` | not available: self-referential (a file cannot hash its own pinned value); identified by the commit that contains it |

The panel is built by `scripts/build_copy_trade_panel.py --out var/scratch/anticipation_v3/copy_trade_panel.parquet`
(with `--events` and `--membership` as above). **The published `var/research/copy_trade_panel.parquet` is not
read as an input to v3 and is not written.**

The runner records the sha256 of each input it reads in the artifact, under the `inputs` block.

## Outputs

- Artifact: `var/factors/copy_trade_anticipation_v3.json` (new path; the v2 artifact
  `var/factors/copy_trade_anticipation.json` is not touched).
- Note: `var/factors/copy_trade_anticipation_v3_note.md`, rendered from the artifact alone.
- Schema: `copy_trade_anticipation_v3`.

## Diagnostic (not part of the verdict)

The artifact records, for each class (positive, negative) in the design matrix, the share of rows with
`fills_60s > 0`. This is a diagnostic of the sampling rule only. It does not enter the acceptance rule.
If a class has no rows, the share is `not available` (never `0`).

v2 states that after matching, `fills_60s` and `trail_flow_60s` should be zero for both classes, because
the matching rule and the negative rule both exclude cohort fills in the 60 s before the instant. v3
reports the measured shares, not the expected ones. A nonzero share for either class is a finding about
the sampling rule and is reported as measured; it does not change the verdict.

## Limits stated now

- Results are historical simulation output only. Case-control probabilities are not calibrated and imply
  no profitability; only ranking and skill are read.
- Fills inside a burst remain out of scope, as in v2.
- The tape is whole-second; "5 s before" is one to five seconds before.

## Open items for the master before the run

1. `scripts/copy_trade_anticipate.py` hard-codes the v2 schema (`SCHEMA = "copy_trade_anticipation_v2"`),
   the v2 registration path (`PREREGISTRATION`) and the v2 default `--out`/`--note`. A v3 run needs either
   a code change to those constants or an explicit override. This registration does not change code.
2. The rebuilt panel's git SHA and every `PINNED BEFORE RUN` line are filled before the run, not after.
