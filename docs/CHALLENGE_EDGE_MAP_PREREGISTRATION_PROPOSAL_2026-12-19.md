# Edge map (C3) — pre-registration PROPOSAL (2026-12-19)

> **PROPOSED — NOT REGISTERED. No reveal has been spent.** This is a dated version of
> `docs/CHALLENGE_EDGE_MAP_PREREGISTRATION_DRAFT_2026-12-18.md`. The draft is unchanged.
> Every **TBD by owner** field in the draft is filled below with a value marked
> `PROPOSED (orchestrator, 2026-12-19)` and a one-line reason. These fills are proposals, not decisions.
>
> **Machine-readable source of truth:** `docs/challenge/edge_map_registration.json`. Its `status` is `proposed`.
> The owner registers this file by changing `status` to `registered` and adding a date. After that, any change
> needs a new dated version of this document, not an edit.
>
> Nothing here is a result. Nothing here says a bucket is or will be profitable, tradeable, or allowed by any
> firm. The check months have not been computed.

## Question

Across football moneyline markets on Polymarket, does any bucket show a realised win rate above the
entry price after fee and half-spread? If so, does it hold on later months, and how stable is it month
to month?

This is the C3 component in `docs/SESSION_MASTER_2026-12-18_CHALLENGE_PIVOT.md`. The prior evidence is
null or mixed. Pre-match soccer prices sit about 0.7¢ from sharp closing lines, and the taker fee is
1.25¢ a share at 50¢ (REPORT.md, "Sports prices" section). The one new residual, +0.64¢, is third-party and not
out of sample (same section).

## Datasets (DATA_REGISTER ids)

| Use | Dataset id | Notes |
|---|---|---|
| Entry prices, fills, volume | `polymarket_football_tape` | Fills at YES-normalised prices with USD notional. **No fee column in the tape** (recon, see Amendments). The fee is taken from the published formula. |
| Outcome and settlement | `polymarket_results_markets`, `polymarket_events` | `polymarket_events` has no recorded upstream source; owner to confirm (DATA_REGISTER). |
| Market-to-match map | `polymarket_sii_markets`, `espn_fixture_map` | Token and event mapping. |
| Kickoff and phase | `trader_tape_events` (columns `phase`, `time_to_kickoff_s`, `actual_kickoff_utc`) | The tape builder derives these from `match_lifecycle` (DATA_REGISTER, `trader_tape_events` row: "Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement"). A missing lifecycle row means `phase = unknown`: excluded from phase-based buckets, never given a nominal kickoff. (docs-007) |
| In-play minute and score state | `espn_match_events` | ESPN terms: personal research use only; outputs stay internal. **Score state not available for 2025 (ESPN match events are 2026-only). In-play score state is dropped from v1.** |
| Liquidity and book depth | `polymarket_orderbooks_compact` | L2 store covers 2026-01-01..2026-10-21. **No L2 for 2025.** Liquidity uses the trailing tape notional (see Buckets), not the book. |

**Tape coverage (DATA_REGISTER, `edge_layers` note, measured 2026-12-15).** 23 tape months from 2024-08 to
2026-10, with none in 2025-06, 2025-07, 2026-06 or 2026-07. For 2025 that is 10 of 12 months: 2025-01 to 2025-05
and 2025-08 to 2025-12 are present. **2025-06 and 2025-07 are treated as missing:** no entries from them are
estimated, and nothing is interpolated or filled from neighbouring months. The treatment of matches that depend on
those months is in Split.

**Kickoff provenance.** 2026 kickoffs come from ESPN summary `keyEvents` wallclock. Pre-2026 lifecycle rows are
backfilled through the ESPN scoreboard API (DATA_REGISTER, `espn_match_lifecycle`). Recorded figures for 2025
kickoffs are in Amendments; they are not estimated here.

## Estimand

For a bucket `b`, with entries `i` in `b`:

- `win_i` is 1 if the bought token settles at $1, else 0 (settlement from the mapped results table).
- `fill_i = price_i`, the entry price of the bought token. The primary adds no spread: a taker BUY already crosses the spread (Known limits). The half-spread sensitivity is an extra friction (Metrics, item 3), not a spread charge (docs-004).
- `fee_i` is the per-share taker fee, `fee_rate × p × (1 − p)`. The fee multiplier is 1 (owner decision
  2026-12-19: 1× only, no 2× sensitivity).

