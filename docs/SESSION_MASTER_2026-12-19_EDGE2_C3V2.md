# Session master — 2026-12-19 — edge2 (C3 v2 edge-power study): eight estimators, expanding window, two data defects

> Follows `docs/SESSION_MASTER_2026-12-19_C3_EDGE_MAP_AND_C4_SENSITIVITY.md` (next step 2: raise C3's power).
> Every number is simulation output on 2025 data, read-only, or a descriptive statistic. Nothing here says any policy,
> cell or market is or will be profitable. **No holdout reveal was spent**: no 2026 month was loaded
> (`common.check_months`), and `var/edge/holdout_ledger.jsonl` is untouched.

## Scope (owner decisions, in chat)

- `/parallel` run `1219-edge2`, children on `claude-agent/haiku#high` (owner override of the skill pin).
- Implement the proposal doc + data acquisition ("1+2") and every technique discussed:
  - pre-match: P1 match weighting, P2 CLV + pooled calibration, P3 outside sharp close, P4 calibrator choice;
  - in-play: I1 short-horizon markout CLV, I2 goal surprise, I3 Poisson fair price, I4 half-time drift.
- Expanding window: ≥ 3 training months, monthly step, 2025 kickoffs only.
- ESPN 2025 events from the existing cache (no network); football-data.co.uk CSVs downloaded once (owner accepted the
  private-use terms); fresh free Pinnacle for Aug–Dec 2025 searched for and **not found** → skipped.
- Flags: BH q = 0.10, ≥ 10 matches per cell (owner lowered from 30), stable = ≥ 3 qualifying months, ≥ 2/3 same sign.

## Landed (`1c87dca..`, pushed)

| Commit(s) | What |
|---|---|
| `d99ce7d`, `2e1cb1a`, `058c1a1` | `backend/data/challenge/edge2/` skeleton: frozen contracts, `common.py` helpers, test group `edge2` |
| `0246ff7`, `e0e0bd7`, `0c9af93` | `inputs.build_inputs` (tape → entries/tokens/1-min snapshots/scores); lifecycle plausibility gate; decided-market gate |
| `7c8582f`, `08183b6` | ESPN 2025 events from `var/raw/espn/summary`; football-data fetch, history, mapping (`team_codes.csv`) |
| `a79e0f5`, `d9098d7`, `f8f2bdb`, `9fb7012`, `add140f` | P1 weighting, P4 calibrators + Koning–Zijm test + grouped CV, P2 `clv_pooled`, P3 `outside_close` (+ F2 review fixes) |
| `d50a924`, `9b6d079`, `089a69e`, `582cb03`, `599fb18`, `1f27d55`, `c84f226` | I1 `inplay_markout`, I2 `goal_surprise`, I3 `poisson_cv`, I4 `halftime_drift` (+ F3 review fixes) |
| `9be3389`, `bb029cc` | `expanding.run_expanding` + `scripts/challenge_edge2.py`; only outcome-based estimands flagged |
| `5ca089d` + this commit | `docs/CHALLENGE_EDGE_MAP_V2_PROPOSAL_2026-12-19.md`, `docs/challenge/edge_map_v2_registration.json` (`status: proposed`) |
| `f135e82`, `db5dcb0` | DATA_REGISTER: `football_data_closes`, `edge2_outside_closes`, `edge2_events_2025`; lifecycle defect recorded |

**Verification:**

- **Gates:** `scripts/test_domains.sh --all --jobs auto` passed after wave 1, after wave 2, and on the final tree
  (data, indicators, engine, api, frontend, tooling; e2e skipped, no built app).
- **Review:** sharded (SEM, F1, F2, F3) plus re-reviews of the F2 and F3 fix diffs. Every blocker and major was fixed,
  with these exceptions:
  - SEM-004 (2024 training months) is intentional.
  - F3-003 (half-time drift is not an edge) is intentional; it is excluded from flags.
  - F2R-001 (duplicate outside quotes) is accepted: 0 duplicates in the real data.
- **Ledger:** `/tmp/opencode/parallel/1219-edge2/ledger.json`.

## Two data defects found (they change the sample)

1. **Lifecycle (`var/lifecycle/match_lifecycle.parquet`).** Of 874 matches kicking off in 2025 or earlier, 177 have
   end − kickoff outside 100–180 min (170 at 0 min, at impossible clock times; e.g. `epl-ars-ast-2025-01-18` kicks off
   2025-01-19 04:55 UTC). A further 8 have a kickoff date more than 1 day from the key date. Before 2025-04 almost
   every match fails: 2024-10, 2024-11 and 2025-02 have 0 plausible matches.
2. **Tape (`trader_tape_events`).** 73 of the 694 gated matches have a kickoff YES price ≥ 0.97, in 73/73 cases on the
   eventual winner, with trades at 0.999 hours before the recorded kickoff (`lal-sev-bar-2025-10-05`). Post-result
   prices are labelled `pre_match`. 62 of the 73 are in 2025-09/10.

**Handling.** edge2 excludes both: `inputs.lifecycle_plausibility` and `inputs.market_decided_keys`.

**Impact on earlier work.** C3 v1 (`edge_map.py`) and earlier 2025 copy-trade work did not exclude these matches.
Before the second gate, Betfair outside-close flags (+2 to +9¢ on 5–25¢ pre-match cells) all came from these matches;
after the gate none remain. The cause of either defect is not diagnosed. Trail learning committed.

## Results (run `var/challenge/edge2/4f81e82a8ae0/`, git `0c9af93`, 2 min 12 s, 1.0 GB peak)

**Sample.**

- **Months loaded** (after the gates): 2024-12, 2025-01, 2025-04, 2025-05, 2025-08..12.
- **Months scored:** 2025-05, 2025-08..12. 2025-05 trains on 29 matches.
- **Size:** 35–119 matches per scored month; 308k entries over the scored months.
- **Output:** 737 pooled rows, of which 639 are eligible and flaggable.

**Precision.** Median 95% CI half-width per eligible cell:

| Variant | Half-width | Assumption |
|---|---|---|
| `outside_close:betfair_exchange:identity` | ±0.33¢ | Betfair close calibrated |
| `clv_pooled:identity` | ±0.59¢ | Polymarket kickoff price calibrated |
| `outside_close:betfair_exchange:logistic` | ±0.76¢ | — |
| `inplay_markout:2m/5m/10m:identity` | ±0.8 / 1.0 / 1.4¢ | — |
| `clv_pooled:logistic`, `:beta` | ±1.8¢ | — |
| `settle_match` (no model) | ±5.1¢ | — |
| `settle_fill` (C3 v1 weighting) | ±7.7¢ | — |

- **Why `settle_match` is ±5.1¢.** The gates cut the sample, and these cells split each band further by timing. The
  ±2.9¢ pre-run estimate pooled timing within a band.
- **The precision claim.** Sub-1¢ precision exists only for the CLV-style estimands, under their calibration
  assumption. Fitting the calibration term costs about 3× the width.

**Calibrator choice (P4).** Out-of-sample log loss summed over 6 months and 3,556 kickoff tokens:

| Calibrator | Log loss |
|---|---|
| identity | **2009.7** |
| logistic | 2012.6 |
| beta | 2012.6 |
| spline | 2014.4 |

The raw kickoff price remains the best out-of-sample calibration. The Koning–Zijm p-values swing between about 1e-20
and 1.0 by month; they are treated as **numerically unreliable** (see Open items).

**Pre-match, 25–35¢ (C4's lever).**

- **`clv_pooled:identity`:** −0.5 to −1.3¢ per timing cell, with every interval below or just touching 0.
- **Betfair identity:** −0.9 to −1.3¢.
- **`settle_match`:** −2.3 to −5.4¢, wide.
- **Read.** At these prices, the average taker buy in the sample went in below the later market/close by about 1¢. No
  pre-match cell is flagged (BH) in any variant.

**In-play and model-based.**

- **Unlagged run:** 8 BH flags, all `*_selected_realised` from `poisson_cv` or `goal_surprise` (+5 to +38¢).
- **Lag sensitivity:** treating goals and cards as visible 60 s after the ESPN wallclock leaves 3 flags; at 300 s,
  **0 flags**, and the selected samples shrink 203 → 63 and 221 → 22 matches.
- **Read.** These signals rest on knowing the score before the market's last fill, i.e. event latency. They are **not
  candidates**. Outputs: `/tmp/opencode/parallel/1219-edge2/scratch/lag{60,300}/out/`.
- **I1 markout:** no flags.
- **I4 half-time drift:** +0.88¢ (95% CI +0.01 to +1.76¢, 93 matches), the scorer's YES price drifting up over the
  break. This is an efficiency test, not an edge, and is not flagged.

**Bottom line.** No candidate cell survives. The CLV-style estimators resolve the ~1¢ that C4 needs only if the kickoff
or outside close is taken as calibrated. With that assumption the 25–35¢ pre-match edge is slightly negative (about
−1¢ per share before the half-spread).

## Open items for the owner

1. **Data gates.** Confirm the lifecycle (100–180 min, ±1 day) and decided-market (0.97) gates, and decide whether to
   diagnose the two defects upstream. They also affect C3 v1 and 2025 copy-trade numbers.
2. **Registration.** `docs/challenge/edge_map_v2_registration.json` stays `proposed`. Register it, or amend it to drop
   the model-based in-play methods given their latency dependence.
3. **Known gaps (follow-ups):**
   - The run key omits the git sha, so a code change can overwrite a run directory; the manifest records the sha.
   - The pooled table drops the `clv`/`calib` split.
   - The Koning–Zijm test is singular when YES and NO tokens of the same match both enter.
   - Pinnacle outside-close cells are thin (median 17 matches, fresh only to 2025-07).
4. **C4.** If the calibrated-close assumption is acceptable, feed C4 an edge of about −1¢ at 25–35¢ with a ±0.6–1.8¢
   band, rather than a point estimate.

## Plan log rows

| Date | Change | Why | Evidence |
|---|---|---|---|
| 2026-12-19 | edge2 built; 8 estimators; expanding window | raise C3 power | this file |
| 2026-12-19 | lifecycle + decided-market gates | hindsight-contaminated 2025 rows | trail learning; register |
| 2026-12-19 | model-based in-play signals rejected | vanish at 300 s event lag | `scratch/lag300` |

**Start a fresh session for the next objective.**
