# Copy-trade entry attribution — results (2026-12-04)

## Re-run 2026-12-11 (code 0cbd4c6)

Method: the same runner (`scripts/copy_trade_entry_attribution.py`) and the same frozen inputs, re-executed on code `0cbd4c6` with factor data version `sha256:73c737dd…`. Artifacts (untracked): `var/rerun_1211/entry_attribution/copy_trade_entry_attribution.json`, SHA-256 `7698ba37eaf9ca64…`, and the trades parquet, SHA-256 `6cfa4f8f9e2ae956…`.

Audit context: docs/COPY_TRADE_AUDIT_2026-12-10.md (fix status, batch 2).

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A 30 s, filled | 10,597 | 10,872 |
| Cohort A 30 s, settlement exits, n | 6,893 | 7,061 |
| Cohort A 30 s, settlement exits, net USD | −12,642.52 | −11,722.06 |
| Cohort A 30 s, wallet-sell exits, n | 3,701 | 3,808 |
| Cohort A 30 s, wallet-sell exits, net USD | +5,051.27 | +5,225.06 |
| Cohort A 30 s, total net USD | −7,591.25 | −6,496.99 |
| Cohort B, 30 s, filled | 1,587 | 1,587 (unchanged); other delays not re-measured |

**Superseded statements** (original sentence, then the re-run figure):

- §2: "Cohort A at 30 s reproduces the prior wallet-only benchmark **exactly**: 10,597 filled, 6,893 settlement exits at −$12,642.52, 3,701 wallet-sell exits at +$5,051.27, total −$7,591.25" → no longer reproduces: 10,872 filled, 7,061 settlement exits at −$11,722.06, 3,808 wallet-sell exits at +$5,225.06, total −$6,496.99.
- §3 table, the 30 s row: "| 30 s | 10,597 | 6,893 | −$12,642.52 | 3,701 | +$5,051.27 | −$7,591.25 |" → see the table above.
- §3: "The primary-kind net totals (−$12,642.52 / +$5,051.27) remain the comparable benchmark figures." → −$11,722.06 / +$5,225.06.

Not re-measured in this pass: the other delays in the §3 table, the leg decomposition, §4 to §7 (deciles, price buckets, wallet-ROI buckets, leagues), and the Cohort B detail in §8 beyond the trade count.

Partial exits with unknown settlement: 0 (0.00 USD)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> Historical simulation output. This is **not evidence of profitability** and not a trading
> recommendation. No order was placed, no venue credential was used and no fund moved. Fees are
> unavailable in the tape and stay `null`; every money figure is **excluding fees**.

Study: `docs/copy_trade_entry_attribution_preregistration_2026-12-04.json`
(`sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206`).
Runner: `scripts/copy_trade_entry_attribution.py`.
Artifacts: `var/factors/copy_trade_entry_attribution.json`,
`var/factors/copy_trade_entry_attribution_trades.parquet` and the generated note
`var/factors/copy_trade_entry_attribution_note.md` (not committed).

## 1. What was built

Stage 1 of the research note: a descriptive, trade-level attribution dataset. For every
executed copy trade it records the wallet signal price, the simulated copy entry VWAP, the
entry-price deterioration (bps and logit change), the wallet's signal size, recent token
volume, the wallet's prior activity in the token, the league, the exit kind and the PnL split
between settlement and wallet-sell exits.

The new wallet-performance features are **expanding-window and point-in-time**:

- a wallet metric at signal time `t` uses only buy lots/sells whose outcome was available by
  `t` (`resolved_ts <= t`); equal timestamps count, later ones never do;
- the window expands from the wallet's first resolved lot — no fixed lookback, no full-sample
  fit, no random split;
- minimum 20 settled lots and shrinkage `n·ROI/(n+20)` toward zero;
- settlement ROI marks buy lots to settlement; sell-to-settlement edge is a separate metric so
  the two are never blended;
- average holding is the **first-sell** holding of closed lots (`sell_ts − buy_ts`), and is
  `null` when a lot was not sold; it is never derived from a resolution timestamp;
