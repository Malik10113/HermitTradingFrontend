# Session master — 2026-12-04 copy-trade entry attribution

## Goal

Build the research note's **Stage 1** trade-attribution study with **expanding windows and no
future leakage**: a per-trade dataset and diagnostic tables separating late-entry cost from
wallet selection, plus point-in-time wallet performance. The note's Stages 2–4 (inventory,
entry filters, holding policy) are explicitly out of scope and need their own registrations.

## What shipped

| Path | Role |
|---|---|
| `backend/data/copy_trade/attribution.py` | logit/bps deterioration, rank deciles, price buckets, PnL summaries |
| `backend/data/copy_trade/wallet_history.py` | expanding-window wallet ledger: settlement ROI, shrunk ROI, Brier, calibration, holding, sell edge |
| `scripts/copy_trade_entry_attribution.py` | cohort × delay runner, 85,057-row trade parquet, artifact, note |
| `docs/copy_trade_entry_attribution_preregistration_2026-12-04.json` + note | frozen registration, canonical hash |
| `docs/COPY_TRADE_ENTRY_ATTRIBUTION_RESULTS_2026-12-04.md` | results summary |
| `tests/data/test_copy_trade_{attribution,wallet_history,entry_attribution,entry_attribution_contract,entry_attribution_preregistration}.py` | synthetic offline tests |

## Landed commits

| Commit | What |
|---|---|
| `c6cd7c6` | frozen contracts skeleton + domain mapping |
| `6a315a4` | preregistration test mapping |
| `bfd4225` | attribution helpers |
| `f799064` | expanding wallet-history ledger |
| `0c31d0c` | frozen preregistration JSON/note/test |
| `fcc21c8` | runner, trade dataset, artifact, note |
| `56d97e2` | one canonical hash in the generated note |
| `a5c27dc` | results note + changelog |
| `9d2ec37` | review fixes: first-sell holding, partial-exit legs, shrunk ROI bucket, medians, fail-closed join, tests |
| `555a468` | review 2 fixes: admit negative-cost SELL rows, gate holding at resolution, settlement/wallet-sell win rates, unresolved shares |
| `bec8c6c` | review 3 polish: per-exit win rates in the delay table; Cohort B rounding |

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| `time_to_scheduled_end_s` stays `null` | No scheduled match-end source exists; observed end/resolution is future information at trade time | Nominal 90-minute duration |
| Logit change is the primary deterioration measure | 50→55¢ and 95→99¢ differ in probability terms; median bps is +23.6 but mean is +2,211 due to low-price tails | bps-only deciles |
| Expanding window keyed on `resolved_ts <= signal_ts` | Outcome availability, not trade time, is the leak-free cut; equal timestamps included, later ones never | Fixed lookback or full-sample wallet stats |
| Shrink ROI by `n/(n+20)` toward zero, min 20 lots | Stops a handful of lucky lots becoming an edge | Raw ROI ranking |
| Wallet-only baseline, Conservative, fixed stake, permanent | Reproduces the write-up's benchmark exactly and isolates entry/selection from exit geometry | Re-running the adaptive-gate matrix |
| First-sell holding only; unsold lots `null` | Review blocker: a resolution-derived holding value contradicted the "labels only" rule | Resolution-to-settlement holding |
| League derived from `match_key` prefix | The event-frame loader drops the tape's league column; 5,988/5,988 conditions agree with the results table | Guessing or dropping the category table |
| Settlement ROI and sell edge kept separate | Settlement ROI is a hold-to-settlement mark; blending it with realized sells would hide the exit decision | One "wallet PnL" number |

## What was measured

- `scripts/test_domains.sh --all`: data, indicators, engine, api, frontend, tooling green; e2e
  skipped (`HTF_E2E` unset).
- Full study: exit 0 in ~45 s; 85,057 trade rows; artifact 189 KB; note 28 KB.
- Two runs byte-identical (JSON, parquet, note).
- Cohort A 30 s: 10,597 filled; settlement 6,893 / −$12,642.52; wallet-sell 3,701 / +$5,051.27;
  total −$7,591.25 — exactly the prior wallet-only benchmark.
