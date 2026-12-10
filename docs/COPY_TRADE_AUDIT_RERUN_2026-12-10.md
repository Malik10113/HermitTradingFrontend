# Copy-trade audit fixes — before/after re-run (2026-12-10)

> Historical simulation output. **Not evidence of profitability**, not a significance test and not a
> trading recommendation. No order was placed, no venue credential was used and no fund moved.
> Cohort B is a hindsight set and is never pooled with Cohort A. Every net figure excludes fees.

## Method

Each affected runner was run twice on the same `var/` inputs (read-only), with outputs under
`var/rerun_1210/` (the "after" side is kept at `var/rerun_1210/fixed/`): **before** = code at `f6b93f1` (the audit base), **after** = code with this
session's fixes (`9ea61b8`…`ffc01d4`). The only code differences between the two are the audit fixes,
so every difference below comes from them. The published artifacts under `var/factors/` were not
overwritten.

The "before" runs reproduce the published stop-policy v2 and sizing SL/TP figures exactly (e.g.
v2 cohort A 30 s fixed `first_sell` 5 %: −2,796.23; sizing wallet-only cohort A 0 s: −5,971.65).
The published stop-policy v1 artifact was produced by older code and differs from the "before"
run in a few counters, independent of this session.

| Report | Runner | Moves? | Wall (each side) |
|---|---|---|---:|
| Feasibility | `scripts/copy_trade_feasibility.py` | No (paths only) | 25 s |
| Price band | `scripts/copy_trade_price_band.py` | No (paths only) | 180 s |
| Stop policy v1 | `scripts/copy_trade_stop_policy.py` | **Yes** | 84 s |
| Stop policy v2 | `scripts/copy_trade_stop_policy_v2.py` | **Yes** | 104 s |
| Exit policy | `scripts/copy_trade_exit_policy.py` | **Yes** (cohort A; `hold_to_settlement` unchanged) | 130 s |
| Sizing SL/TP | `scripts/copy_trade_sizing_sltp.py` | **Yes** | 1,160 s, 4.6 GB peak RSS |
| Capture curve | — | Not re-run: A9 adds a label only | — |

Artifact SHA-256 prefixes (before → after): stop policy `15479fde30289f66` → `3af208dd9bf34cbe`;
v2 `041cf36406897b71` → `601eb48421b29601`; exit policy `3ae5fe593c54aabf` → `36c419af2e49ffc5`;
sizing SL/TP `5c2882a59b02fecb` → `6b9edb0703c314ab`.

## Which fix moves the numbers

A third stop-policy run with the A6 fix only (A7 reverted) is **identical** to "before": in these
reports no rejected exit walk's prints were later needed by another copy. **All movement comes from
A7.**

Mechanism: before A7, a position whose exit sold only part of its shares settled the remainder at
`max(exit_ts, window_end)`, the end of the evaluation window, even when the market had resolved
earlier. Those positions held a concurrent-position slot until `window_end`. With
`MAX_CONCURRENT_POSITIONS` binding, a few such positions blocked thousands of later signals:
stop-policy cohort A 10 s `max_positions` rejections fall from 18,786 to 9,742 for `first_sell_none`
and from 2,380 to 96 for `first_sell_stop_1000`. Average holding time drops accordingly (cohort B
stop arms: about 1.4 M s → 37–58 k s). The sizing study's monthly series shrink from 15 to 13
months because cash was being released in months after the data ends.

Consistency check: before the fix, 16 of 32 stop-policy v1 policies disagreed with the matching v2
fixed-stake arm (their common-entry sets differed, 8,906 vs 8,904 at cohort A 10 s). After the fix,
all 32 agree.

## Stop policy v2 — net excluding fees (USD)

### Cohort A, 10 s — common entries 8,904 → 9,124

