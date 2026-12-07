# Two-stage risk sizer: fractional Kelly + volatility/liquidity/time overlay

> Status: **frozen before implementation and the run**. Diagnostic only: no
> profitability, significance, effectiveness or tradeability claim, no order,
> no venue credential.

## Question

Does a two-stage sizer beat flat sizing? Stage 1 is a wallet-calibrated
fractional Kelly bet; Stage 2 is a risk overlay that scales it by volatility,
liquidity and time-to-resolution. The 5 % signal-notional cap is removed.

This does **not** forecast returns. It estimates a probability from the
wallet's own prior results and then sizes to risk.

## Stage 1 — wallet-calibrated fractional Kelly

For a signal at price `p`, with the wallet's prior closed trades in the same
price bucket whose `exit_ts` is strictly before the signal:

```
pooled_rate = (pooled_wins + alpha * p) / (pooled_n + alpha)
q           = (wins + k * pooled_rate) / (n + k)
full_kelly  = max(0, (q - p) / (1 - p))
stage1      = 0.25 * full_kelly
```

- `alpha = 10`, `k = 20`: a thin wallet-bucket sample is pulled toward the
  pooled bucket rate; a thin pooled sample is pulled toward the market price.
- No wallet history → use the pooled rate. No pooled history → use `p`.
- `q <= p` → no bet for that signal.
- History uses only the evaluated delay, so one signal is not counted several
  times.
- `q` is the probability that a copy trade of this wallet in this bucket is
  profitable, not the token's settlement probability. It is a proxy.

## Stage 2 — risk overlay

```
h          = 60 minutes (fixed)
move       = sigma_price * sqrt(h)
vol        = clip(prior_median_move / move, 0.25, 2.0)
liquidity  = 0.5 + 0.5 * min(1, volume_60m / prior_median_volume)
overlay    = vol * liquidity
stage2     = clip(stage1 * overlay, 0, 0.05)
```

The Stage 1 rows have **no scheduled-end source**
(`time_to_scheduled_end_s` is null for every row), so the horizon is fixed at
60 minutes and the time component is omitted. No time-to-end is invented.

Prior medians use only strictly prior decision months. A missing sigma uses
overlay `1.0` and is counted; nothing is imputed from a future print.

## Controls

| Arm | Sizing |
| --- | --- |
| `fixed_stake_1000` | 1,000 USD |
| `fixed_fraction_2pct` | 2 % of bankroll |
| `kelly_only` | Stage 1 only |
| `kelly_risk_overlay` | Stage 1 × Stage 2 |
| `vol_only` | 2 % × prior median sigma / current sigma, clipped 0.5–5 % |

## Execution and evaluation

Conservative profile, `wallet_only` fill, `first_sell` exit, no stop, one
position per `(wallet, token)`, 100,000 USD base, 10 s and 30 s, cohort A.
Signal-notional cap **removed**; bankroll, token, market, total-open and
concurrency caps remain.

Out-of-sample months: **2026-01, 02, 03, 04, 05 and 08**, replayed through the
engine with a fresh 100,000 USD. Metrics: net/gross/slippage, final equity,
return, drawdown against base and peak, turnover, average and median position,
median fraction, skipped-no-edge count, peak utilisation, concurrency, cap
reasons and the monthly path.

## Limits

- Six out-of-sample months, one tape, before fees; realised equity only.
- `q` is a wallet win-rate proxy, not a calibrated settlement probability; the
  smoothing parameters are fixed before the run.
- The cap removal is a capacity assumption.
- No hypothesis test and no multiplicity correction: one two-stage design and
  four controls.

## Reproduction

```bash
uv run python scripts/copy_trade_risk_sizer.py
uv run python scripts/copy_trade_risk_sizer.py --note-only
uv run pytest tests/data/test_copy_trade_risk_sizer.py -q
```
