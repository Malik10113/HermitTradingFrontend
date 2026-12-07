# Full-delay two-stage risk sizer (2026-12-07)

> Status: **frozen before the full-delay run**. Extends
> `docs/COPY_TRADE_RISK_SIZER_PREREGISTRATION_2026-12-07.md`; the Stage 1 and
> Stage 2 definitions, controls and execution are unchanged. Only the delay
> list changes, so this is a new registration.

## Delays

All seven: **0, 1, 5, 10, 15, 20 and 30 seconds**. `0 s` and `1 s` are
identical because the tape timestamps are whole seconds; both are reported so
the full stack is visible. Every delay is reported; none is selected as best
after the run.

## Stages

**Stage 1 — wallet-calibrated fractional Kelly.** `q` is the wallet's prior win
rate in the same price bucket, smoothed two levels: wallet bucket → pooled
bucket (`k = 20`), pooled bucket → price (`alpha = 10`). Fractional Kelly
`0.25`; `q <= price` means no bet.

**Stage 2 — volatility × liquidity overlay.** `move = sigma_price × sqrt(60)`
(the Stage 1 rows have no scheduled-end source, so the horizon is fixed at 60
minutes and cancels in the prior-median ratio), scaled against the prior-month
median move, times a liquidity factor in `[0.5, 1.0]`. Final fraction clipped
to 0–5 % of bankroll.

## Execution and evaluation

Conservative profile, `wallet_only` fill, `first_sell` exit, no stop, one
position per `(wallet, token)`, 100,000 USD base, cohort A. Signal-notional cap
removed; bankroll, token, market, total-open and concurrency caps kept.
Out-of-sample months: 2026-01, 02, 03, 04, 05, 08, with a fresh 100,000 USD at
the first month.

Controls: fixed 1,000 USD, fixed 2 %, Kelly only, Kelly + overlay, vol-only.

## Limits

- Six out-of-sample months, one tape, before fees; realised equity only.
- `q` is a wallet win-rate proxy, not a calibrated settlement probability.
- Sigma is missing for part of the universe; overlay is neutral there.
- No hypothesis test, no multiplicity correction, and no delay selection.

## Reproduction

```bash
uv run python scripts/copy_trade_risk_sizer.py \
  --registration docs/copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json \
  --output var/factors/copy_trade_risk_sizer_full_delays.json \
  --note var/factors/copy_trade_risk_sizer_full_delays_note.md
```
