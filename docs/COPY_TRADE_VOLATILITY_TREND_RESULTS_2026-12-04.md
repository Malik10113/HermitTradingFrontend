# Volatility- and trend-aware copy-trade exits — results (2026-12-04)

## Re-run 2026-12-11 (code 0cbd4c6)

Method: the same registered runner (`scripts/copy_trade_volatility_trend.py`) on the same `var/factors` event frame (factor data version `sha256:73c737dd…`), with outputs under `var/rerun_1211/volatility_trend/` (`copy_trade_volatility_trend.json` sha256 `d6c46ba8…`, `copy_trade_volatility_trend_note.md` sha256 `9ef8a107…`); the §3 and §4 figures and the §7 fixed-grid comparison were compared, while §5 and §6 were not re-compared in full; their 30 s full-gates `first_fill_past` rows are superseded (§5 Cohort A net -3,994.00 USD, 13,906 closed; §6 Cohort A stop 5,163, take 2,181, wallet sell 3,786, settlement 2,776; Cohort B values in `cohorts/B/delays[6]`), and the §6 30 s wallet-behaviour counts and the §7 percentages were checked against the re-run `wallet_behavior` block and the diagnostic artifact `var/rerun_1211/wallet_behavior/copy_trade_wallet_behavior_diagnostic.json` and match. At 0 s and 1 s the re-run does not match the published run: 0 closed trades at 0 s in both cohorts, and 833 (Cohort A) / 62 (Cohort B) closed trades at 1 s, against 15,857 / 1,436 published. The cause of the 30 s change is discussed in "Cause of the 2026-12-11 change" below (consistent with commit `d0a472d`, not isolated); the 0 s and 1 s rows are not used in any conclusion here. The fix status of the 2026-12-10 audit batches is in `docs/COPY_TRADE_AUDIT_2026-12-10.md`.

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| §3 Cohort A net excl fees (USD) | -9,198.32 | -3,994.00 |
| §3 Cohort A gross (USD) | -8,329.37 | -3,157.84 |
| §3 Cohort A slippage (USD) | 868.94 | 836.17 |
| §3 Cohort A closed trades | 15,292 | 13,906 |
| §3 Cohort A stop hit | 38.20% | 37.13% |
| §3 Cohort A take hit | 16.86% | 15.68% |
| §3 Cohort B net excl fees (USD) | 877.18 | 3,357.75 |
| §3 Cohort B gross (USD) | 1,156.37 | 3,670.58 |
| §3 Cohort B slippage (USD) | 279.19 | 312.83 |
| §3 Cohort B closed trades | 1,393 | 1,192 |
| §3 Cohort B stop hit | 34.60% | 34.56% |
| §3 Cohort B take hit | 14.72% | 14.51% |
| §4 Cohort A `wallet_only` net (USD) | -7,591.25 | -6,496.99 |
| §4 Cohort A `fixed_grid` net (USD) | -1,778.76 | -1,664.85 |
| §4 Cohort A `volatility_no_gates` net (USD) | -5,942.53 | -4,570.91 |
| §4 Cohort A `volatility_chase` net (USD) | -7,041.71 | -1,368.99 |
| §4 Cohort A `volatility_chase_trend_regime` `trigger_limit` net (USD) | -10,447.47 | -5,549.43 |
| §4 Cohort A `volatility_chase_trend_regime` `first_fill_past` net (USD) | -9,198.32 | -3,994.00 |
| §4 Cohort A `position_policy_permanent` net (USD) | -5,773.14 | -3,424.75 |
| §4 Cohort B `wallet_only` net (USD) | 618.73 | 618.73 |
| §4 Cohort B `fixed_grid` net (USD) | 1,088.32 | 3,340.75 |
| §4 Cohort B `volatility_no_gates` net (USD) | 238.90 | 4,769.03 |
| §4 Cohort B `volatility_chase` net (USD) | 242.77 | 2,987.56 |
| §4 Cohort B `volatility_chase_trend_regime` `trigger_limit` net (USD) | -733.66 | 2,002.14 |
| §4 Cohort B `volatility_chase_trend_regime` `first_fill_past` net (USD) | 877.18 | 3,357.75 |
| §4 Cohort B `position_policy_permanent` net (USD) | 1,280.87 | 1,544.94 |

**Superseded statements (original body, quoted):**

