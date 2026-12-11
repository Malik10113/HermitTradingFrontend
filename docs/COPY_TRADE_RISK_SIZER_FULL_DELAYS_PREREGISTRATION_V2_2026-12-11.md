# Full-delay two-stage risk sizer — amended registration v2 (2026-12-11)

> Status: **frozen before the amended run.** Amends
> `docs/COPY_TRADE_RISK_SIZER_FULL_DELAYS_PREREGISTRATION_2026-12-07.md` (v1) and
> extends the amended risk sizer `copy-trade-risk-sizer-2026-12-11`.
> Machine-readable form: `docs/copy_trade_risk_sizer_full_delays_preregistration_v2_2026-12-11.json`.

## Supersedes

- **Supersedes:** `copy-trade-risk-sizer-full-delays-2026-12-07`
- **v1 preregistration hash:** `sha256:296c362820754c81b46d85c94fa6cc15afb64ecc10dbb7d20e74f8b82ff3d6a5`
- **Reason (1):** audit batch-3 fixes changed the stage-1 trades (85,057 → 87,404
  rows). The stage-1 trades hash and row count are re-pinned to the
  `var/rerun_1211b/` output.
- **Reason (2):** the code change of 2026-12-11 (commit `a0f2628`): `sigma_logit`,
  realized and `sigma_price` are None, not 0.0, when history is insufficient;
  such signals are skipped under `insufficient_history`.

## Pinned inputs (v2)

Same as `docs/COPY_TRADE_RISK_SIZER_PREREGISTRATION_V2_2026-12-11.md`:
stage-1 trades `sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19`,
87,404 rows, under `var/rerun_1211b/entry_attribution/`; factor and membership
data versions unchanged.

## Unchanged from v1

The seven delays (0, 1, 5, 10, 15, 20, 30 s), every reported delay with none
selected as best, and all Stage 1 and Stage 2 definitions, controls, execution,
evaluation months, metrics, no-leakage rules, forbidden claims and `fees:
null_not_available`.

## Scope

Out-of-sample replay only. This is historical simulation output. It makes no
profitability, significance, effectiveness, tradeability or "should be traded"
claim.