- the current trade's observed match end and resolution timestamp are **never feature values**;
  a *past* lot's resolution timestamp is used only as the `resolved_ts <= t` availability gate.

Frozen reference execution: Conservative profile, `wallet_only` fill model, fixed-stake sizing,
permanent position policy, delays `0, 1, 5, 10, 15, 20, 30` seconds. The study is deliberately
descriptive: no entry filter is fitted and no ML model is trained.

## 2. Validation

- Cohort A at 30 s reproduces the prior wallet-only benchmark **exactly**: 10,597 filled,
  6,893 settlement exits at −$12,642.52, 3,701 wallet-sell exits at +$5,051.27, total
  −$7,591.25 (the write-up's "wallet only −$7,591").
- 0 join mismatches across all 14 cohort × delay runs.
- Two full runs produced byte-identical JSON, parquet and note (SHA-256 compared).
- 3 unresolved positions are counted and excluded from PnL, never zeroed.

## 3. Settlement is the drag at every delay

Cohort A, excluding fees:

| Delay | Filled | Settlement n | Settlement net | Wallet-sell n | Wallet-sell net | Total net |
|---:|---:|---:|---:|---:|---:|---:|
| 0 s | 10,519 | 6,794 | −$9,710.15 | 3,722 | +$3,738.50 | −$5,971.65 |
| 1 s | 10,519 | 6,794 | −$9,710.15 | 3,722 | +$3,738.50 | −$5,971.65 |
| 5 s | 10,515 | 6,790 | −$12,158.76 | 3,722 | +$1,032.85 | −$11,125.91 |
| 10 s | 10,561 | 6,831 | −$14,787.46 | 3,727 | +$2,643.77 | −$12,143.69 |
| 15 s | 10,585 | 6,863 | −$13,602.77 | 3,719 | +$5,661.80 | −$7,940.97 |
| 20 s | 10,621 | 6,879 | −$12,356.76 | 3,739 | +$4,375.57 | −$7,981.19 |
| 30 s | 10,597 | 6,893 | −$12,642.52 | 3,701 | +$5,051.27 | −$7,591.25 |

The wallet-sell subset is positive at every delay; the settlement subset is negative at every
delay and more than offsets it. The 0 s and 1 s rows are identical because no print moves the
entry inside one second.

The payoff asymmetry, not the hit rate, explains the settlement loss. At 30 s the settlement
subset wins **55.3 %** of trades but has a mean win of **+$12.08** against a mean loss of
**−$19.08**. The wallet-sell subset wins only **43.6 %** but has a mean win of **+$11.68**
against a mean loss of **−$6.61**.

The primary-exit split above is the benchmark convention: 109 of the 10,597 trades are partial
exits whose primary kind is `wallet_sell` and whose remainder settles. The artifact therefore
also records a raw **leg** decomposition at 30 s: the settlement leg is −$10,009.26 across
7,002 legs (6,893 full settlement + 109 remainders) and the wallet-sell leg is +$2,971.48 across
3,701 legs; the legs sum to the −$7,037.78 gross total before −$553.47 of Conservative
slippage. No partial exit has an unresolved remainder (0 trades); the 3 primary-unresolved
trades carry 79.108 unresolved shares. The primary-kind net totals (−$12,642.52 / +$5,051.27)
remain the comparable benchmark figures.

## 4. Entry-price deterioration does not separate winners monotonically

Cohort A, 30 s, deciles of `logit(copy entry) − logit(wallet signal)`; decile 1 is the copy
paying the least relative to the wallet, decile 10 the most. Unresolved rows keep a decile and
contribute to counts and feature means, but are excluded from PnL and win rate.

| Decile | n | Median logit Δ | Settlement net | Wallet-sell net | Total net | Settlement win rate | Mean shrunk wallet ROI |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1,060 | −0.215 | −$383.03 | +$75.26 | −$307.77 | 0.479 | 0.13 |
| 2 | 1,060 | −0.039 | −$3,077.27 | +$1,039.98 | −$2,037.29 | 0.528 | 0.08 |
| 3 | 1,060 | +0.004 | −$1,536.91 | +$1,006.67 | −$530.24 | 0.527 | 0.08 |
| 4 | 1,059 | +0.004 | +$2,587.92 | +$435.55 | +$3,023.47 | 0.550 | 0.08 |
| 5 | 1,060 | +0.005 | −$4,439.41 | +$2,433.45 | −$2,005.97 | 0.515 | 0.06 |
| 6 | 1,060 | +0.006 | −$2,750.87 | +$42.38 | −$2,708.49 | 0.585 | 0.07 |
| 7 | 1,059 | +0.035 | −$2,021.02 | −$580.28 | −$2,601.30 | 0.544 | 0.08 |
| 8 | 1,060 | +0.058 | −$1,798.23 | +$688.54 | −$1,109.69 | 0.558 | 0.07 |
| 9 | 1,060 | +0.155 | +$819.21 | +$44.85 | +$864.06 | 0.609 | 0.11 |
| 10 | 1,059 | +0.875 | −$42.92 | −$135.12 | −$178.03 | 0.667 | 0.21 |

There is **no monotone relationship**. The loss is not concentrated in the decile that paid the
most: decile 10 is roughly flat, decile 9 is positive, and deciles 2–8 carry the drawdown
(their settlement net sums to −$13,035.79, slightly more than the whole settlement loss because
the outside deciles are net positive, notably decile 9 at +$819.21). The overall median entry deterioration is small — **+23.6 bps** and
**+0.005 logit** —
so the typical copied trade is not badly late; the mean is pulled to +2,211 bps by a tail of
low-price signals where a small absolute move is a large percentage move. This is why the logit
scale is the primary measure and the bps decile is only a sensitivity view.

Settlement win rate *rises* with the decile (0.479 → 0.667) while PnL does not, which is
consistent with the copy paying up into higher-probability positions whose wins are small.

## 5. Entry probability buckets

Cohort A, 30 s:

| Copy entry price | n | Settlement net | Wallet-sell net | Total net | Win rate |
|---|---:|---:|---:|---:|---:|
| 0.00–0.10 | 589 | +$268.12 | +$177.63 | +$445.75 | 0.14 |
| 0.10–0.25 | 1,116 | −$2,751.31 | +$55.56 | −$2,695.76 | 0.22 |
| 0.25–0.50 | 2,822 | −$3,619.59 | +$6,841.18 | +$3,221.59 | 0.38 |
| 0.50–0.75 | 3,431 | −$5,858.92 | −$1,683.65 | −$7,542.58 | 0.59 |
| 0.75–0.90 | 1,619 | −$880.24 | −$161.42 | −$1,041.66 | 0.72 |
| 0.90–1.00 | 1,020 | +$199.42 | −$178.02 | +$21.40 | 0.86 |

The mid-price **0.50–0.75** bucket is the single largest drag (−$7,542.58, 99 % of the total
loss). The 0.25–0.50 bucket is profitable only because its wallet-sell exits made +$6,841.18;
its settlement exits are still negative. Favourites (0.90–1.00) are roughly flat.

## 6. Wallet-specific history is implemented but not monotone

Cohort A, 30 s, bucketed by the expanding-window shrunk settlement ROI at the signal:

| Wallet ROI bucket | n | Settlement net | Wallet-sell net | Total net | Win rate |
|---|---:|---:|---:|---:|---:|
| insufficient history | 4 | −$0.95 | $0.00 | −$0.95 | 0.50 |
| negative | 533 | −$55.33 | −$0.89 | −$56.22 | 0.48 |
| 0–10 % | 6,827 | −$875.70 | +$1,421.22 | +$545.52 | 0.52 |
| 10–25 % | 2,412 | −$9,850.31 | +$3,614.74 | −$6,235.57 | 0.53 |
| ≥ 25 % | 821 | −$1,860.25 | +$16.21 | −$1,844.04 | 0.47 |

The bucket uses the shrunk ROI (`n·ROI/(n+20)`), not the raw ROI. Feature coverage is 99.96 %
(only 4 of 10,597 filled trades lack 20 settled lots). The expanding-window sell edge (sell
price minus settlement value per share) has mean **+$0.0267** and median **+$0.0325** at 30 s
and is positive for **71.7 %** of rows; the wallet's average first-sell holding is 10.98 h
(mean) / 3.82 h (median), with 10,521 of 10,597 rows having at least one closed lot. The 10–25 % bucket contains the largest
loss; the ≥ 25 % bucket is also negative. A high historical settlement ROI did **not** select
better copied trades in this cut. This is a descriptive result, not a rejection of the metric:
the buckets are coarse, the history is marked to settlement, and the sample is one execution
configuration.

## 7. League and market concentration

Cohort A, 30 s:

| League | n | Total net | Win rate |
|---|---:|---:|---:|
| epl | 3,939 | −$5,732.61 | 0.52 |
| lal | 2,860 | −$5,115.69 | 0.50 |
| bun | 2,138 | +$375.86 | 0.52 |
| fl1 | 1,660 | +$2,881.19 | 0.50 |

The top 10 conditions by absolute net account for about 10 % of absolute net PnL; no single
market dominates the result. 91 wallets and 3,820 conditions are represented in the 30 s
Cohort A cut.

## 8. Cohort B (hindsight, not a selector)

Cohort B at 30 s: 1,587 filled; settlement 1,100 at −$146.63; wallet-sell 487 at +$765.37;
total +$618.73. The wallet-sell subset again carries the positive side. Cohort B is a fixed
five-wallet hindsight set and is not pooled with Cohort A.

## 9. What this does and does not answer

**Does late entry explain the losses?** Not on its own. The typical deterioration is small, and
the decile relationship is non-monotone. The settlement subset loses because its mean loss is
larger than its mean win even though it wins more than half the time, and because the copy holds
positions the wallet sells.

**Does wallet history separate winners?** Not monotonically in this cut. The expanding-window
features are now implemented and tested, so Stage 3 can test them as an independent filter
rather than as an assumed edge.

**What remains unavailable?** The scheduled match end does not exist in the data, so
`time_to_scheduled_end_s` is `null` on every row with reason `no_scheduled_end_source`; no
nominal 90-minute duration was substituted. Fees remain `null`. Portfolio metrics requested in
the note (maximum drawdown, capital utilisation, concurrent positions, daily returns) are not
part of this Stage 1 artifact and remain open.

## 10. Limits

Descriptive only: no confidence intervals, no significance tests and no multiple-testing
correction. Trades in the same market are correlated; the market-concentration table is a
diagnostic, not a clustered regression. One execution profile and one exit policy are frozen.
Cohort B is hindsight. The run is a historical simulation and must not be read as evidence that
any filter or strategy is profitable.

## 11. Reproduction

```bash
uv run python scripts/copy_trade_entry_attribution.py
uv run python scripts/copy_trade_entry_attribution.py --note-only
uv run pytest tests/data/test_copy_trade_attribution.py \
  tests/data/test_copy_trade_wallet_history.py \
  tests/data/test_copy_trade_entry_attribution.py \
  tests/data/test_copy_trade_entry_attribution_preregistration.py -q
scripts/test_domains.sh --domain data
```

The full run takes about 45 s on the current tape. Data version:
`73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`.

## 12. Next steps (new registrations only)

1. **Stage 2 — wallet inventory.** Model YES/NO inventory, add-ons, hedges and partial
   liquidations; test whether inventory changes predict better exits. This addresses the
   settlement drag directly.
2. **Stage 3 — independently tested entry filters.** Test price-bucket and wallet-history
   filters one at a time, with chronological/expanding-window estimation and clustered
   market-level evaluation. Do not combine filters before each shows a stable effect.
3. **Stage 4 — holding policy and portfolio reporting.** Compare mirror-liquidation,
   time-based and inactivity exits against the fixed-grid benchmark; add drawdown, capital
   utilisation and concentration metrics.
4. Keep the wallet-only, fixed-grid and permanent-position configurations as frozen
   benchmarks; every new study needs its own preregistration and immutable artifact.
