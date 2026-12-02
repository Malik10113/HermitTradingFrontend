# Session master — 2026-12-02 — P0-b pre-registered walk-forward

> Parallel-skill run `1202-1229`, base `1095c1f`, master, width 3 (cap 6), 7 waves.
> Objective: implement P0-b from `docs/RESEARCH_IMPLEMENTATION_PLAN.md` — pre-register the next
> walk-forward in writing, run it on a pre-committed window, and report an explicit
> multiple-testing-corrected verdict plus seasonal windows.

## Gate

Passed: four independently mergeable atoms plus a run/doc tail; the frozen contract
(pre-registration schema, `verdict`/`seasonal_windows` keys) was under ~40% of the work; E1/E2/E3
started in the same wave from one base; domain harness frozen. Two disjoint recon scopes
(engine/stats vs tests/docs/consumers), ≤1,500-token reports; notes under
`/tmp/opencode/parallel/1202-1229/reports/`.

Registered parameters (user decision, fixed before the run): A2 + A3 vs `active_10k`, 2-month
horizon, 7-day decision delay, holdout month ends 2026-01…2026-10, Holm α = 0.05. The reference
distribution (Student-t, `df = n − 1`) and the truncation-corrected Newey–West lag 1 were added to
the registration **before the run** after review, with a dated pre-run amendment note.

## What shipped (master, all gates green)

- `382ca08` **E3** pre-registration contract: `backend/data/factors/preregistration.py` (schema
  validation, canonical hash, family/holdout accessors), `docs/p0b_preregistration.json`, the
  registration document, 95 tests.
- `d269488` **E2** `adjust_p_values` (Holm/BH) and `newey_west_paired_t` in
  `backend/data/factors/walkforward_stats.py`, hand-computed tests.
- `8be32c9` **E1** `decision_delay_days`, explicit `forward_window_start`,
  `BUILDER_VERSION = walk_forward_cohorts_v2`; delay 0 is exactly the old month-index admission.
- `bede8ca` **E4** runner: `--preregistration`, `--decision-delay-days`, `verdict`,
  `seasonal_windows`, guard returning 2 before building.
- `13c0f08` **FIX2** spec v2: required `reference` block, real date validation, amended doc/hash.
- `c0996e5` integration fixture alignment (test-only).
- `f828eae` **FIX1** Student-t two-sided p via an in-module incomplete beta; aggregate-schema parity;
  delayed late-resolution test.
- `d420aed` **FIX3** verdict corrections: registered-family correction placeholder, `p_method`,
  per-hypothesis `paired_month_ends`, `allow_nan=False`, caught holdout `ValueError`.
- `02554d5` **FIX4** registered months with no forward rows are reported in
  `missing_forward_month_ends`, never imputed.
- `f4ca958` **DOC**, `cea8f29` **DOCFIX** WS1 report, implementation-plan status, dev-loop status,
  changelog; four number-review defects corrected.

## Result (pre-registered)

Artifact `var/factors/trader_walkforward.json`, 65,959 B; data version
`sha256:69ddb21627a3eb85be982017255321ab444536a60af3c598e497dc38df8c2c06`; builder
`walk_forward_cohorts_v2`; code `02554d5`. Panel 127,290 rows / 13,965 wallets / 25 months
(2024-10…2026-10); forward frame 29,325 rows, 2,314,326 unmatched sells excluded from PnL and
notional.

**Verdict: both hypotheses `not_evaluable`.** Each paired sample has **5** shared holdout months
(2026-01…05, 08) against the 6-month floor; `family_size = 2`, `n_evaluable = 0`, no p-value was
computed. The registered holdout names 2026-06/07, which have no forward rows at all (the four
summer month-ends are empty for every cohort) and are reported in `missing_forward_month_ends`.
The 2-month window also leaves the tail month ends unresolvable inside the data.

Full-panel numbers are **descriptive and outside the pre-registered family**: pooled ROI A2 6.883 %,
A3 7.335 %, `active_10k` 3.262 %, `roi_only` 10.534 %, `clv_only` 2.800 %, `random_active` 2.945 %;
paired A2 +55.26 pp (t = 2.092, 17 months), A3 +71.99 pp (t = 2.554) using the old normal
approximation. The top-10 whale ablation leaves A2 at −0.625 % and A3 at −0.405 % pooled. None of
these is a verdict and none is a profitability claim.

Seasonal windows (`seasonal_windows`): summer month ends 2025-06, 2025-07, 2026-06, 2026-07 are
empty for all six cohorts; A2/A3 are also empty at 2026-10.

