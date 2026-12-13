# Two-stage copy-trade risk sizer — amended registration v2 (2026-12-11)

> Status: **frozen before the amended run.** Amends
> `docs/COPY_TRADE_RISK_SIZER_PREREGISTRATION_2026-12-07.md` (v1).
> Machine-readable form: `docs/copy_trade_risk_sizer_preregistration_v2_2026-12-11.json`.

## Supersedes

- **Supersedes:** `copy-trade-risk-sizer-2026-12-07`
- **v1 preregistration hash:** `sha256:20ea837ce06c22b0fe93d626377d1e02bd253e096f061fb73cec81b1e5c176ce`
- **Reason (1):** audit batch-3 fixes changed the stage-1 trades (85,057 → 87,404
  rows). The stage-1 trades hash and row count are re-pinned to the
  `var/rerun_1211b/` output.
- **Reason (2):** the code change of 2026-12-11 (commit `a0f2628`) makes
  `sigma_logit`, realized and `sigma_price` None, not 0.0, when history is
  insufficient. The risk sizer skips such signals under skip reason
  `insufficient_history`.

## Pinned inputs (v2)

| input | v2 value |
|---|---|
| stage-1 trades | `var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet`, `sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19`, 87,404 rows |
| factor data version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` (unchanged) |
| membership data version | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` (unchanged) |

The stage-1 registration hash (`sha256:c8190d4a…3206`) is unchanged.

## Unchanged from v1

Every hypothesis, the Stage 1 wallet-calibrated fractional Kelly (smoothing
k = 20, alpha = 10, fraction 0.25), the Stage 2 volatility and liquidity
overlay (60-minute horizon, clip 0.05), the five controls, the conservative
`wallet_only` / `first_sell` execution, the caps, the six out-of-sample months,
the metrics, the no-leakage rules, forbidden claims and `fees:
null_not_available`. Missing sigma uses overlay 1.0 and is counted; it is never
imputed.

## Scope

Out-of-sample replay only. This is historical simulation output. It makes no
profitability, significance, effectiveness, tradeability or "should be traded"
claim.

## Erratum 2026-12-13

- The `supersedes.reason` text in
  `docs/copy_trade_risk_sizer_preregistration_v2_2026-12-11.json`, and Reason (2)
  above, say the risk sizer skips signals with insufficient history. That
  description was wrong. The registered missing-sigma rule governs:
  `stage2_risk_overlay.missing` reads "a missing sigma uses overlay 1.0 and is
  counted". A signal with no measured sigma is sized by every arm: its Stage 2
  overlay is 1.0, so `kelly_risk_overlay` equals `kelly_only` for it; the
  `vol_only` control uses its base fraction 0.02 (overlay 1.0); `kelly_only` has
  no sigma term.
- The count is `sigma_missing_overlay_defaulted` per delay: distinct
  `(wallet, token, second)` keys in the out-of-sample universe with no measured
  sigma, the same unit as `skipped_no_edge`.
- The 2026-12-12 run used the skip and is superseded by the 2026-12-13 run.
  Figures from the 2026-12-12 run must not be cited.
- The JSON registration is not edited; its digest stays pinned. Hypotheses,
  parameters, pinned inputs, controls, caps, months and metrics are unchanged.
- Artifact `inputs` record the input paths passed on the CLI (repo-relative
  inside the repository, as given outside it), with their SHA-256.
