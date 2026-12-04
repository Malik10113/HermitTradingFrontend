# Copy-trade sizing and SL/TP exits — frozen preregistration (2026-12-04)

> **Status: Frozen 2026-12-04.** This is a research comparison, not a verdict,
> a profitability claim or a tradeable strategy. It freezes the sizing rules and
> the stop-loss / take-profit exit policy before the first run, so no knob can be
> tuned to the numbers. Cohort B is a hindsight set, not a selector.

- Canonical JSON: [`docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json`](copy_trade_sizing_sltp_preregistration_2026-12-04.json)
- Canonical hash: `sha256:b71a78bfe9764dab94225df7a7b209ffd9cb085df92071e08629ede6e41e23bb`
- Schema: `copy_trade_sizing_sltp_preregistration_v1`
- Handoff: [`docs/COPY_TRADE_SIZING_SLTP_HANDOFF_2026-12-04.md`](COPY_TRADE_SIZING_SLTP_HANDOFF_2026-12-04.md)
- Owner defaults for handoff questions 13.1–13.5: all `A`.

## Summary

- **Cohorts.** A: the frozen Experiment C `consistency_primary` per decision
  month, copied inside a 7-day-delayed two-month forward window with the
  Experiment C gap overrides. B: five fixed wallets over the same window — a
  hindsight set, not a tradeable selector.
- **Delays.** `0, 1, 5, 10, 15, 20, 30` seconds; all seven are reported and the
  headline is `none` with a `0s` upper bound and `30s` as the conservative
  reference.
- **Sizing.** Three modes — `fixed_stake` ($1,000), `fixed_fraction` (1 % of a
  $100,000 bankroll) and `risk_to_stop` (0.5 % of bankroll to a fixed stop). The
  bankroll basis is closed-trade realised net PnL only; open positions are not
  marked. `risk_to_stop` without a stop is `invalid_risk`. One position per
  instrument, no pyramiding.
- **Caps.** Max position fraction 5 %, signal notional fraction 5 %, $5,000 per
  token, $10,000 per market, $50,000 total open cost, 100 concurrent positions,
  $0 cash floor.
- **Entry price basis.** Sizing uses the signal price known at signal time; the
  fixed stop/take levels and the recorded risk use the realised entry VWAP.
- **Exit grid.** Stop grid `500, 1000, 2000, 3000` bps; take grid
  `500, 1000, 2000, 3000, 5000` bps; tick `0.001`. Levels are fixed at entry from
  the realised entry VWAP; no trailing stop and no partial take.
- **Priority.** `stop_loss`, then `take_profit`, then `wallet_sell`, then
  `settlement`; a stop and take on the same print tie to `stop_loss`.
- **Fill models.** `trigger_limit` holds to settlement and records an unfilled
  limit on a gap; `first_fill_past` fills at the trigger print and walks up to 10
  prints. The trigger scan starts strictly after the entry fill timestamp, so the
  entry print and signal print are never triggers.
- **Selection.** `rolling_1m`, `expanding` and `full_sample`, chosen on
  Conservative net USD with at least 10 closed trades; `rolling_1m` and
  `expanding` use prior months only; `full_sample` is an in-sample upper bound
  only. Ties prefer wider stop, then wider take, then no SL/TP; the fallback is
  no SL/TP.
- **Profiles.** Frictionless, Conservative (primary) and Stress. The price band
  is disabled (`primary: null`) to isolate the exit policy.
- **Metrics.** Net/gross, slippage, fees, ROI, cost bps, turnover, exit-reason
  counts, stop/take hit rates, holding time, MFE/MAE (evaluation only), position
  size stats, risk, cap reasons, drawdown, concentration, monthly path and
  per-wallet-per-month breakdown.
- **No leakage.** Sizing uses only the signal, signal price, closed-trade
  bankroll and prints strictly before the signal. Stop and take levels are fixed
  at the entry fill with no future high/low, settlement, MFE or MAE in a
  decision. The trigger scan starts strictly after the entry fill. Parameter
  selection uses only months before the current month. `full_sample` is never the
  headline, and MFE/MAE never feed a sizing or exit decision.

## Change control

Any change to cohorts, delays, sizing modes, caps, the exit grid, priority, fill
models, selection or profiles is a new registration with a new canonical hash,
never an edit to this file or its JSON.

## Reproduce

```bash
uv run python - <<'PY'
import json
from pathlib import Path
from backend.data.factors.preregistration import preregistration_hash
spec = json.loads(Path("docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json").read_text())
print(preregistration_hash(spec))
PY
```