- §7, paragraph 3, sentence 1: "In this artifact's 30 s Conservative fixed-stake cell the representative fixed-grid ablation is -1,778.76 USD for Cohort A and 1,088.32 USD for Cohort B, while the adaptive full-gates ablation is -9,198.32 USD and 877.18 USD." Re-run: fixed-grid -1,664.85 USD (Cohort A) and 3,340.75 USD (Cohort B); adaptive full-gates -3,994.00 USD (Cohort A) and 3,357.75 USD (Cohort B).
- §7, paragraph 3, sentence 2: "The adaptive cells are worse than that fixed-grid cell for both cohorts at 30 s, with fees excluded as in every net figure here." Re-run: adaptive -3,994.00 vs fixed-grid -1,664.85 (Cohort A); adaptive 3,357.75 vs fixed-grid 3,340.75 (Cohort B). The "worse for both cohorts" direction no longer holds.
- §4, Cohort B table, row `volatility_chase_trend_regime` / `trigger_limit`: net excl fees "-733.66" becomes 2,002.14 (sign flip).

§4 Closed, Gross, Slippage and Stop / take columns are also superseded by the re-run for every row except Cohort B `wallet_only`; the re-run values sit at the same keys as the net figures in var/rerun_1211/volatility_trend/copy_trade_volatility_trend.json.

Unresolved exits at 30 s, full-gates `first_fill_past`, `fixed_stake`, Conservative: 0 in Cohort A and 0 in Cohort B (`exit_kinds.unresolved`). Unresolved exits are excluded from net, so no USD figure applies.

### Cause of the 2026-12-11 change

Status: **consistent with, not isolated.** The re-run shows the mechanism of commit `d0a472d` (`fix(copy-trade): skip signals whose chase cannot be measured`) at 30 s and at 0 s / 1 s, and the published artifact does not. The 30 s net move is not attributed to `d0a472d` alone: this study was not re-run per commit, so the attribution is open.

Measured values (historical simulation output; no performance claim):

- Headline, Cohort A, 30 s, `volatility_chase_trend_regime` / `first_fill_past` / `fixed_stake` / Conservative, `totals/conservative/net_pnl_excl_fees_usd`: published -9,198.32 (`var/factors/copy_trade_volatility_trend.json`, `cohorts/A/delays/6/ablations/volatility_chase_trend_regime/sizing/fixed_stake/fill_models/first_fill_past/totals/conservative`); re-run -3,994.00 (`var/rerun_1211/volatility_trend/copy_trade_volatility_trend.json`, same path). Difference +5,204.32 between the two values.
- Chase-unavailable share at 30 s: `cohorts/A/delays/6/gate_counts/chase/chase_unavailable` = 50,899 of `cohorts/A/signals` = 284,938, i.e. 17.9 % (re-run artifact). The published artifact has no `chase_unavailable` key on that path; its `gate_counts/chase` holds only `chase` 268 and `wallet_sold_before_entry` 2,386.
- Code version: published `provenance/code_version` `0d9bc359…`; re-run `0cbd4c6733…`. `d0a472d` is an ancestor of the re-run code.
- 0 s: every Cohort A signal is `skip_chase_unavailable` (284,938; `cohorts/A/delays/0/ablations/volatility_chase_trend_regime/sizing/fixed_stake/fill_models/first_fill_past/counters`), so 0 closed trades. The published 0 s `gate_counts/chase` is `{}`, and its `counters/closed_trades` is 15,857. The rule predicts this: at 0 s the window (signal_ts, decision_ts] contains no print, so the chase is unmeasurable.
- 1 s: `skip_chase_unavailable` 281,726 and `closed_trades` 833 (re-run) against 15,857 published (`cohorts/A/delays/1/...`, same path).
- 30 s full gates, Cohort A (`cohorts/A/delays/6/gate_counts/full`): published `trend` 1,853, `vol_regime` 32,375, `invalid_levels` 3, `chase` 268, `wallet_sold_before_entry` 2,386; re-run `chase_unavailable` 50,899, `chase` 268, `trend` 1,312, `vol_regime` 30,042, `wallet_sold_before_entry` 2,386. The chase-unavailable check runs before the trend and volatility gates, so signals that were trend or volatility skips move into this count.

Why it is not isolated:

1. The two artifacts are separated by many commits: 181 commits from `0d9bc35` to `d0a472d^` and 58 from `d0a472d` to `0cbd4c6` (`git rev-list --count`). Several touch the same runner or copy-trade model, for example `82efb7b` (partial-exit settlement), `21608f5` (entry walk window) and `a66e8c5` (unresolved stake returned to cash). None was tested alone.
2. The runner has no cohort, delay or ablation selector. Its `--help` at `d0a472d^` and at `d0a472d` is identical: registration, event-frame, membership, panel, settlement, output, note, note-only, workers. A restricted pair of runs (Cohort A, 30 s, before and after `d0a472d`) therefore cannot be made with the runner as it stands. The full study takes about 2,835 s at 4.6 GB peak RSS, and was not re-run for this attribution.
3. Other counters move at 30 s: `counters/max_positions` is 21,104 published and 0 re-run, and `duplicate_position` is 208,820 published and 184,594 re-run. Skipped signals change which signals reach the position cap, so the chase effect cannot be separated from these counters.
4. The runner stores no trade rows, only the JSON summary. The realised net of the 50,899 chase-unavailable signals under the published code is not in any artifact.

What would settle it: run the registered study at `d0a472d^` and at `d0a472d` with a cohort-A, 30 s restriction added to the runner (a runner change, not made here), and compare the 30 s `net_pnl_excl_fees_usd` and the `chase_unavailable` counters.

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> **Research comparison, not a verdict.** Not a profitability, significance, effectiveness or tradeability claim. Fees are **not available** in the tape and are never assumed zero; every net figure is `net_pnl_excl_fees_usd`. Cohort B is a **hindsight set, not a tradeable selector** and is never pooled with Cohort A. No monthly best-pair selection is used, and the fixed-grid ablation is a single representative cell, not a headline.

## 1. Status and scope

Registration `copy-trade-volatility-trend-2026-12-04` (schema `copy_trade_volatility_trend_preregistration_v1`; artifact schema `copy_trade_volatility_trend_v1`) was run as registered over two cohorts — A, the point-in-time Experiment C consistency set (284,938 signals), and B, the hindsight wallet set (60,177 signals). The run covered seven copy delays (0, 1, 5, 10, 15, 20 and 30 s), three execution profiles (frictionless, Conservative, Stress), six ablations and both fill models. In the artifact, `trigger_limit` is present for the full-gates ablation only; the other ablations carry `first_fill_past`, and `wallet_only` has no stop or take, so its fill path is the wallet path. The registration canonical hash is `sha256:6dc5d186a6cc529547522a48dc25b5b142fef6406ba94b88e920cb030fdbfc22`.

The artifact is `var/factors/copy_trade_volatility_trend.json`, 15,433,590 bytes, generated locally and not committed. Inputs, cited as bare 64-hex digests: factor/event frame `73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`, membership/panel `044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`, settlement `3e424f2d9fa0e4b83c0889004396f17c7ace4f59889fc84ef68ce9743fd36aa9`. The tape and membership digests differ (`tape_vs_membership_versions_differ = true`); the membership panel match is `true`.

This note reports historical simulation output only. It is a research comparison, not a verdict, and makes no profitability, significance, effectiveness or tradeability claim.

## 2. Frozen design

At a signal with price `p` (0–1 probability):

```
L               = log(p / (1-p))
sigma_L         = EWMA(dL, lambda=0.94) over a trailing 60-minute window   # per sqrt-minute
sigma_realized  = sigma_L * sqrt(H) * p(1-p)
sigma_deadline  = sqrt(p(1-p) * min(H, tau) / tau)
sigma_H         = sqrt(sigma_realized^2 + sigma_deadline^2)
```