| Policy | Sizing | Stop bps | Net excl. fees before | after | Δ | Max DD before | after | Avg hold s before | after |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fixed_first_sell_none` | fixed_stake | — | -7,971.47 | -9,475.19 | -1,503.72 | 9,952.96 | 10,799.19 | 78,903 | 57,484 |
| `fixed_first_sell_stop_500` | fixed_stake | 500 | -7,563.24 | -7,225.06 | +338.18 | 7,753.56 | 7,415.38 | 80,517 | 30,514 |
| `fixed_first_sell_stop_1000` | fixed_stake | 1000 | -7,908.01 | -7,693.48 | +214.53 | 8,099.52 | 8,012.37 | 89,677 | 35,526 |
| `fixed_first_sell_stop_2000` | fixed_stake | 2000 | -6,625.10 | -6,990.04 | -364.94 | 6,861.52 | 7,272.86 | 88,507 | 38,608 |
| `fixed_hold_none` | fixed_stake | — | -5,330.35 | -7,107.78 | -1,777.43 | 9,388.27 | 9,329.03 | 69,595 | 68,999 |
| `fixed_hold_stop_500` | fixed_stake | 500 | -8,569.12 | -8,058.32 | +510.80 | 8,759.87 | 8,249.71 | 81,122 | 33,010 |
| `fixed_hold_stop_1000` | fixed_stake | 1000 | -7,880.38 | -7,495.51 | +384.86 | 8,094.95 | 7,898.23 | 90,451 | 38,743 |
| `fixed_hold_stop_2000` | fixed_stake | 2000 | -5,395.58 | -5,722.39 | -326.81 | 6,701.75 | 6,689.31 | 92,196 | 42,717 |
| `risk_first_sell_stop_500` | risk_to_stop | 500 | -9,461.50 | -9,123.32 | +338.18 | 9,651.82 | 9,313.64 | 80,517 | 30,514 |
| `risk_first_sell_stop_1000` | risk_to_stop | 1000 | -10,090.62 | -9,876.09 | +214.53 | 10,282.13 | 10,194.98 | 89,677 | 35,526 |
| `risk_first_sell_stop_2000` | risk_to_stop | 2000 | -8,807.72 | -9,172.66 | -364.94 | 9,044.13 | 9,455.47 | 88,507 | 38,608 |
| `risk_hold_stop_500` | risk_to_stop | 500 | -10,467.38 | -9,956.58 | +510.80 | 10,658.13 | 10,147.97 | 81,122 | 33,010 |
| `risk_hold_stop_1000` | risk_to_stop | 1000 | -9,330.59 | -8,945.73 | +384.86 | 9,545.17 | 9,348.44 | 90,451 | 38,743 |
| `risk_hold_stop_2000` | risk_to_stop | 2000 | -7,578.19 | -7,905.00 | -326.81 | 8,142.53 | 8,412.45 | 92,196 | 42,717 |

### Cohort A, 30 s — common entries 8,881 → 9,114

| Policy | Sizing | Stop bps | Net excl. fees before | after | Δ | Max DD before | after | Avg hold s before | after |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fixed_first_sell_none` | fixed_stake | — | -4,568.17 | -5,107.35 | -539.18 | 9,116.13 | 8,109.25 | 73,709 | 56,877 |
| `fixed_first_sell_stop_500` | fixed_stake | 500 | -2,796.23 | -2,057.19 | +739.04 | 3,137.01 | 4,208.39 | 77,952 | 29,977 |
| `fixed_first_sell_stop_1000` | fixed_stake | 1000 | -3,714.24 | -3,051.09 | +663.15 | 5,846.95 | 5,936.55 | 87,039 | 35,372 |
| `fixed_first_sell_stop_2000` | fixed_stake | 2000 | -2,993.72 | -2,757.90 | +235.81 | 5,267.72 | 5,237.37 | 84,912 | 38,107 |
| `fixed_hold_none` | fixed_stake | — | -888.32 | -1,394.48 | -506.16 | 7,988.06 | 7,927.73 | 68,970 | 68,267 |
| `fixed_hold_stop_500` | fixed_stake | 500 | -4,711.87 | -3,768.64 | +943.23 | 5,017.31 | 5,973.79 | 80,100 | 32,435 |
| `fixed_hold_stop_1000` | fixed_stake | 1000 | -2,177.98 | -1,191.52 | +986.46 | 5,815.04 | 6,205.84 | 90,744 | 38,558 |
| `fixed_hold_stop_2000` | fixed_stake | 2000 | -984.16 | -658.00 | +326.16 | 5,119.39 | 5,577.87 | 91,127 | 42,123 |
| `risk_first_sell_stop_500` | risk_to_stop | 500 | -2,694.69 | -1,955.66 | +739.04 | 3,928.65 | 5,134.59 | 77,952 | 29,977 |
| `risk_first_sell_stop_1000` | risk_to_stop | 1000 | -3,994.63 | -3,331.47 | +663.15 | 6,285.99 | 6,455.74 | 87,039 | 35,372 |
| `risk_first_sell_stop_2000` | risk_to_stop | 2000 | -3,274.08 | -3,038.27 | +235.81 | 5,706.73 | 5,756.53 | 84,912 | 38,107 |
| `risk_hold_stop_500` | risk_to_stop | 500 | -4,610.34 | -3,667.11 | +943.23 | 5,943.51 | 6,899.99 | 80,100 | 32,435 |
| `risk_hold_stop_1000` | risk_to_stop | 1000 | -2,458.36 | -1,471.90 | +986.46 | 6,254.07 | 6,725.02 | 90,744 | 38,558 |
| `risk_hold_stop_2000` | risk_to_stop | 2000 | -1,264.52 | -938.36 | +326.16 | 5,558.40 | 6,097.03 | 91,127 | 42,123 |

