# Data register

This file is generated from [`docs/data_register.json`](data_register.json). Do not edit it by hand: edit the JSON (or use `python scripts/data_register.py add ...`) and then run `python scripts/data_register.py render`.

**Add new data to `docs/data_register.json` before using it; include name, path, source URL, retrieval date, size, license and the exact re-download/rebuild command. Run `python scripts/data_register.py verify` after a restore.**

`data/` is gitignored, so a clone contains no datasets. Every path below must be restored from its source or rebuilt from the recorded command. `verify` reports `MISSING` when a path is absent and `SIZE_DRIFT` when the measured size differs from the registered size by more than 10%.

Registered: **21 datasets** (12 raw, 9 derived), **11.2 GB** on disk at registration.

## Datasets

| Name | Kind | Path | Size | Source | Retrieved | License |
|---|---|---|---:|---|---|---|
| `espn_match_lifecycle` | derived | `var/lifecycle/match_lifecycle.parquet` | 48.2 KB | Derived from ESPN public site/core API keyEvents (kickoff and end-regular-time wallclock) | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `polymarket_epl_tape` | raw | `../FundedBetBacktesting/data/polymarket/epl/epl_moneyline_tape.parquet` | 173.1 MB | Derived from SII sports trades + market metadata (EPL moneyline) | 2026-11-18 | MIT (upstream SII data); this repo does not redistribute it |
| `polymarket_football_tape` | raw | `../FundedBetBacktesting/data/polymarket/football/football_moneyline_tape.parquet` | 378.3 MB | Derived from SII sports trades + market metadata (Big-4 moneyline) | 2026-12-02 | MIT (upstream SII data); this repo does not redistribute it |
| `polymarket_sii_markets` | raw | `../FundedBetBacktesting/data/polymarket/sii/markets.parquet` | 545.5 MB | SII Polymarket market metadata | 2026-11-18 | MIT (upstream SII metadata); this repo does not redistribute it |
| `polymarket_results_markets` | raw | `../FundedBetBacktesting/data/results/polymarket_markets.parquet` | 1.3 MB | Derived from local SII market metadata + Big-4 results | 2026-12-02 | MIT (upstream SII metadata) |
| `polymarket_orderbooks_compact` | raw | `../FundedBetBacktesting/data/cache/orderbooks_compact` | 1.6 GB | Derived compaction of the Predexon per-token L2 files | 2026-11-18 | Predexon API terms of service; not redistributable |
| `espn_fixture_map` | raw | `../FundedBetBacktesting/data/events/fixture_map.parquet` | 32.9 KB | ESPN fixture spine (match_key to event id) | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `espn_summary_cache` | raw | `../FundedBetBacktesting/data/events/espn/summary` | 34.1 MB | ESPN match summaries with keyEvents kickoff/end wallclock | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `espn_match_events` | raw | `../FundedBetBacktesting/data/events/match_events.parquet` | 329.1 KB | ESPN in-play match events (goals, cards, VAR, penalties) for the match spine | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `trader_factor_panel` | derived | `var/factors/trader_factor_panel.parquet` | 339.0 KB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-11-30 | Internal derived artifact |
| `trader_model_fit` | derived | `var/factors/trader_model_fit.json` | 20.8 KB | Derived from trader_factor_panel, the wallet-event cache, polymarket_markets, match_lifecycle, and settlement | 2026-12-01 | Internal derived artifact |
| `trader_monthly_leaderboards` | derived | `var/factors/trader_monthly_leaderboards.json` | 5.5 MB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-11-30 | Internal derived artifact |
| `trader_tape_events` | derived | `var/factors/trader_tape_events.parquet` | 494.6 MB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-11-30 | Internal derived artifact |
| `polymarket_sii_trades_monthly` | raw | `../FundedBetBacktesting/data/polymarket/sii/trades_monthly` | 7.3 GB | Upstream SII Polymarket trade tape (monthly zstd Parquet partitions + _manifest.json) | 2026-12-02 | MIT (upstream SII data); this repo does not redistribute it |
| `edge_layers` | derived | `var/edge/` | 650.5 MB | trader_tape_events, match_lifecycle, espn_match_events, espn_fixture_map, polymarket_sii_markets (token map), polymarket_orderbooks_compact (read-only, as-of) | built 2026-12-15, layer version sha256:7f4d65e6…f30048 | Internal derived artifact |
| `polymarket_events` | raw | `../FundedBetBacktesting/data/results/polymarket_events.parquet` | 63.4 KB | sibling-repo results table of mapped Polymarket events (match spine). The upstream source URL and builder are not recorded in this repo. | not recorded; file mtime 2026-12-02, measured 2026-12-15 | not recorded in this repo; owner to confirm. This repo does not redistribute it. |
| `edge_latency_lags` | derived | `var/edge/latency/lags.parquet` | 32.6 KB | derived from `trader_tape_events` (YES prints) and `espn_match_events` goal rows by `scripts/edge_latency.py` (method `tape_jump_vs_wallclock`). The ESPN-derived timestamps fall under the ESPN terms of service (personal research use only). | built 2026-12-15 (local mtime 03:17) | internal derived artifact; contains ESPN-derived timestamps (ESPN terms: personal research use only, not redistributable) |
| `football_data_closes` | raw | `var/external/football_data/*.csv` | 4.6 MB | football-data.co.uk season CSVs (E0, SP1, D1, F1; seasons 2019/20-2025/26), Pinnacle closing 1X2 (PSCH/PSCD/PSCA) and Betfair Exchange closing 1X2 | 2026-12-19T01:44:34.479850+00:00 | football-data.co.uk: free for private individuals only, not for commercial or data-training products; owner accepted these terms for a one-off private-research download on 2026-12-19; not redistributed |
| `edge2_outside_closes` | derived | `var/external/football_data/outside.parquet` | 288.5 KB | derived from `football_data_closes` and `espn_match_lifecycle` by `scripts/fetch_football_data.py --build` (team codes: backend/data/challenge/edge2/team_codes.csv) | 2026-12-19T01:44:34.479850+00:00 | internal derived artifact; football-data.co.uk private-use terms apply |
| `edge2_events_2025` | derived | `var/edge2/events_2025.parquet` | 38.4 KB | derived from the cached ESPN summaries `var/raw/espn/summary` (lifecycle backfill cache) and `espn_match_lifecycle` by `scripts/build_edge2_events.py` | built 2026-12-19 | internal derived artifact; contains ESPN-derived timestamps (ESPN terms: personal research use only, not redistributable) |
| `polymarket_trade_clock` | raw | `var/external/polymarket_clock/ (trades/<condition_id>.parquet, clock.parquet, manifest.json)` | 95.6 MB | Polymarket public Data API v2 trades per condition (cursor-paged), fetched by scripts/fetch_polymarket_clock.py; only condition_id, transaction_hash, api_ts, price, size, side, outcome_index are stored (no wallet or profile fields) | 2026-12-19 | Polymarket public API terms; private research use; not redistributed |

