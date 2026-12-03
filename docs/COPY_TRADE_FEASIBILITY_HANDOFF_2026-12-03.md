# Handoff — copy-trader feasibility for the consistency cohort and the original top wallets (2026-12-03)

> **For an agent starting fresh. Read this whole note, then start at §10.**
> This is a **feasibility test**, not a live strategy. Nothing here is a
> verdict, a significance claim or a profitability claim. The working dataset
> ends at the tape's last fill on `2026-10-04`; do not gate this phase on
> 2026-11+ data.

## 1. One sentence

Measure whether a copy-trader can capture either (A) the **Experiment C
consistency cohort** or (B) the **original top-five wallets by forward PnL**
after realistic delay, fees, slippage, position caps and capacity — and report
the net result honestly, including when it is not feasible.

## 2. What is already known

### A. Consistency cohort (point-in-time)

Experiment C selected the top 20 `active_10k` wallets each month by
`median monthly ROI / max(downside deviation, 0.01)`, with at least 4 active
months, a positive-month share ≥ 0.60 and a positive median. Over 13 months
(2025-04 … 2026-08) the equal-weighted forward gap vs `active_10k` was
**+30.67 pp** mean, but:

- **2026-01 alone was +179.71 pp**, mostly because the baseline pool had a
  −178.24 pp month; the selected cohort was roughly flat (+1.47 pp).
- Dropping the largest month gives **+18.25 pp**.
- Notional-weighted, the gap is only **+5.50 pp**.
- Power is **0.517**; MDE **42.11 pp**.

Source: `docs/EXPERIMENT_C_CONSISTENT_WALLET_RESULTS_2026-12-03.md` and
`var/factors/walkforward_consistency.json`. The artifact records the selected
wallet list per month under `memberships.consistency_primary`.

### B. Original top-five wallets (hindsight set)

The prior forward-PnL clustering analysis names the same five wallets in A2 and
A3. They are a **descriptive, survivorship-biased set**: they were chosen using
their full-period forward PnL, so copying them is not a tradeable selector. Use
them as a feasibility probe, not as evidence that a strategy works.

