# Expanding-window ridge sizing model (2026-12-07)

> Status: **frozen before implementation and the run**. Diagnostic only: no
> profitability, significance, effectiveness or tradeability claim, no order,
> no venue credential.

## Question

Can a model that uses point-in-time market conditions size copy-trade positions
better than fixed stake or fixed fraction, once the 5 % signal-notional cap is
removed? The model is fitted on an expanding window of earlier matches and is
evaluated only on later, unseen months.

## Model

- Family: **ridge regression**, `alpha = 1.0`, intercept, features standardised
  on each training window.
- Target: **per-dollar trade return** `net / entry_cost`, winsorised at the 1st
  and 99th training percentiles. Raw PnL is not the target because it rewards
  size itself.
- Refit: each evaluation month, on every strictly prior decision month. The
  first six distinct decision months are training only; the seventh is the first
  out-of-sample month.
- Minimum training: 6 months and 5,000 rows.
- Missing feature: training median plus a binary missing flag. No row is
  dropped for a missing feature.

## Features (all point-in-time)

`sigma_logit_60m` (trailing 60-minute realised volatility from prints strictly
before the signal), `log1p(token_volume_60m_usd)`, `signal_size_to_volume`,
`time_to_scheduled_end_hours`, `logit(signal_price)`,
`wallet_settlement_roi_shrunk`, `wallet_brier`, `prior_buys_same_token`, and
missing flags for sigma and time-to-end.

`time_to_scheduled_end` is a scheduled-time condition, not a lifecycle phase;
the tape does not carry a phase column per signal. That limitation is recorded.

## Sizing map

```
z = (predicted_return - mean_training_prediction) / sd_training_prediction
fraction = clip(0.02 * exp(0.5 * z), 0.005, 0.05)
```

A zero training-prediction standard deviation falls back to 2 %. The fraction
is a share of bankroll at entry.

## Cap change

The **5 % signal-notional cap is removed entirely** for this study:
`signal_notional_fraction = null`. The bankroll position cap (5 %), token
(5,000 USD), market (10,000 USD), total open cost (50,000 USD), concurrency
(100) and cash floor still apply. This is a new capacity assumption; results
are not comparable to studies that kept the cap.

## Controls

| Control | Sizing |
| --- | --- |
| `fixed_stake_1000` | 1,000 USD per signal |
| `fixed_fraction_2pct` | 2 % of bankroll |
| `vol_only` | 2 % × (training median sigma / current sigma), clipped 0.5–5 % |
| `ridge_model` | the frozen sizing map |

All controls share the same execution: Conservative profile, `wallet_only`
fill, `first_sell` exit, no stop, one position per `(wallet, token)`,
100,000 USD base, 10 s and 30 s, Cohort A only.

## Evaluation

Out-of-sample months only, replayed through the engine with a fresh 100,000 USD
at the first out-of-sample month. Metrics: net, gross, slippage, fees null,
final equity, return, drawdown against base and peak, turnover, average
position and % bankroll, peak utilisation, peak concurrency, cap reasons and
the monthly path. Model diagnostics: out-of-sample R², MAE, test-row counts and
the coefficient path by month.

No hypothesis test and no multiplicity correction: the registration fixes one
model and one mapping. Tuning them after seeing the result would be a new
registration.

## No leakage

- Features use prints strictly before the signal.
- The realised return enters the fit only once its month is strictly prior.
- No evaluation month enters its own fit.
- Missing values are imputed from training only.
- The engine replay uses only out-of-sample months.

## Limits

- The cap removal is a capacity assumption, not a performance finding.
- `time_to_scheduled_end` is not a lifecycle phase.
- Fees are unavailable and stay `null`; equity is realised only.
- One model family, one feature set, one mapping; the result does not establish
  that another model would fail.

## Reproduction

```bash
uv run python scripts/copy_trade_sizing_model.py
uv run python scripts/copy_trade_sizing_model.py --note-only
uv run pytest tests/data/test_copy_trade_sizing_model.py -q
```
