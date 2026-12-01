# Data trace: the pre/post-2026 distinction

> Quick reference for what the sibling repo actually holds either side of
> **2026-01-01**, and what that means for this dashboard. Compiled 2026-11-18
> from `FundedBetBacktesting/docs/DATA_REGISTER.md`,
> `docs/SESSION_MASTER_2026-10-26_GATES_EVENTS_CREATION.md`,
> `docs/CHANGELOG.md`, `docs/families/README.md`, the trail learnings, and a
> direct read of the parquet/DuckDB files.

## The short version

The cut is **depth, not price quality**. Pre-2026 has a clean trade-price tape.
It has no order-book ladder, so it cannot support execution, slippage or
queue-aware claims. 2026 is the only period with local L2 books, and even those
are snapshots without queue position.

The 2026 boundary is also a **collection boundary**: Predexon backfill starts
2026-01-01. It is not evidence that the market changed character on that date.

## What exists, by layer

| Layer | Coverage | Granularity | Pre-2026? | Post-2026? |
|---|---|---|---|---|
| Match results (`results/big4_matches.parquet`) | 1993-94 → 2026-27, 47,628 matches | Match score / result | Yes | Yes |
| Polymarket football tape | 2022-11 → 2026-10 (Big-4); EPL file starts 2024-10-08 | Fill: price, USD notional, token, maker/taker direction | Yes | Yes |
| Polymarket L2 books (`cache/orderbooks_compact`) | 2026-01-01 → 2026-10-21, 17.18M rows, 1,013 matches | L2 snapshot: best bid/ask, depth, ladder, no queue | **No** | Yes |
| Kalshi EPL L1 (`kalshi/epl_2025`) | 2025-05-11 → 2025-12-30, 579 markets / 193 matches | 1-minute `yes_bid` / `yes_ask`, no size, no ladder | Yes (2025 only) | Upstream 2026 exists (612/204), not local |
| ESPN in-play events (`events/match_events.parquet`) | 2026-01-01 → 2026-10-21, 7,678 events / 1,006 matches | Goals, cards, VAR; wallclock + 30 s publication bound | **No** | Yes |
| ESPN key events (`events/espn/summary`) | 2026 cache, 1,006/1,007 fixtures; pre-2026 backfill | Actual `kickoff` and `end-regular-time` UTC wallclock | Yes (backfill) | Yes |
| Betfair historic (`data/betfair`) | 2015-05 and 2015-06-12, 14,992 files | Last-traded price only | Neither useful side | Neither useful side |

Notes:

- `orderbooks_compact` has no 2026-06 or 2026-07 partitions. The Big-4 seasons
  are off in June–July; it is a seasonal gap, not missing data.
- The EPL tape holds 3,517,070 fills from 2024-10-08 to 2026-10-05.
- Lifecycle phases use ESPN `keyEvents`, not an assumed duration. A fixture
  without a verified kickoff/end row reports `phase = unknown`.
- Lifecycle source: `https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/summary?event={id}`;
  discover event ids with `.../scoreboard?dates=YYYYMMDD`. Read
  `keyEvents[].type.type` in `{kickoff, end-regular-time}` and
  `keyEvents[].wallclock` (UTC). Leagues: `eng.1`, `esp.1`, `ger.1`, `fra.1`.
- Kalshi is a **quote proxy**, not an exchange substitute: L1 only, no ladder,
  no size, no queue.
- Betfair's free historical tier is last-traded price; depth is a paid tier.

## Why the distinction matters

The sibling repo encodes the consequence in its own rules:

- **Book execution stays 2026-only.** Anything that needs actual spread, depth
  or queue is restricted to the 2026 Polymarket books. Optimistic, Conservative
  and Stress use fixed bps and work on any period.
- **Pre-2026 is development/validation data.** The tape is trade price, not an
  executable book.
- **Kalshi is signal/validation only.** It is not treated as an execution venue
  (worse depth/queue, no easier challenge).

Two findings that show the boundary in practice:

1. **Carry replication (pre-2026 development, 2026 holdout).** One band and one
   side were selected on the pre-2026 tape. The pre-registered extreme bands did
   not fire (B1 0.05–0.20 long mean +22.1%, match-clustered t +0.04; B5 0.80–0.95
   long mean −11.4%, t −0.05). The only significant bands were mid-bands the rule
   forbids selecting. No band → the 2026 panel was **not scored**. The family is
   closed.
2. **Cross-market consistency (2026 books).** Raw inconsistencies were
   placeholder/stale quotes; after the 60 s delay, 5-cent width cap and 500-share
   depth floor, only 7 post-hygiene violations and zero executable primary
   observations remained. The family is closed as inconclusive. So even 2026 L2
   needs hygiene before it is treated as executable.

## What the EPL tape quality report actually says

The 2026-10-19 report sampled 200 matches / 600 condition_ids:

- 942,934 fills; 593 markets; span 2024-10-10 → 2026-10-04.
- 0 monotonicity violations and 0 price-range violations (`price_yes` 0.001–0.999).
- 758/760 matches have exactly three moneyline legs; 2 have none
  (`epl-ast-liv-2026-05-15`, `epl-mac-cry-2026-05-13`).
- One row per fill, carrying both `maker_direction` and `taker_direction`;
  signed flow must use the taker/aggressor leg or it cancels to zero.
