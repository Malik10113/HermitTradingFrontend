# Anticipation model — pre-registration v5 (2026-12-13)

> **Registered.** This document is pinned by sha256 in `scripts/copy_trade_anticipate.py` (`REGISTRY_V5`). The run
> happens only with this file's bytes as committed. Results are historical simulation output only: no
> profitability, tradeability or significance claim. Only ranking skill is read.

## Supersedes

- Predecessor: [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md)
  (git blob sha `a0312227601ee620e923cd8928c34baf0bc6366b`, `git hash-object`; sha256 `ecc3f3d2a7e6dababcbd2906466f685eb648df8ace479dc623da3378910a838b`).
  v4 was **never run as a registered study**. Reason, recorded in the design artifact and the findings record:
  v4 drew negatives uniformly over each token's whole observed print span, so the match phase (pre-match,
  in-play, post-match) separated the classes, and the in-play split carried most of the separation. See
  [`COPY_TRADE_ANTICIPATION_FINDINGS_2026-12-13.md`](COPY_TRADE_ANTICIPATION_FINDINGS_2026-12-13.md) §4 and the
  design draft [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_DRAFT_2026-12-13.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_DRAFT_2026-12-13.md),
  which this document replaces. The owner decided on 2026-12-13 not to run v4 and to redesign the negative
  sampling first.
- Earlier, unchanged: v2 (superseded, hindsight cohort) and v3 (vacuous verdict). See the findings record §§1–2.

## Disclosure

- v4 was not run. No `var/factors/copy_trade_anticipation_v4.json` exists and none is cited.
- Diagnostic probes of the v4 design, and any AUC they printed, are **diagnostic, not registered results**. They
  are not evidence for or against predictability and are not carried into this document.
- v2 and v3 are not cited as evidence, as in v4.

## Owner decisions (2026-12-13)

These are the owner's choices. They are recorded here as decisions, not as options.

1. **Negatives are phase-matched.** Each negative takes the lifecycle phase of the positive it is paired with
   (`pre_match`, `in_play`, `post_match`, or `unknown` when no kickoff is known for the token, from
   `match_lifecycle`; no nominal duration is substituted, AGENTS §5). Phase is used **only to choose where
   negatives are drawn**. It is not a model feature (see decision 4).
2. **No time-to-kickoff band.** Negatives are not matched on a band of time-to-kickoff.
3. **Same token as the positive**, as in v4. A negative is never drawn from another token of the same match.
4. **Feature list changed.** `phase_code` and `time_to_kickoff_s` are dropped from the model's feature list. Every
   other feature is unchanged.
5. **Wallet concentration.** The primary result is the pooled and monthly result, as before. A **secondary**
   result is reported with the top three wallets excluded, where "top three" is the three wallets with the most
   positives in each test month. They are excluded from that month's test rows; training is unchanged. The
   secondary result is fixed here and does not enter the verdict.
6. **Floor and month rule.** The positives floor of 200 per calendar month (UTC) and the "last six qualifying
   months" rule stay. Positives are unchanged by v5 (no cap), so the expected month set is the v4 set (see
   "Expected consequences"). The acceptance rule is unchanged from v4, including `insufficient_data` below six
   evaluated test months.
7. **Negatives per positive.** The target is 4, as in v4. If fewer than 4 eligible phase-matched negatives
   survive for a positive, the positive is kept with as many as exist (possibly zero). A positive with zero
   eligible negatives is kept as a positive and is counted in the distribution. The run reports the distribution
   of negatives per positive: the number of positives with 4, 3, 2, 1 and 0 negatives.

## Sampling design (stated plainly)

**Realised-time use.** Phase is computed from the **realised** (observed) kickoff and end-of-regular-time of
each match, the same lifecycle the v4 design used (`match_lifecycle`, `actual_kickoff_utc` and `actual_end_utc`).
A live predictor cannot know these in advance. v5 uses them in one place only: to decide the phase window from
which a negative is drawn, so that a negative and its positive share a phase. Phase is not a model input.
Consequence: the AUC measures how well public, causal features rank a taker fill above a same-token,
same-phase bucket with no cohort fill. It does not measure whether the phase itself is known in advance.