### Cohort B, 10 s — common entries 1,256 → 1,591

| Policy | Sizing | Stop bps | Net excl. fees before | after | Δ | Max DD before | after | Avg hold s before | after |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fixed_first_sell_none` | fixed_stake | — | -5,446.99 | -5,024.81 | +422.19 | 6,405.81 | 8,738.57 | 424,153 | 56,472 |
| `fixed_first_sell_stop_500` | fixed_stake | 500 | -1,963.94 | 1,004.97 | +2,968.91 | 4,363.28 | 5,199.52 | 1,506,557 | 36,886 |
| `fixed_first_sell_stop_1000` | fixed_stake | 1000 | -3,063.66 | -2,131.91 | +931.74 | 5,892.95 | 6,603.68 | 1,500,028 | 40,473 |
| `fixed_first_sell_stop_2000` | fixed_stake | 2000 | -1,945.75 | -868.73 | +1,077.02 | 8,516.69 | 5,416.02 | 1,416,905 | 43,682 |
| `fixed_hold_none` | fixed_stake | — | -2,763.01 | -5,500.61 | -2,737.60 | 5,856.27 | 9,429.80 | 82,959 | 77,548 |
| `fixed_hold_stop_500` | fixed_stake | 500 | -2,230.68 | 1,043.53 | +3,274.21 | 4,597.14 | 4,952.49 | 1,419,061 | 45,297 |
| `fixed_hold_stop_1000` | fixed_stake | 1000 | -2,444.71 | -1,488.60 | +956.11 | 6,775.89 | 5,299.86 | 1,371,533 | 53,420 |
| `fixed_hold_stop_2000` | fixed_stake | 2000 | 156.77 | 658.24 | +501.48 | 9,278.49 | 4,284.14 | 1,359,431 | 57,954 |
| `risk_first_sell_stop_500` | risk_to_stop | 500 | 1,050.14 | 1,699.08 | +648.94 | 4,902.56 | 5,717.22 | 1,521,641 | 36,911 |
| `risk_first_sell_stop_1000` | risk_to_stop | 1000 | -770.45 | -1,720.52 | -950.07 | 7,135.82 | 6,068.08 | 1,500,028 | 40,483 |
| `risk_first_sell_stop_2000` | risk_to_stop | 2000 | -1,377.92 | -1,891.71 | -513.79 | 9,956.52 | 6,995.55 | 1,416,905 | 43,692 |
| `risk_hold_stop_500` | risk_to_stop | 500 | 407.44 | 1,361.68 | +954.24 | 5,472.00 | 5,470.19 | 1,434,145 | 45,322 |
| `risk_hold_stop_1000` | risk_to_stop | 1000 | -556.30 | -1,209.89 | -653.58 | 8,354.33 | 6,161.90 | 1,371,533 | 53,430 |
| `risk_hold_stop_2000` | risk_to_stop | 2000 | 743.39 | -382.28 | -1,125.66 | 11,053.90 | 6,635.94 | 1,359,430 | 57,964 |

### Cohort B, 30 s — common entries 1,284 → 1,587

| Policy | Sizing | Stop bps | Net excl. fees before | after | Δ | Max DD before | after | Avg hold s before | after |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fixed_first_sell_none` | fixed_stake | — | -2,419.42 | 618.73 | +3,038.15 | 5,951.81 | 6,368.48 | 372,719 | 56,734 |
| `fixed_first_sell_stop_500` | fixed_stake | 500 | 1,523.28 | 5,540.07 | +4,016.79 | 691.94 | 1,944.77 | 1,468,303 | 37,364 |
| `fixed_first_sell_stop_1000` | fixed_stake | 1000 | -108.60 | 2,982.13 | +3,090.73 | 2,906.93 | 4,265.69 | 1,452,976 | 41,350 |
| `fixed_first_sell_stop_2000` | fixed_stake | 2000 | 930.12 | 3,441.84 | +2,511.72 | 5,029.57 | 3,036.28 | 1,403,175 | 44,245 |
| `fixed_hold_none` | fixed_stake | — | -736.45 | 91.88 | +828.33 | 5,142.16 | 5,142.16 | 81,361 | 77,187 |
| `fixed_hold_stop_500` | fixed_stake | 500 | 892.79 | 5,048.56 | +4,155.77 | 3,144.34 | 2,494.52 | 1,434,836 | 45,127 |
| `fixed_hold_stop_1000` | fixed_stake | 1000 | 724.43 | 2,649.05 | +1,924.62 | 5,473.31 | 4,639.51 | 1,389,762 | 53,781 |
| `fixed_hold_stop_2000` | fixed_stake | 2000 | 2,807.09 | 4,527.29 | +1,720.20 | 7,570.97 | 3,351.26 | 1,421,849 | 57,948 |
| `risk_first_sell_stop_500` | risk_to_stop | 500 | 4,837.92 | 4,937.78 | +99.86 | 881.42 | 5,405.56 | 1,468,303 | 37,364 |
| `risk_first_sell_stop_1000` | risk_to_stop | 1000 | 1,932.00 | 1,481.15 | -450.85 | 4,374.39 | 7,667.34 | 1,452,976 | 41,350 |
| `risk_first_sell_stop_2000` | risk_to_stop | 2000 | 1,592.77 | 1,432.90 | -159.87 | 6,887.32 | 7,794.08 | 1,403,175 | 44,245 |
| `risk_hold_stop_500` | risk_to_stop | 500 | 4,168.97 | 4,407.81 | +238.84 | 4,498.81 | 5,270.97 | 1,434,836 | 45,127 |
| `risk_hold_stop_1000` | risk_to_stop | 1000 | 2,697.72 | 1,064.49 | -1,633.24 | 8,105.77 | 8,111.12 | 1,389,762 | 53,781 |
| `risk_hold_stop_2000` | risk_to_stop | 2000 | 3,826.11 | 2,783.82 | -1,042.28 | 10,593.72 | 7,476.12 | 1,421,849 | 57,948 |