## Re-download and rebuild notes

### `espn_match_lifecycle`

- **Path:** `var/lifecycle/match_lifecycle.parquet`
- **Kind:** derived
- **Source:** Derived from ESPN public site/core API keyEvents (kickoff and end-regular-time wallclock) <https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/summary>
- **Retrieved:** 2026-11-18
- **Size:** 48.2 KB (48,248 bytes)
- **License:** ESPN terms of service; personal research use only, not redistributable
- **Re-download / rebuild:**

  ```bash
  python scripts/build_match_lifecycle.py
  ```
- **Notes:** One row per match: actual_kickoff_utc, actual_end_utc, source=espn_keyevents, precision=observed. Built by scripts/build_match_lifecycle.py; 2026 fixtures use data/events/espn/summary plus events/fixture_map.parquet (1,006/1,007 with both events); pre-2026 is backfilled through the ESPN scoreboard API. Rows without wallclock are omitted and phase is unknown, never a nominal duration. The derived file lives under var/; the local build is 54,945 bytes. A clean clone has no file until scripts/build_match_lifecycle.py runs. **Implausible pre-2026 rows (measured 2026-12-19, read-only):** of 874 matches with kickoff year <= 2025, 177 have actual_end - actual_kickoff outside 100..180 minutes (170 at 0 minutes, at impossible clock times such as epl-ars-ast-2025-01-18 kicking off 2025-01-19 04:55:54 UTC; a few span up to 72,006 minutes) and 8 have an actual kickoff date more than 1 day from the match-key date. The tape's phase and minute labels derive from these kickoffs, so such matches carry wrong pre-match/in-play labels. edge2 excludes them with `backend/data/challenge/edge2/inputs.py::lifecycle_plausibility`; C3 v1 (`backend/data/challenge/edge_map.py`) did not, so its 2025 timing cells include them. The cause (scoreboard backfill vs keyEvents wallclock) is not yet diagnosed. **Rebuilt 2026-12-19 with builder lifecycle-1.1.0** (`lifecycle.observed_rejection`: duration 100–180 min, kickoff within −30/+120 min of the ESPN header date, halftime 30–75 min, second half 0–40 min after halftime). Cause of the bad rows: the cached pre-2026 ESPN keyEvents wallclocks were ingest timestamps, not match time. 179 pre-2026 rows were rejected (177 duration, 2 header) and are now absent (phase unknown); 1,701 rows remain; no time was substituted.

### `polymarket_epl_tape`

- **Path:** `../FundedBetBacktesting/data/polymarket/epl/epl_moneyline_tape.parquet`
- **Kind:** raw
- **Source:** Derived from SII sports trades + market metadata (EPL moneyline) <https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data>
- **Retrieved:** 2026-11-18
- **Size:** 173.1 MB (173,110,881 bytes)
- **License:** MIT (upstream SII data); this repo does not redistribute it
- **Re-download / rebuild:**

  ```bash
  python scripts/build_bars.py --all --league epl
  ```
- **Notes:** Read-only v1 source. One row per fill with YES-normalised price_yes and USD notional usd_amount; token_amount is contracts. Provenance: SII-WANGZJ/Polymarket_data on HuggingFace, transformed by the sibling repo. See docs/IMPLEMENTATION.md.

### `polymarket_football_tape`

