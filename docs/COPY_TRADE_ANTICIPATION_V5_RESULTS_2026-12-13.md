# Copy-trade anticipation — v5 results (2026-12-13)

> Registered run of `copy_trade_anticipation_v5`. Historical simulation output only. The ranking statistics
> below describe a case-control sample; they are not calibrated probabilities. Nothing here says a strategy is
> profitable, tradeable or should be traded. No order was placed and no fund moved.

Artifact: `var/factors/copy_trade_anticipation_v5.json` (schema `copy_trade_anticipation_v5`), with note
`var/factors/copy_trade_anticipation_v5_note.md`. Both are generated, gitignored and read-only for this document.
Every figure below is read from the artifact (derived values are marked).

## Question

Can a cohort A taker fill be ranked above a same-token bucket with no cohort fill, using only public state
strictly before the prediction instant (`fill_ts − 5 s`)?

## Verdict

**`not_predictable`.** Pooled out-of-fold AUC 0.5675 is below the 0.60 bar. Brier skill (0.0148) is positive
and four of six test months clear AUC 0.55, but the verdict rule needs all three conditions (see "Acceptance rule").

## Context

- **v2 — superseded.** Its cohort was a hindsight union over every variant and month (fixed at `2572ac6`).
  Its `predictable` label is not a result. See `docs/COPY_TRADE_ANTICIPATION_FINDINGS_2026-12-13.md` §1.
- **v3 — no test month.** The floor of 2,000 positives per month was never reached on the windowed cohort, so the
  verdict is vacuous. See the findings record §2.
- **v4 — registered, not run.** Its negatives were drawn uniformly over each token's whole print span, so the
  match phase separated the classes. A read-only diagnostic of the v4 design gave pooled AUC 0.9589 with the
  timing features and 0.6055 without `phase_code` and `time_to_kickoff_s`. These are diagnostic figures, not
  results, and they are not compared with v5 here. See the findings record §4 and
  `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md`.
- **v5** draws negatives from the realised lifecycle phase of their positive (sampling only). Phase is not a model
  feature.

## Registration and provenance

| Item | Value (as recorded) |
|---|---|
| Pre-registration | `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md` |
| Registration sha256 | `c964129f48d975c261dec784276c12d76f0de7f695d8abbf0a680d7f7d98ad77` (artifact `preregistration.sha256`; equals the `REGISTRY_V5` pin in `scripts/copy_trade_anticipate.py` and the file bytes in this checkout) |
| Code | `93a4fbe` (the commit named in the run brief; the artifact JSON carries no git SHA field) |
| Command | `uv run python scripts/copy_trade_anticipate.py --prereg docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md` |
| Run cost | wall 5.61 s; peak RSS 1,351,484 kB (≈1.35 GB); exit 0 |

Inputs (sha256 as recorded in the artifact `inputs` and `panel` blocks):