- Horizon `H = 900` s, window `3600` s, lambda `0.94`, logit clamp `1e-06`. The order-flow term is disabled by the registration because the tape has no bid–ask spread source; it is not evaluated per signal, and no per-signal `missing_spread` reason is emitted. `K` and `nu` are unused.
- Tau source `sports_actual_end_utc_else_resolved_ts`: observed match end (UTC) first, else the resolution timestamp. Cohort A: actual end 283,409, resolution timestamp 1,525, missing 4. Cohort B: actual end 59,315, resolution timestamp 862, missing 0. A missing tau disables the deadline term and is recorded; no nominal duration is substituted.
- Adaptive geometry: stop `2.0` x sigma_H, reward:risk `2.0`, cap `1.0` x p(1-p), tick `0.001`; levels are computed at signal time then re-anchored to the entry fill preserving distances (`computed_at_signal_time_then_reanchored_to_entry_fill_preserving_distances`). No trailing stop and no partial take. Exit priority `stop_loss -> take_profit -> wallet_sell -> settlement`.
- Gates apply to entries only: chase greater than `1.5` sigma, trend z less than `-1.0`, and sigma_H above the volatility percentile `0.9` of the trailing `30` days (`trailing_30_days_strictly_before_the_utc_day`). The volatility threshold had 284,914 prior-day evaluations and 24 insufficient-prior-day records in Cohort A, and 60,159 / 18 in Cohort B. Trend was unavailable on 15,407 Cohort A and 13,365 Cohort B signals and is treated as neutral there.
- Wallet-behavior classes and their policy:

| Class | Policy |
|---|---|
| `sold_before_entry` | skip the entry |
| `sold_after_entry` | exit at the first eligible wallet sell |
| `no_sell` | hold to settlement |
| complement buy | recorded as `complement_exit_unmodeled`; **not** modelled as an exit |
| wallet added | diagnostic only |

- Position policy A: `reentry_after_close`, `no_pyramiding = true`, maximum `100` concurrent positions; permanent block is the comparison variant.

## 3. Headline at 30 s, Conservative, fixed stake, full gates

Full-gates ablation `volatility_chase_trend_regime`, `first_fill_past`, `fixed_stake`, Conservative profile, 30 s delay.

### Cohort A — point-in-time consistency set

| Net excl fees (USD) | Gross (USD) | Slippage (USD) | Closed trades | Stop hit | Take hit |
|---:|---:|---:|---:|---:|---:|
| -9,198.32 | -8,329.37 | 868.94 | 15,292 | 38.20% | 16.86% |

### Cohort B — hindsight set, not a tradeable selector

| Net excl fees (USD) | Gross (USD) | Slippage (USD) | Closed trades | Stop hit | Take hit |
|---:|---:|---:|---:|---:|---:|
| 877.18 | 1,156.37 | 279.19 | 1,393 | 34.60% | 14.72% |

Cohort B is shown separately because its wallets were chosen with hindsight; it is not a selector and the two cohorts are never combined.

## 4. All ablations at 30 s

Conservative profile, `fixed_stake`, 30 s delay. The `fixed_grid` row is a **representative cell** (stop 2,000 bps / take 5,000 bps, `first_fill_past`), not the monthly-selection headline of the prior fixed-grid note.

### Cohort A — point-in-time consistency set

| Ablation | Fill model | Closed | Gross (USD) | Slippage (USD) | Net excl fees (USD) | Stop / take hit |
|---|---|---:|---:|---:|---:|---|
| `wallet_only` | `wallet_only` | 10,594 | -7,037.78 | 553.47 | -7,591.25 | 0.00% / 0.00% |
| `fixed_grid` | `first_fill_past` | 11,480 | -987.83 | 790.93 | -1,778.76 | 46.40% / 17.94% |
| `volatility_no_gates` | `first_fill_past` | 17,052 | -5,030.27 | 912.26 | -5,942.53 | 37.73% / 17.03% |
| `volatility_chase` | `first_fill_past` | 17,010 | -6,127.11 | 914.60 | -7,041.71 | 37.75% / 16.93% |
| `volatility_chase_trend_regime` | `first_fill_past` | 15,292 | -8,329.37 | 868.94 | -9,198.32 | 38.20% / 16.86% |
| `volatility_chase_trend_regime` | `trigger_limit` | 15,990 | -9,501.16 | 946.31 | -10,447.47 | 31.29% / 32.78% |
| `position_policy_permanent` | `first_fill_past` | 10,355 | -5,019.77 | 753.37 | -5,773.14 | 41.97% / 17.90% |

### Cohort B — hindsight set, not a tradeable selector