> **edge_b = mean(win_i) − mean(fill_i) − mean(fee_i) − h**, in probability units (per share). `h` is 0 in the primary and 0.005 in the `half_spread_0005` sensitivity, where it lowers edge.

Buys only in this draft. Short NO positions are a separate estimand and are not pre-registered here.
The estimand is measured per share, not per dollar. A per-dollar variant needs its own owner decision.

**Proposed entry definition (PROPOSED (orchestrator, 2026-12-19)).** Entries are taker BUY fills only. The token bought
is YES or NO. The price of the bought token is `price_yes` (YES) or `1 − price_yes` (NO). The outcome is
`yes_settlement` (YES) or `1 − yes_settlement` (NO). Reason: C4 policies are market (taker) buys.

## Buckets

| Dimension | Definition | Cut points |
|---|---|---|
| Price band | Fill price in the bucket, `[lo, hi)` | **PROPOSED (orchestrator, 2026-12-19):** edges 0.05, 0.15, 0.25, 0.35, 0.50, 0.65, 0.75, 0.85, 0.95. Reason: brackets C4 prices of 30¢ and 84¢ and FP's ≤85¢ cap. Prices outside [0.05, 0.95) are excluded and counted. |
| Minutes to kickoff | Entry time minus observed kickoff: `time_to_kickoff_s` on `trader_tape_events`, built from `match_lifecycle` and `actual_kickoff_utc` (see Known limits) | **PROPOSED (orchestrator, 2026-12-19):** pre-match edges 0, 15, 60, 360, 1440, inf minutes → labels `pre:0-15`, `pre:15-60`, `pre:60-360`, `pre:360-1440`, `pre:1440+`. Reason: a fixed set of horizons chosen before any result. |
| In-play state | Minute bin after kickoff; pre-match is its own level | **PROPOSED (orchestrator, 2026-12-19):** in-play edges 0, 30, 60, inf minutes → `inplay:0-30`, `inplay:30-60`, `inplay:60+`. **Score state dropped from v1:** not available for 2025 (0 rows in 2025). Reason: a bucket cannot be estimated from data that does not exist for the estimate split. |
| League | Competition from the tape's league code | **PROPOSED (orchestrator, 2026-12-19):** one level per league code. Exploratory, one-way table, separate BH family. |
| Liquidity | Trailing 1 h USD notional on the same token before the fill (fill itself excluded) | **PROPOSED (orchestrator, 2026-12-19):** edges 0, 1000, 10000, inf USD → `liq:<1k`, `liq:1k-10k`, `liq:10k+`; null → `liq:unknown`. Reason: fixed before any result is seen. Exploratory, one-way table. |

**Primary family (PROPOSED (orchestrator, 2026-12-19)).** Price band × timing: 8 × 8 = 64 cells. League and
liquidity are one-way tables, labelled exploratory, with a separate BH family. Reason: keeps the tested family small.

Pre-match, in-play and unknown phase are reported as separate strata. Rows with `phase = unknown` are reported
as a count and excluded from the edge estimate. Excluded rows are counted per reason (`not_taker_buy`,
`phase_unknown`, `phase_post`, `null_outcome`, `price_out_of_grid`, `kept`) and never imputed. The manifest `exclusions` object holds exactly these keys plus three tape-wide and split counts: `taker_rows_total`, `kickoff_unknown_fills` (taker rows with no kickoff, in neither split) and `month_outside_split` (taker rows whose kickoff month is outside the split), and `zero_token_amount` (taker rows with a null or non-positive token amount, dropped before entries). `fills_outside_kickoff_month` and `matches_in_both_splits` are manifest counts outside `exclusions`. On the estimate split `phase_unknown` is 0: every 2025 unknown-phase fill has a null kickoff and is counted in `kickoff_unknown_fills` (docs-009).

## Split

- **Month basis (docs-006):** kickoff month is `actual_kickoff_utc` converted to UTC. Fill month is the UTC month of the fill's epoch `timestamp` (seconds). Both come from the tape; no local time zone is used.
- **Estimate (PROPOSED (orchestrator, 2026-12-19, review F3-007)):** matches whose **kickoff month (UTC)** is 2025-01 to
  2025-05 or 2025-08 to 2025-12, the months present in the tape. Split is by **kickoff month**, not fill month
  (`split_by: kickoff_month` in the JSON). Reason: a match is the unit of resampling, so one match must not sit in
  both sets.
  - A match belongs to the split that contains its kickoff month, and **all of its fills come with it**, whatever month
    they were filled in. Fills with no kickoff are in neither split and are counted (`kickoff_unknown_fills`).
  - Matches kicking off in 2025-06 or 2025-07 have no tape rows for those months. Nothing is imputed, and they are not
    in either split. Reason: the estimate uses data that exists; no neighbour is borrowed.
  - Recorded under the earlier fill-month rule: 59 matches with 2025 fills kick off in 2026. Under the kickoff rule
    their 2025 fills move with them to the check split. The manifest counts those fills as `fills_outside_kickoff_month`.