Several signs change: cohort B fixed `first_sell`/5 % at 10 s goes from −1,963.94 to +1,004.97, and
the cohort B 30 s `risk_to_stop` arms now trail the fixed-stake arms at 10 % and 20 %, where they
led before. Cohort B is a hindsight set; none of this is evidence of an edge.

## Exit policy — net excluding fees (USD)

### Cohort A

| Rule | Delay s | n before | after | Net excl. fees before | after | Δ |
|---|---:|---:|---:|---:|---:|---:|
| `any_sell_full` | 0 | 10,519 | 10,912 | -5,971.65 | -4,877.57 | +1,094.08 |
| `any_sell_full` | 1 | 10,519 | 10,912 | -5,971.65 | -4,877.57 | +1,094.08 |
| `any_sell_full` | 5 | 10,515 | 10,896 | -11,125.91 | -11,503.35 | -377.44 |
| `any_sell_full` | 10 | 10,561 | 10,899 | -12,143.69 | -11,447.39 | +696.30 |
| `any_sell_full` | 15 | 10,585 | 10,890 | -7,940.97 | -6,283.30 | +1,657.66 |
| `any_sell_full` | 20 | 10,621 | 10,883 | -7,981.19 | -6,540.85 | +1,440.33 |
| `any_sell_full` | 30 | 10,597 | 10,872 | -7,591.25 | -6,496.99 | +1,094.25 |
| `reduce_50_full` | 0 | 10,526 | 10,660 | -6,936.14 | -4,850.07 | +2,086.08 |
| `reduce_50_full` | 1 | 10,526 | 10,660 | -6,936.14 | -4,850.07 | +2,086.08 |
| `reduce_50_full` | 5 | 10,527 | 10,663 | -11,836.56 | -11,385.37 | +451.19 |
| `reduce_50_full` | 10 | 10,567 | 10,671 | -12,288.22 | -10,330.37 | +1,957.85 |
| `reduce_50_full` | 15 | 10,567 | 10,663 | -5,752.14 | -4,808.80 | +943.33 |
| `reduce_50_full` | 20 | 10,540 | 10,654 | -7,550.79 | -5,604.77 | +1,946.02 |
| `reduce_50_full` | 30 | 10,556 | 10,646 | -5,392.39 | -4,059.75 | +1,332.64 |
| `reduce_50_proportional` | 0 | 7,389 | 10,226 | -4,250.69 | -4,737.05 | -486.36 |
| `reduce_50_proportional` | 1 | 7,389 | 10,226 | -4,250.69 | -4,737.05 | -486.36 |
| `reduce_50_proportional` | 5 | 7,398 | 10,219 | -7,393.90 | -11,060.96 | -3,667.06 |
| `reduce_50_proportional` | 10 | 7,417 | 10,244 | -9,382.92 | -10,669.35 | -1,286.43 |
| `reduce_50_proportional` | 15 | 7,428 | 10,236 | -5,350.87 | -5,295.79 | +55.08 |
| `reduce_50_proportional` | 20 | 7,427 | 10,231 | -6,105.70 | -6,389.84 | -284.13 |
| `reduce_50_proportional` | 30 | 7,433 | 10,219 | -3,612.77 | -5,065.34 | -1,452.57 |
| `reduce_100_full` | 0 | 10,401 | 10,491 | -6,643.77 | -6,111.86 | +531.90 |
| `reduce_100_full` | 1 | 10,401 | 10,491 | -6,643.77 | -6,111.86 | +531.90 |
| `reduce_100_full` | 5 | 10,412 | 10,480 | -14,002.79 | -11,660.58 | +2,342.21 |
| `reduce_100_full` | 10 | 10,410 | 10,494 | -12,156.98 | -10,489.79 | +1,667.19 |
| `reduce_100_full` | 15 | 10,408 | 10,483 | -6,471.09 | -4,702.02 | +1,769.07 |
| `reduce_100_full` | 20 | 10,371 | 10,473 | -7,083.50 | -5,473.91 | +1,609.59 |
| `reduce_100_full` | 30 | 10,388 | 10,470 | -5,674.25 | -4,855.96 | +818.29 |
| `hold_to_settlement` | 0 | 9,200 | 9,200 | -573.98 | -573.98 | +0.00 |
| `hold_to_settlement` | 1 | 9,200 | 9,200 | -573.98 | -573.98 | +0.00 |
| `hold_to_settlement` | 5 | 9,199 | 9,199 | -6,350.41 | -6,350.41 | +0.00 |
| `hold_to_settlement` | 10 | 9,217 | 9,217 | -6,791.15 | -6,791.15 | +0.00 |
| `hold_to_settlement` | 15 | 9,212 | 9,212 | -1,671.60 | -1,671.60 | +0.00 |
| `hold_to_settlement` | 20 | 9,209 | 9,209 | -2,777.44 | -2,777.44 | +0.00 |
| `hold_to_settlement` | 30 | 9,211 | 9,211 | -695.70 | -695.70 | +0.00 |

