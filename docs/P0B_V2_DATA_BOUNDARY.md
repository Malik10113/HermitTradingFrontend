# P0-b v2 data boundary — checking 2024 before declaring it unavailable

> Written 2026-12-02 for feature F1. Companion to [`P0B_V2_HANDOFF.md`](P0B_V2_HANDOFF.md) §2,
> which asks for one upstream check before "2024 not available" is recorded. All counts below are
> measured read-only over the registered sources; nothing was built, copied or rewritten.

## Verdict

**2024 May→August pair not available.** The 2024-10 panel start is a builder choice, not
absent data, and it is the earliest month the current tape can support.

## The upstream check the handoff asked for

- The trade tape behind the moneyline tapes is now registered:
  [`polymarket_sii_trades_monthly`](DATA_REGISTER.md#polymarket_sii_trades_monthly) —
  `/root/FundedBetBacktesting/data/polymarket/sii/trades_monthly/`, 48 zstd Parquet partitions
  plus `_manifest.json`, 172,122,096 rows, 7,264,347,933 bytes, 2022-11..2026-10, MIT, read-only.
- Big-4 **match-level** markets that exist before the derived tape starts: **207 markets /
  69 matches**, carrying **27,640 fills** from **2024-08-13T19:19:00Z** to
  **2024-10-06T17:37:29Z**, across **5,284 wallets**, **$1,913,308.89** notional.
- Those 207 markets are a partial August–October window only. Their outcome is not in the
  registered settlement table, so they cannot be scored: it has **0 rows** for all 207 of them.

## Exact counts proving May→August 2024 fails

| Check | Count | Meaning |
|---|---:|---|
| Big-4 match markets with `end_date` in 2024-05 | **0** | no May 2024 decision month |
| Match-level markets created before 2024-08-01 | **0** | nothing to select a May cohort on |
| Settlement rows for the 207 pre-tape markets | **0** | the partial window cannot be evaluated |

League start cross-check, same sources: EPL match-level markets start **2024-08-13**; La Liga,
Bundesliga and Ligue 1 start **2025-08-15**; the registered results table's first EPL row is
**2024-10-19**. So there is no Big-4 league in play in May 2024 at all.

## Why the panel starts at 2024-10

The derived `football_moneyline_tape.parquet` starts 2024-10-08. The sibling builder restricts
match-level markets with `EPL_START` and `DATED_MATCH`: the tape begins where a dated EPL match
market first clears those filters, not where the raw trades stop. Extending to the 207 August 2024
markets would need a settlement source that does not exist for them — a separate, pre-registered
decision. This atom does not lower `EPL_START`, accept `-vs-` slugs, or add a settlement source.

The consequence for the handoff is unchanged: the 2024 May→August pair cannot be formed, so the
gap-aware rule applies only to 2025 and 2026, and the 2024-10 sensitivity month stays a
sensitivity ([`P0B_V2_HANDOFF.md`](P0B_V2_HANDOFF.md) §2–§3).