| Wallet | Forward PnL | Fills | Notional | Member months | Trade months | Note |
|---|---:|---:|---:|---:|---:|---|
| `0xdc876e6873772d38716fda7f2452a78d426d7ab6` | $1,556,483 | 5,210 | $7.42M | 1 | 1 | Only 2026-01; a single-month event |
| `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | $793,808 | 37,638 | $13.59M | 10 | 8 | 2026-05 was −$678,581 |
| `0x8b3234f9027f4e994e949df4b48b90ab79015950` | $267,166 | — | — | 2 | 2 | 2026-02 … 2026-03 |
| `0x2c335066fe58fe9237c3d3dc7b275c2a034a0563` | $255,280 | 9,023 | — | 3 | 2 | 2026-03 … 2026-05 |
| `0x71cd52a9bf9121cf8376ba13999468f5d659912d` | $162,132 | 2,178 | — | 13 | 11 | 11 positive months; the spread-out wallet |

The PnL figures are from the prior clustering analysis
(`/tmp/opencode/wallet_clustering.json`, local to this machine; recompute them
from the frozen panel before freezing the spec). The full addresses above are
the exact match for the `0xdc876e68…` prefix in the Experiment C handoff.

**Do not** present the five as a strategy or as out-of-sample evidence. If the
user wants a tradeable version, add a **separate point-in-time variant** that
ranks wallets by a backward-looking PnL/ROI metric at each month, and freeze it
as its own registration. Do not silently substitute the hindsight set for it.

## 3. The two copy cohorts

### Cohort A — consistency

- Membership: `memberships.consistency_primary` in
  `var/factors/walkforward_consistency.json`, one top-20 list per decision
  month.
- A decision at month `t` uses only data through `t`. Copy that cohort's fills
  in the next two trading months with the 7-day delay and the gap overrides
  already frozen in Experiment C.
- Membership changes monthly. Freeze whether a position in a wallet that drops
  out is exited at the rebalance or held to settlement.

### Cohort B — original top wallets

- Membership: the five addresses in §2B, fixed for the whole evaluation.
- Copy their fills after the same delay ladder. This is a descriptive probe.
- Because the set is hindsight-selected, label every Cohort B result
  **“hindsight set, not a tradeable selector”**.

## 4. The feasibility question

For each cohort, the copy-trader answers:

1. Can the copy actually be filled at a realistic delay?
2. What do fees, spread and slippage cost?
3. How much of the copied notional is available at the cap?
4. Does the net result survive the Conservative and Stress profiles?
5. Is the result carried by one wallet, one month or one trade?
6. What bankroll, position cap and capacity would be required?

A positive gross result that disappears under Conservative/Stress is **not
feasible**. A result that needs Frictionless is **not feasible**.

## 5. Frozen spec to write before the run

Write `docs/COPY_TRADE_FEASIBILITY_PREREGISTRATION_2026-12-03.md` plus a
machine-readable JSON, and record its canonical hash. It must pin:

1. **Cohorts and windows.** Cohort A = the frozen Experiment C membership,
   evaluation 2025-04 … 2026-08 (2026-08 partial). Cohort B = the five fixed
   addresses, with an explicit evaluation window (suggest 2025-04 … 2026-08 for
   comparability; state the start and the bankroll).
2. **Signal observation delay.** A ladder, fixed in advance: `0s`, `30s`,
   `5min`, `1h`, next 1-minute bar open. `0s` is an idealised upper bound, never
   the headline. The feasibility gate uses a realistic delay (at least
   `5min` or next-bar).
3. **Fill model.** After the delay, the copy is a market order in the same
   token at the next observed fill price. If no fill prints within a frozen
   window, no fill and a recorded miss. Do not use the copied wallet's own
   price as the copy price.
4. **Copy size and capacity.** `copy_notional = min(fixed_stake,
   cap_fraction × observed_fill_notional, remaining_position_cap)`. Freeze
   `cap_fraction` (e.g. 1% or 5%) and the per-market / per-token / total
   exposure caps. If the next print is smaller than the copy, walk subsequent
   prints within the window; record partial fills and capacity-capped signals.
5. **Sizing and bankroll.** Fixed stake per signal or equal weight across the
   current cohort; a paper bankroll (e.g. $100,000); maximum concurrent
   positions; one position per instrument, no pyramiding beyond the cap. No
   fractional Kelly in this phase.
6. **Fees.** Use the venue fee source the data actually has; if the fee is not
   available, report **“not available”** and do not assume zero. Frictionless
   is a labelled upper bound only.
7. **Slippage and impact.** Use the brief's five execution profiles
   (`Frictionless`, `Optimistic`, `Conservative`, `Stress`, `Book`). Book needs
   historical L2 coverage; if there is none, fall back to **Conservative** with
   `reason: no_book_coverage`, never Frictionless. Apply the profile formula to
   the copy fill price and report the delay price move separately.
8. **Intents.** Copy a buy as a buy of the same token; copy a sell as a sell of
   the held token, never a naked short. If the copy-trader did not hold the
   token, the sell is a **missed close**, not a short. Handle the copied
   wallet's partial sells and closes explicitly.
9. **Holding and settlement.** Freeze whether the copy-trader mirrors the
   copied wallet's exit, holds to settlement when the wallet never exits, or
   exits at the cohort rebalance. Do not leave this implicit.
10. **Evaluation months, metrics and gate.** Same monthly path discipline as
    Experiment C: cohort size, copied signals, filled signals, missed signals,
    capacity-capped fraction, gross PnL, fees, slippage/impact, net PnL, net
    ROI on bankroll, cost in bps, turnover, max drawdown, per-wallet and
    per-month contribution. Aggregate mean/sd, Newey–West lag-1 t, power and
    MDE where the monthly series supports them.
11. **What “feasible” means.** A pre-declared scoping gate, not a verdict.
    Suggested: net positive under Conservative **and** Stress at a realistic
    delay; not carried by one wallet or one month; capacity-capped fraction
    below a frozen threshold; enough months to report power. Otherwise the
    result is **“not feasible under these assumptions”** or **“inconclusive”**.
12. **Change control.** A change to any of the above is a new spec with a new
    hash, not an edit.

## 6. Data and code to reuse

| Concern | Path |
|---|---|
| Consistency membership per month | `var/factors/walkforward_consistency.json` → `memberships.consistency_primary` |
| Consistency selector, panel returns, placebo/gate helpers | `backend/data/factors/consistency.py` |
| Consistency runner / artifact writer | `scripts/walkforward_consistency.py` |
| Point-in-time panel | `var/cache/walkforward/panel.parquet` (`sha256:044734f0…808c5a`) |
| Forward windows, gap overrides | `backend/data/factors/walkforward.py` (`forward_returns`, `_forward_windows`) |
| Wallet-event contract (fills, settlement, resolution) | `backend/data/factors/tape.py` (`extract_wallet_events`, `_EVENT_COLUMNS`) |
| Monthly realised returns / PnL clamping | `backend/data/factors/returns.py` (`wallet_month_returns`) |
| Execution profiles, fill price, cost estimate | `backend/engine/execution.py` (`PROFILES`, `profiled_fill_price`, `calculate_cost_estimate`) |
| Prior strategy handoff (context, not a substitute) | `docs/EXPERIMENT_B_ADAPTIVE_Q_TO_STRATEGY_HANDOFF_2026-12-03.md` |
| Experiment C result | `docs/EXPERIMENT_C_CONSISTENT_WALLET_RESULTS_2026-12-03.md` |
| Experiment C frozen spec | `docs/experiment_c_consistency_preregistration.json` |

**Stale-cache warning.** `var/factors/trader_tape_events.parquet` was built
before the current tape changed; its sidecar `factor_data_version` is
`88d9…`, while the current value is `73c7…`. Do not read that cache silently
for the copy simulation. Rebuild the event frame from the current
`config.FOOTBALL_TAPE` with `extract_wallet_events_to_parquet` (or a bounded
extract), record the data version, and fail loudly if it does not match the
panel's `data_version`. The panel itself is current; the event cache is not.

## 7. What “done” means

- A frozen copy-trade spec with a hash, written before the run.
- A module and tests for the copy simulation: delay is point-in-time, no naked
  short, caps and partial fills are explicit, the fill model is deterministic,
  a null/absent fill is a miss not a zero, and the artifact schema is stable.
- One reproducible artifact with the exact settings and the monthly path.
- A result note with the monthly table, gross/net decomposition, fees,
  slippage/impact, capacity, drawdown, per-wallet contribution and the
  pre-declared gate. Every cut is reported, not just the best.
- A clean-context review.
- `scripts/test_domains.sh --all` green before merge.

## 8. Do not

- Do not place orders, use venue credentials, or describe any result as
  profitable, significant, working or tradeable.
- Do not use the hindsight top-five set as a tradeable selector; if you want a
  selector, freeze a point-in-time ranking as a separate variant.
- Do not use Frictionless as the headline; it is an upper bound.
- Do not invent a fee, a fill price, a capacity number or a missing value. If
  the data does not have it, show **“not available”**.
- Do not use the stale event cache without rebuilding from the current tape.
- Do not use future data or same-month membership to copy that month's trades.
- Do not modify the frozen Experiment C, A2/A3 or adaptive-q artifacts and
  registrations.
- Do not write to `/root/FundedBetBacktesting/`; `var/` is the only generated
  state.

## 9. Suggested evaluation order

1. **Cohort B first** (five wallets, fixed set): the smallest, cheapest recon.
   It answers whether copying a known good wallet is mechanically possible at
   all. Label it hindsight.
2. **Cohort A next**: the point-in-time consistency membership. Same mechanics,
   monthly rebalances.
3. Report both side by side. A positive Cohort B does **not** validate Cohort A;
   they are different selection mechanisms.

## 10. First action

1. Read the Experiment C result note and this handoff.
2. Do a **read-only recon**: extract the five wallets' fills and the
   consistency cohort's fills from the current tape; confirm the event contract,
   settlement mapping and data version. Write a short recon note. Do not start
   the simulator until the recon exists.
3. Write the frozen copy-trade spec and its hash from §5. Do not tune after
   seeing output.
4. Implement the module and tests; run the primary once; report the delay
   ladder and every robustness cut; write the result note; run the clean-context
   review; run `scripts/test_domains.sh --all`; commit and push.