- **Path:** `../FundedBetBacktesting/data/polymarket/football/football_moneyline_tape.parquet`
- **Kind:** raw
- **Source:** Derived from SII sports trades + market metadata (Big-4 moneyline) <https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data>
- **Retrieved:** 2026-12-02
- **Size:** 378.3 MB (378,343,223 bytes)
- **License:** MIT (upstream SII data); this repo does not redistribute it
- **Re-download / rebuild:**

  ```bash
  cd ../FundedBetBacktesting && python scripts/build_football_tape.py --refresh
  ```
- **Notes:** Read-only v1 source for the Big-4 leagues. One row per fill with YES-normalised price_yes and USD notional usd_amount. Coverage starts 2024-08-16 after the 2026-12-02 fix that resolved 69 legacy undated EPL events (207 markets, 27,640 fills) to dated match keys from big4_matches; the previous tape started 2024-10-08. Provenance: SII-WANGZJ/Polymarket_data on HuggingFace, transformed by the sibling repo. See docs/IMPLEMENTATION.md.

### `polymarket_sii_markets`

- **Path:** `../FundedBetBacktesting/data/polymarket/sii/markets.parquet`
- **Kind:** raw
- **Source:** SII Polymarket market metadata <https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data>
- **Retrieved:** 2026-11-18
- **Size:** 545.5 MB (545,510,579 bytes)
- **License:** MIT (upstream SII metadata); this repo does not redistribute it
- **Re-download / rebuild:**

  ```bash
  restore from the sibling repo; never modified
  ```
- **Notes:** Read-only metadata source: condition_id, slug, token1/token2, end_date and outcome_prices. 4,049,900 rows upstream. This repo uses it for the YES/NO instrument pair and expiry, never writes it. See docs/IMPLEMENTATION.md.

### `polymarket_results_markets`

- **Path:** `../FundedBetBacktesting/data/results/polymarket_markets.parquet`
- **Kind:** raw
- **Source:** Derived from local SII market metadata + Big-4 results <https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data>
- **Retrieved:** 2026-12-02
- **Size:** 1.3 MB (1,338,203 bytes)
- **License:** MIT (upstream SII metadata)
- **Re-download / rebuild:**

  ```bash
  cd ../FundedBetBacktesting && python -c "from polymarket_research.data.market_results import build_market_results; build_market_results()"
  ```
- **Notes:** Derived in the sibling repo from local SII market metadata plus Big-4 results. The result side inherits football-data.co.uk terms (personal use; not redistributable) and the metadata side is MIT. One row per (market_id, selection_index); settlement_value is 0/1. The 2026-12-02 rebuild resolved the 207 legacy 2024-08/09 EPL markets from big4_matches; all 414 of their selection rows carry settlement_match=true. This repo indexes it into var/settlement/ and never rebuilds or edits the source table.

### `polymarket_orderbooks_compact`

- **Path:** `../FundedBetBacktesting/data/cache/orderbooks_compact`
- **Kind:** raw
- **Source:** Derived compaction of the Predexon per-token L2 files <https://api.predexon.com/v2/polymarket/orderbooks>
- **Retrieved:** 2026-11-18
- **Size:** 1.6 GB (1,550,607,921 bytes)
- **License:** Predexon API terms of service; not redistributable
- **Re-download / rebuild:**

  ```bash
  v1 reads coverage only; L2 replay is deferred to v2
  ```
- **Notes:** Predexon L2 snapshots, 2026-01-01..2026-10-21 (17,182,464 rows; no 2026-06/07 partitions because the Big-4 seasons are off). Snapshots carry depth but no queue position. v1 reads coverage and the latest snapshot at or before a decision; in addition (C3 F2 scope change), `backend/data/challenge/spreads.py`, run by `scripts/challenge_spreads.py`, reads every snapshot's `best_bid`, `best_ask`, `timestamp_ms`, `indexed_at_ms` and `book_hash` read-only to build measured half-spread distributions per mid-price band, written under `var/challenge/spreads/`; quote-side only, no outcome or edge metric. Tick-by-tick L2 replay is deferred to v2. Read-only; not redistributed. Freshness study (measured 2026-12-15; `var/edge/freshness/freshness_summary.json`, written by `scripts/edge_freshness.py`; staleness 60 s; 16,106,035 gaps over 35,834 token-months): gap median 15.0 s, p90 3199.7 s, share of gaps > 60 s 0.372, share of token-time fresh 0.016. Quiet-book rule (owner decision, 2026-12-15): a snapshot stays valid until the next taker print on the token, capped at 6 h. Change-driven probe (measured 2026-12-15): in-play median print-to-snapshot lag 2–3 s; pre-match 21–27 s; 3–5 % of pre-match prints have no snapshot within 1 h.

### `espn_fixture_map`

- **Path:** `../FundedBetBacktesting/data/events/fixture_map.parquet`
- **Kind:** raw
- **Source:** ESPN fixture spine (match_key to event id) <https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/scoreboard>
- **Retrieved:** 2026-11-18
- **Size:** 32.9 KB (32,882 bytes)
- **License:** ESPN terms of service; personal research use only, not redistributable
- **Re-download / rebuild:**

  ```bash
  python scripts/build_match_lifecycle.py
  ```