| Input | Path | sha256 |
|---|---|---|
| Copy-trade panel | `var/research/copy_trade_panel.parquet` | `sha256:64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` |
| Trader tape events | `var/factors/trader_tape_events.parquet` | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` |
| Cohort membership | `var/factors/walkforward_consistency.json` | `sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` |

The pre-registration names the panel as `var/rerun_1211b/research/copy_trade_panel.parquet`. The artifact
records `var/research/copy_trade_panel.parquet`. The sha256 prefix of the `var/research` copy was checked here
and matches (`64dfe90d066f33e4`); the `var/rerun_1211b` copy was not hashed.

## Dataset and sampling

| Quantity | Value |
|---|---|
| Taker fills before matching | 7,959 |
| Dropped by the 60 s matching rule | 3,038 |
| Matched positives (= positives kept) | 4,921 |
| Negative draws | 19,684 |
| Draws removed by the 60 s and 5 s rules | 2,551 |
| Negatives kept | 17,133 |
| Draws without a phase window | 0 |
| Negative–positive phase mismatches | 0 (required 0) |
| Positives with zero negatives (kept, counted) | 67 |
| Fills-in-60 s non-zero share, positive / negative | 0.01687 / 0.00333 |

Negatives per positive (number of positives with that count):

| Negatives | 4 | 3 | 2 | 1 | 0 |
|---|---:|---:|---:|---:|---:|
| Positives | 3,382 | 854 | 425 | 193 | 67 |

Phase counts (realised lifecycle phase, sampling only):

| Class | unknown | pre_match | in_play | post_match | Total |
|---|---:|---:|---:|---:|---:|
| Positives | 24 | 1,399 | 3,474 | 24 | 4,921 |
| Negatives | 94 | 5,590 | 11,354 | 95 | 17,133 |

Features (eight, fixed L2 logistic; `phase_code` and `time_to_kickoff_s` dropped):
`trail_flow_60s`, `trail_flow_300s`, `secs_since_cohort_fill`, `fills_60s`, `price`, `price_delta_60s`,
`spread_proxy`, `maker_share_token_30m`. A missing feature is set to the training-fold median; no test-fold
information is used and a null is never set to zero.

## Walk-forward results

Test months are the last six qualifying months, as pre-registered. Each month trains on every earlier month.
Expected and evaluated test months match: 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05.

| Month | AUC | n | Positives | Negatives (derived: n − positives) |
|---|---:|---:|---:|---:|
| 2025-12 | 0.5313 | 1,946 | 379 | 1,567 |
| 2026-01 | 0.6041 | 2,679 | 622 | 2,057 |
| 2026-02 | 0.5760 | 3,467 | 807 | 2,660 |
| 2026-03 | 0.5497 | 2,329 | 560 | 1,769 |
| 2026-04 | 0.5540 | 1,753 | 462 | 1,291 |
| 2026-05 | 0.5751 | 1,524 | 371 | 1,153 |

Pooled (all six test months): AUC **0.5675**; `pooled_n` 13,698; positives 3,201 and negatives 10,497
(derived sums); Brier skill **0.01478**; calibration slope 0.854 and intercept −0.237; top-decile lift 1.5805.

Brier skill and calibration describe the sampled set and are not calibrated probabilities.

## Acceptance rule (applied item by item)

Rule (pre-registration, "Acceptance rule"): verdict `predictable` requires all three of: pooled AUC ≥ 0.60,
Brier skill > 0, and ≥ 4 of 6 test months with AUC ≥ 0.55.

| Condition | Value | Result |
|---|---|---|
| Pooled AUC ≥ 0.60 | 0.5675 | **Not met** |
| Brier skill > 0 | 0.01478 | Met |
| ≥ 4 of 6 months with AUC ≥ 0.55 | 4 (2026-01 0.6041, 2026-02 0.5760, 2026-04 0.5540, 2026-05 0.5751) | Met |

Month count, stated exactly: the four months with AUC ≥ 0.55 are 2026-01, 2026-02, 2026-04 and 2026-05. Two
months fall short: 2025-12 (0.5313) and 2026-03 (0.5497). The artifact note rounds 2026-03 to 0.550, but its
unrounded value is strictly below 0.55.

Result: the pooled AUC condition fails, so the verdict is `not_predictable`. The artifact's `verdict` field
reads `not_predictable`, consistent with this reading. The Brier and monthly conditions were met but do not
change the verdict.

## Secondary: top three wallets excluded per test month

Not part of the verdict. For each test month the three wallets with the most positives that month (ties by
ascending address) are excluded, with their positives and paired negatives, from that month's test rows only.
Training is unchanged.

| Month | Excluded wallets (positives in month) | n | Positives | AUC |
|---|---|---:|---:|---:|
| 2025-12 | `0xcef7546f9069ecd6a05f7c1ad04c92b0f851e7d7` (127), `0xf699a6477fa8e385987f8ae6a3657b2e106107e1` (82), `0xb0d7480a7a75026ec76dd92ac382bd66dda2f9fa` (29) | 777 | 141 | 0.5180 |
| 2026-01 | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` (216), `0xf699a6477fa8e385987f8ae6a3657b2e106107e1` (111), `0x37e053beabee77acc15e641dfe8e395b2b2d024e` (68) | 1,073 | 227 | 0.5560 |
| 2026-02 | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` (542), `0x5e10bea5b234d7d8f992c6044986c23da35570f4` (81), `0x37e053beabee77acc15e641dfe8e395b2b2d024e` (72) | 536 | 112 | 0.5686 |
| 2026-03 | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` (265), `0x1d949489f736378cbde40db18c093c5cff459100` (183), `0xdbb9b3616f733e19278d1ca6f3207a8344b5ed8d` (20) | 416 | 92 | 0.5549 |
| 2026-04 | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` (318), `0x1d949489f736378cbde40db18c093c5cff459100` (62), `0x57cd939930fd119067ca9dc42b22b3e15708a0fb` (30) | 210 | 52 | 0.6772 |
| 2026-05 | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` (287), `0x51790f3d3da964230930768aa5c6c9a13ba12b29` (33), `0x6c743aafd813475986dcd930f380a1f50901bd4e` (19) | 130 | 32 | 0.5171 |

Secondary pooled AUC over the remaining test rows: **0.5566** over 3,142 scored rows (656 positives, derived).

Concentration (derived from the table above and the monthly positives): the excluded wallets hold 238 of 379
positives in 2025-12, 395 of 622 in 2026-01, 695 of 807 in 2026-02, 468 of 560 in 2026-03, 410 of 462 in
2026-04 and 339 of 371 in 2026-05. Wallet `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` is among the excluded
wallets in five of six months. Excluding the top three removes most of the positives in each test month, so the
secondary AUC rests on a much smaller set. Monthly secondary n ranges from 130 to 1,073.

## Caveats

- The number of wallets per month is small, and monthly AUC is noisy. The pre-registration reports 11–21 wallets
  per month among qualifying positives; that count was not recomputed here.
- Phase matching uses realised kickoff and end times for sampling only. The result is conditional on realised
  phase and does not show that phase is known in advance.
- The cohort was selected with hindsight over the same tape. The wallet set is therefore not an out-of-sample
  population, even though the monthly split is.
- Positives are cohort A taker fills with no other cohort fill on the token in the preceding 60 s. Fills inside a
  burst are out of scope.
- The tape is whole-second, so "5 s before" means one to five seconds before the fill.
- No fee, slippage or market impact is modelled. A positive ranking result would not establish that acting on
  it is profitable; any costed evaluation is a separate, later registration.
- The v4 diagnostic probe is not a result and is not used as one here.
- This document makes no claim that cohort trades can or cannot be traded on.
