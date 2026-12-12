# Expanding-window ridge sizing model — results (2026-12-07)

> **Re-measured 2026-12-12 under the v2 registration:** see [Re-measured 2026-12-12 (v2 registration)](#re-measured-2026-12-12-v2-registration) at the end of this document. The body below is the 2026-12-07 record and is kept unchanged.

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Fees are unavailable and every figure is before fees.

Registration: `docs/copy_trade_sizing_model_preregistration_2026-12-07.json`,
canonical SHA-256
`sha256:878f8a930b02941576e9ae22b6faca5cf0ea3f0813d330420ab98679cb9788e3`.
Written before the implementation and run. Artifact:
`var/factors/copy_trade_sizing_model.json` (SHA-256
`bbd3dc5bc2726f0c1d83cf700f0d65ba96723e41e1f700840cfa4643d6f2e6c1`);
note: `var/factors/copy_trade_sizing_model_note.md` (SHA-256
`75308d8bb7081785d35fdb5d8b85a7ae140a075a16d07cafe37336ec61b62197`).
Code version of the observed run: `f13c53fad3f55a693dfbd624d6013fcf718ef00b`.
Two reruns reproduced both files byte-for-byte.

## What was tested

A ridge model predicts the per-dollar trade return from point-in-time market
conditions, is refit each month on strictly prior months, and maps the
prediction to a bankroll fraction:

```
z = (prediction - training mean) / training sd
fraction = clip(0.02 * exp(0.5 z), 0.005, 0.05)
```

Features: trailing 60-minute sigma, trailing 60-minute token volume, signal
size to volume, time to scheduled end, logit signal price, wallet settlement
ROI, wallet Brier score, prior buys in the token, and missing flags. The **5 %
signal-notional cap was removed entirely**; bankroll, token, market,
total-open and concurrency caps remained.

The first six decision months are training only. The model produced
out-of-sample predictions for six months, **2026-01, 02, 03, 04, 05 and 08**;
the 5,000/4,993-signal universes are the Stage 1 signals in those months.
Controls: fixed 1,000 USD, fixed 2 % of bankroll, and a volatility-only rule.
Only those out-of-sample months were replayed, with a fresh 100,000 USD at the
start.

## Model diagnostics

| Delay | Out-of-sample R² | MAE (per USD) | Test rows |
|---:|---:|---:|---:|
| 10 s | **−0.0090** | 0.788309 | 4,140 |
| 30 s | **−0.0115** | 0.793903 | 4,139 |

A negative R² means the model predicts the held-out per-dollar return worse
than the training mean. The coefficients are small and unstable across months:
the logit price coefficient stays around +0.084 to +0.088 and the Brier
coefficient around +0.048 to +0.050, while wallet ROI moves from +0.013 to
−0.002 and sigma from −0.030 to −0.022. The time-to-end coefficient is zero in
every month.

## Trading result on the out-of-sample months

### 10 s

| Arm | n | Net USD | Return | Max DD | Turnover | Avg position | Peak util. |
|---|---:|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 1,983 | 14,709.70 | 14.71 % | 22,219.64 | 7.81× | 393.98 | 47.90 % |
| `fixed_fraction_2pct` | 1,657 | 12,145.31 | 12.15 % | 18,823.68 | 8.82× | 532.30 | 55.01 % |
| `vol_only` | 1,678 | 353.58 | 0.35 % | 30,842.03 | 8.67× | 516.79 | 56.34 % |
| `ridge_model` | 1,586 | 8,884.37 | 8.88 % | 18,110.14 | 9.02× | 568.82 | 56.06 % |

### 30 s

| Arm | n | Net USD | Return | Max DD | Turnover | Avg position | Peak util. |
|---|---:|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 2,005 | 27,926.01 | 27.93 % | 16,037.55 | 7.99× | 398.72 | 49.62 % |
| `fixed_fraction_2pct` | 1,690 | 9,421.36 | 9.42 % | 19,321.37 | 8.96× | 530.35 | 53.15 % |
| `vol_only` | 1,715 | 6,188.98 | 6.19 % | 26,499.92 | 8.89× | 518.08 | 55.19 % |
| `ridge_model` | 1,621 | −2,359.89 | −2.36 % | 15,243.92 | 9.08× | 560.14 | 57.02 % |

## What this says

- **The learned model has no out-of-sample predictive power on this target.**
  R² is negative at both delays. Its sizing is therefore driven by noise, and
  it underperforms both fixed stake and fixed fraction: +8.88 % vs +14.71 % at
  10 s, and −2.36 % vs +27.93 % at 30 s.
- **The volatility-only rule also underperforms fixed stake** (+0.35 % and
  +6.19 %), despite a drawdown reduction at 30 s.
- **Removing the signal-notional cap changes the capacity picture by ~20×.**
  Average positions are 394–569 USD instead of ~19 USD, and turnover is 7.8–9.1×
  base instead of ~1.7×. The fixed-stake arm finished positive in this window,
  but that is one six-month out-of-sample period on one tape, before fees; it is
  not a general result and not a recommendation.
- **More model complexity is not justified by this test.** The model's negative
  R² is the honest headline: market conditions did not predict per-dollar
  returns well enough to improve sizing here.

No profitability, significance, effectiveness or tradeability claim is made.

## Limits

- Six out-of-sample months (2026-01…05, 08), one tape, one venue, before fees.
- Equity is realised only; open positions are never marked.
- The signal-notional cap removal is a capacity assumption, not a measured
  improvement; the other caps still bind, and average positions are well below
  the 1,000 USD stake because of partial fills and absolute caps.
- `time_to_scheduled_end` is a scheduled-time condition, not a lifecycle phase;
  the tape has no per-signal phase column.
- One model family, one feature set, one mapping. A negative result here does
  not prove that no sizing model could work, only that this one does not
  generalise on this data.
- A missing sigma is imputed from the training median with a flag; it is never
  filled from a future print.

## Reproduce

```bash
uv run python scripts/copy_trade_sizing_model.py
uv run python scripts/copy_trade_sizing_model.py --note-only
uv run pytest tests/data/test_copy_trade_sizing_model.py -q
scripts/test_domains.sh --group sizing-model
```

The runner pins the registration hash, the Stage 1 trade-row file, the
membership data version and the factor data version, and fails closed on a
mismatch. The note is rendered from the artifact only.

## Re-measured 2026-12-12 (v2 registration)

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Fees are not available (`fees` = `null_not_available`) and
> every figure is before fees.

Registration: `docs/copy_trade_sizing_model_preregistration_v2_2026-12-11.json`,
file SHA-256 `sha256:364be6de…` (artifact `registration_sha256`
`sha256:e8a0dc16…`). Amended on 2026-12-11 under the owner's decision to
re-measure on the post-fix inputs. Run at code `b0708df`
(`generated_from.code_version`).

Inputs, from the artifact `inputs` block:

- Stage-1 trades `inputs.trades_sha256` `sha256:6cfa4f8f…` (checked against
  the v2 pin before the run; 87,404 rows, per the RUN-B log)
- Event frame `inputs.event_frame_sha256` `sha256:9840adda…`
- Membership `inputs.membership_sha256` `sha256:b47d4999…`
- Factor data version `inputs.factor_data_version` `sha256:73c737dd…`

Artifact: `var/rerun_1211b/sizing_model/copy_trade_sizing_model.json`, SHA-256
`0731c112…`; note SHA-256 `dfb5ece4…`. Command:

```bash
uv run python scripts/copy_trade_sizing_model.py \
  --registration docs/copy_trade_sizing_model_preregistration_v2_2026-12-11.json \
  --trades var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet \
  --event-frame var/factors/trader_tape_events.parquet \
  --membership var/factors/walkforward_consistency.json \
  --output var/rerun_1211b/sizing_model/copy_trade_sizing_model.json \
  --note var/rerun_1211b/sizing_model/copy_trade_sizing_model_note.md
```

### Model diagnostics (v2)

Out-of-sample months (`delays[*].oos_months`): 2026-02, 2026-03, 2026-04,
2026-05 and 2026-08. That is five months; the 2026-12-07 run replayed six and
included 2026-01. The artifact does not record why 2026-01 is not replayed.

| Delay | Out-of-sample R² | MAE (per USD) | Test rows | Signals | 2026-12-07 R² / MAE |
|---:|---:|---:|---:|---:|---:|
| 10 s | `delays[0].model.oos_r2` **−0.008393** | `oos_mae` 0.836627 | `n_test` 3,175 | `delays[0].signals` 3,801 | −0.0090 / 0.788309 |
| 30 s | `delays[1].model.oos_r2` **−0.010473** | `oos_mae` 0.836593 | `n_test` 3,171 | `delays[1].signals` 3,794 | −0.0115 / 0.793903 |

R² stays negative at both delays, so the headline in the 2026-12-07 section
still holds on this run: the model does not beat the training mean out of
sample.

### Trading result (v2)

Keys: `delays[d].arms[arm].summary.{n, net_pnl_excl_fees_usd, roi,
max_drawdown_usd, turnover}`, where `arm` is the arm id. `roi` is the summed
net over summed entry cost (`backend/data/copy_trade/stop_policy.py:334`), not
a share of the 100,000 USD bankroll. The 2026-12-07 `Return` column is net over
the 100,000 USD base, so the `roi` values below are not comparable to it.

#### 10 s

| Arm | n | Net USD | Net USD 2026-12-07 | `roi` (raw) | Max DD USD | Turnover |
|---|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 3,052 | −16,317.91 | 14,709.70 | −0.014454 | 41,897.37 | 11.289809 |
| `fixed_fraction_2pct` | 2,933 | −23,157.89 | 12,145.31 | −0.016461 | 64,570.88 | 14.068305 |
| `vol_only` | 2,956 | −36,147.52 | 353.58 | −0.026384 | 68,232.13 | 13.700413 |
| `ridge_model` | 2,809 | −7,854.40 | 8,884.37 | −0.005201 | 59,464.33 | 15.102338 |

#### 30 s

| Arm | n | Net USD | Net USD 2026-12-07 | `roi` (raw) | Max DD USD | Turnover |
|---|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 3,052 | +8,066.35 | 27,926.01 | 0.006975 | 32,506.46 | 11.564224 |
| `fixed_fraction_2pct` | 2,865 | −14,171.89 | 9,421.36 | −0.009645 | 67,766.80 | 14.693516 |
| `vol_only` | 2,888 | −17,972.33 | 6,188.98 | −0.012334 | 67,212.36 | 14.571265 |
| `ridge_model` | 2,732 | −10,917.03 | −2,359.89 | −0.007041 | 72,210.27 | 15.505519 |

What changed from 2026-12-07:

- At 10 s all four arms are negative in v2. The ridge arm (−7,854.40 USD) is
  above fixed stake (−16,317.91 USD), which reverses the ordering in the
  2026-12-07 table. The 2026-12-07 statement that the fixed-stake arm finished
  positive at 10 s does not hold in v2.
- At 30 s only `fixed_stake_1000` is positive (+8,066.35 USD). The ridge arm
  (−10,917.03 USD) is below it.
- These are one five-month replay on one tape, before fees. They are not
  evidence that any arm is better or worse, and the negative R² still applies.

### Sigma exclusion

`inputs.sigma_reasons.insufficient_history` = 3,618 sigma values are set to
`None` and left out of the sigma map because the trailing history is
insufficient. `inputs.sigma_reasons.missing_tau` = 281,320 is a separate reason
key. The artifact has no signal-level key for these exclusions, so the number
of signals or trades affected is not available.

### Open owner question (design not changed)

Rows with a missing sigma are median-imputed as model features, with the
`sigma_missing` flag set to 1 (`backend/data/copy_trade/sizing_model.py:145`;
imputation in `_matrix` and `_medians`, lines 165-188). The volatility-only
control instead gives such rows `base_fraction` (`sizing_model.py:396-397`).
This design was not changed in this re-measurement. The owner has not yet
decided whether it needs to change.
