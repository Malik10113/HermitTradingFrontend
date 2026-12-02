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
| `trader_factor_panel` | derived | `var/factors/trader_factor_panel.parquet` | 339.0 KB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-12-02 | Internal derived artifact |
| `trader_model_fit` | derived | `var/factors/trader_model_fit.json` | 20.8 KB | Derived from trader_factor_panel, the wallet-event cache, polymarket_markets, match_lifecycle, and settlement | 2026-12-02 | Internal derived artifact |
| `trader_monthly_leaderboards` | derived | `var/factors/trader_monthly_leaderboards.json` | 5.5 MB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-12-02 | Internal derived artifact |
| `trader_tape_events` | derived | `var/factors/trader_tape_events.parquet` | 494.6 MB | Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement | 2026-12-02 | Internal derived artifact |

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
- **Retrieved:** 2026-12-02
- **Size:** 339.0 KB (338,995 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** Point-in-time top-50 Polymarket football trader rankings (shrunk_roi, net_pnl_usd, shrunk_clv), the 18 core factors and their cohort z-scores. Materialised as 1,251 (snapshot, wallet) rows across 26 monthly checkpoints (2024-10..2026-10). The companion fit is `var/factors/trader_model_fit.json` (20,794 bytes). The panel is small because it holds one row per checkpoint per ranked wallet; the regression expands each checkpoint's later fills into observations (1,487,750 raw, see the model-fit register entry). The builder streams one projected, time-cut snapshot at a time and never materialises the 15.5M-row event table. The 2026-12-02 full rebuild (cold cache) completed in 4m06s at 7.84 GiB peak RSS; the unmodified master build on the same inputs measures 7.87 GiB, so the earlier 3.68 GiB note reflected a smaller tape, not a cheaper path. The panel is not byte-reproducible: two runs of the same code on a fresh `master` tree (not the stale `var/` artifact) keep the same `(snapshot_utc, wallet)` key set and row order, but the floats move in the last bits because the sums are float-order dependent -- measured max 6.99e-10 on `net_pnl_usd`, no column above 1e-9. Compare panels numerically, not by bytes; the wallet-event cache both runs read was byte-identical.

### `trader_model_fit`

- **Path:** `var/factors/trader_model_fit.json`
- **Kind:** derived
- **Source:** Derived from trader_factor_panel, the wallet-event cache, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_model_fit.json>
- **Retrieved:** 2026-12-02
- **Size:** 20.8 KB (20,794 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** Walk-forward panel Ridge fit of the 18 factors (l2_alpha=10, HC1 covariance, league/leg fixed effects, composite target from clv + markout_6h + net_return). 1,487,750 raw observations; 293 right-censored rows excluded, leaving 1,487,457 fitted observations (1,366,287 train through 2026-05-31, 121,170 holdout 2026-06-01..2026-09-30). Train r2=0.00283 / holdout r2=-0.06383; Spearman IC=-0.186 train / -0.369 holdout; 37,808 missing factor/control cells imputed to the training mean. The fit is descriptive, not a profitability claim. Coefficients move in the last bits between two runs of the same code because the panel's sums are float-order dependent: measured run-to-run movement is 8.3e-13 on the coefficients and 2.5e-14 on the controls, with `holdout_metrics.ic_spearman` at 3.5e-9; that is not a model change. The file lives under var/ and is absent from a clean clone until the builder runs.

### `trader_monthly_leaderboards`

- **Path:** `var/factors/trader_monthly_leaderboards.json`
- **Kind:** derived
- **Source:** Derived from football_moneyline_tape, polymarket_markets, match_lifecycle, and settlement <local://var/factors/trader_monthly_leaderboards.json>
- **Retrieved:** 2026-12-02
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
- **Retrieved:** 2026-12-02
- **Size:** 494.6 MB (494,567,790 bytes)
- **License:** Internal derived artifact
- **Re-download / rebuild:**

  ```bash
  uv run python scripts/build_trader_factors.py
  ```
- **Notes:** One row per (fill, role) wallet event: 15,527,630 rows in the pruned **34-column** on-disk contract (`tape._CACHE_COLUMNS`), streamed from the football tape in 500k-row chunks and external-sorted by DuckDB into the canonical wallet-first order. The logical read contract stays the 35 columns of `tape._EVENT_COLUMNS` (the 32nd is `settlement_known`, the 35th `event_date`); the cache drops `timestamp_utc` (re-derived from `timestamp` on every read by `tape.normalise_event_frame`, the same epoch-second -> UTC-datetime conversion) and `transaction_hash` (replaced by `tx_fingerprint`, `UInt64` = `int(transaction_hash[2:18], 16)`). `log_index` is written `Int32` and widened back on read; `wallet` is dictionary-encoded. All 33 fully-stored columns, their row order and their values are identical to the pre-prune 876.7 MB / 35-column artifact: the 2026-12-02 rebuild compared **5,571,515 distinct hashes to 5,571,515 distinct fingerprints (no collisions)**, matched every common column row for row, and cut the file by **43.6 %** (382,177,649 bytes). Read only through projections (24 factor columns, 14 rank columns, 14 observation columns) with a timestamp cutoff per snapshot. **Builder version:** `FACTOR_BUILDER_VERSION = "trader_factors_v2"` (2026-12-02); the pruning is a representation change, but the builder is hashed into the data version, so the bump is the one invalidation. The cache is reused when its footer carries `_CACHE_COLUMNS` and the sidecar's data version matches; a second `--stages panel` run reuses it (`stage=events wall_s=0.008`) and the checked-in size is the 2026-12-02 local build (Snappy Parquet); the file lives under var/ and is absent from a clean clone. **Naked sells and conversions (measured 2026-12-01, read-only over the football tape):** the tape records no conversion, merge or CTF event, and `neg_risk = 1` for all 5,781 conditions, so that flag does not discriminate conversions either. A sell with no recorded buy therefore has cause `unknown`; buy-side quantity is never fabricated (AGENTS.md §2). Over 15,527,630 rows (7,763,815 fills × 2 roles; 260,228 wallets, 5,781 conditions) the same 3,622,175 `(wallet, condition, token)` pairs are classified two ways; both are measured 2026-12-01, read-only, over the registered tape, and their class USD must not be added across views. **Shipped-clamp view** (`tape.wallet_inventory_completeness`; ordering-based, what the code computes): `no_buy_any` **2,235,128** pairs (61.7%, $650.5 M sell notional, 1,299.4 M naked tokens) and both legs present but an ordered sell still exceeding the on-tape buys **≈323,097** pairs, with matched pairs making up the rest of the 3,622,175; fill-level naked notional is **$904,478,577** of **$1,115,404,000** total sell USD (81.1%). **Order-independent view** (the earlier probe definition, kept for continuity with the WS3 research numbers): pairs with both legs where sells exceed buys **248,160** (±36 float-tie pairs against the previously documented 248,124/248,157), a **376,905,200**-token deficit, **$327,475,447** sell USD in the class and **$237,909,671** clamp-naked USD. Tie-order note: events sharing `(timestamp, log_index, transaction_hash)` have no defined order beyond the hash, and since 2026-12-02 the cache sorts on `tx_fingerprint`, the top 64 bits of that hash (no collisions across the tape's 5,571,515 distinct hashes), so the order — and every clamp result — is the one the raw-hash sort produced; a replica of the raw tape still differs from this cache only where two fills share the same hash prefix, which does not occur here. The earlier ~0.1 % replica spread (36,440 vs 36,472 in the Polars spot-check) came from that undefined tie order, not from the fingerprint: a 2026-12-01 DuckDB replication run gives 2,235,128 `no_buy_any` pairs, 323,123 both-legs-naked pairs (Δ26), 248,159 sell-exceeds-buy pairs (Δ1), 376,905,236 deficit tokens (Δ36), $327,481,754 class sell USD (0.002 %) and $237,909,671 clamp-naked USD. Reproduce the shipped-clamp view with this bucketed DuckDB replica (one scan into a scratch table, then 64 `hash(wallet) % 64` buckets, `SET memory_limit='4GB'`, scratch under `/tmp`; measured 96 s, under the 600 s bound):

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

---

Generated by `scripts/data_register.py render`. Run `python scripts/data_register.py verify` after a restore.