| Ablation | Fill model | Closed | Gross (USD) | Slippage (USD) | Net excl fees (USD) | Stop / take hit |
|---|---|---:|---:|---:|---:|---|
| `wallet_only` | `wallet_only` | 1,587 | 910.75 | 292.01 | 618.73 | 0.00% / 0.00% |
| `fixed_grid` | `first_fill_past` | 1,213 | 1,337.85 | 249.53 | 1,088.32 | 44.93% / 19.37% |
| `volatility_no_gates` | `first_fill_past` | 1,519 | 514.05 | 275.15 | 238.90 | 36.60% / 15.14% |
| `volatility_chase` | `first_fill_past` | 1,497 | 517.69 | 274.92 | 242.77 | 36.87% / 15.03% |
| `volatility_chase_trend_regime` | `first_fill_past` | 1,393 | 1,156.37 | 279.19 | 877.18 | 34.60% / 14.72% |
| `volatility_chase_trend_regime` | `trigger_limit` | 1,501 | -434.84 | 298.82 | -733.66 | 27.18% / 21.32% |
| `position_policy_permanent` | `first_fill_past` | 1,118 | 1,545.68 | 264.81 | 1,280.87 | 41.50% / 17.35% |

`wallet_only` has no stop or take level, so its stop and take hit rates are 0.00% by construction. `trigger_limit` and `first_fill_past` are both present only for the full-gates ablation.

## 5. All delays

Full-gates ablation `volatility_chase_trend_regime`, Conservative, `fixed_stake`. `ffp` is `first_fill_past`; `tl` is `trigger_limit`. No delay is omitted.

### Cohort A — point-in-time consistency set

| Delay | ffp net (USD) | ffp gross (USD) | ffp slippage (USD) | ffp trades | ffp stop / take | tl net (USD) | tl gross (USD) | tl slippage (USD) | tl trades | tl stop / take |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---|
| 0s | -7,604.57 | -6,730.07 | 874.50 | 15,857 | 38.43% / 16.78% | -10,073.81 | -9,135.64 | 938.17 | 16,428 | 30.90% / 32.50% |
| 1s | -7,604.57 | -6,730.07 | 874.50 | 15,857 | 38.43% / 16.78% | -10,073.81 | -9,135.64 | 938.17 | 16,428 | 30.90% / 32.50% |
| 5s | -13,190.99 | -12,310.46 | 880.53 | 15,610 | 38.53% / 16.78% | -14,758.12 | -13,811.66 | 946.46 | 16,269 | 31.20% / 32.58% |
| 10s | -13,278.53 | -12,392.62 | 885.91 | 15,608 | 38.54% / 16.78% | -15,322.15 | -14,371.60 | 950.55 | 16,230 | 31.24% / 32.59% |
| 15s | -10,549.71 | -9,665.45 | 884.26 | 15,576 | 38.34% / 16.78% | -11,175.15 | -10,218.73 | 956.42 | 16,224 | 31.14% / 32.62% |
| 20s | -9,785.42 | -8,904.42 | 881.01 | 15,538 | 38.14% / 16.88% | -9,559.25 | -8,606.68 | 952.56 | 16,096 | 31.13% / 32.69% |
| 30s | -9,198.32 | -8,329.37 | 868.94 | 15,292 | 38.20% / 16.86% | -10,447.47 | -9,501.16 | 946.31 | 15,990 | 31.29% / 32.78% |

### Cohort B — hindsight set, not a tradeable selector

| Delay | ffp net (USD) | ffp gross (USD) | ffp slippage (USD) | ffp trades | ffp stop / take | tl net (USD) | tl gross (USD) | tl slippage (USD) | tl trades | tl stop / take |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---|
| 0s | 2,668.72 | 2,935.94 | 267.22 | 1,436 | 34.12% / 14.14% | -614.45 | -334.86 | 279.58 | 1,497 | 27.52% / 21.71% |
| 1s | 2,668.72 | 2,935.94 | 267.22 | 1,436 | 34.12% / 14.14% | -614.45 | -334.86 | 279.58 | 1,497 | 27.52% / 21.71% |
| 5s | 1,376.24 | 1,632.84 | 256.60 | 1,381 | 34.54% / 14.05% | -2,202.34 | -1,917.54 | 284.79 | 1,478 | 27.67% / 21.58% |
| 10s | -3,443.85 | -3,191.55 | 252.30 | 1,346 | 34.62% / 14.19% | -5,557.00 | -5,297.62 | 259.37 | 1,391 | 28.32% / 22.21% |
| 15s | -633.59 | -355.76 | 277.82 | 1,424 | 34.41% / 14.26% | -2,436.86 | -2,155.75 | 281.11 | 1,446 | 27.94% / 22.06% |
| 20s | 396.04 | 682.18 | 286.14 | 1,448 | 34.12% / 14.50% | -1,558.04 | -1,272.13 | 285.90 | 1,456 | 28.02% / 22.25% |
| 30s | 877.18 | 1,156.37 | 279.19 | 1,393 | 34.60% / 14.72% | -733.66 | -434.84 | 298.82 | 1,501 | 27.18% / 21.32% |