- **Check (PROPOSED (orchestrator, 2026-12-19)):** matches kicking off in 2026-01 to 2026-05, 2026-08, 2026-09, 2026-10 (8 months). The reused months 2026-01..05, 08 and 09 are not a fresh holdout (Amendment 8); 2026-10 is the only unseen month. The
  draft's rule is "every month after 2025 in the tape"; the register's edge-layer test months are 2026-01 to 05, 08
  and 09 (940 matches). The proposal adds 2026-10, which is in the tape and unrevealed under this universe. Reason:
  it follows the draft's rule and keeps the 2026-10 month that the register does not list.
- Matches are the unit of resampling. No match appears in both sets. **Enforced (PROPOSED (orchestrator, 2026-12-19,
  review F3-007)):** the run refuses if any match kicks off in both lists, and the manifest records
  `matches_in_both_splits` (0 on the registered tape).

**Holdout ledger (PROPOSED (orchestrator, 2026-12-19)).** Checking the later months is **one counted reveal**. Before any
check-month metric is computed, one row is appended to the existing append-only ledger `var/edge/holdout_ledger.jsonl`
via `backend/data/copy_trade/edge/ledger.py`, keyed by `(universe, strategy_hash, split)`, with
**universe `polymarket_football_edge_map_c3`** and naming this reveal. Reason: sharing the copy-trade universe would
silently return old reveal records. **`strategy_hash` (PROPOSED (orchestrator, 2026-12-19, review F3-002)):** SHA-256 of the
canonical JSON (sorted keys) of the registration with `status` and every `*_at` key removed. Editing only the status
or a date keeps the key, so the second reveal still warns. A change to any registered field gives a new key. A second
reveal with the same key warns (soft warning, AGENTS.md §12); it is not blocked. The check run refuses unless
`status` is `registered` (review F3-003). Estimate-split metrics are not a reveal.

## Metrics

Per bucket, per split:

1. `n` entries and `n` distinct matches.
2. `edge_b` with a 95% **unadjusted** match-cluster percentile bootstrap interval. **PROPOSED (orchestrator, 2026-12-19):**
   `n_boot = 2000`, seed `20261219`. Reason: outcomes are correlated within a match, so the resampling unit is the match.
3. Sensitivities (registered in the JSON `sensitivities`), each with its own interval:
   - `fee_dated`: the dated historical rate (`fee_regime.historical_sports_rate`).
   - `half_spread_0005`: an extra friction of 0.005 per share, subtracted from edge (`h` above). It models a fill 0.5¢ worse than the observed print, so edge falls by 0.005. It is not a spread re-charge, because the taker price already crosses the spread (docs-004).
   - `shares_weight`: share-weighted entries.
4. Month-by-month: `edge_b` and its interval for each check month. Report the sign and the count of positive
   months.
5. The share of check months with positive edge. **PROPOSED (orchestrator, 2026-12-19): pass threshold ≥ 2/3 of check months that
   have ≥ 50 entries in the cell, and at least 3 such months (`stable_min_months` = 3).** Reason: the 2/3 share, 50-entry minimum and 3-month minimum are fixed before any result. A cell with 0 qualifying months has share "not available" and is not stable. A cell with 1 or 2 qualifying months is never stable, whatever their sign (docs-003).

The report must show every month, not only the mean. A mean that comes from one month is reported as that.

**Fee multiplier (owner decision, 2026-12-19).** Fees are 1× only. The draft's "test at multiplier 1 and 2" is
withdrawn: no multiplier-2 row or sensitivity exists in this proposal, the JSON, or later work.

**Eligibility (PROPOSED (orchestrator, 2026-12-19)).** `n_entries ≥ 500` and `n_matches ≥ 30` on the estimate split.
Reason: thresholds fixed before any result. Ineligible cells keep their interval and p-value where `n_matches ≥ 2`,
otherwise they are null and marked "not available". Never 0.

## Multiple comparisons

The bucket grid is large, so most cells will look positive by chance. The proposal:

