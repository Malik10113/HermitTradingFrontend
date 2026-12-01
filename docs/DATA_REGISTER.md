# Data register

This file is generated from [`docs/data_register.json`](data_register.json). Do not edit it by hand: edit the JSON (or use `python scripts/data_register.py add ...`) and then run `python scripts/data_register.py render`.

**Add new data to `docs/data_register.json` before using it; include name, path, source URL, retrieval date, size, license and the exact re-download/rebuild command. Run `python scripts/data_register.py verify` after a restore.**

`data/` is gitignored, so a clone contains no datasets. Every path below must be restored from its source or rebuilt from the recorded command. `verify` reports `MISSING` when a path is absent and `SIZE_DRIFT` when the measured size differs from the registered size by more than 10%.

Registered: **13 datasets** (8 raw, 5 derived), **3.6 GB** on disk at registration.

## Datasets

| Name | Kind | Path | Size | Source | Retrieved | License |
|---|---|---|---:|---|---|---|
| `espn_match_lifecycle` | derived | `var/lifecycle/match_lifecycle.parquet` | 0 B | Derived from ESPN public site/core API keyEvents (kickoff and end-regular-time wallclock) | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `polymarket_epl_tape` | raw | `../FundedBetBacktesting/data/polymarket/epl/epl_moneyline_tape.parquet` | 173.1 MB | Derived from SII sports trades + market metadata (EPL moneyline) | 2026-11-18 | MIT (upstream SII data); this repo does not redistribute it |
| `polymarket_football_tape` | raw | `../FundedBetBacktesting/data/polymarket/football/football_moneyline_tape.parquet` | 376.5 MB | Derived from SII sports trades + market metadata (Big-4 moneyline) | 2026-11-18 | MIT (upstream SII data); this repo does not redistribute it |
| `polymarket_sii_markets` | raw | `../FundedBetBacktesting/data/polymarket/sii/markets.parquet` | 545.5 MB | SII Polymarket market metadata | 2026-11-18 | MIT (upstream SII metadata); this repo does not redistribute it |
| `polymarket_results_markets` | raw | `../FundedBetBacktesting/data/results/polymarket_markets.parquet` | 1.3 MB | Derived from local SII market metadata + Big-4 results | 2026-11-18 | MIT (upstream SII metadata) |
| `polymarket_orderbooks_compact` | raw | `../FundedBetBacktesting/data/cache/orderbooks_compact` | 1.6 GB | Derived compaction of the Predexon per-token L2 files | 2026-11-18 | Predexon API terms of service; not redistributable |
| `espn_fixture_map` | raw | `../FundedBetBacktesting/data/events/fixture_map.parquet` | 32.9 KB | ESPN fixture spine (match_key to event id) | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `espn_summary_cache` | raw | `../FundedBetBacktesting/data/events/espn/summary` | 34.1 MB | ESPN match summaries with keyEvents kickoff/end wallclock | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `espn_match_events` | raw | `../FundedBetBacktesting/data/events/match_events.parquet` | 329.1 KB | ESPN in-play match events (goals, cards, VAR, penalties) for the match spine | 2026-11-18 | ESPN terms of service; personal research use only, not redistributable |
| `trader_factor_panel` | derived | `var/factors/trader_factor_panel.parquet` | 366.1 KB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-11-30 | Internal derived artifact |
| `trader_model_fit` | derived | `var/factors/trader_model_fit.json` | 20.8 KB | Derived from trader_factor_panel, the wallet-event cache, polymarket_markets, match_lifecycle, and settlement | 2026-12-01 | Internal derived artifact |
| `trader_monthly_leaderboards` | derived | `var/factors/trader_monthly_leaderboards.json` | 5.5 MB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-11-30 | Internal derived artifact |
| `trader_tape_events` | derived | `var/factors/trader_tape_events.parquet` | 876.7 MB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-11-30 | Internal derived artifact |

## Re-download and rebuild notes

### `espn_match_lifecycle`

- **Path:** `var/lifecycle/match_lifecycle.parquet`
- **Kind:** derived
- **Source:** Derived from ESPN public site/core API keyEvents (kickoff and end-regular-time wallclock) <https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/summary>
- **Retrieved:** 2026-11-18
- **Size:** 0 B (0 bytes)
- **License:** ESPN terms of service; personal research use only, not redistributable
- **Re-download / rebuild:**

  ```bash
  python scripts/build_match_lifecycle.py
  ```
- **Notes:** One row per match: actual_kickoff_utc, actual_end_utc, source=espn_keyevents, precision=observed. Built by scripts/build_match_lifecycle.py; 2026 fixtures use data/events/espn/summary plus events/fixture_map.parquet (1,006/1,007 with both events); pre-2026 is backfilled through the ESPN scoreboard API. Rows without wallclock are omitted and phase is unknown, never a nominal duration. The derived file lives under var/, so a clean clone has no file and size_bytes is 0; run verify after building and re-measure the size if it is recorded.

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
- **Retrieved:** 2026-11-18
- **Size:** 376.5 MB (376,483,503 bytes)
- **License:** MIT (upstream SII data); this repo does not redistribute it
- **Re-download / rebuild:**

  ```bash
  python scripts/build_bars.py --all --league big4
  ```
- **Notes:** Read-only v1 source for the Big-4 leagues. One row per fill with YES-normalised price_yes and USD notional usd_amount. Provenance: SII-WANGZJ/Polymarket_data on HuggingFace, transformed by the sibling repo. See docs/IMPLEMENTATION.md.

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
- **Retrieved:** 2026-11-18
- **Size:** 1.3 MB (1,313,866 bytes)
- **License:** MIT (upstream SII metadata)
- **Re-download / rebuild:**

  ```bash
  python scripts/build_match_lifecycle.py; settlement index is derived from this file
  ```
