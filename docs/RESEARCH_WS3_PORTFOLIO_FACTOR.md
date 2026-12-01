# WS3 — portfolio and factor methodology

> Research workstream 3 of the top-trader factor programme. It answers the allocation,
> concentration and target-quality questions the factor spec raises, and it names the
> factor families the shipped 18-factor set does not cover.
>
> **This document reports a simulation of historical data. It does not claim that any
> allocation scheme, wallet or factor "works", and nothing here should be read as a
> recommendation to trade.** Every number below is either computed by
> `scripts/build_trader_research_ws3.py` in this run (artifact
> `var/factors/trader_research_ws3.json`) or read from the existing
> `var/factors/trader_model_fit.json`; where a value is not available the text says so.

## 1. Data and method

| Item | Value |
|---|---|
| Event tape | `trader_tape_events.parquet`, 15,527,630 rows, 260,228 wallets, 5,781 conditions |
| Tape data version | `sha256:a40267d9afc8bac54f219233ee530f5eea3b73cd44f08d14ee477a607cee0dd2` |
| Tape sum of `usd_amount` | 2,230,809,178.46 (both counterparties are stored; see §6) |
| Trace window | fills 2024-10-08 → 2026-10-04T23:59:28Z; last resolution 2026-10-17T18:30:12Z |
| Snapshot panel | 1,251 rows, 308 wallets, 26 snapshots (`trader_factor_panel.parquet`) |
| Panel share of tape notional | 8.88 % (the panel only ever ranked the top-50 per checkpoint) |
| Code version | `fac772c` |

Run parameters (frozen in the artifact):

- **No cap.** All 26 snapshots and the full 1,251-row (wallet, snapshot) grid were run.
  The brief authorised a documented wallet cap if the run overran; it did not.
- Wallet-month returns are aggregated in 8 disjoint `hash(wallet) % 8` buckets through
  DuckDB, so the 15.5M-row event frame is never materialised. The aggregation is
  separable by wallet (every group key and join in `wallet_month_returns` contains
  `wallet`), so the concatenated result equals one full pass.
- Forward targets are built from the panel wallets' events plus the two rows carrying the
  global max fill and max resolution timestamps, so the builder's censoring horizon is
  exactly the full tape's. The artifact records
  `censoring_horizon_matches_full_tape: true`.
- Cold run: 415.2 s wall, 2,959 MB peak RSS (returns 380.8 s, targets 24.2 s). A replay
  with the cached returns panel: 45.9 s, 2,046 MB — that replay is the run behind this
  artifact (`timings_s.total_s` 45.87, `peak_rss_mb` 2,046).

Accounting conventions carried over from the merged modules and not re-derived here:
wallet-month notional and PnL are booked together in the month the outcome becomes
knowable (`returns.wallet_month_returns`); censored windows are null, never zero.
Forward ROI (`targets.build_forward_snapshot_targets`) is **not** the PnL of closed round
trips alone. Its numerator is the realised PnL of sells clamped to held inventory (a sell
never opens a short) **plus** the settlement mark of any position still held when its
market resolves inside the window; its denominator is the notional of **every eligible
forward fill** — buys and the matched part of sells — **including buys whose outcome is
still unresolved at the window end**. An unresolved outcome therefore stays in the
exposure base and dilutes the ROI instead of being dropped, and the unmatched part of a
sell contributes to neither side: it is excluded and counted separately
(`n_naked_sells`, §7).

**No mean-variance optimisation is performed, by design.** The spec forbids it at this
stage: the covariance matrix cannot be estimated from 12–20 monthly observations. The
three schemes compared are heuristics — equal weight, inverse volatility and capped rank
(`w ∝ 1/√rank`, 15 % cap) — and inverse volatility is *not* equal-risk-contribution.

## 2. Q1 — wallet correlation and concentration

