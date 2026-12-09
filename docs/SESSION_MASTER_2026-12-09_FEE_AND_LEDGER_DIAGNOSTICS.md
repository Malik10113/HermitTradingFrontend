# Session master — fee regimes, clean-wallet and duplicate audit (2026-12-09)

> Objective: implement the single run order agreed after the unblocked-analysis review, in parallel
> where the work was genuinely independent. Research only: no order was placed, no venue credential
> was used and no fund moved. Nothing here is a profitability, significance, effectiveness or
> tradeability claim.

## Gate and run shape

The parallel gate passed: four independently mergeable analysis atoms plus a docs atom, disjoint
write sets, a frozen `data` acceptance runner, and a serial spine small enough to skip a separate
skeleton (every wave-1 atom creates new files and imports nothing from another atom). `plan_check`
was green; the baseline `scripts/test_domains.sh --domain data --fast` was green before dispatch.

Run: `/tmp/opencode/parallel/1209-1637/` (`ledger.json`, `plan.tsv`, briefs, reports, findings).
Model for every child: `opencode-go/deepseek-v4.1-flash#high`.

## Landed

| Commit | Change |
|---|---|
| `ffd501a` | fee-regime and clean-wallet pre-registrations |
| `39341b4` | pure fee/rebate regime math |
| `dd21f31` | clean-wallet coverage sensitivity |
| `fcbefb6` | full-set conversion attribution from the activity feed |
| `e9e4174` | duplicate-position skip audit |
| `dad1519` | gross / constant-cost / historical fee re-score |
| `8d090ab` | fill-level coverage in the clean-wallet audit |
| `702231e` | `--from-feasibility` without a separate signals path |
| `f40fb5e` | engine-order duplicate replay |
| `6df2dec` | fee re-score role gate, net identity and league schedule |
| `874fe86` | clean-wallet causality and registered outputs |
| `5215a37` | conversion event precedence and duplicate booking |
| `4e5b11f` | duplicate markout join on signal keys |
| `25f7f54` | corrected fee and clean-wallet pre-registrations |
| `513a93f` | cross-regime comparable fee re-score |
| `69218a5` | empty duplicate-audit artifact |

Two concurrent fetch fixes (`5f69eb7`, `dbcd98e`) landed on `master` during the run; they are
operator work and are not part of this objective.

## Measured results (corrected runs)

### Fee re-score

Artifacts: `var/factors/copy_trade_fee_rescore.json` and `_note.md`.

- Maker panel rows pay zero: 1,219,656 maker fills, `fee_bps_entry = 0` in every regime.
- 98 trade groups; zero cross-regime mismatches in `gross_pnl_usd` / `net_pnl_excl_fees_usd`;
  all-rows sums are published separately.
- Cohort A at 30 s, 10,597 trades:

| Regime | Gross USD | Fees USD | Net USD |
|---|---:|---:|---:|
| `gross` | −7,591.25 | 0.00 | −7,591.25 |
| `cost_3pct` | −7,164.55 | 3,233.45 | −10,951.09 |
| `cost_5pct` | −7,164.55 | 5,389.09 | −13,106.73 |
| `historical` | −7,048.69 | 1,296.43 | −8,898.50 |

- Panel taker at 30 s: gross markout **+72.55 bp**; `cost_5pct` entry fee **158.13 bp**, net
  **−85.58 bp**, round-trip upper bound **−249.76 bp**. `historical` entry fee 25.35 bp, net
  +47.20 bp, round-trip +18.32 bp. Historical is accounting only; `cost_5pct` is the stationary
  stress view.

### Clean-wallet sensitivity

Artifacts: `var/factors/copy_trade_clean_wallet.json`, `_trades.parquet`, `_note.md`.

- Strict wallet-level clean set is **empty**: `strict_zero_wallets = 0` of 304.
- Row-level covered fills: 76,445 rows; covered taker 30 s mean **+74.92 bp**, 5–95% wallet-cluster
  interval **[+42.09, +123.07]**, 52,880 fills, 294 wallets.
- Bucket taker 30 s: `clean` 0 fills; `near_clean` −14.78 bp; `partial` −24.07 bp; `naked`
  +73.20 bp. `naked − clean` is undefined because the clean bucket is empty.