- **Notes:** Derived in the sibling repo from local SII market metadata plus Big-4 results. The result side inherits football-data.co.uk terms (personal use; not redistributable) and the metadata side is MIT. One row per (market_id, selection_index); settlement_value is 0/1. This repo indexes it into var/settlement/ and never rebuilds or edits the source table.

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
- **Notes:** Predexon L2 snapshots, 2026-01-01..2026-10-21 (17,182,464 rows; no 2026-06/07 partitions because the Big-4 seasons are off). Snapshots carry depth but no queue position. v1 reads coverage and the latest snapshot at or before a decision; tick-by-tick L2 replay is deferred to v2. Read-only; not redistributed.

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
- **Size:** 366.1 KB (366,099 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** Point-in-time top-50 Polymarket football trader rankings (shrunk_roi, net_pnl_usd, shrunk_clv), the 18 core factors and their cohort z-scores. Materialised as 1,251 (snapshot, wallet) rows across 26 monthly checkpoints (2024-10..2026-10) and 308 distinct wallets. The companion fit is `var/factors/trader_model_fit.json` (20,819 bytes). The panel is small because it holds one row per checkpoint per ranked wallet; the regression expands each checkpoint's later fills into observations (1,485,536 raw, see the model-fit register entry). The builder streams one projected, time-cut snapshot at a time and never materialises the 15.5M-row event table; the production build completed in 2m36s at 3.68 GiB peak RSS after the columnar numpy/Polars rewrite.

### `trader_model_fit`

- **Path:** `var/factors/trader_model_fit.json`
- **Kind:** derived
- **Source:** Derived from trader_factor_panel, the wallet-event cache, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_model_fit.json>
- **Retrieved:** 2026-12-01
- **Size:** 20.8 KB (20,819 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** Walk-forward panel Ridge fit of the 18 factors (l2_alpha=10, HC1 covariance, league/leg fixed effects, composite target from clv + markout_6h + net_return). 1,485,536 raw observations; 293 right-censored rows excluded, leaving 1,485,243 fitted observations (1,364,035 train through 2026-05-31, 121,208 holdout 2026-06-01..2026-09-30). Train r2=0.0028 / holdout r2=-0.0626; Spearman IC=-0.186 train / -0.381 holdout; 37,794 missing factor/control cells imputed to the training mean. The fit is descriptive, not a profitability claim. The file lives under var/ and is absent from a clean clone until the builder runs.

### `trader_monthly_leaderboards`

- **Path:** `var/factors/trader_monthly_leaderboards.json`
- **Kind:** derived
- **Source:** Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_monthly_leaderboards.json>
- **Retrieved:** 2026-11-30
- **Size:** 5.5 MB (5,497,080 bytes)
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
- **Size:** 876.7 MB (876,745,439 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** One row per (fill, role) wallet event: 15,527,630 rows of the 35-column contract (the 35th is `settlement_known`), streamed from the football tape in 500k-row chunks and external-sorted by DuckDB into the canonical wallet-first order. The on-disk `var/factors/trader_tape_events.parquet` predates the `settlement_known` column and is a 34-column artifact; rebuild it with `uv run python scripts/build_trader_factors.py` (AGENTS.md §4). Read only through projections (24 factor columns, 14 rank columns, 14 observation columns) with a timestamp cutoff per snapshot. The checked-in size is the final 2026-12-01 local build (876,745,439 bytes, Snappy Parquet); the file lives under var/ and is absent from a clean clone. **Naked sells and conversions (measured 2026-12-01, read-only over the football tape):** the tape records no conversion, merge or CTF event, and `neg_risk = 1` for all 5,781 conditions, so that flag does not discriminate conversions either. A sell with no recorded buy therefore has cause `unknown`; buy-side quantity is never fabricated (AGENTS.md §2). Over 15,527,630 rows (7,763,815 fills × 2 roles; 260,228 wallets, 5,781 conditions), (wallet, condition, token) pairs classify as `no_buy_any` 2,235,128 pairs (61.7%, $650.5 M sell notional, 1,299.4 M naked tokens), `sell_gt_buy` 248,124 (6.9%, $327.4 M, 376.9 M tokens) and matched 1,138,923 (31.4%); pairs whose sells exceed buys total 2,483,252 (68.6%). The classes are the ordering-based clamp of `tape.wallet_inventory_completeness` (same `(wallet, condition, token)` grouping and `(timestamp, log_index, tie-break)` order): `no_buy_any` has sells and no buy on the pair at all, `sell_gt_buy` has both legs but an ordered sell still exceeded the on-tape buys, matched is the rest. Derive them with `uv run --no-sync python -c "import polars as pl; from backend.data.factors.tape import wallet_inventory_completeness as w; e = pl.read_parquet('var/factors/trader_tape_events.parquet'); print(w(e).select(pl.col('n_no_buy_pairs').sum(), pl.col('n_both_legs_naked_pairs').sum()))"` over the registered tape. At fill level 6,318,556 sells carry naked quantity, 5,791,317 of them fully naked, and $904.5 M of $1,115.4 M sell notional (81.1%) is naked; complementary-token purchases explain only 275,990 of the 2,235,128 `no_buy` legs (12.3%). Position-clamped PnL remains the only safe accounting: the sanctioned exposure surface is naked-sell magnitude telemetry (naked tokens/USD/share, fully-naked counts, and wallet inventory completeness with `cause='unknown'`), never a reconstructed buy. The WS3 30-day "30,084 unmatched sells" figure is a count of window fills summed over overlapping snapshots; it is not comparable with the fill-level counts here, and the two must not be mixed.

---

Generated by `scripts/data_register.py render`. Run `python scripts/data_register.py verify` after a restore.