**Phase rule at the prediction instant.** For a bucket at second `t`, the instant is `t − 5 s` (`LEAD_SECONDS_DEFAULT`).
The phase of an instant `i` on a token with kickoff `K` and end `E` (both realised; either may be absent) is:

- `unknown` if `K` is absent;
- `pre_match` if `i < K`;
- `post_match` if `E` is present and `i > E` (and `i ≥ K`);
- `in_play` otherwise.

The same rule gives the positive's phase at its own instant. Both are computed from `K` and `E` on the token's
observed schedule.

**Negative window.** For a positive with phase `p` on token `τ`, the candidate seconds are the integer seconds
`t` in the token's print span `[min_ts + 6, max_ts]` (the first usable instant is `min_ts + 1`, as in v4) whose
instant `t − 5` has phase `p`. Each phase's set of instants is one interval, so the candidate set is one
interval `[a, b]` of whole seconds:

- `pre_match`: instants `≤ K − 1`;
- `in_play`: instants in `[K, E]` (or `[K, ∞)` when `E` is absent);
- `post_match`: instants in `[max(K, E + 1), ∞)`;
- `unknown`: all instants, when `K` is absent.

**Draw.** The four draws per positive are uniform over `[a, b]`. The seed is `20261209`
(`SEED_DEFAULT`, `numpy.random.default_rng`), drawn once as a `(positives × 4)` uniform array in the order of the
positives sorted by `(token_id, timestamp, wallet)`. An empty window gives zero eligible draws for that positive.

**Eligibility.** A drawn bucket is kept only if (a) it is not within 60 s of any cohort fill on its token, before
or after it, and (b) no cohort fill lies inside its own 5 s prediction window. These are the v4 rules, unchanged.
A dropped draw is **dropped, never replaced**. The number of kept negatives per positive is therefore 0 to 4.

**Positives.** Unchanged from v4: a taker fill with no other cohort fill on the token in the preceding 60 s. The
positives do not depend on the sampler.

## Features and model

- **Feature list (8):** `trail_flow_60s`, `trail_flow_300s`, `secs_since_cohort_fill`, `fills_60s`, `price`,
  `price_delta_60s`, `spread_proxy`, `maker_share_token_30m`. The removed features are `phase_code` and
  `time_to_kickoff_s` (decision 4). Their definitions are otherwise as in v4.
- **Prediction instant:** `fill_ts − 5 s`. The tape is whole-second, so "5 s before" is one to five seconds before.
- **Model:** L2 logistic regression, `C = 1.0`, 200 iterations. Missing features are set to the training-fold
  median before standardisation (never a fabricated zero). The median and the standardisation are training-fold
  statistics applied unchanged to the test fold.
- **Walk-forward:** each test month trains on every earlier present month, including months below the floor.
  A test month never trains a later one.

## Test months and secondary result

- **Test months:** the last six calendar months that clear the 200-positives floor (after matching, UTC).
- **Primary:** all test rows of the month (positives and their paired negatives). Pooled AUC, Brier skill,
  calibration intercept and slope, top-decile lift, per-month AUC, `n` and positives.
- **Secondary (`secondary_excluding_top3`):** for each test month, the three wallets with the most positives in
  that month, ranked by positive count, with ties broken by ascending wallet address. Those wallets' positives
  and the negatives paired with them are removed from that month's **test** rows. Training is unchanged. The
  artifact reports, per month, the excluded wallets (address and positive count), `n`, `positives` and AUC, and
  the pooled AUC over the remaining test rows. The secondary result does not enter the verdict.
- A negative inherits its paired positive's wallet (`pair_wallet`) for the purpose of the secondary exclusion.
  Negatives have no wallet of their own.

