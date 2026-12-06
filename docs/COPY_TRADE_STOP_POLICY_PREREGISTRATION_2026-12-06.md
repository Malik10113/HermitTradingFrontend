# Copy-trade stop-only exit policies with portfolio reporting

> Status: **frozen before the run**. This document and its JSON sibling fix
> every choice below. It is a diagnostic: no profitability, significance,
> effectiveness or tradeability claim, no order, no venue credential.

## What is new here

Stage 2 tested stop/take *pairs* (a stop and a take together) and reported
net PnL. Stage 4 tested mirrored wallet exits but carried no stop, so the
portfolio diagnostic in Stage 4 had no protective exit and `risk_to_stop`
never applied there. This study tests **stop-only** policies (no take) on top
of the two anchor wallet exits, and reports realised-equity drawdown and
utilisation on the common-entry set.

It does not repeat the Stage 2 stop/take grid, does not edit Stage 2 or
Stage 4, and adds no take-profit level.

## Policies

Eight policies, each a wallet exit plus an optional fixed stop:

| Policy | Wallet exit | Stop |
| --- | --- | --- |
| `first_sell_none` | first wallet sell | none |
| `first_sell_stop_500` | first wallet sell | 5 % below entry |
| `first_sell_stop_1000` | first wallet sell | 10 % below entry |
| `first_sell_stop_2000` | first wallet sell | 20 % below entry |
| `hold_none` | hold to settlement | none |
| `hold_stop_500` | hold to settlement | 5 % below entry |
| `hold_stop_1000` | hold to settlement | 10 % below entry |
| `hold_stop_2000` | hold to settlement | 20 % below entry |

Stops are fixed at the realised entry VWAP, clamped to the observed tick and
to `[0, 1]`. No trailing stop, no partial stop. Exit priority is the frozen
engine order: stop, then the mirrored wallet sell, then settlement. A wallet
sell strictly before the stop trigger wins; at the same print the stop wins.

Fill model: `first_fill_past` (a marketable stop fills at the first print at
or past the level, which is worse than the level for a stop). A resting
`trigger_limit` stop that gaps through is `limit_unfilled` and holds to
settlement; that behaviour is deliberately **not** mixed in here.

## Universe and execution

- Cohorts: A (Experiment C consistency cohort, point-in-time) is primary;
  B is the hindsight set, reported separately and never pooled.
- Delays: **10 s** and **30 s**. 10 s is the Stage 3 reference; 30 s is the
  Stage 4 conservative reference.
- Execution: Conservative profile, fixed stake 1,000 USD, one position per
  `(wallet, token)`, permanent position policy, 100,000 USD base capital.
- Fees are unavailable on the tape and stay `null`. No fee is assumed zero.
- Open positions are never marked; equity is realised only. An unresolved
  exit books zero net but still closes its position.

## Comparison basis

Every policy changes exit timing and therefore frees a `(wallet, token)` slot
at a different moment, so per-policy entry samples differ. The like-for-like
comparison is the **common-entry intersection**: only signals entered by every
policy at the same cohort and delay. Portfolio metrics (drawdown, utilisation,
concurrency, daily returns) are computed on that common subset for each
policy. All-entry numbers are reported as an entry sample, never as the
headline.

The primary contrast is each stop width against the same wallet exit with no
stop. The study is descriptive: **no hypothesis test and no multiplicity
correction** are applied, and no stop width is labelled best.

## Metrics

Per policy on common entries: trade count, net and mean net (before fees), win
rate, exit mix (stop / wallet sell / settlement / unresolved), final equity,
total return, max drawdown in USD and against both base and running peak, peak
utilisation at every event tick, time-weighted mean utilisation, peak
concurrent positions, daily rows with exits.

## Decisions fixed before the run

| Decision | Why | Rejected |
| --- | --- | --- |
| Stop-only, no take | Isolates the protective exit from Stage 2's stop/take pairs | Re-running the Stage 2 grid |
| `first_fill_past` | Honest marketable-stop fill; the engine cannot rest a real queue | Mixing `trigger_limit` unfilled cases into the headline |
| Two wallet anchors (`first_sell`, `hold`) | Separates the stop effect from the mirrored exit | Testing only one anchor |
| Two delays (10, 30 s) | Bounds runtime; covers the Stage 3 and Stage 4 references | All seven delays |
| Common-entry portfolio metrics | Removes entry-selection differences from the drawdown comparison | Comparing each policy's own sample |
| No formal test | The contrast is descriptive and pre-specified; a test would imply a sampling model the design does not have | Inventing significance |

## Limits

- Common entries do not remove every liquidity interaction: entry fills can
  still differ because the shared print pool is consumed in policy-specific
  order.
- A stop at 5 % of a 5¢ token is 0.25¢; tick clamping can make the stop
  effectively immediate. The artifact records the stop price and exit kind per
  trade, so this is visible rather than smoothed.
- Drawdown is realised-only; a stop that exits before a settlement loss can
  improve realised drawdown while changing the trade population's outcome.
- Results are historical simulation output for this tape. They are not a
  forecast and not a recommendation.

## Reproduction

```bash
uv run python scripts/copy_trade_stop_policy.py
uv run python scripts/copy_trade_stop_policy.py --note-only
uv run pytest tests/data/test_copy_trade_stop_policy.py -q
```

Artifacts: `var/factors/copy_trade_stop_policy.json` and a note rendered from
that artifact only. Both are deterministic for the same inputs and commit.
