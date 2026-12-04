# Copy-trade volatility/trend-aware exits — frozen preregistration (2026-12-04)

> **Status: Frozen 2026-12-04.** This is a **research-only** registration. It
> does not claim profitability, significance, effectiveness or tradeability.
> Cohort B is a hindsight set, not a tradeable selector. No live orders, no
> venue credentials, no fund movement.

- Canonical JSON: [`docs/copy_trade_volatility_trend_preregistration_2026-12-04.json`](copy_trade_volatility_trend_preregistration_2026-12-04.json)
- Handoff: [`docs/COPY_TRADE_VOLATILITY_TREND_HANDOFF_2026-12-04.md`](COPY_TRADE_VOLATILITY_TREND_HANDOFF_2026-12-04.md)
- Canonical hash: `sha256:796d4effc303a841e58bdccb169460a9f18ea556316872e7b334126081461345`
- Schema: `copy_trade_volatility_trend_preregistration_v1`
- Relationship: a **new** registration. The fixed-grid sizing/SLTP registration
  is not edited and remains authoritative for its own study.

## 1. Question

Can a per-trade, probability-variance stop/take model combined with entry gates
(chase, trend, volatility regime) and wallet-behavior filters change the copy
result for either cohort, relative to fixed-percentage stops and a permanent
one-position block?

## 2. Owner defaults

All ten open questions (§13.1–13.10) are resolved to **A** and frozen here:

| Item | Choice |
|---|---|
| 13.1 horizon `H` | A — 900 s (5 min / 30 min sensitivity) |
| 13.2 stop multiple `k_s` | A — 2.0 (1.5 / 2.5 / 3.0 sensitivity) |
| 13.3 reward:risk `r` | A — 2.0 (1.5 / 3.0 sensitivity) |
| 13.4 gates | A — chase 1.5σ, trend −1.0, vol 90th percentile |
| 13.5 position policy | A — re-entry after close, no pyramiding |
| 13.6 wallet-sell replication | A — full exit at the first eligible wallet sell |
| 13.7 complement/merge exits | A — record `complement_exit_unmodeled`, not an exit |
| 13.8 spread/L2 | A — use L2 if coverage suffices, else omit and record |
| 13.9 trailing stops | A — none in v1 |
| 13.10 Cohort B | A — report separately, hindsight label, never pooled |

## 3. Cohorts, delays, profiles, fills

- **Cohort A** — the frozen Experiment C `consistency_primary` set per decision
  month, copied inside that month's 7-day-delayed forward window (2 months) with
  the Experiment C gap overrides (`2025-05 → 2025-08, 2025-09`;
  `2026-05 → 2026-08, 2026-09`).
- **Cohort B** — five fixed wallets over the same window. **Hindsight set, not a
  tradeable selector.** The five addresses are listed verbatim in the JSON.
- **Delays (seconds):** `0, 1, 5, 10, 15, 20, 30`.
- **Profiles:** `frictionless`, `conservative`, `stress`. Fees are unavailable in
  the tape and are never assumed zero.
- **Fill models:** `trigger_limit` and `first_fill_past`, same priority order
  (stop → take → wallet sell → settlement).

## 4. Volatility model

At a signal with price `p = signal_price`:

```
L = log(p / (1-p))
σ_L = EWMA(ΔL, λ=0.94) over a trailing 60-minute window   # per √minute
σ_realized(H)  = σ_L · sqrt(H) · p(1-p)
σ_deadline(H)  = sqrt(p(1-p) · min(H, τ) / τ)
σ_orderflow(H) = sqrt(K · ν(V) · s²/4 · H/60)             # only if s exists
σ_H = sqrt(σ_realized² + σ_deadline² + σ_orderflow²)
```

Frozen values: `H = 900` s primary (300 / 1800 sensitivity), `window = 3600` s,
`λ = 0.94`, logit clamp `1e-06`, σ in per-√minute units. The order-flow term is
**disabled** because spread is missing (`reason: missing_spread`); `K` and `ν`
(`log1p`) are recorded but unused. `τ` comes from the sports actual end (UTC),
else the resolved timestamp. A missing `τ` disables the deadline term and is
recorded; a missing spread omits the order-flow term and is recorded. Never
invent a spread or a nominal duration. No input uses a print at or after the
signal (`no_future_prints: true`).

## 5. Stop and take geometry

