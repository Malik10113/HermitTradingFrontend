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

## Erratum 2026-12-13

- The `supersedes.reason` text in
  `docs/copy_trade_risk_sizer_full_delays_preregistration_v2_2026-12-11.json`,
  and Reason (2) above, say such signals are skipped under
  `insufficient_history`. That description was wrong. The registered
  missing-sigma rule governs: `stage2_risk_overlay.missing` reads "a missing
  sigma uses overlay 1.0 and is counted". A signal with no measured sigma is
  sized by every arm: Stage 2 overlay 1.0 for `kelly_risk_overlay`, base
  fraction 0.02 (overlay 1.0) for `vol_only`, and no sigma term for `kelly_only`.
- The count is `sigma_missing_overlay_defaulted` per delay: distinct
  `(wallet, token, second)` keys in the out-of-sample universe with no measured
  sigma, the same unit as `skipped_no_edge`.
- The 2026-12-12 run used the skip and is superseded by the 2026-12-13 run.
  Figures from the 2026-12-12 run must not be cited.
- The JSON registration is not edited; its digest stays pinned. Delays, the
  stage definitions, controls, execution, months and metrics are unchanged.
- Artifact `inputs` record the input paths passed on the CLI (repo-relative
  inside the repository, as given outside it), with their SHA-256.
