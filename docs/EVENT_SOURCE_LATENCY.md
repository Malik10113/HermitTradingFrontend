# Event-source latency (roadmap §0)

Status: **acceptance not met.** Retrospective measurement only; no live capture has been recorded.
Date: 2026-12-15. Spec: `docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md` §0.
Historical simulation research. Nothing here says a strategy is or will be profitable.

## 1. Question

Our ESPN event file stores `publication_bound_utc = wallclock + 30 s` with `publication_latency_s = 30` on every row
(`docs/edge/R2_registration.json` `decisions_2026_12_15`). That 30 s is an assumed constant bound, not a measured
delay. The registered observation lag `ESPN_OBSERVATION_LAG_S` (`backend/data/copy_trade/edge/contracts.py:59`) is
0. This note records what was measured, what was not, and what lag the exploratory registrations use.

## 2. Sources surveyed

| Source | What it gives | Receive time? | Status |
|---|---|---|---|
| ESPN scoreboard JSON, `https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard?dates={dates}` (`backend/data/lifecycle_backfill.py:48`) | fixture list, event ids | no | not used for timing |
| ESPN summary JSON, `https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/summary?event={event_id}` (`backend/data/lifecycle_backfill.py:49`) | `keyEvents[].wallclock` (goals, cards, VAR, penalties, kickoff) | no | historical cache only |
| Stored ESPN summaries, `/root/FundedBetBacktesting/data/events/espn/summary` (1,007 gzip files) | the same summary JSON | no (see below) | used for the event wallclock |
| Live ESPN polling logs | none | — | `var/raw/espn_live/` does not exist |
| Polymarket YES prints, `var/factors/trader_tape_events.parquet` | fill price and timestamp | fill time, not receive time | used as the market reaction clock |

League slugs used by the backfill: `eng.1` (EPL), `esp.1` (La Liga), `ger.1` (Bundesliga), `fra.1` (Ligue 1).

**Stored cache has no receive times.** The gzip header mtime and the filesystem mtime are identical for every
file sampled (five files, 2026-10-26 10:05 to 10:06 UTC). That is the write time of the cache, not the time an
event reached us. The files cannot give a publication or receive time.

**Other free sources (roadmap §0 item 1).** Not evaluated. Only ESPN and the Polymarket tape were examined.
The roadmap's candidate list (other score APIs, websocket feeds) is open.

## 3. Method (retrospective, tape-jump versus wallclock)

Script: `scripts/edge_latency.py --out var/edge/latency`. Logic: `backend/data/copy_trade/edge/latency.py`.

- Events: ESPN goal rows, season 2026, `wallclock_s` from the summary `keyEvents`.
- Market reaction: for each goal and each team leg, the baseline is the last YES print strictly before
  `wallclock_s - 120 s`. The jump is the first YES print in `[wallclock_s - 120 s, wallclock_s + 120 s]` whose
  move from the baseline is at least `0.03` (`jump_abs`).
- `lag_s = market_jump_s - wallclock_s`. A negative lag means the market moved before ESPN's wallclock stamp.
- Null (`lag_s` null) when there is no baseline or no qualifying jump. Nulls are counted, never filled.
- Outputs: `var/edge/latency/lags.parquet` (LATENCY_SCHEMA, one row per goal) and `var/edge/latency/summary.json`.

## 4. Results

Copied from `var/edge/latency/summary.json` (season 2026, `jump_abs` 0.03, window 120 s). Units: seconds.

| league | n | n_null | median_lag_s | p90_lag_s | p95_lag_s |
|---|---:|---:|---:|---:|---:|
| all | 2977 | 625 | -1.0 | 5.0 | 12.0 |
| bun | 763 | 176 | 0.0 | 6.399999999999977 | 14.699999999999932 |
| epl | 720 | 126 | 2.0 | 5.0 | 10.0 |
| fl1 | 640 | 154 | -4.0 | 2.0 | 14.75 |
| lal | 854 | 169 | -2.0 | 2.0 | 8.599999999999909 |

Values are as stored in `summary.json`, including float representation. `summary.json` is the registered table.
A plain Polars quantile on `lags.parquet` gives slightly different p90/p95 values (up to about 0.4 s on bun and
fl1), because the quantile convention differs. Use the `summary.json` values.

## 5. Interpretation

- The lag measures **market reaction relative to the ESPN event wallclock**. It is not ESPN's publication delay.
- A negative median (all leagues; fl1 and lal) means the market moved before the ESPN wallclock stamp. That can
  mean the market is early, or that the stamp is late. This method cannot separate the two.
- 625 of 2,977 goals (21%) have no qualifying jump in the window and are null.
- The 30 s constant in the data is not supported by this measurement. The measurement does not establish it
  either. Its status stays "assumed".

## 6. The gap

- Publication latency needs live capture. `scripts/capture_espn_live.py` records a receive time per tick
  (`--interval` default 5 s, `--duration` default 3600 s, `--out` default `var/raw/espn_live/`). Run it with
  `--duration` covering live matches.
- No live events have been recorded. Acceptance §0 is not met: it requires at least 20 live events across at least
  2 leagues, with median under 5 s and p95 under 10 s for the source used live, or a documented finding that no
  such source exists.

## 7. Registration decision

- `ESPN_OBSERVATION_LAG_S` stays **0** for exploratory runs (R4, R5 and R6 registrations).
- Sensitivity variant `lag_p95_proxy` = **12 s**, the all-league p95 of the market-reaction lag above. It is a
  **proxy**: a percentile of market reaction, not a measured publication delay. It is labelled that way in the
  registrations.
- Any run with a non-zero lag is a counted variant in `var/edge/holdout_ledger.jsonl`.
- When live capture meets acceptance, the measured live latency replaces the proxy, and that change is a registration
  amendment.

## 8. Reproduction

```bash
uv run python scripts/edge_latency.py --out var/edge/latency
uv run python scripts/capture_espn_live.py --dry-run          # prints planned URLs; no network
uv run python scripts/capture_espn_live.py --duration 7200    # during live matches; writes var/raw/espn_live/
```