- **Notes:** ESPN fixture spine mapping match_key to event id; used by scripts/build_match_lifecycle.py. ESPN terms of service: personal research use only, not redistributable.

### `espn_summary_cache`

- **Path:** `../FundedBetBacktesting/data/events/espn/summary`
- **Kind:** raw
- **Source:** ESPN match summaries with keyEvents kickoff/end wallclock <https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/summary>
- **Retrieved:** 2026-11-18
- **Size:** 34.1 MB (34,147,446 bytes)
- **License:** ESPN terms of service; personal research use only, not redistributable
- **Re-download / rebuild:**

  ```bash
  python scripts/build_match_lifecycle.py
  ```
- **Notes:** 2026 ESPN match-summary cache (1,006/1,007 fixtures with both kickoff and end-regular-time wallclocks). Only keyEvents[].wallclock is read for lifecycle; pre-2026 backfill is cached under var/raw/espn. ESPN terms of service: personal research use only, not redistributable.

### `espn_match_events`

- **Path:** `../FundedBetBacktesting/data/events/match_events.parquet`
- **Kind:** raw
- **Source:** ESPN in-play match events (goals, cards, VAR, penalties) for the match spine <https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/summary>
- **Retrieved:** 2026-11-18
- **Size:** 329.1 KB (329,111 bytes)
- **License:** ESPN terms of service; personal research use only, not redistributable
- **Re-download / rebuild:**

  ```bash
  restore from the sibling repo; never modified
  ```
- **Notes:** One row per observed in-play event (match_key, event_type, wallclock_utc, team, event_text, sequence); 7,678 rows across 1,006 matches, 2026-01-01..2026-10-18 (last observed wallclock 2026-10-18T20:49Z). The chart reads goal types only (goal, goal---*, own-goal, penalty---scored); cards, VAR decisions and missed/saved penalties are never returned. Read-only; this repo never rebuilds or edits it.

### `trader_factor_panel`

