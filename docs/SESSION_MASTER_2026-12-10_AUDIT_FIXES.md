# Session master — copy-trade audit fixes (2026-12-10)

> Historical simulation output only. Not a profitability, significance or tradeability statement.

## Objective

Apply the fixes recommended by `docs/COPY_TRADE_AUDIT_2026-12-10.md` (recommended order items 1–4),
then re-run the affected reports and record whether published numbers move.

## Outcome

| Item | Commit | Result |
|---|---|---|
| A1 wallet-skill lookahead | `9ea61b8` | Window `[t − 30 d, t − 300 s]` |
| A2 stationary bootstrap | `0df6853` | Block start drawn at its own boundary |
| A3 anticipation leakage | `0fd10bc`, `7474d2f`, `ffc01d4` | Pre-registration v2: positives matched to the 60 s exclusion |
| A4 unfilled stop limit | `270fc14` | Intended per pre-registration; pinned by a test |
| A5 / A12 conversions | `3f86663` | Burns debited in replay; `--tape` refuses TRADE rows in activity |
| A6 / A7 exit walks | `52ce2de` | Rejected walks restore liquidity; remainders stamp resolution |
| A9 capture winner's curse | `dfd44f5` | Interval labelled `in_sample_selected_max_ci_lo` |
| B1 / B2 test drag | `588f061` | Fetch tests 190.6 s → 5.5 s; `slow` marker registered |

Gate: `scripts/test_domains.sh --all` green for data, indicators, engine, api, frontend and
tooling; e2e skipped (no built app), as in earlier sessions.

Measured impact: `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`. A7 materially moves stop policy v1/v2,
exit policy and sizing SL/TP: partly sold positions had held their slot until the end of the
evaluation window. A6 alone moves nothing. First runs: anticipation v2 `predictable`, direction
`not_directional`, wallet skill `not_persistent`.

## Decisions (user)

- A3: match positives to the negatives' 60 s exclusion (v2 registration), not drop features.
- A4: keep: the pre-registration says an unfilled stop limit holds to settlement.
- A9: label only, because the published per-delay table carries no selection.
- Re-run the affected reports on the existing data.

## Method notes

- `/parallel` run `1210-1441`: six Haiku executor atoms in separate worktrees (a1, a2, a3, a5, a6,
  b12). A4 and A9 were small enough for the orchestrator. Audit trail:
  `/tmp/claude-parallel/1210-1441/` (scratch).
- Before/after isolation: runner pairs on the same inputs, base `f6b93f1` vs fixed, outputs under
  `var/rerun_1210/`; a third A6-only stop-policy run attributed the shift to A7.

## Open

1. Re-run the other `sltp`-path studies (entry attribution → risk sizer / sizing model, portfolio,
   entry filters, volatility trend, wallet inventory, wallet-behaviour diagnostic, profile) and
   write corrected results docs for the four bannered reports.
2. Audit items still open: A8, A10, A11, A13–A24, B3–B8, C1–C10.
3. Anticipation: the frozen negative rule also drops buckets followed by a cohort fill within 60 s;
   a v3 registration could test the AUC without that exclusion.
4. Capture: a v2 registration (exclude d = 0, choose on even months, report on odd).
5. Results produced with `model.py` that had partial wallet-sell exits are affected: a partial exit
   with known settlement now settles its remainder per leg (`exit_partial_settled`), where the
   earlier code excluded the whole trade. These results have not been re-run.

Start a fresh session for the next objective.