Universe: the top 25 wallets by cumulative realised PnL over the whole tape (the
`returns.allocation_weights` ranking). Pairwise Pearson correlation over months where
both wallets have a non-null ROI and at least 3 overlapping months.

| | top-10 | top-15 | **top-25** |
|---|---|---|---|
| pairs | 45 | 105 | **300** |
| pairs with a defined correlation | 28 | 66 | **131** |
| pairs undefined (overlap < 3 months) | 17 | 39 | **169** |
| mean correlation | 0.0438 | 0.0306 | **−0.0214** |
| median correlation | 0.0240 | 0.0240 | **−0.0096** |
| min / max | −0.901 / 0.987 | −0.951 / 0.987 | **−0.990 / 0.987** |
| share > 0.5 | 21.4 % | 22.7 % | **19.1 %** |
| share < 0 | 46.4 % | 45.5 % | **51.1 %** |
| share \|corr\| ≥ 0.3 | 67.9 % | 65.2 % | **64.9 %** |
| median overlap (months) | 3 | 3 | **2** |

Reading:

- At the mean, top wallets do **not** co-move: the median pair correlation is
  indistinguishable from zero and half the pairs are negative. "Every wallet is the same
  bet" is not supported.
- But the distribution is fat: 19–23 % of measurable pairs are above +0.5 and about
  two-thirds exceed |0.3| in either direction. A naive equal-weight book of 25 is
  therefore exposed to a handful of correlated clusters, positively and negatively.
- **56 % of the top-25 pairs (169 of 300) cannot be measured at all** at monthly
  frequency. That is the binding limitation of this question, not the correlation level.

Concentration (Herfindahl on absolute realised PnL, `concentration_hhi`):

| grouping | HHI | groups | top share |
|---|---|---|---|
| wallet, all 260,228 wallets | 0.0043 | 260,020 with settled PnL | 1.95 % |
| wallet, top-25 universe | 0.0529 | 25 | 9.86 % |
| month, all wallets | 0.1457 | 20 months with settled PnL | 27.2 % |
| month, top-25 universe | 0.1368 | 20 | 20.1 % |