## Verification

- Baseline and final `scripts/test_domains.sh --all`: green (`data indicators engine api frontend
  tooling`; `e2e` skipped, no browser fixture). One `--all` run reported a transient frontend
  failure while a reviewer ran concurrently; the rerun was green and `frontend` passed 293/293 in
  isolation. Log: `/tmp/opencode/parallel/1202-1229/gate-all.log`.
- Per-atom gates: `data` after every cherry-pick; final four walk-forward files 230 tests.
- Live guards: a mismatched horizon prints `preregistration mismatch: p0b-a2.horizon_months 2 != 1`
  and exits 2 with no artifact; the registration hash `sha256:0262a301…c5c0` recomputes from the
  JSON and matches the document.
- Reviews: **R1 BLOCK** (1 blocker: family-size/correction mismatch; 1 major: normal tail on 6–10
  months) → fixed in the FIX wave; **R2 PASS**; **R3 PASS** with two minor + two nit documentation
  defects → corrected in `cea8f29`.
- `trail check` reports three phrase-level conflicts, all explained: the `roi_only` figure moved
  from 10.77 % to 10.534 % because the rung-3 cache rebuild changed the data version; the
  `forward_window_start` docstring and the dev-loop “rungs 1–3 shipped” line are phrase matches,
  not behaviour regressions.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Student-t (`df = n − 1`) for the verdict | 6–10 monthly observations; normal tail is anti-conservative | normal approximation (review major) |
| Non-evaluable hypothesis contributes `p = 1.0` to Holm | keeps the registered family at 2; otherwise one missing test halves the correction | correcting only over tested p-values |
| Empty registered months reported, not refused | missing data explicit; the registration is not edited to fit the data | shrinking the holdout after seeing the data |
| Newey–West lag 1 in the registration | 2-month windows overlap, so monthly differences are serially correlated | independent-months t |
| Delay 0 exactly preserves the old admission | rebuild parity, no silent change to historical numbers | redefining admission |
| Report `not_evaluable`, not a fallback verdict | a descriptive full-panel result is not the pre-registered test | quoting the full-panel t as the verdict |

## Accepted risk

- `main`'s `except ValueError` around `build_artifact` labels any provenance `ValueError` as a
  pre-registration holdout error; it still fails closed with exit 2 and no artifact (R2 minor).
- `verdict.p_method` is a literal, not derived from `spec["reference"]`; today the validator admits
  only Student-t / `n_minus_1` (R2 nit).
- The pre-run amendment note is a process claim the repository cannot corroborate; the hash matches
  the JSON (R2 nit).
- `top5_share` can exceed 1 for signed PnL (pre-existing, documented).
- `_exact_window_marks`'s late-resolution path is not reachable from the real tape (resolution is
  floored at the last trade); its test crafts a ledger (FIX1 risk).
- Forward pass peak 6,388 MiB against the 6,144 MiB budget (4 % over); a 2-month run needs ~6.5 GiB.
- The first `--all` frontend failure was transient contention, not reproduced.

## Measurements

- Executor wall clock vs budget: E1 1000/3000, E2 400/1800, E3 360/1800, E4 2050/2400, FIX1
  1500/2400, FIX2 287/1800, FIX3 1480/2500, FIX4 520/1500, DOC 380/1800, DOCFIX 240/900. One
  STEER (E1, report-file liveness) ended in a commit; no narrow, split or abandon.
- Canonical run: panel phase 212 s, peak 3,753 MiB; forward phase 56 s, peak 6,388 MiB; artifact
  65,959 B. Logs: `run-panel.log`, `run-forward.log` under `/tmp/opencode/parallel/1202-1229/`.
- Scratch/audit: `/tmp/opencode/parallel/1202-1229/` (ledger, plans, briefs, reports, artifact copy).

## Next step

P0-b's machinery is delivered, but the **registered test itself is not evaluable**. Start a fresh
session with a new pre-registration whose holdout is long enough for the paired sample it implies
(2-month horizon + 7-day delay + the four empty summer month-ends + the 6-month floor); do not lower
the floor post hoc and do not re-use the 2026-01…10 window as if it had produced a result. The
concrete handoff — holdout 2024-11…2026-08 (17 paired months maximum), the gap-aware May→Aug/Sep
months for 2025/2026, the 27–39-month power requirement that this tape cannot meet, and the exact
engine/registration changes — is `docs/P0B_V2_HANDOFF.md`. P0-c (maker/queue simulator) remains the
other open P0 item.