- Report every cell, with its `n`, interval and monthly sign. No cell is dropped.
- **Adjusted quantity: p-values.** Each cell gets a one-sided match-level bootstrap p-value for H0: `edge_b` ≤ 0,
  computed as `(k + 1)/(B + 1)` where `k` is the count of resampled means ≤ 0 and `B = 2000`, on the estimate split.
  The p-values are adjusted across eligible primary cells with Benjamini–Hochberg.
  **FDR level (PROPOSED (orchestrator, 2026-12-19)): q = 0.10.** Reason: a conventional level set before any result; BH controls the false
  discovery rate on p-values, so it is not applied to intervals.
- **Intervals are unadjusted.** They are labelled "unadjusted 95%" and are not simultaneous intervals.
- A cell that passes the adjusted test is a candidate. It is not a finding until the owner reviews it and
  decides what to do next.

## Decision rules

- **Candidate bucket (PROPOSED (orchestrator, 2026-12-19)):** eligible on the estimate split (`n_entries ≥ 500`,
  `n_matches ≥ 30`), BH-rejected at q = 0.10 among eligible primary cells, and `edge > 0` in at least 2/3 of check
  months that have ≥ 50 entries in the cell, and at least 3 such months (`stable_min_months` = 3). Reason: the same thresholds as the frozen contract, plus the minimum-months rule (docs-003).
- Stability is reported, not only the mean. A bucket with a strong mean and unstable months is recorded as
  unstable.
- If no bucket is a candidate, the report says so. A null result is a valid result.
- Any candidate goes to the working loop (session master): a qualitative read, a structural reason, and a
  check of whether a firm rule bans the bucket.

## Known limits

- **Fee in the tape: absent.** The tape has no fee column (recon). Fees come from the published formula. The primary
  uses the current 0.05 rate; the dated historical rate is a sensitivity (see Amendments).
- **L2 coverage: absent for 2025.** No L2 book exists for 2025. Bucket definitions use trailing tape notional, not depth.
  The primary adds no half-spread because a taker BUY price already crosses the spread. The sensitivity applies an extra friction of 0.005 per share, so edge falls by 0.005 (docs-004).
- **In-play score state: absent for 2025.** In-play buckets are by minute only; score-state buckets are dropped from v1.
- **In-play rules: unknown.** No firm states an in-play rule (REPORT.md, "Eight firms publish rules" section). This study measures market data only.
  It does not test whether a firm allows the trade.
- **Observed kickoff, not scheduled (docs-008).** Buckets use `time_to_kickoff_s`, which the tape computes from `actual_kickoff_utc`: the wallclock kickoff recorded after the match. Phase is also set against that kickoff. The observed kickoff is known only after the match, so a delayed kickoff can move a pre-match entry into a different minute bin. This is descriptive bucketing. Any policy built on these buckets must use the scheduled kickoff available at decision time; this proposal does not register one.
- **No delay model.** The copy study shows a one-cent delay can remove a gain (REPORT.md, "Sports prices" section). This draft has
  no delay, so any estimate is an upper bound on what a late entrant could get.
- **Draws and 1X2.** Each outcome is one token. No sharp draw benchmark exists (REPORT.md, "Sports prices" section).
- **Historical only.** The output is a historical simulation of prices. It is not a backtest of a strategy and
  not an entry rule.
- **Data licence.** ESPN-derived fields are personal research use only and are not redistributed.

## Amendments to the draft

Recorded facts from recon, cited as given (not re-measured in this proposal).

1. **Dated sports fee (docs-005).** `historical_sports_rate` (`backend/data/copy_trade/fee_regime.py:255-280`) gives the taker
   rate for the big-4 leagues (`epl`, `bun`, `lal`, `fl1`): 0.0 before 2026-03-30, 0.03 from 2026-03-30, 0.05 from
   2026-07-10. Serie A and NCAAB are 0.03 from 2026-02-18. Every 2025 fill is 0.0 under the dated rate. Checked by
   evaluating the function: epl 2026-03-01 gives 0.0, epl 2026-04-01 gives 0.03, epl 2026-08-01 gives 0.05. The
   primary uses the current 0.05 rate; the dated rate is a sensitivity (`fee_dated`).
2. **No fee column in the tape.** The fee is taken from the published formula.
3. **No 2025 L2 book.** The store covers 2026-01-01..2026-10-21 only. A taker BUY price already crosses the spread, so the
   primary adds no half-spread. The sensitivity applies an extra friction of 0.005 per share, so edge falls by 0.005. The value is the
   all-snapshot median half-spread from a one-month probe, not a full-year 2026 measurement (docs-012). The full measurement is a separate artifact.
