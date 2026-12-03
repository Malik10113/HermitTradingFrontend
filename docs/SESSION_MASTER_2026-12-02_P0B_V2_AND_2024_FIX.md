# Session master — 2026-12-02 — P0-b v2 and the 2024 undated-market fix

> Wrapup for run `1202-2134`. Scratch state and reports:
> `/tmp/opencode/parallel/1202-2134/`.

## Goal

Implement experiment A from [`P0B_V2_HANDOFF.md`](P0B_V2_HANDOFF.md): a gap-aware
`next_trading` window for the 2026-05 decision, the 17-decision-month v2 holdout
(2024-11…2026-08), power/MDE in the artifact, and an explicit 2024 data-boundary
decision. Mid-session the user asked for the 2024 August–September markets to be
rescued in the sibling repo as a bug fix; that was done and used as a sensitivity,
not folded into the frozen v2 holdout.

## What shipped

- `backend/data/factors/walkforward.py` — `window_mode="next_trading"` with an
  explicit decision→outcome-month map, `BUILDER_VERSION = walk_forward_cohorts_v3`;
  the contiguous path is unchanged and pinned by a checked-in golden fixture.
- `backend/data/factors/preregistration.py` + `docs/p0b_v2_preregistration.json` —
  optional `evaluation.window_mode`, `outcome_months`, `excluded_months`; the v2
  registration (id `p0b-v2-2026-12-02`, canonical hash `sha256:a0fa58c9…`) is
  separate from the v1 document.
- `scripts/build_trader_walkforward.py` — threads the window, reports
  `window_mode`, `trading_months`, `excluded_months`, `partial_window_months`,
  `power`, `mde_pp`, and `power_se="newey_west"`.
- `backend/data/factors/walkforward_stats.py` — power/MDE accept the same
  Newey–West SE as the t-test.
- `/root/FundedBetBacktesting` (branch `fix/epl-undated-2024`, `66970bd`) — resolves
  69 legacy undated EPL events (207 markets, 27,640 fills) to dated keys from
  `big4_matches`; `EPL_START` is 2024-08-01; 414 selection rows, 0 settlement
  mismatches.
- `docs/P0B_V2_DATA_BOUNDARY.md` — 2024 May→August remains impossible; 2024
  August–September is now available but has 0 A2/A3 members.
- `docs/DATA_REGISTER.md` / `docs/data_register.json` — re-measured; `verify`
  reports 14 OK, 0 missing, 0 size drift.
- `docs/RESEARCH_WS1_STATISTICAL_VALIDATION.md` — v2 verdict section and the
  pre-extension sensitivity; §2–§7 carry a revision note that they are v1
  descriptive tables.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Keep schema `walkforward_preregistration_v2`, add optional evaluation keys | a version bump would have broken the artifact-test fixture owned by the next atom; the handoff only requires a builder-version bump | bump to v3 and edit another atom's test |
| Put `window_mode`/`outcome_months` at evaluation level | the window is one run-level property shared by both hypotheses | per-hypothesis mapping (duplicated) |
| Power/MDE use the verdict's Newey–West SE | otherwise the reported power describes an iid test that was not run | keep iid and label it approximate |
| Add `partial_window_months` instead of dropping 2026-08 | the registration names 17 months; flag the October overrun, never post-hoc drop a month | drop 2026-08 or lower the floor |
| Treat the sibling change as `fix:`, not a feature | the undated slugs were wrongly excluded by `EPL_START` + `DATED_MATCH`; the dates come from `big4_matches` | build a competing tape in this repo |
| Keep 2024-08/09 outside the v2 holdout | both primary cohorts have 0 members there; adding them post-hoc would change the frozen registration | widen the v2 series to 19 months |
| Run a pre-extension sensitivity | prove the v2 rejection is not caused by the 2024 fix | trust the primary run alone |

## What was measured

- Tests: data domain green after every merge; `scripts/test_domains.sh --all`
  green at wave 1, wave 2 and final (e2e skipped as operator-gated).
- Reviewer: two cycles; R1 **BLOCK** (stale register sizes, iid power, leakage
  test, contiguous pin, partial window); R2 **PASS** after the fixes.
- v2 artifact `var/factors/trader_walkforward.json`: data version
  `sha256:044734f0…`, code `6ea56da`, builder `walk_forward_cohorts_v3`.
  `rejected = 2`, `failed = 0`, `not_evaluable = 0`; A2 `n=17`,
  `mean_diff_pp=53.410`, `p_adjusted=0.03891`, `power=0.4117`,
  `mde_pp=79.24`; A3 `n=16`, `mean_diff_pp=70.809`, `p_adjusted=0.03861`,
  `power=0.5518`, `mde_pp=90.70`; `partial_window_months=["2026-08"]`.
- Sensitivity on the pre-extension tape (7,763,815 fills; panel 127,290 rows /
  13,965 wallets / 25 months): A2 `p_adjusted=0.03456`, A3 `0.02702`; both reject.
- Panel build 6m52s at 6,130 MiB; forward 69s at 7,196 MiB (operator-measured,
  not stored in the artifact). The `trader_tape_events` cache is still the
  34-column 494,567,790-byte build; the register now records that, not the
  stale 876,745,439.
- 2024 boundary: 207 markets / 69 matches / 27,640 fills / 414 selection rows /
  0 settlement mismatches; cohorts 0/0 at 2024-08 and 2024-09.

## Open questions

- **Experiment B (rolling top-q % cohort)** — the handoff's higher-power route.
  It needs a new module, a pilot, a frozen `q`, and its own power analysis; not
  started.
- **Descriptive refresh** — the report's §2–§7 still show v1 full-panel tables
  (clearly labelled). A v2 descriptive pass would replace them.
- **Known minors** — gap-aware marks read the whole ledger window (harmless
  because the skipped months are structurally empty); the suffix guard accepts
  a registered exclusion without checking it is empty; `_MONTH_RE` still uses
  `\d`/`$`; `mde_pp` vs the handoff's `mde` naming is documented.
- **Sibling merge** — `fix/epl-undated-2024` is pushed as a branch, not merged
  into the sibling's mainline.

## Addendum — 2026-12-03 placebo

- The sibling fix was merged into `feat/orderbook-execution-study` (fast-forward
  to `96323c5`); `master` was not a valid target because it has removed the old
  `polymarket_research` package.
- The pre-registered matched-random placebo
  ([`PLACEBO_PREREGISTRATION_2026-12-03.md`](PLACEBO_PREREGISTRATION_2026-12-03.md))
  puts both A2 and A3 above the 95th percentile of random same-size
  `active_10k` selections: A2 +53.41 pp vs q95 +45.34 pp (p_upper 0.009,
  two-sided 0.018); A3 +70.81 pp vs q95 +49.77 pp (p_upper 0.006, two-sided
  0.012). The placebo null is heavy-tailed, with a median of +34/+38 pp, so the
  edge over a typical random subset is about +19/+33 pp, not +53/+71 pp over
  zero. Details: [`PLACEBO_RESULTS_2026-12-03.md`](PLACEBO_RESULTS_2026-12-03.md).
- This strengthens “not just size/activity” but does not remove threshold-
  discovery bias or replace a future-month OOS test.

## Next step

Do not run more variants of the fixed A2/A3 rule on this tape. The next primary
work is experiment B (rolling top-q % cohort pilot) in a fresh session, or a
true future-month replication once the tape extends past 2026-10.
