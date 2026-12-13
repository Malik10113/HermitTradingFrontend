# Anticipation model — pre-registration v4 (2026-12-13)

> **DRAFT — written before any v4 number is produced; not yet registered.** The v4 run happens only
> after this registration is committed. Results will be historical simulation output only. Not a
> profitability, tradeability or significance claim.

## Supersedes

- Predecessor: [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V3_2026-12-11.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_V3_2026-12-11.md)
  (git blob sha `fe2ddd7efb602706add0018c037836f2a620716a`, `git hash-object`; the committed blob
  is the same). v3 is superseded for two reasons:
  1. v3's floor (`MIN_POSITIVES = 2,000`, the default of `min_positives` in
     `backend/data/copy_trade/anticipate.py`) is met by **no** month on the corrected cohort (see
     "Expected consequence" below). The v3 artifact `var/rerun_1211b/anticipation_v3/copy_trade_anticipation_v3.json`
     therefore has `monthly: []`, `pooled_n: 0` and verdict `not_predictable`. That verdict rests on zero test
     months: no test ran, so it is a vacuous label and is not a result.
  2. v3 stated that "the only change is the input". That was wrong: the input changed and the cohort
     definition changed under it (see the disclosure below).
- Predecessor: [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md)
  (git blob sha `89c172c9e54fe279422d569f23137e6c57d72dbd`). **v2 is superseded, and its verdict is not a
  result.** Reason (audit item A19, `docs/COPY_TRADE_AUDIT_2026-12-10.md`): commit `2572ac6`
  (2026-12-10, "tag Cohort A by the pre-registered decision windows") replaced the hindsight Cohort A
  union (every variant, every month) with `consistency_primary` tagging inside each decision month's
  window (`scripts/copy_trade_anticipate.py:138-139`; `backend/data/copy_trade/cohort_windows.py:31,69`).
  The v2 artifact `var/factors/copy_trade_anticipation.json` (verdict `predictable`, pooled AUC
  0.9033, `pooled_n` 171,716, 64,787 matched positives) reproduces exactly from the pre-fix code
  (`ffc01d4` and `1578459`). So v2 was measured on the hindsight cohort.
- v2 and v3 are not edited. Their artifacts are not overwritten.

## Disclosure: what the earlier measurements were run on

- v2 (`copy_trade_anticipation.json`) ran on a cohort that used future information: every variant and
  every month was unioned, so a wallet could be Cohort A at a decision instant where it was not yet in
  the pre-registered membership list. Its AUC is **not** a result about the pre-registered design.
- v3 ran on the corrected cohort but reached no test month, because its floor was 2,000 positives per
  month. No AUC, Brier skill or acceptance decision was produced.
- Neither earlier artifact is cited as evidence for or against predictability.

## Changes from v3

1. **Positives floor lowered from 2,000 to 200 per month** (`MIN_POSITIVES = 200`). Owner decision,
   2026-12-13. The floor counts matched positives per calendar month (UTC), after matching.
2. **Test months = the last 6 qualifying months** (unchanged count; the floor is what changes). Expected
   months are listed below and were computed before any v4 run.
3. **Training = every earlier month present in the data, including months below the floor.** This is
   how the code already behaves: `_fold_specs` builds the training list from every present month
   strictly before the test month (`backend/data/copy_trade/anticipate.py:780-782`). Its docstring
   (`anticipate.py:757-761`) says "a month below the floor is skipped, not trained on"; that sentence is
   wrong about the code and was corrected before the run (see "Resolved before the run (2026-12-13)", item 4). The registered
   behaviour is the code's behaviour.
4. **Zero qualifying months reports `insufficient_data`**, not a predictability verdict. An artifact
   with no test months must not emit `predictable` or `not_predictable`. (Current code emits
   `not_predictable` in this case; a code change was needed, see "Resolved before the run (2026-12-13)", item 3.)
5. **Disclosure** above is recorded in every v4 artifact note.

Nothing else changes. Prediction instant, feature list, model, matching rule, negative rule, seed,
statistics, AUC threshold, Brier rule and acceptance rule are unchanged from v2 and v3 (quoted below).

## Expected consequence (computed before any v4 run)

