# Edge map (C3) — pre-registration DRAFT (2026-12-18)

> **DRAFT — not registered. No reveal counted.** This file is a proposal for the owner to edit.
> It has no pinned hash and no code reads it yet. Nothing here is a result. Nothing here says a bucket
> is or will be profitable, tradeable, or allowed by any firm. Thresholds marked **TBD by owner** are
> not in the spec and must not be filled in by an executor.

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
| Entry prices, fills, volume | `polymarket_football_tape` | Fills at YES-normalised prices with USD notional. **Fee column: not verified. Check before registration (SESSION_MASTER open question 5).** |
| Outcome and settlement | `polymarket_results_markets`, `polymarket_events` | `polymarket_events` has no recorded upstream source; owner to confirm (DATA_REGISTER). |
| Market-to-match map | `polymarket_sii_markets`, `espn_fixture_map` | Token and event mapping. |
| Kickoff and phase | `espn_match_lifecycle` | Missing row means `phase = unknown`. Excluded from phase-based buckets, never given a nominal kickoff. |
| In-play minute and score state | `espn_match_events` | ESPN terms: personal research use only; outputs stay internal. |
| Liquidity and book depth | `polymarket_orderbooks_compact` | **L2 coverage at kickoff and in-play windows: pending check.** |

Coverage months for `polymarket_football_tape` are not in the register. Record them before the split is fixed.

## Estimand

For a bucket `b`, with entries `i` in `b`:

- `win_i` is 1 if the bought token settles at $1, else 0 (settlement from the mapped results table).
- `fill_i = price_i + half_spread_i` (the entry price after half-spread).
- `fee_i` is the per-share taker fee, `fee_rate × p × (1 − p)`. Test at multiplier 1 and 2 (grid convention).

> **edge_b = mean(win_i) − mean(fill_i) − mean(fee_i)**, in probability units (per share).

Buys only in this draft. Short NO positions are a separate estimand and are not pre-registered here.
The estimand is measured per share, not per dollar. A per-dollar variant needs its own owner decision.

## Buckets

Every bucket edge is **TBD by owner**. The executor must not choose them after seeing results.

| Dimension | Definition | Cut points |
|---|---|---|
| Price band | Fill price in the bucket | TBD by owner |
| Minutes to kickoff | Entry time minus kickoff, from `espn_match_lifecycle` | TBD by owner |
| In-play state | Minute bin and score state at entry; pre-match is its own level | TBD by owner |
| League | Competition from the market metadata | One level per league in the tape |
| Liquidity | Volume or depth in a trailing window before entry | TBD by owner |

Pre-match, in-play and unknown phase are reported as separate strata. Rows with `phase = unknown` are reported
as a count and excluded from the edge estimate.

## Split

- **Estimate:** matches with kickoff in 2025.
- **Check:** later months, in full. The check months are fixed here as "every month after 2025 in the tape".
  Their list is recorded when the file is registered.
- Matches are the unit of resampling. No match appears in both sets.

**Owner decision needed:** whether the check months count as a reveal in the holdout ledger. This draft counts
none. If the owner wants a count, add a ledger row and name the reveal before any check is run.

## Metrics

Per bucket, per split:

1. `n` entries and `n` distinct matches.
2. `edge_b` with a 95% interval from a match-level bootstrap. The bootstrap uses a fixed seed set at
   registration, and the number of resamples is **TBD by owner**.
3. The same interval at fee multiplier 1 and 2.
4. Month-by-month: `edge_b` and its interval for each check month. Report the sign and the count of positive
   months.
5. The share of check months with positive edge. **Pass threshold: TBD by owner.**

The report must show every month, not only the mean. A mean that comes from one month is reported as that.

## Multiple comparisons

The bucket grid is large, so most cells will look positive by chance. The draft proposes:

- Report every cell, with its `n`, interval and monthly sign. No cell is dropped.
- Adjust the intervals across cells with Benjamini–Hochberg. **FDR level: TBD by owner.**
- A cell that passes the adjusted test is a candidate. It is not a finding until the owner reviews it and
  decides what to do next.

## Decision rules (placeholders)

- Candidate bucket: adjusted interval above zero on the estimate split, with `n ≥ TBD by owner`. Also sign-stable
  on the check months, at a share **TBD by owner**.
- Stability is reported, not only the mean. A bucket with a strong mean and unstable months is recorded as
  unstable.
- If no bucket is a candidate, the report says so. A null result is a valid result.
- Any candidate goes to the working loop (session master): a qualitative read, a structural reason, and a
  check of whether a firm rule bans the bucket.

## Known limits

- **Fee in the tape: unknown.** Until checked, fees come from the published formula, at multipliers 1 and 2.
- **L2 coverage: pending.** Buckets that depend on depth or in-play windows are marked "not tested" if coverage
  is missing. They are not estimated from neighbouring data.
- **In-play rules: unknown.** No firm states an in-play rule (REPORT.md, "Eight firms publish rules" section). This study measures market data only.
  It does not test whether a firm allows the trade.
- **No delay model.** The copy study shows a one-cent delay can remove a gain (REPORT.md, "Sports prices" section). This draft has
  no delay, so any estimate is an upper bound on what a late entrant could get.
- **Draws and 1X2.** Each outcome is one token. No sharp draw benchmark exists (REPORT.md, "Sports prices" section).
- **Historical only.** The output is a historical simulation of prices. It is not a backtest of a strategy and
  not an entry rule.
- **Data licence.** ESPN-derived fields are personal research use only and are not redistributed.

## Outputs

- A table per bucket and split with the metrics above.
- A monthly stability table.
- A run manifest with the data versions, split list, seed, resample count and fee convention.
- The output goes under `var/` and is never committed.

## Changes to this draft

Any change after the owner registers this file needs a new dated version, not an edit.
