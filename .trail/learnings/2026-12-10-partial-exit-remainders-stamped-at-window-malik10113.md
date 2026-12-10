---
title: Partial-exit remainders stamped at window_end blocked position slots and distorted every sltp-based copy study
author: Malik10113
date: 2026-12-10
branch: master
cost: { minutes: 3, tokens: 50518 }
id: l-3ec1419d
scope: repo
status: active
src: agent
touches:
  - docs/COPY_TRADE_AUDIT_2026-12-10.md
  - docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md
  - docs/COPY_TRADE_EXIT_POLICY_RESULTS_2026-12-05.md
  - docs/COPY_TRADE_SIZING_SLTP_RESULTS_2026-12-04.md
  - docs/COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md
  - docs/COPY_TRADE_STOP_POLICY_V2_RESULTS_2026-12-06.md
---

## Decided
- `sltp._settle_remainder` now stamps a partial exit's remainder at `_settlement_ts(resolved_ts, window_end, entry_fill_ts)` (audit A7, `52ce2de`). Before, it used `max(exit_ts, window_end)`, so ~130 partial exits per run held a `MAX_CONCURRENT_POSITIONS` slot until the evaluation-window end, often weeks after resolution, and blocked thousands of later signals (cohort A 10 s `max_positions` 18,786 → 9,742).
- Before/after record: `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`. Stop policy v1/v2, exit policy and sizing SL/TP move materially; feasibility and price band do not.

## Tried and ruled out
- Attributing the shift to A6 (rejected exit walks returning liquidity): an A6-only run was byte-identical to the pre-fix run on stop policy.

## Watch out
- Every runner on the `sltp` exit path that was not re-run (entry attribution → risk sizer / sizing model, portfolio, entry filters, volatility trend, wallet inventory, wallet-behaviour diagnostic, profile) still reports pre-fix numbers.
- Check: stop-policy v1 policies must equal the v2 fixed-stake arms; a mismatch means the common-entry sets diverged.
