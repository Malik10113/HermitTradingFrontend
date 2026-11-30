---
title: Leaderboard shrinkage hides longshot tails and cumulative inactivity
author: Malik10113
date: 2026-11-30
branch: master
id: l-5ee623d1
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/tape.py
  - backend/data/factors/leaderboards.py
  - scripts/build_trader_factors.py
  - docs/SESSION_MASTER_2026-11-30_TOP_TRADER_FACTOR_MODEL.md
---

Interrogating `var/factors/trader_monthly_leaderboards.json` (25 cumulative month-end boards) showed three non-obvious behaviours that code reading alone misses.

1. The 18-factor builder OOMs for a concrete reason, not a DuckDB limit. `tape.py::_as_frame` calls `pl.read_parquet` and loads all 17 tape columns eagerly: 2.09 GB RSS measured on the 7.76M-fill / 376 MB tape. The maker/taker explosion is 15.5M rows × 33 columns (`_EVENT_COLUMNS`), which scales to ~9.3 GB; the builder is SIGKILLed at ~9.19 GB on the 11 GB / 0-swap box before writing `trader_tape_events.parquet`, so the panel and fit never appear. `leaderboards.py` succeeds because it selects a 14-column compact frame before handing it to DuckDB (`memory_limit='4GB'` + spill), peaking at 8.4 GiB. Streaming/chunking the event extraction is the fix; adding RAM only moves the threshold. The panel itself is small (~26 snapshots × eligible wallets × ~40 columns); the cost is the repeated full-tape factor pass, not the output size.

2. `shrunk_roi` with λ=30 and a $1k / 20-market floor is partly a small-sample lottery. 26% of ROI-board rows are under $3k resolved notional and 40% under 40 markets. One wallet held #1 for 9 months on 26 markets, $1,145 notional, 35 fills and a 26.9% win rate; raising λ to 300 leaves it #1 because its raw ROI is 5.91. Notional-weighted λ or a ≥$10k / ≥100-fill floor changes the board (only 4–15 of the current 50 survive), so report sample size beside the shrunk value and treat ROI rank as capital efficiency, not skill.

3. The monthly boards are mostly legacy, and CLV is not profitability. 55% / 47% / 65% of ROI / PnL / CLV rows are dormant >31 days at their month end; 46–59% added no fill in the ranking month (excluding the partial first/last and the 2025-06/07 and 2026-06/07 frozen months). Retained wallets are active only 29–53% of the time. 21% of CLV-top-50 rows have negative realised PnL, including the final #1 and #2; the cause is the kickoff cutoff (46.9% of fills are post-kickoff and get no CLV), not 1-hour anchor sparsity (97.7% of fills have a fill within 1h). Add last-fill date, dormancy flag and `clv_trades_count` to every row before calling retention persistence.
