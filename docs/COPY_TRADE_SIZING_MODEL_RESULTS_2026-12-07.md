# Expanding-window ridge sizing model — results (2026-12-07)

> **Not re-measured (2026-12-11).** The re-run on code 0cbd4c6 stopped at the runner's frozen-input guard: the upstream entry-filter trade rows changed after the audit fixes (SHA-256 `6cfa4f8f…` vs pinned `d6802c45…`, 87,404 vs 85,057 published rows; F3-compare §9, §14). The figures below predate the audit fixes and may move; the "negative OOS R²" statement remains unverified. Re-measuring needs an amended registration with the new input hash (owner decision).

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