## Acceptance rule (unchanged from v4)

- **Verdict `predictable`:** pooled AUC ≥ 0.60 **and** Brier skill > 0 **and** ≥ 4 of 6 test months with AUC ≥ 0.55.
- **Verdict `not_predictable`:** six evaluated test months, and the rule above is not met.
- **Verdict `insufficient_data`:** fewer than six evaluated test months, zero included. No AUC, Brier or acceptance
  decision is computed or reported for the verdict. The count is stated in `verdict_reason`.
- The verdict uses the **primary** result only.

## Inputs

Identical to the v4 pins (`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`, "Inputs"), copied with their
sha256 and row counts. Not re-hashed in this document; the runner records the sha256 of each input it reads.

| Input | Path | sha256 |
|---|---|---|
| Copy-trade panel | `var/rerun_1211b/research/copy_trade_panel.parquet` | `sha256:64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` (1,361,013 rows) |
| Trader tape events | `var/factors/trader_tape_events.parquet` | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` (15,582,910 rows) |
| Cohort membership | `var/factors/walkforward_consistency.json` | `sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` (121,549 bytes) |
| This registration | `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md` | not available: self-referential; pinned by sha256 in the runner's `REGISTRY_V5` |

- The panel is not rebuilt for v5. The run's code `master` commit SHA is recorded in the artifact, as in v4.

## Outputs

- Artifact: `var/factors/copy_trade_anticipation_v5.json`. The v2, v3 and v4 artifacts are not touched.
- Note: `var/factors/copy_trade_anticipation_v5_note.md`, rendered from the artifact alone. It carries the
  disclosure above and the expected-consequence check.
- Schema: `copy_trade_anticipation_v5`. Default `--out` and `--note` are the two paths above.
- The artifact additionally records:
  - `dataset.features`: the feature list actually used;
  - `sampling`: per-class phase counts (positives and negatives, with `unknown`, `pre_match`, `in_play`,
    `post_match`), the distribution of kept negatives per positive (keys `4`, `3`, `2`, `1`, `0`), the number of
    positives with zero negatives, draws, draws with an empty phase window, draws removed by the 60 s and 5 s
    rules, and a count of negatives whose phase differs from their positive's phase (required to be 0);
  - `secondary_excluding_top3`: the block described above.
- Verdict values: `predictable`, `not_predictable`, `insufficient_data`.

## Expected consequences

Stated before the run; the run is checked against them.

- **Positives.** Unchanged from v4. Matched positives in the 14 present months: 4,921. Qualifying months at
  floor 200: **10** (2025-08 … 2026-05; 4,671 positives in those months). Expected test months, the last six
  qualifying months: **2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05**. These are the v4 expected values,
  carried over; the run must still check them.
- **Negatives.** The count is bounded above by 4 × positives, so at most 4 × 4,921 = 19,684 for the 14 present
  months. The realised count depends on the phase windows and the exclusions and is reported by the run, not
  asserted here. The negatives-per-positive distribution and the per-phase counts are reported.
- **Re-check rule.** If the run's qualifying or test months differ from the list above, the run is not read as
  a v5 result until the difference is explained in the artifact note.
- **Insufficient data.** If fewer than six test months are evaluated, the verdict is `insufficient_data`.

## Caveats

- Monthly wallet counts among qualifying positives are small (11–21 per month). Monthly AUC is noisy. The
  secondary result with the top three wallets excluded tests how much of the pooled result rests on those wallets.
- Case-control probabilities are not calibrated. AUC and lift are the primary statistics.
- The phase windows use realised kickoff and end times (see "Sampling design"). The result is conditional on the
  realised phase, not a claim that the phase is known in advance.
- Fills inside a burst remain out of scope, as in v2 to v4.
- The cohort was selected with hindsight over the same tape, so the wallet set is not an out-of-sample population
  even though the monthly split is.
- Results are historical simulation output only. They imply no profitability and no tradeability.
