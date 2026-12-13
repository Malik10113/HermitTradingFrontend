Superseded by the registered v5: docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md
# Anticipation model — pre-registration v5 (DRAFT)

> **DRAFT — not registered; no run; owner must fix every open choice.** This file is a design draft. It
> fixes nothing, pins no input, and produces no number. Every choice in §3 is open. The owner decides each
> one, and only then is the document registered (with a sha256 pin and a runner registry entry). Results
> will be historical simulation output only. Not a profitability, tradeability or significance claim.

## Supersedes (on registration)

- Predecessor: [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md).
  v4 was **never run** as a registered study. The owner decided on 2026-12-13 not to run it and to redesign
  the negative sampling first. Why: [`COPY_TRADE_ANTICIPATION_FINDINGS_2026-12-13.md`](COPY_TRADE_ANTICIPATION_FINDINGS_2026-12-13.md) §4.
- Earlier: v2 (superseded, hindsight cohort) and v3 (vacuous verdict). See the findings record §§1–2.

## Why a v5 is being drafted

The v4 design separates "cohort taker fill during play" from "uniform bucket over the token's whole life".
Negatives are drawn uniformly over each token's full observed print span (`backend/data/copy_trade/anticipate.py:263-277`,
span at `:626-628`). Positives are fills, mostly in play. A diagnostic probe gives pooled AUC 0.9589 with the
timing features and 0.6055 without `phase_code` and `time_to_kickoff_s`. The probe is **diagnostic, not a
registered result**. The high AUC mostly measures the in-play split. v5 changes only the negative sampling, so
that the question asked is about anticipation within a matched state.

## Carried from v4 unchanged

Everything in v4 is kept unless listed in §3 or §5. Quoted rules, with current spans in this worktree:

- **Question:** can a Cohort A taker fill be ranked above a same-token bucket with no cohort fill, using only
  public state strictly before the prediction instant (`fill_ts − 5 s`)?
- **Prediction instant:** `LEAD_SECONDS_DEFAULT` = 5 (`anticipate.py:103`). The tape is whole-second, so "5 s
  before" is one to five seconds before the fill.
- **Feature list (10):** `trail_flow_60s`, `trail_flow_300s`, `secs_since_cohort_fill`, `fills_60s`, `price`,
  `price_delta_60s`, `phase_code`, `time_to_kickoff_s`, `spread_proxy`, `maker_share_token_30m`
  (`anticipate.py:56`, FEATURES). Whether two of these stay is a choice (§3.4).
- **Model:** L2 logistic regression, `C = 1.0`, 200 iterations. Missing features are set to the training-fold
  median before standardisation (never a fabricated zero). The median is a training-fold statistic applied
  unchanged to the test fold.
- **Positive rule:** a matched positive is a cohort taker fill with no other cohort fill on the token in the
  preceding `EXCLUSION_SECONDS` = 60 s (`anticipate.py:550`, `_matched_positives`). It takes no seed.
- **Seed:** `SEED_DEFAULT` = 20261209 (`anticipate.py:101`).
- **Negative ratio:** `NEGATIVES_DEFAULT` = 4 (`anticipate.py:102`), i.e. 1:4. This may change only through §3.
- **Negative exclusion:** a bucket within 60 s of any cohort fill on its token, before or after it, is dropped
  rather than replaced; a bucket inside its own 5 s prediction window is dropped as well.
- **Walk-forward:** each test month trains on every earlier present month. A month below the positives floor
  is not tested, but every later test month trains on it.
- **Statistics:** pooled AUC, Brier skill, calibration intercept and slope, top-decile lift, per-month AUC,
  `n` and positives. Probabilities are case-control and are not calibrated; AUC and lift are primary.
- **Acceptance rule (verdict `predictable`):** pooled AUC ≥ `AUC_ACCEPT` = 0.60 **and** Brier skill > 0 **and**
  ≥ `AUC_MONTHS_REQUIRED` = 4 of 6 test months with AUC ≥ `AUC_MONTH` = 0.55 (`anticipate.py:107-109`).
- **Verdict `insufficient_data`:** fewer than six evaluated test months, zero included. No AUC, Brier or
  acceptance decision is computed or reported (v4 "Resolved before the run", item 5).
- **Diagnostics:** the share of rows with `fills_60s > 0` per class, `not available` for an empty class.
- **Floor and months:** positives floor 200 per calendar month (UTC), after matching; test months = the last six
  qualifying months. (See §5 for the re-check that resampling requires.)

## Inputs

Copied from v4, unchanged, with their sha256 from `COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md`
("Inputs"). Not re-hashed for this draft.