- Deterioration deciles are non-monotone; deciles 2–8 carry the loss. Price bucket 0.50–0.75
  is −$7,542.58 (99 % of the total loss); 0.25–0.50 is +$3,221.59 on wallet-sell exits.
- 109 partial exits; raw leg split at 30 s: settlement leg −$10,009.26 (7,002 legs),
  wallet-sell leg +$2,971.48 (3,701 legs), gross −$7,037.78 before −$553.47 slippage.
- Wallet-ROI buckets (shrunk) are non-monotone: 0–10 % is +$545.52, 10–25 % is −$6,235.57,
  ≥ 25 % is −$1,844.04. History coverage 99.96 %. Sell edge mean +$0.0267 / median +$0.0325
  per share, positive for 71.7 %; first-sell holding 10.98 h mean / 3.82 h median.
- Settlement win rate 55.3 % with mean win +$12.08 vs mean loss −$19.08; wallet-sell win rate
  43.6 % with +$11.68 vs −$6.61. Payoff asymmetry, not hit rate, explains the drag.
- Cohort B (hindsight) 30 s: +$618.73; settlement −$146.63, wallet-sell +$765.37.

## Review

Clean-context review 1: **BLOCK** — (a) wallet holding fell back to `resolved_ts`, a
resolution-derived feature; (b) partial exits with a settlement remainder were not recoverable;
(c) the wallet-ROI bucket used unshrunk ROI while the report said shrunk; plus medians,
unresolved wording and missing tests. Fixed in `9d2ec37`: first-sell-only holding,
`shares_sold/shares_settled/remainder_kind/partial_exit` and a raw `exit_legs` block,
shrunk-ROI bucket, decile medians, fail-closed signal join, determinism/frozen-hash/prior-buy
tests. Registration hash re-frozen at
`sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206`.

Clean-context review 2 (fix diff): **BLOCK** — the tape's SELL `cost_usd` is negative, so
`_sell_record` dropped every sell and the wallet sell edge/holding were null on all 85,057
rows; holding also lacked a sell-before-resolution guard; settlement win rate was not in the
artifact; unresolved remainders were invisible; even-median untested. Fixed in `555a468`:
`abs(cost_usd)` for sells, holding only when `sell_ts <= resolved_ts`, settlement and
wallet-sell win rates, `shares_unresolved` + unresolved-remainder counters, even-median and
negative-sell tests.

Clean-context review 3 (final): **PASS** — per-exit win rates now stored in the delay table,
the note's per-kind columns match the method text, and the 30 s benchmark is unchanged.
Accepted risks (minor/nit, not fixed): the league table keeps a blended win rate; sell shares
are `abs(cost_usd)/exec_price` rather than the tape's `token_amount` (only material for
cents-rounded micro-sells); real-tape byte determinism is checked manually (two 85,057-row runs)
but not by a unit test; no partial settlement remainder exists in this data, so that
`exit_legs` branch is only synthetically tested.

## Open questions / next steps

1. **Stage 2:** wallet YES/NO inventory, add-ons, hedges, partial liquidation; test whether
   inventory changes predict better exits. This is the most direct attack on the settlement
   drag.
2. **Stage 3:** test price-bucket and wallet-history filters one at a time, with clustered
   market-level evaluation. The descriptive cut does not support combining them yet.
3. **Stage 4:** compare mirror-liquidation, time-based and inactivity exits; add drawdown,
   capital utilisation and concurrent-position metrics.
4. The scheduled match-end source is still missing; a future pre-match fixture table would
   let the study drop the `null` and re-register the horizon feature.
5. Fees remain unavailable; every net figure is excluding fees.

## Session boundary

This objective is complete after the review and push. Start a fresh session for Stage 2 or
any unrelated objective; do not reuse the accumulated recon/executor context.

Audit trail: `/tmp/opencode/parallel/1204-1808/` (ledger, plan, briefs, reports, gate log).