## 6. Exit mix, skip rates and wallet behavior

Counts are from the full-gates ablation, `first_fill_past`, `fixed_stake`; the exit-kind counts sum to `closed_trades` and unresolved exits are listed separately. A complement buy is recorded (`complement_exit_unmodeled`) and is **not** modelled as an exit.

### Exit kinds

| Cohort / delay | Stop | Take | Wallet sell | Settlement | Unresolved | Closed |
|---|---:|---:|---:|---:|---:|---:|
| A / 0s | 6,094 | 2,661 | 4,067 | 3,035 | 0 | 15,857 |
| A / 1s | 6,094 | 2,661 | 4,067 | 3,035 | 0 | 15,857 |
| A / 5s | 6,014 | 2,619 | 3,957 | 3,020 | 0 | 15,610 |
| A / 10s | 6,016 | 2,619 | 3,932 | 3,041 | 0 | 15,608 |
| A / 15s | 5,972 | 2,614 | 3,915 | 3,075 | 0 | 15,576 |
| A / 20s | 5,926 | 2,623 | 3,901 | 3,088 | 0 | 15,538 |
| A / 30s | 5,842 | 2,578 | 3,769 | 3,103 | 0 | 15,292 |
| B / 0s | 490 | 203 | 611 | 132 | 0 | 1,436 |
| B / 1s | 490 | 203 | 611 | 132 | 0 | 1,436 |
| B / 5s | 477 | 194 | 577 | 133 | 0 | 1,381 |
| B / 10s | 466 | 191 | 558 | 131 | 0 | 1,346 |
| B / 15s | 490 | 203 | 598 | 133 | 0 | 1,424 |
| B / 20s | 494 | 210 | 611 | 133 | 0 | 1,448 |
| B / 30s | 482 | 205 | 576 | 130 | 0 | 1,393 |

### Gate skips

| Cohort / delay | `skip_chase` | `skip_trend` | `skip_vol_regime` | `skip_invalid_levels` | `skip_wallet_sold_before_entry` |
|---|---:|---:|---:|---:|---:|
| A / 0s | 0 | 1,879 | 32,781 | 3 | 0 |
| A / 1s | 0 | 1,879 | 32,781 | 3 | 2 |
| A / 5s | 73 | 1,879 | 32,748 | 3 | 217 |
| A / 10s | 117 | 1,872 | 32,672 | 3 | 628 |
| A / 15s | 139 | 1,869 | 32,623 | 3 | 974 |
| A / 20s | 185 | 1,862 | 32,539 | 3 | 1,504 |
| A / 30s | 268 | 1,853 | 32,375 | 3 | 2,386 |
| B / 0s | 0 | 389 | 8,099 | 0 | 0 |
| B / 1s | 0 | 389 | 8,098 | 0 | 4 |
| B / 5s | 9 | 389 | 8,065 | 0 | 85 |
| B / 10s | 16 | 388 | 8,055 | 0 | 139 |
| B / 15s | 19 | 388 | 8,053 | 0 | 168 |
| B / 20s | 25 | 388 | 8,048 | 0 | 209 |
| B / 30s | 33 | 388 | 8,041 | 0 | 309 |

### Wallet-behavior mix

| Cohort / delay | `sold_before_entry` | `sold_after_entry` | `no_sell` | `added_after_first_buy` | `complement_exit_unmodeled` |
|---|---:|---:|---:|---:|---:|
| A / 0s | 0 | 135,967 | 148,971 | 0 | 0 |
| A / 1s | 2 | 135,965 | 148,971 | 0 | 0 |
| A / 5s | 217 | 135,750 | 148,971 | 89,132 | 22,156 |
| A / 10s | 628 | 135,339 | 148,971 | 120,449 | 33,150 |
| A / 15s | 974 | 134,993 | 148,971 | 143,883 | 43,293 |
| A / 20s | 1,504 | 134,463 | 148,971 | 154,924 | 49,003 |
| A / 30s | 2,386 | 133,581 | 148,971 | 171,485 | 60,991 |
| B / 0s | 0 | 24,821 | 35,356 | 0 | 0 |
| B / 1s | 4 | 24,817 | 35,356 | 0 | 0 |
| B / 5s | 85 | 24,736 | 35,356 | 16,002 | 126 |
| B / 10s | 139 | 24,682 | 35,356 | 22,607 | 197 |
| B / 15s | 168 | 24,653 | 35,356 | 27,907 | 294 |
| B / 20s | 209 | 24,612 | 35,356 | 30,624 | 353 |
| B / 30s | 309 | 24,512 | 35,356 | 34,921 | 514 |