- **Path:** `var/factors/trader_factor_panel.parquet`
- **Kind:** derived
- **Source:** Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_factor_panel.parquet>
- **Retrieved:** 2026-11-30
- **Size:** 339.0 KB (339,004 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** Point-in-time top-50 Polymarket football trader rankings (shrunk_roi, net_pnl_usd, shrunk_clv), the 18 core factors and their cohort z-scores. Materialised as 1,251 (snapshot, wallet) rows across 26 monthly checkpoints (2024-10..2026-10) and 309 distinct wallets. The companion fit is `var/factors/trader_model_fit.json` (20,784 bytes). The panel is small because it holds one row per checkpoint per ranked wallet; the regression expands each checkpoint's later fills into observations (1,487,457 fitted, see the model-fit register entry). The builder streams one projected, time-cut snapshot at a time and never materialises the 15.5M-row event table; the production build completed in 2m36s at 3.68 GiB peak RSS after the columnar numpy/Polars rewrite.

### `trader_model_fit`

- **Path:** `var/factors/trader_model_fit.json`
- **Kind:** derived
- **Source:** Derived from trader_factor_panel, the wallet-event cache, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_model_fit.json>
- **Retrieved:** 2026-12-01
- **Size:** 20.8 KB (20,784 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** Walk-forward panel Ridge fit of the 18 factors (l2_alpha=10, HC1 covariance, league/leg fixed effects, composite target from clv + markout_6h + net_return). 1,487,457 fitted observations (1,366,287 train through 2026-05-31, 121,170 holdout 2026-06-01..2026-09-30); 293 right-censored rows excluded. Train r2=0.0028 / holdout r2=-0.0638; Spearman IC=-0.186 train / -0.369 holdout; 37,808 missing factor/control cells imputed to the training mean. The fit is descriptive, not a profitability claim. The file lives under var/ and is absent from a clean clone until the builder runs.

### `trader_monthly_leaderboards`

- **Path:** `var/factors/trader_monthly_leaderboards.json`
- **Kind:** derived
- **Source:** Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_monthly_leaderboards.json>
- **Retrieved:** 2026-11-30
- **Size:** 5.5 MB (5,497,707 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_leaderboards.py
  ```
- **Notes:** Cumulative month-end top-50 leaderboards from the start of the tape through each month end (2024-10..2026-10; 25 months) for shrunk_roi, net_pnl_usd and shrunk_clv, schema v2. 1,227 rows per metric (3,681 total) across 491 distinct wallets. Every row also carries notional_shrunk_roi, days_since_last_trade, active_within_31d, active_in_month, pre_kickoff_roi, in_play_roi (known kickoff only; unknown lifecycle excluded from both timing buckets), no_buy_notional_share, mid_band_notional_share, clv_coverage_ratio, is_a2_scalable_sharp and is_a3_whale_sharp. Read by GET /api/factors/top-traders/monthly (active_only, cohort) and the Factors page. Median over 2,983 unique wallet-months: shrunk_roi 7.32%, notional_shrunk_roi 5.10%, pre_kickoff_roi 15.97%, in_play_roi 4.47%, no_buy_notional_share 30.23%, mid_band_notional_share 37.21%, clv_coverage_ratio 93.87%. The ROI board flags 169 A2 and 93 A3 wallet-months (82 and 44 distinct wallets). The artifact lives under var/ and is absent from a clean clone until the builder runs.

### `trader_tape_events`

- **Path:** `var/factors/trader_tape_events.parquet`
- **Kind:** derived
- **Source:** Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_tape_events.parquet>
- **Retrieved:** 2026-11-30
- **Size:** 494.6 MB (494,567,790 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** One row per (fill, role) wallet event: 15,527,630 rows of the 35-column contract (the 32nd of 35 columns is `settlement_known`; the 35th is `event_date`), streamed from the football tape in 500k-row chunks and external-sorted by DuckDB into the canonical wallet-first order. The on-disk `var/factors/trader_tape_events.parquet` predates the `settlement_known` column and is a 34-column artifact; rebuild it with `uv run python scripts/build_trader_factors.py` (AGENTS.md §4). Read only through projections (24 factor columns, 14 rank columns, 14 observation columns) with a timestamp cutoff per snapshot. The on-disk 2026-12-01 artifact is the 34-column, 494,567,790-byte build; the 35-column rebuild is pending. the file lives under var/ and is absent from a clean clone. **Naked sells and conversions (measured 2026-12-01, read-only over the football tape):** the tape records no conversion, merge or CTF event, and `neg_risk = 1` for all 5,781 conditions, so that flag does not discriminate conversions either. A sell with no recorded buy therefore has cause `unknown`; buy-side quantity is never fabricated (AGENTS.md §2). Over 15,527,630 rows (7,763,815 fills × 2 roles; 260,228 wallets, 5,781 conditions) the same 3,622,175 `(wallet, condition, token)` pairs are classified two ways; both are measured 2026-12-01, read-only, over the registered tape, and their class USD must not be added across views. **Shipped-clamp view** (`tape.wallet_inventory_completeness`; ordering-based, what the code computes): `no_buy_any` **2,235,128** pairs (61.7%, $650.5 M sell notional, 1,299.4 M naked tokens) and both legs present but an ordered sell still exceeding the on-tape buys **≈323,097** pairs, with matched pairs making up the rest of the 3,622,175; fill-level naked notional is **$904,478,577** of **$1,115,404,000** total sell USD (81.1%). **Order-independent view** (the earlier probe definition, kept for continuity with the WS3 research numbers): pairs with both legs where sells exceed buys **248,160** (±36 float-tie pairs against the previously documented 248,124/248,157), a **376,905,200**-token deficit, **$327,475,447** sell USD in the class and **$237,909,671** clamp-naked USD. Tie-order epsilon: events sharing `(timestamp, log_index, transaction_hash)` order arbitrarily, so a replica differs by ~0.1 % on a bucket (36,440 vs 36,472 in the Polars spot-check); a 2026-12-01 DuckDB replication run gives 2,235,128 `no_buy_any` pairs, 323,123 both-legs-naked pairs (Δ26), 248,159 sell-exceeds-buy pairs (Δ1), 376,905,236 deficit tokens (Δ36), $327,481,754 class sell USD (0.002 %) and $237,909,671 clamp-naked USD. Reproduce the shipped-clamp view with this bucketed DuckDB replica (one scan into a scratch table, then 64 `hash(wallet) % 64` buckets, `SET memory_limit='4GB'`, scratch under `/tmp`; measured 96 s, under the 600 s bound):

```bash
uv run --no-sync python - <<'PY'
from __future__ import annotations

import shutil
import time
from pathlib import Path

import duckdb

TAPE = "/root/FundedBetBacktesting/data/polymarket/football/football_moneyline_tape.parquet"
WORK = Path("/tmp/opencode/wf3d_pairs.duckdb")
BUCKETS = 64
TMP = Path("/tmp/opencode/wf3d_duckdb_tmp")


def main() -> None:
    started = time.perf_counter()
    if WORK.exists():
        WORK.unlink()
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)
    c = duckdb.connect(str(WORK))
    c.execute("SET memory_limit='4GB'")
    c.execute("SET threads=4")
    c.execute(f"SET temp_directory='{TMP}'")
    c.execute("SET preserve_insertion_order=false")

    c.execute(
        f"""
        CREATE TABLE ev AS
        WITH tape AS (
            SELECT condition_id, timestamp, log_index, transaction_hash,
                   nonusdc_side, price_yes, token_amount, maker, taker,
                   maker_direction, taker_direction
            FROM read_parquet('{TAPE}')
        ),
        mapped AS (
            SELECT condition_id, timestamp, log_index, transaction_hash,
                   CASE nonusdc_side WHEN 'token1' THEN 'YES'
                                     WHEN 'token2' THEN 'NO'
                                     WHEN 'yes' THEN 'YES'
                                     WHEN 'no' THEN 'NO' END AS token_symbol,
                   CASE WHEN token_symbol IS NULL THEN NULL
                        WHEN token_symbol = 'YES' THEN price_yes
                        ELSE 1.0 - price_yes END AS exec_price,
                   maker, taker, maker_direction, taker_direction,
                   token_amount
            FROM tape
        ),
        roles AS (
            SELECT taker AS wallet, condition_id, token_symbol, timestamp,
                   log_index, transaction_hash,
                   CASE WHEN taker_direction = 'BUY' THEN token_amount
                        ELSE -token_amount END AS signed_tokens,
                   exec_price
            FROM mapped
            UNION ALL
            SELECT maker AS wallet, condition_id, token_symbol, timestamp,
                   log_index, transaction_hash,
                   CASE WHEN maker_direction = 'BUY' THEN token_amount
                        ELSE -token_amount END AS signed_tokens,
                   exec_price
            FROM mapped
        )
        SELECT *, hash(wallet) % {BUCKETS} AS bucket FROM roles
        """
    )
    rows = c.execute("SELECT count(*) FROM ev").fetchone()[0]
    print(f"events: {rows:,} ({time.perf_counter() - started:.1f}s)", flush=True)

    pair_bounds = {
        "n_pairs": "count(*)",
        "n_no_buy_pairs": (
            "count(*) FILTER (WHERE sell_tokens > 0 AND buy_tokens = 0)"
        ),
        "n_both_legs_naked_pairs": (
            "count(*) FILTER (WHERE buy_tokens > 0 AND sell_tokens > 0 "
            "AND naked_tokens > 0)"
        ),
        "sell_usd": "sum(sell_usd)",
        "naked_usd": "sum(naked_usd)",
        "n_sell_gt_buy_pairs": (
            "count(*) FILTER (WHERE buy_tokens > 0 AND sell_tokens > buy_tokens)"
        ),
        "deficit_tokens": (
            "sum(CASE WHEN buy_tokens > 0 AND sell_tokens > buy_tokens "
            "THEN sell_tokens - buy_tokens ELSE 0 END)"
        ),
        "gt_sell_usd": (
            "sum(CASE WHEN buy_tokens > 0 AND sell_tokens > buy_tokens "
            "THEN sell_usd ELSE 0 END)"
        ),
        "gt_naked_usd": (
            "sum(CASE WHEN buy_tokens > 0 AND sell_tokens > buy_tokens "
            "THEN naked_usd ELSE 0 END)"
        ),
    }
    select = ",\n".join(f"{expr} AS {name}" for name, expr in pair_bounds.items())
    totals = None
    for bucket in range(BUCKETS):
        q = f"""
        WITH ordered AS (
            SELECT *,
                   sum(signed_tokens) OVER w AS cum
            FROM ev
            WHERE bucket = {bucket}
            WINDOW w AS (PARTITION BY wallet, condition_id, token_symbol
                         ORDER BY timestamp, log_index, transaction_hash
                         ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
        ),
        positions AS (
            SELECT *,
                   cum - least(
                       min(cum) OVER (PARTITION BY wallet, condition_id,
                                      token_symbol
                                      ORDER BY timestamp, log_index,
                                               transaction_hash
                                      ROWS BETWEEN UNBOUNDED PRECEDING
                                               AND CURRENT ROW),
                       0.0) AS position
            FROM ordered
        ),
        deltas AS (
            SELECT *,
                   position - coalesce(
                       lag(position) OVER (PARTITION BY wallet, condition_id,
                                           token_symbol
                                           ORDER BY timestamp, log_index,
                                                    transaction_hash),
                       0.0) AS delta
            FROM positions
        ),
        fills AS (
            SELECT *,
                   delta - signed_tokens AS uncovered,
                   CASE WHEN delta - signed_tokens
                             > greatest(abs(signed_tokens), 1.0) * 1e-12
                        THEN delta - signed_tokens ELSE 0.0 END AS naked_tokens,
                   CASE WHEN signed_tokens < 0 THEN -signed_tokens ELSE 0.0 END
                       AS sell_tokens,
                   CASE WHEN signed_tokens > 0 THEN signed_tokens ELSE 0.0 END
                       AS buy_tokens,
                   CASE WHEN signed_tokens < 0
                        THEN -signed_tokens * exec_price ELSE 0.0 END AS sell_usd
            FROM deltas
        ),
        pairs AS (
            SELECT wallet, condition_id, token_symbol,
                   sum(buy_tokens) AS buy_tokens,
                   sum(sell_tokens) AS sell_tokens,
                   sum(sell_usd) AS sell_usd,
                   sum(naked_tokens) AS naked_tokens,
                   sum(naked_tokens * exec_price) AS naked_usd
            FROM fills
            GROUP BY 1, 2, 3
        )
        SELECT {select} FROM pairs
        """
        got = c.execute(q).fetchone()
        cols = list(pair_bounds)
        row = dict(zip(cols, got, strict=True))
        if totals is None:
            totals = row
        else:
            for key, value in row.items():
                totals[key] += value
        if bucket % 8 == 7:
            print(f"bucket {bucket + 1}/{BUCKETS} "
                  f"({time.perf_counter() - started:.1f}s)", flush=True)

    print(f"elapsed_s: {time.perf_counter() - started:.1f}")
    for key, value in totals.items():
        if isinstance(value, float):
            print(f"{key}: {value:,.0f}")
        else:
            print(f"{key}: {value:,}")
    c.close()
    WORK.unlink(missing_ok=True)
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
PY```

At fill level 6,318,556 sells carry naked quantity, 5,791,317 of them fully naked, and $904.5 M of $1,115.4 M sell notional (81.1%) is naked; complementary-token purchases explain only 275,990 of the 2,235,128 `no_buy` legs (12.3%). Position-clamped PnL remains the only safe accounting: the sanctioned exposure surface is naked-sell magnitude telemetry (naked tokens/USD/share, fully-naked counts, and wallet inventory completeness with `cause='unknown'`), never a reconstructed buy. The WS3 30-day "30,084 unmatched sells" figure is a count of window fills summed over overlapping snapshots; it is not comparable with the fill-level counts here, and the two must not be mixed.

### `polymarket_sii_trades_monthly`

- **Path:** `../FundedBetBacktesting/data/polymarket/sii/trades_monthly`
- **Kind:** raw
- **Source:** Upstream SII Polymarket trade tape (monthly zstd Parquet partitions + _manifest.json) <https://huggingface.co/datasets/SII-WANGZJ/Polymarket_data>
- **Retrieved:** 2026-12-02
- **Size:** 7.3 GB (7,264,347,933 bytes)
- **License:** MIT (upstream SII data); this repo does not redistribute it
- **Re-download / rebuild:**

  ```bash
  restore from the sibling repo; never modified (upstream rebuild: python scripts/build_trades_db.py)
  ```
- **Notes:** Read-only upstream trade tape behind the derived moneyline tapes. 48 zstd Parquet partitions plus _manifest.json (per-month rows/bytes/seconds) and the builder logs; 172,122,096 rows over 2022-11..2026-10 (the 2022-11 partition is empty at 0 rows). The upstream source is HF SII-WANGZJ/Polymarket_data trades.parquet (45,846,785,710 bytes), rebuilt locally by the sibling scripts/build_trades_db.py. Registered because the v1 tapes cite 'SII sports trades' but no trades dataset was registered (AGENTS.md §4: register before first read). Never written, moved or deleted by this repo; the size is the directory total at registration and this repo never copies it.

### `edge_layers`

- **Path:** `var/edge/`
- **Kind:** derived
- **Source:** trader_tape_events, match_lifecycle, espn_match_events, espn_fixture_map, polymarket_sii_markets (token map), polymarket_orderbooks_compact (read-only, as-of)
- **Retrieved:** built 2026-12-15, layer version sha256:7f4d65e6…f30048
- **Size:** 650.5 MB (650,469,683 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/edge_pipeline.py base --out var/edge
  uv run python scripts/edge_pipeline.py power --out var/edge
  ```
- **Notes:** Copy-trade edge programme (docs/COPY_TRADE_EDGE_PROGRAMME_PLAN.md). Measured 2026-12-15: 23 tape months (2024-08..2026-10; none in 2025-06/07, 2026-06/07), 11,921 tokens (191 unresolved), 5,819 book-mapped tokens (YES = token1 from sii markets; 95.3 % of 2026-02 rows within 0.02 of tape `price_yes`), 2,006 matches; base build 30 s, 2.9 GB peak RSS. Test months 2026-01..05, 08, 09 hold 940 matches by kickoff month, 933 with observed lifecycle and a resolved book-mapped token. `trader_tape_events` on disk is 15,582,910 rows / 496,159,439 bytes (the entry above lists an older build). ESPN `home_score`/`away_score` are null on every row and `publication_latency_s` = 30 on every row; goal rows already exclude VAR-disallowed goals (763/775 finals agree without netting). Size is the recursive file total of `var/edge/` at registration.

### `polymarket_events`

- **Path:** `../FundedBetBacktesting/data/results/polymarket_events.parquet`
- **Kind:** raw
- **Source:** sibling-repo results table of mapped Polymarket events (match spine). The upstream source URL and builder are not recorded in this repo.
- **Retrieved:** not recorded; file mtime 2026-12-02, measured 2026-12-15
- **Size:** 63.4 KB (63,434 bytes)
- **License:** not recorded in this repo; owner to confirm. This repo does not redistribute it.
- **Re-download / rebuild:**

  ```bash
  restore from the sibling repo; never written by this repo (rebuild command not recorded; open item)
  ```
- **Notes:** 2,030 rows, 17 columns (`match_key`, `league`, `event_date`, team names, `match_id`, goals), measured 2026-12-15 by a read-only scan. `docs/BRIEF.md` states 1,961 rows; that figure is stale, and the measured 2,030 is the registered count. Read by `backend/config.py:30` (`POLYMARKET_EVENTS`), `backend/data/sources.py:56` (dataset registry), `backend/data/instruments.py:96`, `backend/data/lifecycle_backfill.py:519`, and `backend/api/routes.py:454` (dataset listing). Registered here because it is read and was not in this register (AGENTS.md §4).

### `edge_latency_lags`

- **Path:** `var/edge/latency/lags.parquet`
- **Kind:** derived
- **Source:** derived from `trader_tape_events` (YES prints) and `espn_match_events` goal rows by `scripts/edge_latency.py` (method `tape_jump_vs_wallclock`). The ESPN-derived timestamps fall under the ESPN terms of service (personal research use only).
- **Retrieved:** built 2026-12-15 (local mtime 03:17)
- **Size:** 32.6 KB (32,631 bytes)
- **License:** internal derived artifact; contains ESPN-derived timestamps (ESPN terms: personal research use only, not redistributable)
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/edge_latency.py --out var/edge/latency
  ```
- **Notes:** 2,977 goal rows (season 2026), 625 with a null lag. **Measured property (2026-12-15):** the market-reaction lag relative to the ESPN event wallclock: the first YES move of at least 0.03 within ±120 s, minus the wallclock. Median −1 s and p95 12 s across all leagues. This is **not** ESPN's publication delay; publication latency is unmeasured and needs live capture. The registered lag stays 0, and a 12 s p95 proxy is a sensitivity variant. Full method, table and decision: `docs/EVENT_SOURCE_LATENCY.md`. The size is `lags.parquet` alone; `summary.json` sits alongside it.

### `football_data_closes`

- **Path:** `var/external/football_data/*.csv`
- **Kind:** raw
- **Source:** football-data.co.uk season CSVs (E0, SP1, D1, F1; seasons 2019/20-2025/26), Pinnacle closing 1X2 (PSCH/PSCD/PSCA) and Betfair Exchange closing 1X2 <https://www.football-data.co.uk/data.php>
- **Retrieved:** 2026-12-19T01:44:34.479850+00:00
- **Size:** 4.6 MB (4,616,700 bytes)
- **License:** football-data.co.uk: free for private individuals only, not for commercial or data-training products; owner accepted these terms for a one-off private-research download on 2026-12-19; not redistributed
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/fetch_football_data.py --build
  ```
- **Notes:** 28 CSVs. The publisher warns Pinnacle odds since 2025-07-23 are systematically out of date; those rows carry stale=true and are excluded from edge2 primary runs. A 2026-12-19 search found no free fresh Pinnacle close for Aug-Dec 2025 (recon notes in the 1219-edge2 run).

### `edge2_outside_closes`

- **Path:** `var/external/football_data/outside.parquet`
- **Kind:** derived
- **Source:** derived from `football_data_closes` and `espn_match_lifecycle` by `scripts/fetch_football_data.py --build` (team codes: backend/data/challenge/edge2/team_codes.csv)
- **Retrieved:** 2026-12-19T01:44:34.479850+00:00
- **Size:** 288.5 KB (288,538 bytes)
- **License:** internal derived artifact; football-data.co.uk private-use terms apply
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/fetch_football_data.py --build
  ```
- **Notes:** outside.parquet now carries closing sources (pinnacle, betfair_exchange) and pre-closing sources (avg_preclose, max_preclose, pinnacle_preclose, betfair_preclose; collected Friday/Tuesday afternoon before the fixture): 4,169 rows over 695 mapped matches after the lifecycle gate; outside_history.parquet 40,262 rows. Pinnacle rows dated >= 2025-07-23 are stale (football-data warning). Size covers both parquets.

### `edge2_events_2025`

- **Path:** `var/edge2/events_2025.parquet`
- **Kind:** derived
- **Source:** derived from the cached ESPN summaries `var/raw/espn/summary` (lifecycle backfill cache) and `espn_match_lifecycle` by `scripts/build_edge2_events.py`
- **Retrieved:** built 2026-12-19
- **Size:** 38.4 KB (38,424 bytes)
- **License:** internal derived artifact; contains ESPN-derived timestamps (ESPN terms: personal research use only, not redistributable)
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_edge2_events.py
  ```
- **Notes:** 4,439 rows over 694 matches (2024-08..2025-12 kickoffs) after the lifecycle plausibility gate: goal 1,979, penalty 231, red_card 147, halftime 694, second_half 694, kickoff 694; excluded matches by reason: duration_out_of_range 177, kickoff_date_mismatch 1, halftime_out_of_window 1, missing_halftime 1. Own goals credited to the side ESPN names (reproduces all 927 ESPN header finals; score_disagree 0). VAR-disallowed goals are not netted.

### `polymarket_trade_clock`

- **Path:** `var/external/polymarket_clock/ (trades/<condition_id>.parquet, clock.parquet, manifest.json)`
- **Kind:** raw
- **Source:** Polymarket public Data API v2 trades per condition (cursor-paged), fetched by scripts/fetch_polymarket_clock.py; only condition_id, transaction_hash, api_ts, price, size, side, outcome_index are stored (no wallet or profile fields) <https://data-api.polymarket.com/v2/trades>
- **Retrieved:** 2026-12-19
- **Size:** 95.6 MB (95,645,585 bytes)
- **License:** Polymarket public API terms; private research use; not redistributed
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/fetch_polymarket_clock.py --months 2024-08..2025-12 --build
  ```
- **Notes:** 3,051 conditions (kickoff 2024-08..2025-12), 1,517,397 API trade rows, clock.parquet 1,517,395 rows keyed by tx_fingerprint (top 64 bits of the tx hash, as backend.data.factors.tape._fingerprint_expr), 2 timestamp conflicts (min kept). Purpose: the SII-derived tape timestamps drift 0 to ~17 h from Polymarket's clock in 2024-10..2025-10 (prices match exactly by tx hash; measured 2026-12-19, recon R-TAPE); edge2 re-times fills by transaction via build_inputs(clock_path=...). Fetched in 2,726 s at ~0.5 s per page.

---

Generated by `scripts/data_register.py render`. Run `python scripts/data_register.py verify` after a restore.