Computed from the v3 inputs (panel `var/rerun_1211b/research/copy_trade_panel.parquet`, matched
positives 4,921, negatives 19,633) by a read-only diagnostic on 2026-12-13. Monthly counts are
matched positives per UTC month, after matching:

| Month | Positives | Wallets among positives | ≥ 200 |
|---|---:|---:|:---:|
| 2025-04 | 0 | 0 | no |
| 2025-05 | 101 | 14 | no |
| 2025-08 | 281 | 14 | yes |
| 2025-09 | 432 | 18 | yes |
| 2025-10 | 308 | 16 | yes |
| 2025-11 | 449 | 17 | yes |
| 2025-12 | 379 | 19 | yes |
| 2026-01 | 622 | 21 | yes |
| 2026-02 | 807 | 18 | yes |
| 2026-03 | 560 | 15 | yes |
| 2026-04 | 462 | 12 | yes |
| 2026-05 | 371 | 11 | yes |
| 2026-08 | 4 | 2 | no |
| 2026-09 | 145 | 6 | no |

- Qualifying months at floor 200: **10** (2025-08 … 2026-05).
- **Expected test months (last 6 qualifying):** 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05.
- Expected training set per test month (every earlier present month, including below-floor months):

| Test month | Training months | Count |
|---|---|---:|
| 2025-12 | 2025-04, 2025-05, 2025-08, 2025-09, 2025-10, 2025-11 | 6 |
| 2026-01 | … + 2025-12 | 7 |
| 2026-02 | … + 2026-01 | 8 |
| 2026-03 | … + 2026-02 | 9 |
| 2026-04 | … + 2026-03 | 10 |
| 2026-05 | … + 2026-04 | 11 |

- Total matched positives in the 10 qualifying months: 4,671. Total in the 14 present months: 4,921.
  2025-04 and 2025-05 are below the floor but are in the training set of every test month (2025-04 has
  no positives and adds only negatives). 2026-08 and 2026-09 fall after the last expected test month
  (2026-05), so they are in no training set and in no test set.
- For comparison, the same count at other floors (diagnostic only, not used for the verdict): floor 100 →
  12 qualifying months; 300 → 9; 500 → 3; 1,000 and 2,000 → 0.

These are the expected consequences. The v4 run is checked against them: if the run's qualifying months
or test months differ, the run is not read as a v4 result until the difference is explained in the
artifact note.

## Inputs

Identical to the v3 pins (`docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V3_2026-12-11.md`, "Inputs"). Copied
here with their sha256 and row counts; not re-hashed for this document.

