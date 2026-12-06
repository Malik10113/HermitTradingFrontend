# Copy-trade stop-only policies v2: risk-to-stop sizing and full metrics

> Status: **frozen before the v2 run**. v1 (`sha256:5b227e52…6154`) stays
> frozen and its artifact is not rerun. This is a new registration because the
> sizing matrix and metric set change. Diagnostic only: no profitability,
> significance, effectiveness or tradeability claim, no order, no venue
> credential.

## What v2 adds

1. **`risk_to_stop` sizing.** The stop/take handoff (§4.2) specifies risk 0.5 %
   of bankroll between entry and stop; v1 ran fixed stake only. v2 adds that
   arm at the same stop widths.
2. **The handoff §7 metric set.** v1 reported net, drawdown, utilisation and
   concurrency; v2 adds gross, slippage, ROI, cost bps, turnover, exit-reason
   counts and hit rates, holding time, MFE/MAE (analysis only), position and
   risk size, cap reasons, concentration and the monthly path.

## Policies (14)

| Sizing | Wallet exit | Stops |
| --- | --- | --- |
| `fixed_stake` (1,000 USD) | `first_sell`, `hold_to_settlement` | none, 5 %, 10 %, 20 % |
| `risk_to_stop` (0.5 % of bankroll) | `first_sell`, `hold_to_settlement` | 5 %, 10 %, 20 % |

`risk_to_stop` without a stop is `invalid_risk` and is not a policy here.
Stops are fixed at the realised entry VWAP, clamped to the tick and below
entry. No take, no trailing stop, no partial stop. Fills are `first_fill_past`
under the Conservative profile. Delays 10 s and 30 s. Cohorts A (primary) and
B (hindsight, never pooled). Caps and base capital are the frozen Stage 2
values (5 % position, 5 % signal notional, 5,000 / 10,000 / 50,000 USD,
100 concurrent, 100,000 USD base).

## Comparison

As in v1, every policy frees a `(wallet, token)` slot at a different time, so
the like-for-like set is the **common-entry intersection across all 14
policies** at each cohort and delay. Portfolio and trade metrics are computed
on that set. All-entry counts are reported as an entry sample only.

Primary contrasts: `risk_to_stop` vs `fixed_stake` at the same anchor and stop;
each stop vs no stop within fixed stake. Descriptive only — no hypothesis test
and no multiplicity correction.

## Metric definitions

| Metric | Definition |
| --- | --- |
| gross / slippage | summed `gross` and `slip` of closed trades, before fees |
| net | summed realised net of closed trades; unresolved books zero |
| ROI | net divided by total entry cost of the common set |
| cost bps | slippage divided by total entry cost, × 10,000 |
| turnover | total entry cost divided by 100,000 USD base |
| stop / take hit rate | stop or take exits divided by all common trades; take is always 0 |
| holding | mean and median `holding_seconds` of all common trades |
| MFE / MAE USD | `(mfe_price − entry) × shares` and `(entry − mae_price) × shares`, averaged where the engine recorded a path; analysis only, never a decision input |
| position USD | entry cost; mean and median; average entry cost / bankroll at entry |
| risk USD | engine `risk_usd` where the sizing mode produced one; mean |
| cap reasons | engine counters (`max_positions`, `capped`, `invalid_risk`, …) |
| drawdown / utilisation | the portfolio module's realised-equity definitions, unchanged |
| concentration | largest wallet (or signal month) absolute net divided by total absolute net |
| monthly path | net by signal month |

Fees are unavailable and stay `null`; every figure is before fees.

## Limits

- Common entries do not remove every liquidity interaction.
- Equity is realised only; open positions are never marked.
- MFE/MAE use the future path for evaluation only.
- Cohort B is hindsight and never pooled.
- Results describe this tape and this rule set; they are not a forecast.

## Reproduction

```bash
uv run python scripts/copy_trade_stop_policy_v2.py
uv run python scripts/copy_trade_stop_policy_v2.py --note-only
uv run pytest tests/data/test_copy_trade_stop_policy_v2.py -q
```
