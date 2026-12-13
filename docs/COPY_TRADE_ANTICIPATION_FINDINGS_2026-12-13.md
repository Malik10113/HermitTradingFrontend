# Copy-trade anticipation — findings record (2026-12-13)

> Record only. No registration, no new run and no `var/` write is made in this document. Results are
> historical simulation output only: no profitability, tradeability or significance claim. Figures marked
> **diagnostic** come from a read-only probe, are not registered results, and must not be cited as one.

## Status at a glance

| Study | Status | Cohort used | Recorded outcome | Where the record is |
|---|---|---|---|---|
| v2 (`predictable`) | **Superseded.** Verdict is not a result. | Hindsight union of every variant and month (before commit `2572ac6`) | Pooled AUC 0.9033, n 171,716 | `var/factors/copy_trade_anticipation.json` |
| v3 | Ran, but reached **no test month**. Verdict is vacuous. | Windowed (`2572ac6` onward) | `monthly` empty, `pooled_n` 0, all metrics null | `var/rerun_1211b/anticipation_v3/copy_trade_anticipation_v3.json` |
| v4 | Registered design, **not run**. Owner decision 2026-12-13: redesign first. | Windowed | None | `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`; no `var/factors/copy_trade_anticipation_v4.json` exists |
| v4 probe | **Diagnostic only**, not a run of v4. | Windowed | Pooled AUC 0.9589 (diagnostic) | `/tmp/opencode/parallel/1211-2019/reports/v4probe/copy_trade_anticipation_v4.json` |

The probe artifact's `verdict` field reads `predictable`. That field is not a verdict: v4 was not run as a
registered study, and the probe was not produced under the v4 acceptance rule.

## 1. v2 — superseded

Artifact `var/factors/copy_trade_anticipation.json`:

- `schema` = `copy_trade_anticipation_v2`; `verdict` = `predictable`.
- `summary.pooled_auc` = 0.9032789044071547; `summary.pooled_n` = 171716.
- `dataset.taker_fills` = 139768; `dataset.matched_positives` = 64787; `dataset.negatives` = 256151;
  `dataset.dropped_by_matching` = 74981.
- `preregistration.path` = `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md`.

Why it is superseded (audit item A19, `docs/COPY_TRADE_AUDIT_2026-12-10.md`):

- Before `2572ac6` (2026-12-10 19:52:28 +0100, "tag Cohort A by the pre-registered decision windows"),
  `load_cohort_wallets` unioned Cohort A over every variant and every month. A wallet could count as
  Cohort A at a decision instant where it was not yet in the registered membership list. That uses future
  information.
- `2572ac6` replaced it with `cohort_windows.cohort_a_mask` (consistency_primary, inside each decision
  month's window). Current spans: `scripts/copy_trade_anticipate.py:138-139`;
  `backend/data/copy_trade/cohort_windows.py:31`, `:69`.
- Reproduction (F3-R2): `ffc01d4` and `1578459` reproduce the v2 artifact exactly (pooled AUC, n,
  `taker_fills` 139768). HEAD `b0708df` on the same v2 inputs gives `taker_fills` 7959, matched positives
  4921, 0 qualifying months. The cause is code, not inputs: the panel sha256 is identical in both trees
  (`64dfe90d066f33e4…`).

## 2. v3 — ran with no test month

Artifact `var/rerun_1211b/anticipation_v3/copy_trade_anticipation_v3.json`:

- `schema` = `copy_trade_anticipation_v2` (hard-coded constant; not v3).
- `verdict` = `not_predictable`. The verdict rests on zero test months, so it is a vacuous label.
- `summary.monthly` = `[]`; `summary.pooled_n` = 0; `summary.pooled_auc`, `brier_skill`,
  `calibration_slope`, `calibration_intercept`, `top_decile_lift` = null.
- `dataset.positives` = 4921 (matched); `dataset.negatives` = 19633; `dataset.taker_fills` = 7959;
  `dataset.dropped_by_matching` = 3038.
- `diagnostics.fills_60s_nonzero_share`: positive 0.016866…, negative 5.09e-05.
- `inputs.events.sha256` = `sha256:9840adda…`; `inputs.membership.sha256` = `sha256:b47d4999…`;
  `panel.sha256_16` = `64dfe90d066f33e4`.

Why no month qualified: the v3 registration set `MIN_POSITIVES_DEFAULT` = 2,000 per month
(`backend/data/copy_trade/anticipate.py:100`). The floor came from v2, when the union cohort gave 64,787
positives. On the windowed cohort there are 4,921 positives in total, so no month reaches 2,000. The
registration also said "the only change is the input". That was wrong: the cohort definition changed too.

Monthly positives from the v4 registration's table (matched positives per UTC month, read from the v3
inputs): 2025-08 281, 2025-09 432, 2025-10 308, 2025-11 449, 2025-12 379, 2026-01 622, 2026-02 807,
2026-03 560, 2026-04 462, 2026-05 371; 2025-04 0, 2025-05 101, 2026-08 4, 2026-09 145.

