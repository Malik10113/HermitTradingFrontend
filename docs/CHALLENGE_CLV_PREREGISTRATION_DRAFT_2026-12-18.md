# Middle-decile CLV test (C6) — pre-registration DRAFT (2026-12-18)

> **DRAFT — not registered. No reveal counted yet.** The reveal month is one counted reveal, appended to the holdout ledger before its metrics are computed (see Reveal ledger). This file is a proposal for the owner to edit. It has no
> pinned hash, and no code reads it yet. Nothing here is a result. Nothing here says a wallet is skilled, or
> that copying any wallet is or will be profitable. Thresholds marked **TBD by owner** are not in the spec and
> must not be filled in by an executor.

## Question

If wallets are ranked by closing-line value (CLV) in one month, do some deciles keep their rank, and keep a
stable, low-variance CLV, in the next month?

This is the C6 component in `docs/SESSION_MASTER_2026-12-18_CHALLENGE_PIVOT.md`. It is a test of which
wallets show a stable price-based signal, not of profit. The session master's reason: ranking wallets by
settled profit is mostly luck, because most wallets have two or three bets (SESSION_MASTER, "Why the programme
pivoted"). Earlier copy-trade skill models failed the same way (`docs/COPY_TRADE_EDGE_V4_RESULTS.md`).

## Datasets (DATA_REGISTER ids)

| Use | Dataset id | Notes |
|---|---|---|
| Wallet trades, entry fills | `trader_tape_events` (derived), or `polymarket_sii_trades_monthly` (raw, upstream) | Pick one in the registered manifest. The derived set comes from `polymarket_football_tape`. |
| Prices at kickoff and in-play horizons | `polymarket_football_tape` | Price series per token. **Fee column: not verified.** |
| Kickoff time | `espn_match_lifecycle` | Missing row means `phase = unknown`. Those trades are excluded from CLV, never given a nominal kickoff. |
| Market and token mapping | `polymarket_sii_markets`, `espn_fixture_map` | |
| Outcome | `polymarket_results_markets` | Settlement is not needed for CLV. Used only for the sanity counts. |
| In-play horizon liquidity | `polymarket_orderbooks_compact` | **L2 coverage at in-play horizons: pending check.** |

`trader_monthly_leaderboards` is an existing derived ranking by settled profit. It is **not** an input to this test.
Using it would bring back the ranking the session master rejects.

## Estimand

For a trade `j` by wallet `w` in month `m`, with a side-adjusted closing price:

- `entry_j` is the fill price of the trade.
- `close_j` is the price at kickoff, or at a fixed in-play horizon `h` (minutes after kickoff). The horizon
  set is **TBD by owner**. Kickoff is the primary horizon.
- For a buy of a token, `clv_j = close_j − entry_j`. For a sell, the sign flips. Positive CLV means the price
  moved toward the position after entry.
- Fee and half-spread are not subtracted. CLV is a price-movement measure, not a P&L measure.

Wallet-month CLV is the mean of `clv_j` over the wallet's qualifying trades in month `m`.

**Entry window per horizon** (times in UTC; `kickoff` from `espn_match_lifecycle`):

- **Kickoff horizon:** a trade qualifies only if its entry is strictly before kickoff, and `close_j` is the price at
  kickoff. Post-kickoff entries are excluded from the kickoff horizon, because the close would precede the entry.
- **In-play horizon `h`** (minutes after kickoff; the fixed set is TBD by owner): a trade qualifies only if its entry
  is strictly before kickoff + `h`, and `close_j` is the price at kickoff + `h`. An in-play entry therefore uses only
  the in-play horizons that come after it.
- A trade that qualifies for no horizon is excluded. The manifest counts, per horizon, the post-kickoff entries
  excluded from the kickoff horizon, and the trades excluded for having no qualifying horizon.

## Qualifying trades and wallets

- Trades with a known kickoff only (`espn_match_lifecycle`). Unknown-phase trades are counted and excluded.
- Trades at a fill price inside the price band **TBD by owner**.
- A wallet enters the month-`m` ranking with at least **N TBD by owner** qualifying trades. N is fixed at
  registration and not chosen after seeing results.
- Wallet identity is the on-chain address as stored in the tape. No wallet is merged with another.

## Ranking and deciles

1. Rank eligible wallets by month-`m` wallet CLV into ten deciles (1 = lowest, 10 = highest).
2. Report all ten deciles, not a selected subset.
3. **Middle deciles:** the hypothesis is about the middle of the distribution. The set of middle deciles is
   **TBD by owner**. The draft does not pick it for them.

## Test

For each decile `d` set in month `m`, measure the same wallets' CLV in month `m+1`:

- **Mean next-month CLV** per decile, with a 95% interval from a wallet-level bootstrap (unadjusted; see Multiple comparisons). Fixed seed set at
  registration; resample count **TBD by owner**.
- **Stability:** the rank correlation between month `m` and month `m+1` CLV, reported per decile transition.
- **Variance:** the within-decile standard deviation of next-month CLV, reported with the decile's mean.
- **Persistence:** the share of wallets that stay in the same decile band (for example, the same or an adjacent
  decile). The band definition is **TBD by owner**.

Pre-register the expected reading, not a result. The draft predicts nothing about sign. It asks which deciles
have both a stable mean and a low variance.

**Pass threshold for "stable, low-variance": TBD by owner.** The executor must not set it.

## Reveal ledger

- This is the single counted reveal of C6 (SESSION_MASTER, C6 acceptance: "one counted reveal").
- Checking the reveal month is one counted reveal (AGENTS.md §8). Before its metrics are computed, one row is appended
  to the holdout ledger, keyed by `(universe, strategy_hash, split)`, naming the reveal month.
- The reveal month is **TBD by owner** and is named before the run. The ranking month is set before the reveal.
- The reveal is appended to an append-only holdout ledger. **No ledger path is set in this draft.** The owner
  decides where it lives before registration.
- A second reveal for the same universe, strategy and split warns. A second counted reveal of this test is not
  allowed under this draft.

## Multiple comparisons

Ten deciles times several horizons means many tests. The draft proposes:

- Report every decile and horizon. No cell is dropped.
- Treat the set of middle deciles as one pre-registered family.
- **Adjusted quantity: p-values.** Each decile gets a one-sided wallet-level bootstrap p-value for H0: next-month
  mean CLV ≤ 0. The p-values are adjusted across the family with Holm or Benjamini–Hochberg. Adjusting an interval is
  not the rule here. The intervals are reported unadjusted and labelled so. **Method and level: TBD by owner.**
- A horizon chosen after the result is exploratory and is labelled so.

## Decision rules (placeholders)

- A decile is a **candidate** if its adjusted p-value for H0: next-month mean CLV ≤ 0 is below the level
  **TBD by owner**, **and** its variance is within the threshold **TBD by owner**, in the reveal month.
- A candidate is recorded as a candidate. It is not a skill finding, not a copy signal, and not a profit claim.
- If no decile is a candidate, the report says so.
- Any candidate goes to the working loop: a qualitative read, plus a check of the copy-delay result. The copy
  study found a one-cent late copy loses the gain (REPORT.md, "Sports prices" section), so CLV alone does not make a wallet tradeable.

## Known limits

- **Fee in the tape: unknown.** CLV does not use fees. Fees matter for any later profit view, which this test
  does not produce.
- **In-play horizon coverage: pending.** Horizons without price coverage are marked "not available". They are
  not interpolated.
- **Kickoff source.** 2026 kickoffs come from ESPN keyEvents (`espn_match_lifecycle`). Pre-2026 rows are backfilled
  through the ESPN scoreboard API (DATA_REGISTER), so 2025 kickoffs have that provenance. The 2025 lifecycle row count
  and unknown-phase share are **not available** until recorded before registration. ESPN terms: personal research
  use only.
- **Wallet activity.** Many wallets have very few trades. The `N` threshold is what keeps the ranking from being
  noise, so it must be fixed in advance.
- **Persistence is untested on our tape.** The session master lists "a wallet's style is stable, not its skill"
  as a hypothesis (SESSION_MASTER, "Why the programme pivoted"). This test is the first check of it.
- **Historical only.** Output is a ranking test on historical prices. It is not a backtest, a copy strategy, or
  advice to follow any wallet.

## Outputs

- Decile table per month with mean CLV, interval, variance and persistence.
- Rank-correlation table per transition.
- Run manifest: data versions, ranking month, reveal month, `N`, band, seed, resample count, horizon set.
- Output goes under `var/` and is never committed.

## Changes to this draft

Any change after the owner registers this file needs a new dated version, not an edit.