| Input | Path | sha256 |
|---|---|---|
| Copy-trade panel | `var/rerun_1211b/research/copy_trade_panel.parquet` | `sha256:64dfe90d066f33e4ee3c2b2d9d40f1aa8c2187254b8a446e96c5e85a85f6beaf` (1,361,013 rows) |
| Trader tape events | `var/factors/trader_tape_events.parquet` | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` |
| Cohort membership | `var/factors/walkforward_consistency.json` | `sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63` |

The panel is not rebuilt for v5. Code commit at run time is recorded in the artifact, as in v4.

## 3. Open design choices (owner decides; none is chosen here)

Each choice lists what it changes. The draft proposes no default. Where a number is needed, it is left blank.

1. **Negatives matched on match phase.** Options:
   (a) in-play buckets only (negatives and positives both drawn from in-play time);
   (b) phase-matched: each negative takes the phase of the positive it is paired with (pre-match, in-play,
   post-match), with the phase counts per class stated.
   Effect: targets the in-play vs whole-life split that the probe identified. Under (a), most rows of both
   classes fall in one phase, so `phase_code` would carry little signal. Whether that is the intended test is
   the owner's call; the draft does not assume it.

2. **Negatives matched on time-to-kickoff band.** Options: none, or a band of width W seconds around each
   positive's time-to-kickoff. **W is not chosen.** Also state how bands are cut when a match has no kickoff
   (`phase = unknown`; no nominal duration is substituted, per AGENTS.md §5).

3. **Negative token scope.** Options: (a) same token and same market as the positive (current v4 behaviour is
   same token); (b) any token of the same match. The choice changes which price path the negative sees.

4. **Realised vs scheduled timing features.** `time_to_kickoff_s` and `phase_code` currently use realised
   kickoff and end times (`scripts/copy_trade_anticipate.py:186-194`; `anticipate.py:530-537`). A live predictor
   cannot know these in advance. Options:
   (a) drop `phase_code` and `time_to_kickoff_s`, and say so as a changed feature list;
   (b) replace them with scheduled kickoff, which needs a source that is **not verified to exist**.
   What exists, as checked in this draft:
   - `var/lifecycle/match_lifecycle.parquet` has 1,880 rows and columns `match_key`, `actual_kickoff_utc`,
     `actual_end_utc`, `source`, `precision`, `lifecycle_version`. It holds **observed** times only. It has no
     scheduled-kickoff column. (The brief's suggestion that the ESPN schedule is in this file is incorrect.)
   - `docs/DATA_REGISTER.md` lists `espn_fixture_map` (`../FundedBetBacktesting/data/events/fixture_map.parquet`,
     "ESPN fixture spine (match_key to event id)"). Whether it carries a scheduled time is **not verified**. It
     sits in the sibling repo, which this draft did not open. It must be checked and registered before a
     scheduled feature can be used.
   - `docs/BRIEF.md` (around line 157) says the observed kickoff is used, not the scheduled `kickoff_utc`.
     Option (b) would reverse that for this study and needs the owner's decision.

5. **Wallet concentration.** Top-three wallets hold 63–91 % of positives per test month in the v4 probe
   (diagnostic). Options: (a) cap positives per wallet per month at a value to be chosen; (b) report pooled and
   per-month AUC with the top N wallets excluded, N to be chosen and stated before the run; (c) both. Any cap
   changes the positives count, which re-opens §5.

6. **Floor and month rule after resampling.** The positives floor (200) and the "last six qualifying months" rule
   stay as in v4. Their re-check is in §5. The owner confirms whether the floor and rule still apply if §3.5 is
   chosen.

7. **Negatives per positive.** The 1:4 ratio is kept by default. If §3.1 or §3.2 makes a 1:4 draw impossible for
   some positives, the owner chooses: fewer negatives for those positives, or drop the positive. Options are
   stated, not chosen here.

## 4. Acceptance rule

Stays as v4 unless the owner changes it. The draft does not change the thresholds (0.60, 0.55, 4 of 6, Brier skill
> 0, six test months). Any change is a new choice, listed here, and is not implied by this draft.

## 5. Expected consequences (to re-check after resampling)

- **Positives.** The matched positives do not depend on the negative sampler (`_matched_positives` takes no seed).
  If §3.5 is not chosen, the per-month positives are unchanged from v4: total 4,921; 10 qualifying months at floor
  200 (2025-08 … 2026-05); expected test months 2025-12 … 2026-05. These are the v4 expected values, carried over;
  the run would still have to check them.
- **Negatives.** Not available. The count depends on the choices in §3.1–3.3 and 3.7 and cannot be computed until
  they are fixed. The run must report the negative count per month and per class, and the phase and wallet
  counts, so the owner can see what the matching did.
- **Re-check rule.** If the run's qualifying months or test months differ from the list above, the run is not read
  as a v5 result until the difference is explained in the artifact note.
- **Insufficient data.** If fewer than six test months qualify, the verdict is `insufficient_data` (§"Carried").

## Outputs (planned, on registration only)

- Artifact: `var/factors/copy_trade_anticipation_v5.json` (new path; v2, v3 and v4 artifacts not touched).
- Note: `var/factors/copy_trade_anticipation_v5_note.md`, rendered from the artifact alone. It must carry the
  disclosure that v4 was not run and that the probe numbers are diagnostic.
- Schema: `copy_trade_anticipation_v5`. A new registry entry is needed in `scripts/copy_trade_anticipate.py`,
  with the registration's sha256, floor and default `--out`/`--note`. Not written in this draft.
- Verdict values: `predictable`, `not_predictable`, `insufficient_data`.

## Caveats carried from v4

- Monthly wallet counts among qualifying positives are small (11–21 per month). Monthly AUC is noisy.
- Results are historical simulation output only. They imply no profitability and no tradeability. Only ranking and
  skill are read.
- Fills inside a burst remain out of scope.
- The cohort was selected with hindsight over the same tape, so the wallet set is not an out-of-sample population
  even though the monthly split is.

## Not decided here

Every item in §3. Also: whether this draft is registered at all; the band widths (§3.2); the wallet cap or N (§3.5);
the scheduled-kickoff source (§3.4); the negative-matching rule (§3.1, §3.3). The owner must fix each one in writing
before any v5 run.
