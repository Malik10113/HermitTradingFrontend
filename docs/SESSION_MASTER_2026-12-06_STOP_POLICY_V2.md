# Session master — 2026-12-06 stop-only v2 (risk-to-stop + full metrics)

## Goal

Close the two gaps named after v1: add the `risk_to_stop` sizing arm required
by the stop/take handoff and report the handoff §7 metric set. v1 is frozen, so
this is a new registration.

## Gate

One indivisible atom: the v2 registration must be frozen before the run, and
the runner, artifact and note share one output. Fewer than two independently
mergeable atoms, so no worktree dispatch. `defer` was not active; implemented
directly.

## Finding

**The `risk_to_stop` arm is mostly neutralised by the frozen signal-notional
cap.** The handoff asks for 0.5 % of bankroll of risk (about 500 USD), but the
5 %-of-copied-fill cap binds: average position is 19.19 USD and average realised
risk 0.96 USD (Cohort A, 30 s, 5 % stop). The mode therefore behaves close to
fixed stake and, where it differs, usually increases the loss.

| Cohort A 30 s | Fixed stake | Risk-to-stop | Δ |
|---|---:|---:|---:|
| `first_sell`, 5 % stop | −2,796.23 | −2,694.69 | +101.53 |
| `first_sell`, 10 % stop | −3,714.24 | −3,994.63 | −280.38 |
| `first_sell`, 20 % stop | −2,993.72 | −3,274.08 | −280.36 |
| `hold`, 5 % stop | −4,711.87 | −4,610.34 | +101.53 |
| `hold`, 10 % stop | −2,177.98 | −2,458.36 | −280.38 |
| `hold`, 20 % stop | −984.16 | −1,264.52 | −280.36 |

At 10 s the risk arm is materially worse (`first_sell`/5 %: −9,461.50 vs
−7,563.24 fixed). Where larger signals escape the cap, bigger positions
amplify the same losing path.

The fixed-stake arms reproduce v1: Cohort A 30 s `first_sell` −4,568.17 /
9,116.13 becomes −2,796.23 / 3,137.01 at 5 %, −3,714.24 / 5,846.95 at 10 %,
−2,993.72 / 5,267.72 at 20 %. No-stop fills remain 10,597 and 9,211.

Full metrics add the capacity picture: cost bps 26.6 no-stop → 34–36 with a
stop; turnover 1.70×; mean holding 20.5 h; average position 19.19 USD (0.019 %
of bankroll); top wallet 25.87 % and top month 28.99 % of absolute net.

## Shipped

| Path | Role |
| --- | --- |
| `docs/copy_trade_stop_policy_v2_preregistration_2026-12-06.json` | frozen v2 registration, `sha256:8ad0dcdf…dda6` |
| `docs/COPY_TRADE_STOP_POLICY_V2_PREREGISTRATION_2026-12-06.md` | policies, metrics definitions, limits |
| `backend/data/copy_trade/stop_policy.py` | sizing modes, full metric summary |
| `scripts/copy_trade_stop_policy_v2.py` | pinned runner + note |
| `tests/data/test_copy_trade_stop_policy_v2.py` | offline tests |
| `docs/COPY_TRADE_STOP_POLICY_V2_RESULTS_2026-12-06.md` | results |
| `docs/COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md` | v1 links v2 |

## Decisions

| Decision | Why | Rejected |
| --- | --- | --- |
| New v2 registration | v1 is frozen; sizing and metric set change | Editing v1 |
| 14 policies | Fixed-stake controls plus risk at the same anchors and stops | Replacing the controls |
| Common-entry intersection across all 14 | Same like-for-like basis as v1 | Per-policy samples |
| Report the cap binding explicitly | The average risk is ~1 USD, not 500; hiding it would mislead | Quoting only the intended risk budget |
| No hypothesis test | Descriptive contrast | Inventing significance |

## Measured

- `--group stop-policy` 16 passed.
- Real run exit 0; artifact `90539f89…82a1`, note `29c64073…ee31`; reruns
  byte-identical.
- `--all` green (`data indicators engine api frontend tooling`, exit 0,
  `e2e` skipped as unconfigured).

## Limits

- Fees null; realised equity only; common entries do not remove every
  liquidity interaction.
- MFE/MAE use the future path for evaluation only.
- The cap is the binding constraint; changing it is a new registration.
- Cohort B is hindsight-only.

## Follow-ups

- A registered cap study could ask what the risk arm does without the 5 %
  signal-notional cap. That is a different capacity assumption, not an edit.
- Marked equity remains a separate registration.

## Session boundary

Complete after the docs push. Start a fresh session for a different question.
