# Session master — 2026-12-07 expanding-window ridge sizing model

## Goal

Remove the 5 % signal-notional cap and size copy-trade positions dynamically
from point-in-time market conditions, with the model fitted on an expanding
window of earlier months and evaluated only on later months.

## Gate

One indivisible atom: the registration (model, features, mapping, cap removal,
evaluation) had to be frozen before implementation, and the runner, artifact
and note share one output. Fewer than two independently mergeable atoms, so no
worktree dispatch. `defer` was not active; implemented directly.

## Finding

**The ridge model has no out-of-sample predictive power, and the learned sizing
underperforms the simple controls.**

- OOS R²: −0.0090 at 10 s, −0.0115 at 30 s (worse than the training mean).
- MAE: ~0.79 per dollar.
- Trading: model +8.88 % at 10 s vs fixed stake +14.71 %; model −2.36 % at
  30 s vs fixed stake +27.93 %. Fixed fraction +12.15 % / +9.42 %.
- Vol-only: +0.35 % / +6.19 %, also below fixed stake.
- Coefficients are small and unstable: price +0.084…+0.088, Brier
  +0.048…+0.050, wallet ROI +0.013 → −0.002, sigma −0.030 → −0.022,
  time-to-end 0.

Cap removal changes capacity by ~20×: average position 394–569 USD instead of
~19 USD; turnover 7.8–9.1× instead of ~1.7×. The fixed-stake arm happened to
finish positive in this six-month window, but that is not a general result and
not a claim.

## Shipped

| Path | Role |
| --- | --- |
| `docs/copy_trade_sizing_model_preregistration_2026-12-07.json` | frozen registration, `sha256:878f8a93…88e3` |
| `docs/COPY_TRADE_SIZING_MODEL_PREREGISTRATION_2026-12-07.md` | model, features, cap removal, evaluation |
| `backend/data/copy_trade/sizing_model.py` | features, winsor, ridge, monthly predictions, fraction map |
| `scripts/copy_trade_sizing_model.py` | pinned runner + note |
| `tests/data/test_copy_trade_sizing_model.py` | offline model tests |
| `tests/groups.json` | new `sizing-model` group |
| `docs/COPY_TRADE_SIZING_MODEL_RESULTS_2026-12-07.md` | results |
| `backend/data/copy_trade/sizing.py`, `sltp.py`, `sltp_contracts.py` | per-signal fraction override; `signal_notional_fraction=None`; defaults unchanged |

## Decisions

| Decision | Why | Rejected |
| --- | --- | --- |
| Ridge on per-dollar return | Stable, few parameters, coefficients reportable | Direct PnL search (overfit/runtime), trees (opaque) |
| Expanding monthly refits, no evaluation month in its fit | The user's train-window requirement and no leakage | A single full-sample fit |
| Cap removed entirely, other caps kept | The user's instruction; keeps a bound via bankroll/token/market/total/concurrency | Keeping a 5 % cap or removing all caps |
| Six OOS months from 2026-01 | `min_training_rows = 5,000` delayed the first fit; recorded | Lowering the row floor after seeing results |
| Controls fixed stake, fixed fraction, vol-only | Isolate the model from simple sizing | Only model vs no model |

## Measured

- `--group sizing-model` 8 passed; `sizing.py` unit tests pass.
- Two runs of the real study produced byte-identical artifact and note.
- OOS universe: 5,000 signals at 10 s and 4,993 at 30 s, six months.
- Artifact `bbd3dc5b…e6c1`, note `75308d8b…2197`.
- `--all` green (`data indicators engine api frontend tooling`, exit 0,
  `e2e` skipped as unconfigured).

## Limits

- Six OOS months, one tape, before fees; realised equity only.
- `time_to_scheduled_end` is not a lifecycle phase.
- The cap removal is a capacity assumption; average position is still well
  below the 1,000 USD stake because of partial fills and absolute caps.
- One model family/feature set/mapping; the negative result does not prove no
  sizing model can work.

## Follow-ups (new registrations)

- A different target (e.g., risk-adjusted or quantile) or a nonlinear model
  would need a new registration; do not tune this one on the same six months.
- If the phase matters, add a lifecycle phase feature and a new registration.
- A longer OOS window needs more data or a lower, pre-registered row floor.

## Session boundary

Complete after the docs push. Start a fresh session for a different question.