```
d_stop = clamp(k_s · σ_H, tick, c_max · p(1-p))
d_take = r · d_stop
stop   = clamp(p_entry - d_stop, tick, 1-tick)
take   = clamp(p_entry + d_take, tick, 1-tick)
```

Frozen: `k_s = 2.0` (1.5 / 2.5 / 3.0 sensitivity), `r = 2.0` (1.5 / 3.0
sensitivity), `c_max = 1.0`, `tick = 0.001`. Levels are computed at signal time
and **re-anchored to the entry fill preserving distances**. Exit priority is
`stop_loss → take_profit → wallet_sell → settlement`. No trailing stop and no
partial take-profit in v1.

## 6. Entry gates

```
trend_z = (EMA_5m(L) - EMA_30m(L)) / (σ_L · sqrt(30))
chase_z = (p_now - p_signal) / σ_H
```

- Skip a long entry if `chase_z > 1.5` (1.0 / 2.0 sensitivity).
- Skip if `trend_z < -1.0` (0.0 / -0.5 sensitivity).
- Skip if `σ_H` exceeds the trailing 30-day 90th percentile (0.80 / 0.95
  sensitivity).
- Gates apply to **entries only**, not as stop multipliers.

## 7. Wallet behavior

Only wallet trades strictly before the copy decision are used.

| Class | Action |
|---|---|
| `sold_before_entry` | skip |
| `sold_after_entry` | exit via `wallet_sell` |
| `no_sell` | hold to settlement |
| complement exit | record `complement_exit_unmodeled_not_an_exit`; not an exit |
| wallet added | diagnostic only |

A wallet sell after copy entry is an **exit**, never an entry filter.

## 8. Position policy

Primary **A**: one position per token at a time; allow **re-entry after close**;
no simultaneous pyramiding (`add_on: false`, `no_pyramiding: true`); maximum 100
concurrent positions. **C** (permanent block) is the baseline comparison
variant. The two variants are `reentry_after_close` and `permanent_block`.

## 9. Selection and evaluation

- No monthly "best pair" selection; the stop/take is computed per trade
  (`monthly_best_pair: false`).
- Only `order_flow_k` and `vol_percentile` are estimated, on **prior months
  only** (expanding window). No full-sample tuning.
- Holdout: **none**; the result is a research comparison, not a tradeable
  selector.
- Ablations: `wallet_only`, `fixed_grid`, `volatility_no_gates`,
  `volatility_chase`, `volatility_chase_trend_regime`, `position_policy_permanent`.

## 10. Metrics

`net_usd`, `gross_usd`, `slippage_usd`, `fees_usd`, `roi`, `cost_bps`,
`turnover_usd`, `exit_reason_counts`, `stop_hit_rate`, `take_hit_rate`,
`average_holding_seconds`, `mfe_usd`, `mae_usd`, `average_position_usd`,
`median_position_usd`, `position_fraction_of_bankroll`, `risk_usd`,
`cap_reasons`, `max_drawdown_usd`, `top_wallet_concentration`,
`top_month_concentration`, `monthly_path`, `per_wallet_per_month`, `skip_rates`,
`wallet_behavior_mix`.

## 11. No-leakage rules

- Volatility, trend, spread, volume and `τ` use only prints strictly before the
  signal.
- Stop and take distances are computed at signal time and re-anchored at the
  entry fill; no future high/low, settlement, MFE or MAE enters a decision.
- The trigger scan starts strictly after the entry fill.
- Order-flow `K` and the volatility percentile use only prior months.
- Wallet behavior uses only trades strictly before the copy decision; a wallet
  sell after copy entry is an exit, never a filter.
- MFE and MAE are evaluation-only.
- Missing `τ` or spread is an explicit reason, never a nominal duration or an
  invented spread.

## 12. Reproduce

```bash
uv run python - <<'PY'
import json
from backend.data.factors.preregistration import preregistration_hash

with open("docs/copy_trade_volatility_trend_preregistration_2026-12-04.json") as f:
    spec = json.load(f)
print(preregistration_hash(spec))
PY
```

This must print the canonical hash above. The hash is SHA-256 over the
canonical form (sorted keys, no spaces, `allow_nan=False`).

## 13. Change control

Any change to a cohort, delay, profile, fill model, volatility parameter, stop
or take constant, gate threshold, wallet-behavior rule, position policy,
ablation, metric or leakage rule is a **new registration with a new canonical
hash**, never an edit. No value is tuned to any result.