4. **In-play score state not available for 2025.** ESPN match events are 2026-only (0 rows in 2025). In-play score-state
   buckets are dropped in v1.
5. **2025 lifecycle provenance.** 787 matches kick off in 2025. Every lifecycle row has `source = espn_keyevents`.
   Unknown phase is 3.4% of 2025 taker fills (62,926 / 1,850,218, UTC fill month) and 5.3% of their matches (47 / 889),
   concentrated in 2025-01 (29.1%), 02 (25.6%) and 03 (17.7%). Per-fill phase in 2025: pre_match 67.1% (1,241,962),
   in_play 26.5% (490,194), unknown 3.4% (62,926), post_match 3.0% (55,136). Every unknown-phase fill has a null kickoff,
   so on the kickoff-month split these fills are in `kickoff_unknown_fills`, not `phase_unknown` (docs-006).
   **Flag for the owner:** DATA_REGISTER describes pre-2026 rows as backfilled via the ESPN scoreboard API, but the
   `source` field on those rows reads `espn_keyevents`. Reconcile before registration.
6. **Split is by kickoff month (UTC), not fill month.** PROPOSED (orchestrator, 2026-12-19, review F3-007). Under the earlier
   fill-month rule, 59 matches with 2025 fills kicked off in 2026 and one match could have fills in both sets. Under the
   kickoff rule each match is in one split with all of its fills. The manifest records `matches_in_both_splits` and
   `fills_outside_kickoff_month`. On the estimate split the rerun manifest records `matches_in_both_splits` = 0 and
   `fills_outside_kickoff_month` = 108,239 (taker rows of both sides whose fill month differs from their kickoff month).
7. **2025 tape size (rerun counts; replaces the R1 figures, docs-006).** Taker rows filled in 2025, UTC fill month from the
   epoch `timestamp`: 1,850,218 (BUY 385,370; SELL 1,464,848). The R1 figures, 1,850,153 (BUY 385,375; SELL 1,464,778),
   do not reproduce from the tape. The 65-row gap has no cause established here, so the R1 figures are not used. On the
   registered estimate split (kickoff months), the rerun manifest gives 1,778,943 taker rows (BUY 371,022; SELL 1,407,921)
   on 787 matches. 172,808 taker rows tape-wide have no kickoff (`kickoff_unknown_fills`); 5,839,704 are outside the
   estimate months (`month_outside_split`); 5 zero-token rows are dropped (`zero_token_amount`).
8. **Prior reveals on the check months (docs-002).** Check months 2026-01..05, 08 and 09 are **not a fresh holdout**. Each
   already carries 13 reveal rows under universe `polymarket_football_moneyline_big4` (the copy-trade programme: a
   different estimand over the same outcomes). Checked on the ledger: 91 rows, 13 per month for those seven months. C3
   records its reveal under `polymarket_football_edge_map_c3`. That universe keeps the bookkeeping separate; it does
   **not** silence the warning. 2026-10 is the only unseen month.
9. **Fixed before results.** Liquidity cut points and every threshold in this proposal were fixed before any C3
   result was computed.

## Outputs

- A table per bucket and split with the metrics above.
- A monthly stability table.
- A monthly table with every cell and month: `n_entries`, `n_matches`, `edge_mean`, and `ci_lo`/`ci_hi`, the unadjusted
  95% match-cluster bootstrap for that month (null when the month has fewer than two matches). PROPOSED (orchestrator,
  2026-12-19, review F3-005).
- Check run: `candidate_check` = `candidate_estimate` AND `stable`. `candidate_estimate` comes from the estimate split,
  recomputed from the same tape and written as `estimate_primary.parquet`. The check-month bucket table is descriptive
  only, and no BH family is built on check-month data. PROPOSED (orchestrator, 2026-12-19, review F3-001).
- A run manifest with the data versions, split list, seed, resample count, fee convention and the excluded-row counts.
- The check output description labels 2026-01..05, 08 and 09 as reused holdout months (Amendment 8) and reports 2026-10
  separately as the only unseen month.
- The output goes under `var/` and is never committed.

## Changes to this draft

Any change after the owner registers this file needs a new dated version, not an edit. This proposal is itself a dated
version of the 2026-12-18 draft, which is not modified.