Cohort B is unchanged except `reduce_50_proportional` (the rule that always leaves a remainder):
trades 773–782 → 1,587–1,595 per delay, net moving by −5,198.02 to +3,089.58 USD across delays.

## Sizing SL/TP — walk-forward selection vs the wallet-only baseline

Count of (sizing × fill model × delay) cells, 42 per row, where the walk-forward selection's
Conservative net beats the wallet-only baseline at the same sizing and delay:

| Cohort | Method | Beats baseline before | after | Cells whose verdict flips |
|---|---|---:|---:|---:|
| A | `expanding` | 18 | 18 | 8 |
| A | `rolling_1m` | 7 | 23 | 16 |
| B | `expanding` | 13 | 37 | 26 |
| B | `rolling_1m` | 18 | 38 | 24 |

The published sizing SL/TP reading (selection rarely beats wallet-only for cohort A under
`rolling_1m`) does not survive the fix. Wallet-only baselines also move, e.g. cohort A fixed stake
0 s: −5,971.65 → −4,877.57. The "after" artifact is kept at
`var/rerun_1210/fixed/sizing_sltp.json`. The "before" artifacts were deleted with their scratch
worktree; rerun the same command at `f6b93f1` to regenerate them (SHA-256 prefixes above).

## Status of the published results

