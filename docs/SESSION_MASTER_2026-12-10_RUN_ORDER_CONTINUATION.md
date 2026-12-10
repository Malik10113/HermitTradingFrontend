# Session master — run-order continuation: F1G-001 and event-level hedging (2026-12-09/10)

> Objective: continue the agreed run order after the 2026-12-09 fee/ledger diagnostics, skipping
> chain-ledger work because the wallet chain fetch is unfinished. Research only: no order was
> placed, no venue credential was used and no fund moved. Nothing here is a profitability,
> significance, effectiveness or tradeability claim.

## Gate and run shape

The parallel gate passed: two independently mergeable features (F1 fee identity guard, F2
event-level hedging), disjoint write sets and a small serial spine (v2/v3 registration before the
runner pin). Base `7104fe2`; every child used `opencode-go/deepseek-v4.1-flash#high`. Run scratch:
`/tmp/opencode/parallel/1209-2226/` (`ledger.json`, `plan.tsv`, briefs, reports, findings,
run logs).

The chain-ledger item (conversion attribution on real data) and full chain reconciliation stay
out: the scoped wallet fetch (`scripts/fetch_wallet_inventory.py --out-dir var/onchain-scoped`) is
still running and `var/onchain/activity.parquet` / `snapshots.parquet` are not present.

## Landed

| Commit | Change |
|---|---|
| `e8c14c4` | fee re-score identity delta, summary/assert helper, artifact export (F1G-001) |
| `b38b1d9` | frozen v1 event-level hedging pre-registration (md + json) |
| `0bdaed9` | pure match-level hedge-state roll-up module + tests |
| `f052450` | event-hedging runner, artifact, note, `--changed` routing + tests |
| `0c932cd` | exclude the signal's own fill from the same-second tie count |
| `664a927` | first results/changelog docs |
| `2426cba` | separate fee identity membership gaps from stored-slippage diagnostics |
| `afa5c7d` | corrected v2 event-hedging pre-registration |
| `ae17444` | module/runner aligned with v2 (Cohort B, zero evidence, per-table scopes, match cluster, no CLI knobs) |
| `7a3ac42` | results revised for v2 |
| `341b4cb` | fee schema 4, residual/departure bounds, multi-row tests |
| `9c65afd` | corrected v3 event-hedging pre-registration (prose) + runner pin |

## F1G-001 — fee re-score identity guard

- `aggregate_trades` publishes `identity_delta_usd`, `n_membership_split` and
  `expected_stored_slippage_delta_usd`; the runner exports
  `trades_identity_mismatch_count`, `trades_identity_max_abs_delta_usd`,
  `trades_identity_max_abs_residual_usd`, `trades_identity_max_abs_stored_slippage_departure_usd`,
  `trades_stored_slippage_mismatch_count` and the tolerance, and fails closed before writing on a
  membership split or an arithmetic residual while tolerating the documented stored-slippage class.
- Artifact `schema_version` 2 → 4 (the F1G-001 revision includes both the initial guard and the
  policy split; no intermediate schema 3 artifact is retained).
- Real rerun (`scripts/copy_trade_fee_rescore.py`, 70 s): zero identity mismatches, zero
  stored-slippage mismatches, max residual 9.1e-13 in all four regimes.

## F2 — event-level hedging (match-level, chain-free)

Definition: at each panel signal, the followed wallet is `event_hedged` when it holds YES above
`1e-9` in at least two distinct outcome legs (`home`, `away`, `draw`) of the same `match_key`,
using only its own fills strictly before the signal timestamp. The signal's own fill is never a
same-second tie. This is match-level and does not re-report the condition-level `hedge_effect`.

Frozen registration v3 (`sha256:2ba12c8f…f8c3822`) was written before quoting the corrected
numbers; v1 and v2 are kept unchanged on disk. v2 changed the specification after review
(difference estimand, match clustering, Cohort B exclusion, zero-evidence exclusion, per-table
scope); v3 corrected only prose and the null-share signal exclusion. No number changed between v2
and v3.

Real run (`scripts/copy_trade_event_hedging.py`, 42 s, 3.5 GiB, `var/factors/copy_trade_event_hedging_v3.*`):

| Item | Value |
|---|---:|
| Panel signals | 1,361,013 |
| Cohort B excluded | 67,489 |
| Same-second tie excluded | 461,709 |
| Zero pre-signal fills excluded | 38,292 |
| Eligible book | 793,523 |
| Primary (reachable 30 s mark) | 447,549 |
| Settlement resolved / unresolved | 793,481 / 42 |

| Arm | n | mean 30 s markout | 95% match-cluster CI |
|---|---:|---:|---|
| not event-hedged | 172,791 | +66.71 bp | [+45.07, +93.59] |
| event-hedged | 274,758 | +133.34 bp | [+106.22, +162.93] |
| difference | — | **+66.62 bp** | **[+28.68, +103.54]** |

Settlement-only means were +11.77 USD (not hedged) and +3.14 USD (hedged) over the eligible book,
gross of fees/slippage/delay/sizing. All of this is descriptive; the split is not causal, the
interval is not a significance test, and the wallet dependence left after match clustering is
recorded as a limitation.

## Review and corrections

Five clean-context shards reviewed the first wave, then four re-reviewed the fix diffs. Final
state: F2-fix approve with 5 latent minors; docs-v2 approve with 1 minor; semantics-v2 blocked on
three prose inconsistencies (closed by v3); F1-fix blocked on schema/pre-registration drift
(closed by schema 4 and the prereg text). Accepted risks recorded, not hidden:

- The F1 residual/departure bound is the max of per-row departures, not the signed group sum; a
  frame built without the column falls back to `abs(group sum)`, which can understate cancelling
  departures. The real data has zero such rows.
- F2 latent minors: the hex-text `tx_fingerprint` branch is untested; the null-timestamp replay
  guard is unreachable after `normalize_events`; `tape_leg_map`'s duplicate-leg rejection has no
  runner test; the cluster-unit test is degenerate; a zero-`signed_tokens` share-source edge is
  inert on the real panel (6 rows, `cost_usd == 0`).
- v3 still carries a stray duplicate `missing_data_policy.unresolved_outcome` key, outside the
  precedence order and unreachable; a v4 would delete it.
- The results/changelog numbers are hand-copied from the artifact; a docs test does not pin them.

## Verification

- `scripts/test_domains.sh --all`: **passed** for `data`, `indicators`, `engine`, `api`,
  `frontend`, `tooling`; `e2e` skipped (no built app).
- Targeted: F1 70 tests, F2 module + runner 42 tests.
- Real artifacts regenerated: fee re-score schema 4, event hedging v3.
- `trail check`: no conflicts (20 keyword-only "worth a look" notices).
- Every cherry-pick gated with `scripts/test_domains.sh --domain data --fast`.

## Open work, in order

1. Conversion attribution on real data when the wallet chain fetch lands; then compare the
   before/after residual and decide whether transfers are the remaining gap.
2. Next run-order phases after event-level hedging: marked equity, 2026 book join, game-state
   attribution, maker-only rebate ledger, program-level multiplicity, prospective holdout, then
   full chain reconciliation. The 2026 book join needs L2 snapshots; the prospective holdout needs
   tape coverage past 2026-10-05.
3. Optional F2 v4 cleanup (stray key) and runner tests for the latent ordering/share-source edges.
4. Do not quote the event-hedged difference as causal, tradeable or profitable; do not use the
   settlement totals as an edge claim.

## Session boundary

This objective is complete at a clean handoff. Start a fresh orchestration session for the next
run-order phase so the cached recon, executor and reviewer context does not accumulate.