| Input | Path | sha256 |
|---|---|---|
| Copy-trade panel (rebuilt, scratch) | `var/rerun_1211b/research/copy_trade_panel.parquet` (the v3 panel; the same hash as the published `var/research/copy_trade_panel.parquet`) | `sha256:64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` (1,361,013 rows) |
| Code commit used for the panel rebuild | git SHA of post-batch-4 `master` | `aa476b2553f0366c3ef325609396fe4112f3f7e4` (git SHA, not sha256) |
| Trader tape events | `var/factors/trader_tape_events.parquet` | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` (15,582,910 rows; 496,159,439 bytes) |
| Cohort membership | `var/factors/walkforward_consistency.json` | `sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` (121,549 bytes) |
| This registration | `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md` | not available: self-referential; identified by the commit that contains it |

- The run's code is the `master` commit at run time; its git SHA is recorded in the artifact. The panel
  is not rebuilt for v4.
- The runner records the sha256 of each input it reads in the artifact, under `inputs`.
- The published `var/research/copy_trade_panel.parquet` is not written by this analysis.

## Outputs

- Artifact: `var/factors/copy_trade_anticipation_v4.json` (new path; `var/factors/copy_trade_anticipation.json`
  and the v3 artifact are not touched).
- Note: `var/factors/copy_trade_anticipation_v4_note.md`, rendered from the artifact alone. It must carry the
  disclosure paragraph above and the expected-consequence check.
- Schema: `copy_trade_anticipation_v4`.
- Verdict values: `predictable`, `not_predictable`, `insufficient_data`.

## Analysis (unchanged rules, quoted from v2 and v3)

- Question: can a Cohort A taker fill be ranked above a same-token bucket with no cohort fill, using only
  public state strictly before the prediction instant (`fill_ts − 5 s`)?
- Feature list: `trail_flow_60s`, `trail_flow_300s`, `secs_since_cohort_fill`, `fills_60s`, `price`,
  `price_delta_60s`, `phase_code`, `time_to_kickoff_s`, `spread_proxy`, `maker_share_token_30m`.
- Model: L2 logistic regression, `C = 1.0`, 200 iterations. Missing features are set to the training-fold
  median (never a fabricated zero); nulls are `nan` in the design matrix.
- Matched positive rule: as v2 §"The one change". Negative ratio 1:4. Seed `20261209`.
- Negative rule: a negative bucket must be at least `EXCLUSION_SECONDS = 60` s from any cohort fill on its
  token **both before and after** it (`anticipate.py`, `_negative_buckets`, the `distance_back` /
  `distance_forward` condition). Dropping this exclusion is a different question and is not part of v4.
- Walk-forward: each test month trains on every earlier present month; no test month is trained on.
- Statistics reported: pooled AUC, Brier skill, calibration intercept and slope, top-decile lift, per-month
  AUC, `n` and positives.
- **Acceptance rule (verdict `predictable`):** pooled AUC ≥ 0.60 **and** Brier skill > 0 **and** ≥ 4 of 6
  test months with AUC ≥ 0.55 (`AUC_MONTHS_REQUIRED = 4`, `anticipate.py:102`).
- **Verdict `insufficient_data`:** zero qualifying months. No AUC, Brier or acceptance decision is
  computed or reported.
- Not decided here: if 1–5 months qualify, the "≥ 4 of 6" clause cannot be evaluated as written. This
  case does not arise on the expected inputs (10 qualifying months) and is referred to the owner before
  any run that could produce it.
- Diagnostic (not part of the verdict): the share of rows with `fills_60s > 0` per class, `not available`
  for an empty class. Reported as measured.

## Caveats

- Monthly wallet counts among qualifying positives are small: 11–21 distinct wallets per month (table
  above). Monthly AUC is therefore noisy; a single month can move the 4-of-6 count.
- The positives floor is 200 per month, a lower bar than v3's 2,000. The number of positives per test month
  is 371–807 on the expected months, so the test sets are smaller than v2's.
- Case-control probabilities are not calibrated. Results are historical simulation output only: they imply
  no profitability and no tradeability. Only ranking and skill are read.
- Fills inside a burst remain out of scope, as in v2 and v3.
- The tape is whole-second; "5 s before" is one to five seconds before.
- The v3 artifact carries the string `copy_trade_anticipation_v2` in its `schema` field: the script
  hard-codes it. v4 must not inherit it (see "Resolved before the run (2026-12-13)", item 1).

## Resolved before the run (2026-12-13)

1. **Hard-coded v2 constants.** Resolved in code. `scripts/copy_trade_anticipate.py` holds a registry of the
   pinned registrations (v2, v3, v4). Each entry carries the file's sha256, its schema, its positives floor and
   its default `--out` and `--note`. `--prereg` accepts only a registered file whose bytes match the pin;
   otherwise the runner exits 2. The default registration is v4. The schema and the floor come from the
   registry entry, not from a flag. The note header is rendered from the artifact, not typed as v2.
2. **`MIN_POSITIVES_DEFAULT` (`anticipate.py:93`).** Left at 2,000, the v2 and v3 floor. The v4 registry entry
   carries 200, and the runner passes it explicitly.
3. **Zero qualifying months.** Now `insufficient_data`, not `not_predictable`. See item 5.
4. **`_fold_specs` docstring.** Corrected to the coded rule: a month below the floor is not tested, but every
   later test month trains on it.
5. **Owner decision (2026-12-13): fewer than 6 test months.** An artifact with fewer than 6 evaluated test
   months, zero included, has verdict `insufficient_data`, and the count is stated in the artifact's
   `verdict_reason`. The "≥ 4 of 6" clause is therefore never evaluated on fewer than 6 months, and no
   predictability verdict is issued without all 6 test months. Every other rule is unchanged.
6. **Git SHAs.** The panel's rebuild SHA and the run's code SHA are recorded in the artifact at run time.
   No code change is needed for this item.