- `COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md`, `COPY_TRADE_STOP_POLICY_V2_RESULTS_2026-12-06.md`,
  `COPY_TRADE_EXIT_POLICY_RESULTS_2026-12-05.md` and `COPY_TRADE_SIZING_SLTP_RESULTS_2026-12-04.md`
  report pre-fix numbers. Each now carries a banner pointing here. Other runners that use
  the same `sltp` exit path were not re-run and may move the same way: entry attribution (and the
  risk sizer and sizing model built on its trades), portfolio, entry filters, volatility trend,
  wallet inventory, wallet-behaviour diagnostic and profile.
- Feasibility and price band are unaffected.
- Anticipation (v2), direction and wallet skill had no published run. Their first runs on the
  fixed code are below.

## First runs on the fixed code

These are first runs of pre-registered studies, not before/after comparisons. Artifacts and notes
are at the runners' default paths under `var/factors/`. Each verdict is the runner's own
pre-registered verdict.

| Study | Registration | Verdict | Key figures |
|---|---|---|---|
| Anticipation | v2 (matched positives) | `predictable` | pooled AUC 0.9033, Brier skill 0.3257, top-decile lift 4.05, 6 test months, pooled n 171,716; calibration slope 2.22 (case-control: not a calibrated probability) |
| Direction | v3 | `not_directional` | AUC 0.5847; top-decile winsorised markout 161.93 bp vs 367.46 bp overall; n 27,976 over 6 months |
| Wallet skill | v2 | `not_persistent` | Spearman 0.1515; top-minus-bottom 259.32 bp, CI [−134.79, 576.93]; zero share 0.411; 111,869 scoreable |

Anticipation v2 matching kept 64,787 of 139,768 cohort taker fills (74,981 dropped as preceded by
another cohort fill within 60 s); 256,151 negatives. Two reading notes:

- The v2 fix removes the leakage the audit found, but the frozen negative rule also drops buckets
  that a cohort fill **follows** within 60 s. The hardest negatives (quiet moments just before
  activity) therefore never enter, which can still inflate AUC. That is part of the registered
  design, recorded here as a limitation rather than changed after seeing the number.
- `predictable` means the timing of an isolated cohort fill ranks well against random same-token
  moments. It is not a statement that acting on it is profitable; direction is still not
  forecastable (row above).