The runner now reports `insufficient_data` for zero test months (commit `aaa8205`). The v3 artifact was
produced before that change and still says `not_predictable`.

## 3. v4 — registered, not run

- Registration: `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`. Positives floor 200 per
  month; expected qualifying months 10 (2025-08 … 2026-05); expected test months 6 (2025-12 … 2026-05);
  expected matched positives 4,671 in the qualifying months, 4,921 in total.
- The registration's expected values were computed from the v3 inputs before any v4 run.
- No v4 artifact exists under `var/factors/`. Checked: only `copy_trade_anticipation.json` and its note are
  present there.
- Owner decision, 2026-12-13: do not run v4; redesign the negative sampling first. The redesign is drafted
  in `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_DRAFT_2026-12-13.md` and is not registered.

## 4. Why v4 is not run: the timing artifact (diagnostic)

Everything in this section is **diagnostic, not a registered result**. Source: F3-R4 read-only analysis,
`/tmp/opencode/parallel/1211-2019/reports/F3-R4/results.json` and `ablation.json`. Probe run on the
windowed cohort with the v3 panel; the dataset counts match the v3 artifact (4921 / 19633).

Pooled walk-forward, six test months (2025-12 … 2026-05), `pooled_n` 15,754, positives 3,201,
negatives 12,553:

- `pooled_auc_walk_forward` = 0.95890 (replicated: 0.95890).
- Per-month AUC (`monthly[].auc`): 0.964, 0.955, 0.942, 0.981, 0.974, 0.965.

Univariate AUC (`univariate.<feature>.auc`; 0.5 = no ranking):

| Feature | AUC | Note |
|---|---:|---|
| `phase_code` | 0.8499 | Positives median 2 (in_play), negatives median 1 (pre_match); `PHASE_CODES` at `anticipate.py:72-78` |
| `time_to_kickoff_s` | 0.0381 | Inverted. Medians: positives −2634 s, negatives 397,832 s |
| `secs_since_cohort_fill` | 0.0805 | Null share 0.91 among negatives, 0.20 among positives |
| `trail_flow_300s` | 0.6774 | |
| `maker_share_token_30m` | 0.5367 | Null share 0.99 among negatives |
| `trail_flow_60s`, `fills_60s`, `price`, `price_delta_60s`, `spread_proxy` | 0.511, 0.511, 0.512, 0.542, 0.503 | Near chance |

Ablation (`ablation.json`, pooled AUC):

- All ten features: 0.9589.
- Without `phase_code` and `time_to_kickoff_s`: 0.6055 (monthly 0.547, 0.405, 0.692, 0.708, 0.607, 0.633).
- Without those two and `secs_since_cohort_fill`: 0.6002.

Sampling diagnostic (`sampling_diag`; keys are the label, 0 = negative, 1 = positive):

- Share of rows with a cohort fill on the token in the prior 30 min (`fills_prior_30m_gt0_share`):
  negatives 0.0061, positives 0.4003.
- Share with a taker fill on the token within 60 s forward, any role: negatives 0.0, positives 0.061.