## 7. What changed versus the fixed grid and the diagnostic

The wallet-behavior diagnostic at 30 s classifies 0.84% of Cohort A signals as sold before entry, 46.88% as sold after entry and 52.28% as no sell; for Cohort B the shares are 0.51%, 40.73% and 58.75% respectively. The diagnostic is an exit-policy baseline without stops or takes.

The prior fixed-grid note reported, at 30 s with `fixed_stake`, `first_fill_past` and Conservative, a `rolling_1m` monthly-selection net of -2,422.51 USD for Cohort A (11,498 closed trades) and 3,056.94 USD for Cohort B (1,467 closed trades); its `full_sample` figures (120.58 USD for A and 2,183.42 USD for B) were labelled `in_sample_upper_bound_only`. Those figures came from selecting a stop/take pair per month, which this study does not do.

In this artifact's 30 s Conservative fixed-stake cell the representative fixed-grid ablation is -1,778.76 USD for Cohort A and 1,088.32 USD for Cohort B, while the adaptive full-gates ablation is -9,198.32 USD and 877.18 USD. The adaptive cells are worse than that fixed-grid cell for both cohorts at 30 s, with fees excluded as in every net figure here. The adaptive results are a separate pre-registered comparison: no monthly pair selection and no full-sample tuning is applied to them.

## 8. Limitations

- **Fees are not available.** The tape has no fee or rebate column; `fees_usd` stays null and every net figure excludes fees rather than assuming zero fees.
- **Cohort B is hindsight.** Its five wallets were fixed after the fact; it is reported separately and is not a tradeable selector.
- **The fixed-grid ablation is one cell** (2,000/5,000 bps, `first_fill_past`), not the prior note's monthly-selection result; the two are not interchangeable.
- **Tau** uses the observed match end (UTC) or, when absent, the resolution timestamp. Missing tau is recorded (4 Cohort A signals, 0 Cohort B signals) and disables the deadline term; no nominal duration is used.
- **Wallet-sell timing risk:** a same-token wallet sell shortly after the copied buy can be the same wallet's exit rather than new information; the artifact records the delay move, and the sold-before-entry gate handles only prints strictly before the decision.
- **Trend-unavailable signals are counted and treated as neutral** (15,407 Cohort A, 13,365 Cohort B).
- **Unresolved exits are excluded from net, not zeroed.** They are visible in the counters; the full-gates cells show 0 at 30 s, while `wallet_only` carries 3 unresolved exits in Cohort A.
- **MFE/MAE are evaluation-only** summary statistics and are not used in sizing or in any gate.
- **Data caveat:** tape and membership digests differ (`tape_vs_membership_versions_differ = true`); the membership panel match is `true`.
- **`risk_to_stop` with `wallet_only`** has no stop level and records `invalid_risk`; that combination is not a usable cell.
- Prices are 0–1 probabilities; the artifact is deterministic and records no wall time.

## 9. Reproduce

```bash
uv run python scripts/copy_trade_volatility_trend.py
uv run pytest tests/data/test_copy_trade_volatility_trend.py -q
scripts/test_domains.sh --domain data
uv run python scripts/copy_trade_wallet_behavior_diagnostic.py
uv run pytest tests/data/test_copy_trade_wallet_behavior_diagnostic.py -q
```

The two scripts read the read-only tape and write only under `var/`; the artifact above is regenerated, not committed.

## 10. No claims

This note reports historical simulation output only. It makes no profitability, significance, effectiveness or tradeability claim for any strategy, cohort or window.

```
artifact: var/factors/copy_trade_volatility_trend.json (15,433,590 bytes)
schema: copy_trade_volatility_trend_v1
code version: 0d9bc35923afe0c0538072e3bf4574862982282d
python 3.13.17, polars 2.1.0
```