- 2,274 dated moneyline markets: 2,217 closed/resolved, 57 open at report time.

This is a price-data quality check, not an execution check. It does not create a
pre/post split.

## Settlement and resolution provenance

Measured 2026-12-01 against the results table, `sii/markets.parquet` and the
settlement artifact. These fields say *when data arrived*, not *when the market
resolved*, and the difference matters for any factor or backtest that reads a
timestamp other than `end_date`.

- **`resolved_ts` is a synthetic match end**, computed as the null-aware latest
  lower bound
  `max(greatest(actual_end_utc, event_date + 1 d), markets.end_date, last_trade_ts)`.
  End terms are floors, never preferences: `event_date + 1 d` is not a fallback
  for a missing observed end, and `markets.end_date` never replaces the observed
  end or the last fill. Every term can only push the instant later, so adding
  one never moves a condition earlier. It means "the match finished", never
  "the outcome was published". Nothing may treat it as a resolution or
  publication time.
- **`settled_ts_utc` is a row-update proxy**, built from `markets.updated_at`.
  It is later than `resolved_ts` for 5,655 settled conditions (mean +3,565 h,
  max +13,039 h) and earlier for 3 (min −1.76 h). Because it tracks a row
  update, it never set an expiry: `markets.end_date` remains the instrument
  expiry, and `updated_at` never inflates a holding period (see
  `docs/IMPLEMENTATION.md` §Settlement).
- **Resolution basis is a lower bound, not a preference.** `markets.end_date`
  joins the `max(...)` as one more floor rather than replacing the last fill.
  Three match keys clear `end_date > event_date + 1 d` in the results table:
  `epl-lee-eve-2025-08-18`, `lal-cel-osa-2026-08-16` and
  `lal-lev-bil-2026-09-16` — not all October. The 2026-09-16 case is **one**
  fixture, not three: its 3 conditions (`end_date` 2026-10-21) previously
  resolved on their last fill and now resolve at the fixture's real end. The
  same rule moves the 243 conditions with no lifecycle row to
  `max(event_date + 1 d, markets.end_date)`, later than their last fill for 201
  of the 243 and never earlier. Against the pre-change artifact the regression
  moves 180 conditions later and none earlier.
- **123 of 5,781 conditions (2.13%) carry `resolved_ts` with no settlement.**
  All 123 are `closed=false`, `settlement_status='unresolved'` and null
  `settlement_value` in the results table, with `markets.closed=0` at capture.
  One-sided notional is $162,425.73 across 1,218 wallets; the tape double-counts
  counterparties, so the raw join shows 4,698 fills as 9,396 rows and
  $324,851.46 (probe 2026-12-01: football tape grouped by `condition_id`,
  left-joined to `var/settlement/settlement.parquet`, filtered to a null
  `yes_settlement`; one-sided is the `role='taker'` sum, total is all rows).
  Zero conditions are closed with a null settlement, so this repo's
  join has **no settlement-mapping gap**: the gap is upstream, in the captured
  market state, not in the mapping. The affected positions stay null — no value
  or timestamp is imputed — and the factor fit excludes them as right-censored
  rows.

## Implications for this dashboard (Polymarket MVP)

1. **Bars and backtests can use the full tape**, 2024-10 → 2026-10. The fills are
   clean enough for OHLCV construction.
2. **Execution has five profiles.** Frictionless is an explicit zero-cost
   baseline; Optimistic, Conservative and Stress use absolute bps with a minimum
   absolute slippage; Book alone needs the 2026 L2 data and falls back to
   Conservative, with the reason recorded. A pre-2026 run can never be priced
   as Book, and the UI says so before submission.
3. **The MVP can ship without books.** v1 is price/indicator/backtest work;
   L2 replay is already v2.
4. **Show coverage, not just candles.** The UI must render the June–July seasonal
   gap and the pre-2026 "no depth" state explicitly.
5. **Never treat the 2026 cut as a regime change.** It is when Predexon started
   collecting. A strategy that "works only in 2026" may be measuring data
   availability, not market behaviour.

## Open caveats

- Predexon provides L2 snapshots, not full queue position; 2026 execution claims
  are still bounded.
- ESPN publication latency is a pre-registered 30 s bound, not a measured field.
- 57 moneyline markets were still open at the report date; settlement is pending
  for those.
- Kalshi's 2026 data exists upstream but is deliberately not part of the MVP.

## Sources

- `FundedBetBacktesting/docs/DATA_REGISTER.md` — paths, sizes, licences.
- `docs/SESSION_MASTER_2026-10-26_GATES_EVENTS_CREATION.md` §6 — coverage table.
- `docs/CHANGELOG.md` (2026-10-26) — Kalshi L1, no free pre-2026 depth.
- `docs/families/README.md` — pre-2026 data status.
- `.trail/learnings/2026-10-26-no-free-pre-2026-football-depth-malik10113.md`
- `.trail/learnings/2026-10-26-pre-2026-tape-selects-no-carry-malik10113.md`
- `reports/polymarket/epl_data_quality.md` — 2026-10-19 quality and leakage report.
- Direct reads: `epl_moneyline_tape.parquet` (3,517,070 rows),
  `orderbooks_compact` (2026-01…05, 08…10).