Mechanism, as the probe reads the code:

- Negatives are uniform over each token's full observed print span (`anticipate.py:263-277` for the
  bounds and draw; span at `anticipate.py:626-628`). Most of that span is pre-match.
- Positives are cohort taker fills, mostly in play (`in_play` median code 2).
- So the phase and kickoff features separate "in play" from "anywhere in the token's life". The high AUC
  measures that split, not early anticipation of a fill.
- No feature uses the positive fill or later data. Per F3-R4, keys stop at `ts − 6`. This was not re-verified
  here.

Caveat on the timing features: `time_to_kickoff_s` and `phase_code` use **realised** kickoff and end times,
not scheduled times. Source: `scripts/copy_trade_anticipate.py:186-194` (reads `actual_kickoff_utc`,
`actual_end_utc`) and `backend/data/copy_trade/anticipate.py:530-537`. A live predictor could not know the
realised kickoff in advance.

Wallet concentration (`concentration.<month>`, `wallet_top_counts_test`):

- Top-3 wallet share of positives per test month: 2025-12 0.628, 2026-01 0.635, 2026-02 0.861,
  2026-03 0.836, 2026-04 0.887, 2026-05 0.914.
- One wallet (`0x2005d16a…`) has 1,627 of 3,201 test positives (about 51 %).
- `auc_model_excluding_top3_wallets_pos` = 0.9107 (`auc_model_excluding_top3_wallets_n` [5492, 1136]).
  The AUC stays high without the top three wallets, but the sample is still dominated by them.

Read-across to v2 (not tested): v2's pooled AUC 0.9033 uses the same feature set and the same negative
rule. It **likely** shares this timing artifact. It was not ablated, so this is a likelihood, not a finding.

## 5. Open items

- No scheduled-kickoff source has been verified (see the v5 draft, choice 4).
- Earlier docs are not yet marked superseded. The v2 and v3 registrations, and the v4 registration's
  "Resolved" section, need a one-line pointer to this record. That edit is outside this write set.
- Line references in older notes are stale. `MIN_POSITIVES_DEFAULT` is at `anticipate.py:100` in this
  worktree (F3-R2 notes say 93). `AUC_MONTHS_REQUIRED` is at `anticipate.py:109` (the v4 registration says
  102). Current spans are used throughout this document.
- The v4 registry entry (floor 200, schema `copy_trade_anticipation_v4`) is in the runner per the v4
  registration. It was not re-read for this record.

## Sources

- `/tmp/opencode/parallel/1211-2019/reports/F3-R2-notes.md` (v2 reproduction; `2572ac6`; v3 floor).
- `/tmp/opencode/parallel/1211-2019/reports/F3-R3-notes.md` and `F3-R3-count.py` (floors 100–2000 counts).
- `/tmp/opencode/parallel/1211-2019/reports/F3-R4-notes.md`, `F3-R4/results.json`, `F3-R4/ablation.json` (diagnostic).
- `/tmp/opencode/parallel/1211-2019/reports/v4probe/` (probe artifact and note; diagnostic).
- `/tmp/opencode/parallel/1211-2019/reports/RUN-B-compare.md` §7 (v3 run, 2026-12-12).
- `/tmp/opencode/parallel/1211-2019/reports/RUN-C.md` and `RUN-C-compare.md` (2026-12-13 runs at `aaa8205`; no
  anticipation run in RUN-C).
- `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`.
- `docs/DATA_REGISTER.md` (lifecycle and fixture-spine rows; see the v5 draft).

## v5 result (2026-12-13)

- Registered run of `copy_trade_anticipation_v5` (`docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md`).
  Verdict `not_predictable`: pooled AUC 0.5675 (below 0.60), Brier skill 0.0148, six test months.
- Full results, acceptance rule applied item by item, and the top-three-wallet secondary:
  `docs/COPY_TRADE_ANTICIPATION_V5_RESULTS_2026-12-13.md`.
- Historical simulation output only. Not a profitability or tradeability claim.
