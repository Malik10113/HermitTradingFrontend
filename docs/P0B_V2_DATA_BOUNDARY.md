# P0-b v2 data boundary — 2024 availability after the undated-market fix

> Revised 2026-12-02. Companion to [`P0B_V2_HANDOFF.md`](P0B_V2_HANDOFF.md) §2. The first
> version of this note recorded the 2024 August–September markets as unusable; the sibling
> builder was then fixed to resolve their legacy undated slugs. This note records both facts:
> the May→August pair is still impossible, and the August–September window is now available.

## Verdict

- **2024 May→August pair: not available.** No Big-4 match markets exist in May 2024. The
  earliest EPL match market is 2024-08-13; La Liga and Ligue 1 start 2025-08-15, the
  Bundesliga 2025-08-22.
- **2024 August–September: now available.** The 207 legacy EPL markets (69 matches, 27,640
  fills) are in the tape and the settlement map after the 2026-12-02 fix. They add
  **2024-08 and 2024-09 as panel months**, not as A2/A3 holdout months: both cohorts are
  empty at those two month ends (see below). The tape's **event-date** coverage starts
  2024-08-16; its first fill timestamp is 2024-08-13T19:19Z.

## What changed on 2026-12-02

The sibling repo (`/root/FundedBetBacktesting`, branch `fix/epl-undated-2024`, commit
`66970bd`) was fixed as a bug, not a feature:

- `EPL_START` moves from `2024-10-01` to `2024-08-01`, the start of the 2024-25 season.
- The legacy `epl-<home>-vs-<away>` (and `...-oct-5`) convention is resolved to a dated match
  key from `big4_matches` by normalised team pair and season. A pair that does not resolve to
  exactly one fixture stays excluded; no date is guessed.
- Legacy event titles with an `EPL: ` prefix are parsed after stripping the prefix.
- `brighton hove albion` and `wolverhampton` normalise to their full club names.
- The fix has tests for the three legs, `win-vs`/`beat` phrasings, ambiguous pairs, unknown
  teams, corrupt `end_date`s, and the settlement expansion.

Measured after the rebuild:

| Fact | Count |
|---|---:|
| Legacy EPL markets | **207** |
| Distinct matches | **69** |
| Fills added to the tape | **27,640** |
| Selection rows in `polymarket_markets.parquet` | **414** |
| `settlement_match = true` on those rows | **414 / 414** |
| Settlement-mismatch rows in the whole build | **0** |
| Tape event-date coverage | **2024-08-16 … 2026-10-17** (first fill 2024-08-13T19:19Z) |
| Panel coverage | **2024-08 … 2026-10** (129,546 rows, 14,051 wallets) |

The 414/414 settlement check is the mapping validation: each legacy market's published
`outcome_prices` agrees with the scoreline of the single `big4_matches` fixture it resolved to.

## Why the v2 holdout does not change

Cohort membership at the new early month ends, from the rebuilt panel:

| Month end | `a2_scalable_sharp` | `a3_whale_sharp` | `active_10k` |
|---|---:|---:|---:|
| 2024-08 | 0 | 0 | 9 |
| 2024-09 | 0 | 0 | 36 |
| 2024-10 | 1 | 0 | 43 |
| 2024-11 | 5 | 1 | 75 |

The primary cohorts need 20 resolved markets and 31 days of activity, which the August–
September window cannot supply. The registered v2 holdout therefore stays
**2024-11 … 2026-08**, and `2024-10` stays the sensitivity month. The extension is available
for a future v3 or a descriptive analysis; it does not enter the v2 verdict.

A sensitivity run on the **pre-extension tape** (7,763,815 fills, panel 127,290 rows /
13,965 wallets / 25 months) with the same v2 registration rejects both hypotheses as well
(A2 `p_adjusted = 0.0346`, A3 `p_adjusted = 0.0270`), so the v2 conclusion is not an artefact
of the added 2024 window.

## Reproduce the counts (read-only)

Paths are relative to the sibling repo; every query is a `read_parquet` scan and writes
nothing.

```python
import duckdb

con = duckdb.connect()
sii = "data/polymarket/sii/markets.parquet"
tape = "data/polymarket/football/football_moneyline_tape.parquet"
results = "data/results/polymarket_markets.parquet"

con.execute(f"""
CREATE TEMP VIEW legacy AS
SELECT condition_id
FROM read_parquet('{sii}')
WHERE lower(split_part(event_slug, '-', 1)) IN ('epl', 'lal', 'bun', 'fl1')
  AND event_slug LIKE '%-vs-%'
  AND created_at < TIMESTAMP '2024-10-08'
""")

# 207 markets, 0 in May 2024, 69 distinct resolved match keys
print(con.sql("SELECT count(*) FROM legacy").fetchall())
print(con.sql(f"""
SELECT count(*) FROM read_parquet('{results}') r
SEMI JOIN legacy l ON r.market_id = l.condition_id
""").fetchall())
print(con.sql(f"""
SELECT count(*), count(DISTINCT match_key)
FROM read_parquet('{results}') r SEMI JOIN legacy l ON r.market_id = l.condition_id
""").fetchall())

# 27,640 fills and the tape's first event date
print(con.sql(f"""
SELECT count(*), count(DISTINCT condition_id), min(event_date), max(event_date)
FROM read_parquet('{tape}') t SEMI JOIN legacy l USING (condition_id)
""").fetchall())

# 0 settlement disagreements on the 414 legacy selection rows
print(con.sql(f"""
SELECT count(*) FILTER (WHERE settlement_match = false)
FROM read_parquet('{results}') r SEMI JOIN legacy l ON r.market_id = l.condition_id
""").fetchall())
```

The May-2024 check is the same `markets` scan with the Big-4 match filter
(`lower(split_part(event_slug, '-', 1)) IN ('epl','lal','bun','fl1') AND
event_slug LIKE '%-vs-%'`) and `end_date >= DATE '2024-05-01' AND end_date <
DATE '2024-06-01'`; it returns 0. The unfiltered markets table has 520 rows with
a May-2024 `end_date` for other questions, which is why the filter matters.