Realised PnL is **not** concentrated in a few wallets (the top wallet carries 1.95 % of
the universe's absolute PnL), but it *is* concentrated in time: one month contributes
27 % of the universe's absolute PnL. Any month-level performance statistic from this
tape is a statement about one or two months.

Empirical diversification (portfolio standard deviation ÷ the average single-wallet
standard deviation, equal-weight universe):

| universe | mean wallet σ | portfolio σ | ratio |
|---|---|---|---|
| top-10 | 0.3274 | 0.0814 | 0.249 |
| top-15 | 0.2889 | 0.0754 | 0.261 |
| top-25 | 0.2743 | 0.0480 | 0.175 |

The ratio looks like strong diversification, but read it with the next paragraph: in the
average month only 2.81 (top-10), 4.62 (top-15) and 7.52 (top-25) of the held wallets
have a return at all, and 69.5–71.8 % of the book's weight is idle. The measured
"portfolio" is a sparse subset of the book, so the ratio is a lower bound on
co-movement, not evidence of free diversification.

## 3. Q2 — allocation comparison

Fixed weights from the top-N ranking, applied to the full month grid; a wallet with no
return that month parks its weight (`missing_weight`), it is never redistributed.

| universe | scheme | months | mean monthly ROI | monthly σ | Sharpe (ann.) | cumulative | max DD | mean idle weight | mean active wallets |
|---|---|---|---|---|---|---|---|---|---|
| top-10 | equal | 12 | 0.0419 | 0.0814 | 1.78 | 0.585 | 0.102 | 0.719 | 2.81 |
| top-10 | inverse_vol | 12 | 0.0328 | 0.0202 | 5.62 | 0.469 | 0.005 | 0.586 | 2.81 |
| top-10 | capped_rank | 12 | 0.0381 | 0.0789 | 1.67 | 0.520 | 0.105 | 0.718 | 2.81 |
| top-15 | equal | 13 | 0.0227 | 0.0754 | 1.04 | 0.297 | 0.114 | 0.692 | 4.62 |
| top-15 | inverse_vol | 13 | 0.0253 | 0.0276 | 3.17 | 0.378 | 0.027 | 0.605 | 4.62 |
| top-15 | capped_rank | 13 | 0.0257 | 0.0711 | 1.25 | 0.353 | 0.108 | 0.706 | 4.62 |
| top-25 | equal | 20 | 0.0242 | 0.0480 | 1.75 | 0.579 | 0.078 | 0.699 | 7.52 |
| top-25 | inverse_vol | 20 | 0.0177 | 0.0219 | 2.80 | 0.415 | 0.018 | 0.659 | 7.52 |
| top-25 | capped_rank | 20 | 0.0226 | 0.0474 | 1.65 | 0.533 | 0.075 | 0.708 | 7.52 |

Largest-wallet ablation (remove the heaviest wallet, renormalise the remaining weights):

| universe | scheme | largest wallet | weight | Sharpe with → without | cumulative with → without | max DD with → without |
|---|---|---|---|---|---|---|
| top-10 | equal | `0xdc876e…7ab6` | 10.0 % | 1.78 → 1.72 | 0.585 → 0.597 | 0.102 → 0.129 |
| top-10 | inverse_vol | `0x204f72…5e14` | 39.1 % | 5.62 → 5.01 | 0.469 → 0.656 | 0.005 → 0.001 |
| top-10 | capped_rank | `0xdc876e…7ab6` | 15.0 % | 1.67 → 1.58 | 0.520 → 0.528 | 0.105 → 0.138 |
| top-15 | equal | `0xdc876e…7ab6` | 6.7 % | 1.04 → 0.99 | 0.297 → 0.285 | 0.114 → 0.122 |
| top-15 | inverse_vol | `0x204f72…5e14` | 30.1 % | 3.17 → 2.82 | 0.378 → 0.452 | 0.027 → 0.031 |
| top-15 | capped_rank | `0xdc876e…7ab6` | 15.0 % | 1.25 → 1.13 | 0.353 → 0.334 | 0.108 → 0.127 |
| top-25 | equal | `0xdc876e…7ab6` | 4.0 % | 1.75 → 1.73 | 0.579 → 0.584 | 0.078 → 0.081 |
| top-25 | inverse_vol | `0x204f72…5e14` | 22.0 % | 2.80 → 2.71 | 0.415 → 0.477 | 0.018 → 0.019 |
| top-25 | capped_rank | `0xdc876e…7ab6` | 11.6 % | 1.65 → 1.62 | 0.533 → 0.542 | 0.075 → 0.085 |

Reading:

- Inverse volatility produces the lowest volatility and the highest Sharpe in every
  universe — and it does so by parking a fifth to two-fifths of the book in one wallet
  (`0x204f72…5e14`). Removing that wallet *raises* the cumulative return (0.415 → 0.477
  at top-25) while barely moving the Sharpe (2.80 → 2.71). The Sharpe advantage is not
  attributable to the heavy wallet; the low volatility is largely 59–66 % idle weight.
- Capped rank and equal weight are close everywhere (Sharpe 1.65 vs 1.75 at top-25). The
  15 % cap binds only for the top-10 universe.
- No scheme is "better" in an investable sense: 12–20 monthly observations, one month
  carrying 20–27 % of the PnL, and 59–72 % idle weight. The comparison answers "what
  would these heuristics have shown in this tape", nothing more.

## 4. Q3 — fixed-horizon forward targets

`build_forward_snapshot_targets` over the full panel grid, `snapshot_target_summary`
below. "Usable" means the window is fully observed; "null ROI" means the window existed
but produced no realised outcome (not censoring, and never zero-filled).

| horizon | rows | usable | censored | null ROI (of usable) | non-null ROI | mean ROI | median ROI |
|---|---|---|---|---|---|---|---|
| 7 d | 1,251 | 1,201 (96.0 %) | 50 (4.0 %) | 916 | 285 (22.8 % of rows) | 0.1290 | 0.0424 |
| **30 d** | 1,251 | **1,151 (92.0 %)** | **100 (8.0 %)** | **751** | **400 (32.0 % of rows)** | **0.1492** | **0.0486** |
| 60 d | 1,251 | 1,101 (88.0 %) | 150 (12.0 %) | 656 | 445 (35.6 % of rows) | 0.1701 | 0.0542 |

30-day diagnostics:

| metric | value |
|---|---|
| forward CLV, mean / median (n = 426) | 0.0164 / 0.0059 |
| forward max drawdown, mean / median (n = 400) | 0.2388 / 0.1429 |
| forward notional (30 d), total | 45,662,470.21 |
| forward eligible fills (30 d), total | 143,486 |
| naked sells (30 d), fills carrying any naked quantity | 30,084 of 143,486 eligible fills — different populations, see §7 |
| conditions traded in-window but unresolved, total (rows affected) | 861 (147 rows, 12.8 % of usable) |
| usable rows whose window traded nothing eligible (zero notional) | 747 (64.9 %) |

Per-snapshot coverage (30 d non-null ROI rows): 40 of 50 on 2024-11-08, 38 of 50 on
2024-12-08, 6 of 50 on 2026-09-08, and 0 of 50 on the two terminal checkpoints
(2026-10-04, 2026-10-17), which are fully censored. 20 of the 26 snapshots carry at
least one non-null 30-day ROI.

**Effective sample size, not row count:**

- 1,251 rows, but only **400** non-null 30-day ROI observations.
- They come from **229 wallets**; the median wallet contributes **1** row, the maximum
  14; only **34 wallets** carry 3 or more.
- 747 of the 1,151 usable rows (64.9 %) traded nothing eligible inside the window.

A 400-row, 229-cluster panel cannot support an 18-factor per-row regression: the
clustered effective n is closer to 229 than to 400, and the outcome is measured on only
a third of the grid. This dataset is fit for **pooled / shrunk** estimation or for
stage-2 validation against a selection rule, not for a per-wallet factor model.

## 5. Q4 — factor-family gap analysis

The six research families against the shipped `CORE_18_FACTORS`
(`backend/data/factors/__init__.py`), mapped in the artifact:

| family | factors shipped | which |
|---|---|---|
| historical predictive skill | 3 | `net_clv`, `net_roi`, `calibration_brier_skill` |
| trading quality | 9 | `markout_1h/6h`, `risk_adjusted_return`, `early_mover_score`, `momentum_sensitivity`, `conviction_calibration`, `relative_size`, `lead_lag_consensus`, `unique_contribution` |
| execution quality | 1 | `liquidity_adjusted_return` |
| market specialisation | 4 | `pre_vs_inplay_edge`, `league_alpha`, `leg_alpha`, `price_bucket_alpha` |
| participation / capacity | 0 | — |
| risk & portfolio behaviour | 1 | `max_drawdown` |

Missing factors and the exact data each needs:

| family | missing factor | data it needs | available today? |
|---|---|---|---|
| historical skill | `rolling_net_roi_6m` (lifetime ROI only today) | wallet-month returns over a trailing window | **yes** — `returns.wallet_month_returns` |
| historical skill | `clv_split_by_horizon` | close price at kickoff, +1 h and settlement | partly — only the kickoff close is stored |
| historical skill | `consistency_pct_profitable_months` | the same monthly series | **yes** — `wallet_month_returns` |
| trading quality | `win_rate_and_stability` | sign of realised PnL per (wallet, condition) | **yes** — tape + returns |
| trading quality | `conviction_slope_by_decile` | size deciles instead of the current median split | **yes** — `usd_amount` |
| trading quality | `phase_conditional_markout` | phase + kickoff + `price_yes_1h/6h` | **yes** |
| execution quality | `maker_taker_share` | the tape's own `role` column | **yes** — not read by `compute.py` |
| execution quality | `spread_capture` / `slippage_vs_mid` | best bid/ask at fill time | **no** — no L2 snapshots in the tape |
| execution quality | `adverse_selection` | post-fill markout against a mid series | no mid series |
| execution quality | `entry_vs_exit_markout` | exit fills tagged as closes | position ledger not stored |
| market specialisation | `buy_no_share` | `token_symbol` + `side` per fill | **yes** |
| market specialisation | `phase_roi_split` | `phase` + settlement | **yes** |
| market specialisation | `team_or_fixture_alpha` | team identity from `match_key` / `big4_matches` | partly |
| market specialisation | `market_type_concentration` | market tags (totals, handicaps) | **no** |
| participation / capacity | `share_of_condition_volume` | condition notional | **yes** (used only as a 1 % haircut inside `liquidity_adjusted_return`) |
| participation / capacity | `depth_at_fill` | L2 book | **no** |
| participation / capacity | `capacity_decay_with_size` | fill size vs subsequent markout | **yes** |
| participation / capacity | `turnover_and_capital_tied_up` | position ledger over time | derivable, not stored |
| risk & portfolio | `concentration_hhi` | wallet-month returns | **yes** — `concentration_hhi` |
| risk & portfolio | `concurrent_exposure` | open positions per timestamp | derivable from the ledger |
| risk & portfolio | `exposure_volatility` | monthly exposure series | derivable |
| risk & portfolio | `expected_shortfall` | realised PnL distribution | **yes** |
| risk & portfolio | `cross_wallet_correlation` | pairwise wallet correlation | **yes** — `wallet_correlation` |

The two families with real *data* gaps are execution quality and participation/capacity:
both need an order-book snapshot the tape does not carry. Everything else is a
construction gap over data that is already stored.

## 6. Q5 — two-stage model specification

**Stage 1 — eligibility.** Reuse the frozen A2/A3 rule
(`classify_sharp_cohorts`), never a new threshold:

| constant | value | role |
|---|---|---|
| `ACTIVE_WINDOW_DAYS` | 31 | last fill within 31 days of the checkpoint |
| `SCALABLE_SHARP_MIN_NOTIONAL_USD` | 10,000 | A2 notional floor |
| `WHALE_SHARP_MIN_NOTIONAL_USD` | 50,000 | A3 tier on top of A2 |
| `SHARP_MIN_SHRUNK_ROI` | 0.10 | A2 shrunk-ROI floor |
| `min_shrunk_clv` | > 0 | A2 CLV floor |
| `DEFAULT_MIN_RESOLVED_MARKETS` | 20 | ranking floor |
| `DEFAULT_MIN_NOTIONAL_USD` | 1,000 | ranking floor |
| `SHRINKAGE_MIN_TRADES` / `NOTIONAL_SHRINKAGE_USD` | 30 / 25,000 | empirical-Bayes pseudo-counts |

**Stage 2 — conditional prediction** on the new (wallet, snapshot) targets:

- target: `forward_net_roi_30d` (primary), with `forward_net_roi_7d/60d` and
  `forward_clv_30d` as robustness targets;
- features: the stage-1 eligibility state plus a small set of the shipped factors
  (≤ 5, chosen by the family gap above), never all 18 at 400 rows;
- **chronological splits only**: train `snapshot_utc < 2026-06-01`, holdout
  `2026-06-01 .. 2026-09-30` — the same calendar cut the existing fit uses;
- inference: **wallet-clustered bootstrap** (resample wallets, not rows), because the
  median wallet contributes one row and rows within a snapshot share a month;
- baselines to beat, in order: (a) A2/A3 selection alone, (b) a single-factor rank
  (`net_clv` or `net_roi`), (c) equal weight over all eligible wallets.

**The existing 18-factor fit must not drive selection.** Its holdout is negative on
every summary statistic: R² −0.0626, Spearman IC −0.3811, hit rate 0.3301, top-decile
spread −0.0867 (n = 121,208 observations, 60 traders, 598 markets), against train
R² 0.00281 and IC −0.1856. The three walk-forward folds are R² −0.0240 / −0.0107 /
+0.0023 with IC −0.1513 / −0.1913 / −0.1843. The fit's largest weights are
`liquidity_adjusted_return` (27.9 %), `leg_alpha` (23.2 %) and `league_alpha` (7.7 %).
A model with a negative out-of-sample rank IC is a diagnostic, not a selector; stage-2
evaluation must start from the baselines, not from these coefficients.

## 7. Q6 — audit

Checks run against the tape and the target panel:

| check | result | corrupts a stored factor? |
|---|---|---|
| conditions with `resolved_ts` but no settlement | **123 of 5,781 (2.13 %)**, 9,396 rows (0.06 %), $324,851 (0.015 % of notional) | yes, mildly — the `resolved_ts <= as_of` gate admits them and PnL stays null; the fit excludes 293 such observations |
| settlement values off {0, 1} | 0 | no |
| rows with `resolved_ts < timestamp` | 0 | no |
| null `resolved_ts` | 0 | no |
| phase = `unknown` | 290,336 rows (1.87 %) | yes — phase-split factors (`pre_vs_inplay_edge`) silently drop them |
| phase distribution | pre_match 7,960,598; in_play 6,738,012; post_match 538,684; unknown 290,336 | — |
| fills with `usd_amount = 0` | 21,132 (0.136 %) | yes, mildly — zero-weight fills dilute notional-weighted means |
| tape rows per role | maker 7,763,815 (67,492 wallets) / taker 7,763,815 (246,589 wallets), each side $1,115,404,589 | not corruption, but the tape's `usd_amount` sums both counterparties: **do not total it as market volume** |
| sells unmatched against inventory (30 d windows) | 30,084 fills carry **some** naked quantity (fully-naked sells included), beside 143,486 eligible forward fills — different populations, not a share; see the escalation below. Pair-level: 68.6 % of (wallet, token) pairs have sells > buys (2,483,285 of 3,622,175) although aggregate bought = sold tokens (2,124,611,607) | **yes — the largest issue**: the position clamp drops unmatched sells, so per-wallet PnL is understated for wallets that acquire tokens through conversions rather than a recorded BUY |
| usable 30-day rows that traded nothing eligible | 747 of 1,151 (64.9 %) | no, but it is why effective n is 400 |
| 30-day censoring | 100 rows (8.0 %); 60-day 150 rows (12.0 %) | no — explicit and null |
| in-window conditions unresolved | 861 across 147 rows (12.8 % of usable) | no — reported separately, never zero-filled |
| panel coverage | 308 wallets, 8.88 % of tape notional | no — but every factor is fit on a small, top-ranked slice |

Two findings deserve escalation:

1. **30,084 forward fills carry unmatched sell quantity.** The three counts, each with the
   population it belongs to, so no ratio is read as a share of one thing:
   30,084 fills carry *some* naked quantity (a sell that found less inventory than it
   sold, or none at all); the eligible forward-fill base beside it is 143,486 window fills
   (buys and the matched part of sells); and a fully-naked sell contributes no eligible
   notional, so it is in the numerator and not in that base. Both totals are window-fill
   counts summed over overlapping snapshots, not distinct fills. The target builder
   exports no fully-naked subtotal and no naked-notional total, so both are "not
   available" — do not compute a percentage across the two counts. At monthly frequency a
   wallet's sold tokens can exceed the tokens the tape records it buying, because a market
   position can be created by a conversion the tape books on another token. The clamp is
   the right conservative default (no naked short is ever priced), but it means the factor
   store's per-market PnL is biased low for affected wallets, and the bias is not small.
2. **123 resolved-but-unsettled conditions.** `resolved_ts` exists without
   `token_settlement`, so the point-in-time gate admits a market whose outcome is
   missing. The regression already right-censors them; any new factor must do the same
   explicitly rather than treating a null settlement as a zero return.

## 8. Falsification and open questions

Kill criteria tested against the run:

| hypothesis | outcome |
|---|---|
| Top wallets co-move (the "one bet" hypothesis) | **Not supported at the mean** (median pair ρ −0.010, 51 % of pairs negative), but **undecidable for 56 % of pairs** and fat-tailed (19–23 % above +0.5). |
| Equal, inverse-vol and capped-rank allocation differ materially | **Partly.** Inverse-vol has the highest Sharpe in all three universes (2.80 vs 1.75 at top-25), but the edge survives removing its heaviest wallet (2.80 → 2.71) while 59–66 % of its weight is idle in the average month. Capped rank is indistinguishable from equal weight. |
| Concentration is a wallet-level risk | **Rejected by the data**: wallet HHI 0.0043 (top wallet 1.95 % of \|PnL\|). **Time concentration is real**: month HHI 0.1457, one month at 27.2 %. |
| The new (wallet, snapshot) panel is large enough to model | **Rejected at 18 factors**: 400 non-null 30-day rows, 229 wallets, 34 wallets with ≥ 3 rows, median 1 row per wallet. |
| Wallet skill persists into the next 30 days | **Not established.** The existing per-fill fit has holdout IC −0.3811 and R² −0.0626; the new panel is too small and too sparse to overturn or confirm it. |

Open questions for the next workstream:

1. Why do 30,084 forward fills carry unmatched sell quantity, and which wallets/leagues
   does it concentrate in? The fix is either to book conversions explicitly or to cap the
   affected wallets' factors.
2. Are the 123 resolved-but-unsettled conditions a settlement-mapping gap or genuinely
   unresolved markets? Resolve before any factor consumes `resolved_ts` alone.
3. Is monthly the right grid? 169 of 300 top-25 pairs never reach three overlapping
   months. A weekly return grid would give the correlation matrix an order of magnitude
   more overlap; it changes the booking convention and needs its own test.
4. Does an order-book snapshot source exist elsewhere in the sibling data tree? Without
   it, the entire execution-quality family and most of capacity stays unbuilt.

## 9. Reproduce

```bash
# inputs default to <HTF_VAR>/factors; the canonical read-only tree is selected here
export HTF_VAR=/root/HermitTradingFrontend/var
export WS3_OUT=var/factors/trader_research_ws3.json

# cold (≈ 415 s, 2.96 GB peak)
uv run python scripts/build_trader_research_ws3.py --out "$WS3_OUT"

# replay from the cached returns panel (≈ 46 s)
uv run python scripts/build_trader_research_ws3.py --out "$WS3_OUT" \
    --returns-cache var/factors/cache/ws3_returns.parquet

# rebuild the returns panel from the tape
uv run python scripts/build_trader_research_ws3.py --out "$WS3_OUT" --fresh
```

`--factors-dir` overrides `HTF_VAR`/`config.FACTORS_DIR` for every input at once. The
returns cache is keyed on the tape's (size, mtime_ns), the bucket count and
`RETURNS_BUILDER_VERSION`, so a panel written by different return semantics is never
reused.

Artifact: `var/factors/trader_research_ws3.json` (data version, input paths, every
table above, the correlation matrix and the factor-family mapping). The four inputs are
opened read-only from `<HTF_VAR>/factors`; the only files this script writes are `--out`
and, on a cache miss, the returns cache under `--returns-cache`. "Not available" is used
wherever the run produced no value — no number in this document is interpolated or
estimated.
