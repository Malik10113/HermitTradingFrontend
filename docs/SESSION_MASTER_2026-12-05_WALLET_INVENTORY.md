# Session master — 2026-12-05 copy-trade wallet inventory (Stage 2)

## Goal

Implement Stage 2 of the 2026-12-04 research note: model each wallet's YES/NO inventory per
binary market, distinguish additions, reductions, closes, hedges and reversals, and measure
whether the followed wallet's post-signal inventory behaviour separates profitable copied
trades from the settlement losers. Diagnostic only; no engine change and no profitability
claim.

## What shipped

| Path | Role |
|---|---|
| `backend/data/copy_trade/inventory.py` | average-cost YES/NO book, hedge/reduction/reversal actions, capped reduction fraction, unmatched-sell counter |
| `scripts/copy_trade_wallet_inventory.py` | cohort × delay behaviour diagnostic, 43-column trade parquet, artifact, note |
| `docs/copy_trade_wallet_inventory_preregistration_2026-12-05.json` + note | frozen registration, canonical hash |
| `docs/COPY_TRADE_WALLET_INVENTORY_RESULTS_2026-12-05.md` | results summary |
| `tests/data/test_copy_trade_inventory.py`, `test_copy_trade_inventory_contract.py`, `test_copy_trade_wallet_inventory.py`, `test_copy_trade_wallet_inventory_preregistration.py` | synthetic offline tests |

## Landed commits

| Commit | What |
|---|---|
| `a1e4125` | frozen inventory contracts skeleton + domain mapping |
| `4e907dd` | pass the signal timestamp into behaviour |
| `38d5418` | inventory state machine |
| `a8a518b` | frozen preregistration JSON/note/test |
| `bcc53aa` | diagnostic runner, trade dataset, artifact, note |
| `2d06558` | cap reduction at the original signal-time position |
| `9a55763` | clamp post-window balances; reversal cannot come from an oversized sell; zero-holding is not `reduced` |
| `<docs>` | results note + changelog + this master |

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Average cost per side; sells reduce at the running average | Simple, deterministic, and matches the note's “average acquisition costs” | FIFO lots (more state, no benefit at this diagnostic level) |
| Complement purchase is a hedge, never an exit | The note explicitly rejects treating every complement buy as an exit | `complement_exit_unmodeled` as an exit |
| Unmatched sells are counted, not clamped silently | The tape omits mints/transfers/merges; a lower-bound book must say so | Negative balances or silent clipping |
| `reduction_fraction = min(sold, at_signal)/at_signal` | “Original position closed” must not exceed 100 % when the wallet adds before selling | Raw sold/at_signal (produced 1,178 % buckets) |
| Signal-time state includes `timestamp <= signal_ts`; behaviour uses `signal_ts < t <= window_end` | Second-granular tape; the same-second rule is frozen and documented | Same-second exclusion (would drop the signal buy itself) |
| Post-signal behaviour is a label only | It is not known at entry; using it as a filter would leak the outcome | Treating behaviour as an entry feature |
| No new exit policy in this study | Stage 2 is diagnostic; Stage 4 must test thresholds and sizing with a new registration | “Exit on any sell” as a strategy |

## What was measured

- `scripts/test_domains.sh --all` pending before push; data domain module tests green.
- Full study: exit 0 in ~50 s; 85,057 trade rows; deterministic JSON/parquet/note across two
  runs; one canonical note hash.
- 30 s totals unchanged: Cohort A −$7,591.25 (settlement −$12,642.52, wallet-sell +$5,051.27);
  Cohort B +$618.73.
- Cohort A 30 s by behaviour: reversed +$1,662.22 (n=1,783), closed +$889.62 (n=921),
  reduced +$3,088.73 (n=1,885), hedged −$794.58 (n=1,257), added −$7,103.22 (n=2,100),
  no action −$5,334.02 (n=2,651).
- Reduction buckets: none −$12,908.72 (n=6,687), 0–25 % +$2,513.75 (n=530),
  25–50 % +$354.28 (n=228), 50–99 % −$745.31 (n=272), 100 %+ +$3,194.83 (n=2,879).
- Cohort B 30 s shows the same shape: reduced +$3,522.49, reversed +$1,229.92,
  closed +$71.26 vs hedged/added/no action negative.
- Unmatched sells: 2,183 Cohort A signals, 4,388,806 shares; one signal without a same-side
  holding; one dropped share row. Inventory is a lower bound for wallets whose acquisition
  paths are not in the tape.

## Review

Clean-context review 1: **BLOCK** — `reversed` was computed from unclamped post-window
balances, so an oversized same-side sell flipped the net sign while the book clipped the same
sell; 332 of 2,115 `reversed` rows were really closes. `reduced` could also fire when the
signal side had no holding. The results doc's “reduced or closed” grouping wrongly included
complement-driven reversals, the reduction table omitted the one no-holding row, and the
Cohort B total was rounded inconsistently. Fixed in `9a55763`: each side's post-window balance
is clipped at zero before `closed`/`reversed`, `reduced` requires a signal-side holding, and
tests pin oversized-sell, zero-holding and complement-only reversal cases. Results refreshed
to the corrected counts.

Clean-context review 2 (fix diff): **PASS** — clipping, zero-holding and complement-only
reversal behave as registered, and the results tables match the artifact. Accepted risks:
post-window balance aggregates adds/sells rather than replaying every event sequentially; the
complement-side clip is tested only synthetically; full-run byte determinism is checked
manually. Nit fixed: the “doing nothing” prose now uses the class total (−$5,334.02), and the
landed fix SHA is cited as `9a55763`.

## Open questions / next steps

1. **Stage 4:** compare the current “any sell, full exit” policy with inventory-aware exits
   at 50 % and 100 % reduction, full and proportional sizing, against hold-to-settlement.
   The 50–99 % bucket losing money says the threshold matters.
2. Do not use post-signal behaviour as an entry filter; if an entry filter is wanted, Stage 3
   must test pre-signal inventory/price-band/history features separately.
3. The unmatched-sell caveat needs a better acquisition ledger if inventory levels are to be
   used directly for sizing; behaviour classification is less sensitive.
4. Fees and a scheduled match end remain unavailable.

## Session boundary

This objective is complete after the review and push. Start a fresh session for Stage 3/4;
do not reuse the accumulated recon/executor context.

Audit trail: `/tmp/opencode/parallel/1205-0336/` (ledger, plan, briefs, reports).