- The covered subset is **not** a clean-wallet subset: it is fills whose cumulative naked USD is
  zero within the same `(wallet, condition, token)` group at that fill. The strict clean set
  remains the registered empty result.

### Duplicate-position audit

Artifacts: `var/factors/copy_trade_duplicate_audit.json`, `_skips.parquet`, `_note.md`.

- Engine parity: 1,558 filled first buys, 58,195 duplicate skips.
- 45,526 true duplicates (position held), 12,669 re-entries after exit, 1,071 held unresolved;
  11,757 skips had the opposite token open.
- Filled-first markouts: 5 s +22.48, 15 s +2.93, 30 s −3.68, 60 s −13.89, 300 s −19.93 bp.
- Skipped markouts: 5 s +15.90, 15 s −0.17, 30 s −6.66, 60 s −15.03, 300 s −44.03 bp.
- Match quality: 57,546 exact, 2,207 ambiguous, 0 null; ambiguous keys are not imputed.

### Conversion attribution

Code and tests are merged; the real run is blocked because
`var/onchain/activity.parquet` and `var/onchain/snapshots.parquet` do not exist yet in this
checkout. The module resolves full-set conversions by event slug, flags partial/ambiguous rows,
and dedupes duplicate conversion rows. No real-data number is claimed.

## Review and corrections

Five clean-context shards reviewed the wave; the first review found 9 docs blockers, 2 F1 blockers,
4 F2 blockers, 0 F3 blockers, 1 F4 blocker, plus majors. Fix atoms landed for each shard, then a
second review of the fix diffs. Final state:

- F2 fix: pass with minors.
- F3 fix: approve with minors.
- F4 fix: approve after the empty-frame fix; one minor universe-labelling issue.
- F1 fix: no blocker after `513a93f`; the cross-regime identity holds in the regenerated artifact.
- Docs: the cross-regime claim is now true; remaining docs minors are wording/field-list issues.

Accepted risks, recorded rather than hidden:

- **F1G-001 (latent major):** `aggregate_trades` puts gross/slippage/net-excl on the `price_valid`
  set but fees/net-after on the money-complete subset. The frozen artifact has zero such rows and
  the identity holds for all 98 groups, but nothing enforces it. Follow-up: export the mismatch
  count and fail on a non-zero delta.
- **F1G-002 / docs minors:** note row basis wording, duplicated tolerance constant, and stale field
  lists. No result depends on them.
- **F2 minors:** reference-vs-role-split reconciliation is computed but not asserted; covered counts
  are taker-only; a zero-priced naked sell is a latent row-level edge.
- **F3 minors:** duplicate identity ignores timestamp/condition; holdings can short-circuit the
  replay; builder/schema versions were not bumped for the meaning change.
- **F4 minor:** `wallets_replayed` is the panel-builder union, not literally the feasibility
  `consistency_primary` union; the runner now asserts the primary wallets are covered.

## Verification

- `scripts/test_domains.sh --all`: **passed** for `data`, `indicators`, `engine`, `api`, `frontend`,
  `tooling`; `e2e` skipped because no built app is present.
- Targeted: F1 122 tests, F2 29, F3 26, F4 29.
- Every cherry-pick was gated with `scripts/test_domains.sh --domain data --fast`; one transient
  `test_429_on_a_snapshot_date_is_not_a_skip` failure was rerun alone and green, then the full
  domain reran green.
- `trail check` run by each fix executor; the final master commit still needs the master's
  `trail check` before push.

## Open work, in order

1. **Conversion attribution on real data** when the activity/snapshot fetch lands; compare the
   before/after residual and then decide whether transfers are the remaining gap.
2. **F1G-001** identity guard and mismatch export.
3. Next run-order phases: event-level hedging, marked equity, 2026 book join, game-state
   attribution, maker-only rebate ledger, program-level multiplicity, prospective holdout, and only
   then full chain reconciliation.
4. Do not quote the clean-wallet covered subset as a clean-wallet result, and do not use the
   historical fee schedule for model comparison.

## Session boundary

This objective is complete at a clean handoff. Start a fresh orchestration session for the next
run-order phase so the cached recon, executor and review context does not accumulate.
