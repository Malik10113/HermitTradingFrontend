# Role split and markout by role — pre-registration (2026-12-09)

> Written **before** the measurement runs. Frozen parameters and acceptance rules below; the
> runner records this file's SHA-256 in its artifact. This is a descriptive measurement of
> execution, not a profitability or tradeability claim. No order was placed, no venue credential
> was used and no fund moved.

## Question

Of the price movement that the copied wallets' fills are followed by, how much belongs to fills
where the wallet **provided liquidity (maker)** and how much to fills where it **took liquidity
(taker)**? The external review and the Polymarket literature disagree about where the edge sits,
and the answer decides whether the programme continues as a taker-copy study or pivots to passive
entry.

Why it decides the branch: a copier who mirrors an aggressive fill pays the spread; a copier who
mirrors a passive fill earns it. If the cohort's forward markout is concentrated in maker fills,
copying taker fills is structurally buying the wrong side of their business.

## Data

- `var/factors/trader_tape_events.parquet` only. No new data, no network.
- Cohort: the union of every variant and month in
  `var/factors/walkforward_consistency.json` (`memberships`) plus `model.COHORT_B_WALLETS`,
  lowercased, deduplicated, sorted. Both cohorts are reported separately (cohort B is the
  hindsight cohort and is labelled as such).
- One row per trade: the tape's BUY legs already give exactly one row per market fill, carrying
  the buyer's `role`.

## Frozen parameters

| Parameter | Value |
|---|---|
| Horizon set | 0 s (contemporaneous), 5 s, 15 s, 30 s, 60 s, 300 s |
| Markout definition | `m(t + h) − m(t)` signed by the trade direction, where `m` is the last traded price of that token, `m(t)` is the first print strictly after the fill, and a markout is `null` when no print exists at or before `t + h` |
| Units | basis points of the fill price: `10_000 × signed_move / fill_price` |
| Aggregation | notional-weighted mean and median per `(cohort, role, horizon)`, with a stationary block bootstrap (block length 20 fills, 2,000 resamples, seed 20261209) for the 5% interval |
| Segmentation | per month (`YYYY-MM` from `timestamp`), per league, per role |
| Minimum cell | a cell is reported only with ≥ 200 fills; below that it is `null`, never estimated |

## Acceptance and branch rule (fixed before looking)

- **Taker branch** if the taker markout at 30 s is positive with a 5% bootstrap interval that
  excludes zero **and** is at least half the maker markout at 30 s.
- **Maker branch** if the maker markout at 30 s is positive with an interval excluding zero and the
  taker markout is not (or is less than half of it).
- **Neither** if both intervals include zero, or both are negative. Then the programme stops the
  copy line and reports that as the finding; no rescue grid.
- Ties (both positive, similar size) resolve to the **taker** branch, because it is the branch the
  existing engine already simulates.

The branch decides the rest of the day: **maker branch → pivot to passive-entry designs**
(maker/settlement first, then maker/maker with a calibrated fill hazard); taker branch → the
capture curve remains the primary line.

## What this pre-registration does not cover

- It does not select wallets by PnL. Selection by markout is deliberate: markout is per-fill and
  survives the inventory problem, whereas PnL from the tape ignores splits, merges, redemptions and
  conversions and is known to be wrong for 68.6% of wallet/token pairs.
- It does not test execution, fees or rebates; those are later stages.
- Coincident fills at the same second are ordered by `(timestamp, log_index, tx_fingerprint)`; the
  horizon is measured from the fill's own second, and a print at exactly `t` is excluded from the
  markout (it is the fill, not a subsequent price).
