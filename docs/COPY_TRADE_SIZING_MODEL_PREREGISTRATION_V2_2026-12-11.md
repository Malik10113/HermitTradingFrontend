# Expanding-window ridge sizing model — amended registration v2 (2026-12-11)

> Status: **frozen before the amended run.** Amends
> `docs/COPY_TRADE_SIZING_MODEL_PREREGISTRATION_2026-12-07.md` (v1).
> Machine-readable form: `docs/copy_trade_sizing_model_preregistration_v2_2026-12-11.json`.

## Supersedes

- **Supersedes:** `copy-trade-sizing-model-2026-12-07`
- **v1 preregistration hash:** `sha256:878f8a930b02941576e9ae22b6faca5cf0ea3f0813d330420ab98679cb9788e3`
- **Reason (1):** audit batch-3 fixes changed the stage-1 trades (85,057 → 87,404
  rows). The stage-1 trades hash and row count are re-pinned to the
  `var/rerun_1211b/` output.
- **Reason (2):** the code change of 2026-12-11 (commit `a0f2628`) makes
  `sigma_logit`, realized and `sigma_price` None, not 0.0, when history is
  insufficient. The sizing model excludes such rows from the sigma map.

## Pinned inputs (v2)

| input | v2 value |
|---|---|
| stage-1 trades | `var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet`, `sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19`, 87,404 rows |
| factor data version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` (unchanged) |
| membership data version | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` (unchanged) |

## Unchanged from v1

Every feature, the target and winsorisation, the ridge model (alpha 1.0, the
expanding refit, the six-month warm-up), the z-score sizing map (base 0.02,
k 0.5, bounds 0.005 to 0.05), the controls, execution, the evaluation months,
the diagnostics, the no-leakage rules, forbidden claims and `fees:
null_not_available`. Missing features are imputed from training data only.

## Scope

Out-of-sample replay only. The removal of the signal-notional cap is a
capacity assumption, not a performance result. This is historical simulation
output. It makes no profitability, significance, effectiveness, tradeability or
"should be traded" claim.

## Erratum 2026-12-13 — evaluation months

This registration says the evaluation months are unchanged from v1. On the post-fix inputs that cannot hold
without look-ahead, so v2 evaluates 2026-02 to 2026-08, not 2026-01 to 2026-08.

- Rule as run (`backend/data/copy_trade/sizing_model.py:290-302`, `monthly_fractions`): a month is skipped when it
  has fewer than 6 prior months or fewer than 5,000 training rows. Training rows are prior-month trades that had
  settled before the test month starts (`_settled_before`, `sizing_model.py:78-87`). That settlement filter was
  added by commit `ba84c6a` (2026-12-10) to stop the model training on trades whose outcome was not yet known.
- Cohort A, 10 s: 2026-01 has 6,668 prior-month rows but only 4,065 settled before 2026-01 starts, so it is
  skipped. 2025-12 is skipped under both counts (4,763 and 3,185).
- The v1 artifact (2026-12-07, before `ba84c6a`) evaluated 2026-01 with 6,418 training rows, which included trades
  that had not settled by the start of the month.
- Neither the sigma change (`a0f2628`) nor the larger input (87,404 rows) causes the change: on the v1 input the
  settled count for 2026-01 is 4,039.
- Owner decision 2026-12-13: keep the settlement filter. The JSON registration is unchanged (its digest is pinned);
  this erratum records the difference. v2 results cover 2026-02 to 2026-08 and are not directly comparable with
  v1's 2026-01 to 2026-08 replay.
