# Session master — 2026-12-05 Stage 4 copy-trade exit policies

## Goal

Implement Stage 4 of the 2026-12-04 research note: compare the current "any wallet sell, full
exit" rule with inventory-aware exits at 50 % and 100 % cumulative reduction, proportional and
full sizing, against holding to settlement, on the frozen Stage 2 cohorts and delays. Diagnostic
only; no engine claim of profitability.

## What shipped

| Path | Role |
|---|---|
| `backend/data/copy_trade/sltp_contracts.py` | `WALLET_EXIT_POLICIES`, `ExitSpec.wallet_exit_policy` / `wallet_reduction_threshold` |
| `backend/data/copy_trade/model.py` | `SellIndex` retains sell shares; `sells_between` (inclusive upper bound) |
| `backend/data/copy_trade/exits.py` | pure `select_reduction_trigger` (cumulative same-side fraction) |
| `backend/data/copy_trade/inventory.py` | `signal_side_holdings` (monotonic per-(wallet, condition) book) |
| `backend/data/copy_trade/sltp.py` | policy-aware `_resolve_exit`, `wallet_positions` side channel, `shares_target`, `fill_shortfall_shares`, `liquidity_partial` |
| `docs/copy_trade_exit_policy_preregistration_2026-12-05.json` + note | frozen registration, canonical hash `sha256:e03767e0…ee35` |
| `scripts/copy_trade_exit_policy.py` | runner, artifact, trade parquet, note, `--note-only` |
| `docs/COPY_TRADE_EXIT_POLICY_RESULTS_2026-12-05.md` | results summary |
| `tests/data/test_copy_trade_exit_policy.py`, `…_preregistration.py`, plus engine tests | offline synthetic tests |

## Landed commits

| Commit | What |
|---|---|
| `5aa62cb` | frozen skeleton: policy fields, `sells_between`, `select_reduction_trigger`, `wallet_positions` |
| `4f0502c` | engine: reduction triggers, signal-time holdings, policy-aware exit quantities |
| `c2bb5f3` | frozen registration, note, prereg test |
| `6dd3234` | runner, artifact, note, tests, domain mapping |
| `86ea821` | review fix: common-entry comparison, partial-fill split, conformance |
| `8c745e5` | docstring comparison basis + `capped` entry-sample key |
| `docs` | results note, changelog, this master |

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Share source = `abs(cost_usd)/exec_price` for numerator and denominator | The engine's canonical event frame has no `signed_tokens`; one source keeps the ratio consistent | Mixing `signed_tokens` at signal time with cost/price at exit |
| Reduction denominator includes `timestamp <= signal_ts` | Matches the Stage 2 book rule and includes the signal buy | Excluding same-second activity |
| Proportional exit sells `fraction × held shares`, remainder settles | Mirrors the wallet's own reduction; protects the un-reduced part | Selling the whole position at a 50 % trigger |
| 100 % proportional not run twice | Mathematically identical to 100 % full | A duplicate policy row |
| Common-entry intersection is the like-for-like comparison; all-entry numbers are operational | Exit timing changes occupancy and therefore the entry sample | Claiming identical trades (the first review BLOCK) |
| `policy_partial` = designed remainder; `liquidity_partial` = walk shortfall | Separates policy design from fill failure | One conflated partial flag |
| Fees stay null; no scheduled match end | The tape carries neither; never invent a number | A nominal fee or 90-minute end |

## What was measured

- `scripts/test_domains.sh --all`: green (e2e skipped as unconfigured).
- Full run: exit 0 in ~104 s, 386,849 rows, 0 join mismatches, peak RSS 3.55 GiB; canonical JSON,
  typed parquet and note byte-identical on repeated runs; `--note-only` reproduces the note.
- Common entries, 30 s, Cohort A net: any sell −$3,260.28; 50 % full −$729.49; 50 % proportional
  −$878.14; 100 % full −$1,697.96; hold −$257.01. Common n = 7,120.
- Common entries, 30 s, Cohort B (hindsight) net: any sell −$2,185.13; 50 % full −$1,940.74;
  50 % proportional −$1,690.48; 100 % full −$1,258.28; hold −$650.26. Common n = 773.
- Holding is least negative at every delay in both cohorts. All-entry operational numbers differ
  (Cohort A any sell −$7,591.25; hold −$695.70) and the Cohort B all-entry any-sell sign is
  positive while the common-entry sign is negative; both are reported.
- 50–99 % trigger bucket, Cohort A common 30 s, 50 % full: n = 547, +$579.09; the non-triggered
  5,248 settle at −$3,299.40. The bucket is not a clean signal.

## Review

- Review 1 (wave 2): **BLOCK** — the note claimed identical trades while each policy entered a
  different sample; `policy_partial` could not separate a designed proportional remainder from a
  liquidity shortfall; plus four minors (unresolved holding mean, registration/artifact key
  conformance, threshold tolerance unpinned, stale comment).
- Fix wave `86ea821`: registration amended with `comparison_basis`, `entry_sample` and
  `common_entry`; engine records `shares_target` / `fill_shortfall_shares` / `liquidity_partial`
  and keeps the trigger fraction on a missed window; resolved-only holding mean; artifact keys
  conform to the registration tables. New canonical hash `sha256:e03767e0…ee35`.
- Review 2 (wave 3): **PASS**. Accepted minors: the module docstring wording (fixed in `8c745e5`),
  the `capped` entry-sample key (fixed in `8c745e5`), and a partially unresolved remainder not
  separately excluded from the holding mean (no such row in this run; recorded as a limitation).

## Open questions / next steps

1. **Stage 3 — entry filters.** Price-bucket and wallet-history filters one at a time, with
   chronological/expanding-window estimation and clustered market-level evaluation. Never use
   post-signal behaviour as an entry filter.
2. Portfolio reporting (drawdown, utilisation, concurrent positions, daily returns) is still absent.
3. Fees and a scheduled match end would change the holding/settlement comparison; add a new
   registration, never edit this one.
4. The common-entry intersection cannot remove shared-print-pool interactions; a true matched-pair
   design would need per-policy pools or a fixed-entry replay, which is a new method.

## Session boundary

The Stage 4 objective is complete after the final push. Start a fresh session for Stage 3 or for
portfolio reporting; do not reuse this session's recon/executor context.

Audit trail: `/tmp/opencode/parallel/1205-1523/` (ledger, plans, briefs, reports, artifacts).
