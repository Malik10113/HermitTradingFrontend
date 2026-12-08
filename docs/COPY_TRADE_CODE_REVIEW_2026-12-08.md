# Copy-trade — external code review and implementation programme (2026-12-08)

> Review of the copy-trade research line written by an external reviewer against
> the programme review (`docs/COPY_TRADE_PROGRAMME_REVIEW_2026-12-08.md`) and a
> ZIP of `backend/data/copy_trade/`, the research runners, the execution engine
> and the tests. Stored verbatim (paste artefacts removed) as the specification
> for the follow-on implementation work. **Nothing here is a profitability,
> significance, effectiveness or tradeability claim.** No order was placed, no
> venue credential was used and no fund moved.

The reviewer could not retrieve the repository source and could not run the
tests (`polars` and `pyarrow` absent in the review environment), so the
recommendations are grounded in the write-up, the Polymarket mechanics and a
static read of the ZIP. Findings that were checked against the code are marked
with the file and line they refer to in the sections this repo added below the
verbatim review.

---

## 1. Improving the copy-trading strategy

### Priority 1: Fix the missing inventory ledger

**Critical.** The programme review identifies:

- 68.6% of wallet/token pairs selling more tokens than the tape records them buying.
- 30,084 forward fills containing unmatched sell quantities.
- Approximately 2.3 million naked sells excluded from the factor panel.
- No recorded conversions, merges or transfers.
- All 5,781 conditions marked as NegRisk.

Polymarket's NegRiskAdapter supports converting NO positions across mutually
exclusive markets into complementary YES positions and collateral. It burns the
original NO tokens and transfers the resulting YES tokens to the wallet, recorded
through a `PositionsConverted` event. A wallet can therefore legitimately sell
tokens it never bought through the trades appearing in the tape: the missing
acquisitions may be missing inventory transformations rather than missing trades.

**What to implement.** A canonical, on-chain wallet inventory ledger incorporating:

1. ERC-1155 `TransferSingle` and `TransferBatch` events.
2. CTF `PositionSplit`, `PositionsMerge` and redemption events.
3. NegRiskAdapter `PositionsConverted` events.
4. Transfers between wallet addresses, including proxy-wallet relationships.
5. The collateral movements associated with these operations.

The data model should track:

| Field             | Purpose                                                     |
| ----------------- | ----------------------------------------------------------- |
| Wallet            | Actual token holder                                         |
| Token ID          | YES/NO instrument                                           |
| Timestamp / block | Exact event ordering                                        |
| Quantity delta    | Change in holdings                                          |
| Event type        | Buy, sell, transfer, split, merge, conversion or redemption  |
| Transaction hash  | Reconciliation and deduplication                            |
| Market ID         | Connect related NegRisk outcomes                            |

Use on-chain token transfers as the basis of the balance ledger, with the trade
tape supplying execution prices and trade attribution. Do not count the same
exchange trade twice. Validate reconstructed balances against on-chain balance
checkpoints.

**Why it matters:** the current results may be evaluating incorrect wallet
inventories, contaminating wallet ROI, position sizing, entry attribution and
exit behaviour. Do not invest much more time in strategy optimisation until this
is resolved.

### Priority 2: Copy changes in exposure, not individual transactions

An individual transaction does not necessarily represent a change in the
trader's underlying exposure. Introduce a **wallet position-state model**. For
each wallet and market calculate `Q_t` (net exposure after event `t`),
`ΔQ_t = Q_t − Q_{t−1}` and

    R_t = (Q_{t−1} − Q_t) / Q_{t−1}

the fractional reduction in exposure when the wallet reduces its position. This
classifies activity into: opening, increasing, maintaining, partially reducing,
closing, reversing, and restructuring through conversion or transfer. For
NegRisk markets, compute exposure across the entire mutually exclusive outcome
group rather than treating every YES/NO token independently.

Investigate the feasibility report's 261,442 signals skipped as duplicate
positions against 10,636 filled signals: establish whether these are genuinely
duplicated records or whether the simulator discards legitimate subsequent
purchases and position adjustments.

### Priority 3: Revisit wallet reductions as a predictive signal

S2b reports +$5,640.57 net PnL for wallets that reduced, closed or reversed and
−$13,231.82 for wallets that added, held or hedged, while S4 showed holding to
settlement was less negative than every mirrored-exit policy at every delay.
Do not abandon the signal; change what is tested.

Rather than copying wallet sells, measure whether a reduction in a wallet's net
exposure predicts subsequent market returns: subsequent 1-, 5-, 15- and 30-minute
returns after a 10%, 25%, 50% reduction and after complete liquidation, using
the reconstructed inventory rather than individual sell transactions. Compare
the subsequent price movement against the market price at the signal. That
separates the information content of the wallet's behaviour from the execution
performance of a copying strategy.

### Priority 4: Improve execution and market-state information

Three missing inputs:

| Missing information            | Why it matters                              |
| ------------------------------ | ------------------------------------------- |
| Actual order-book depth        | Market impact and realistic execution       |
| Trading fees                   | Actual net profitability                    |
| Match state and time remaining | Context for interpreting football positions |

Book execution falls back to Conservative because there is no historical book
coverage; fees are unavailable; scheduled end time is null across all 85,057
Stage 1 signals. Start collecting these prospectively. For football markets,
enrich signals with match clock and period, current score and score difference,
red cards, time until scheduled completion, and market spread and depth. Market
context is worth investigating before another sophisticated machine-learning
sizing model.

Keep three measurements separate:

1. **Signal performance:** did the wallet's activity predict subsequent price movement?
2. **Execution performance:** could that movement be captured after latency, spread and fees?
3. **Portfolio performance:** could the strategy deploy across simultaneous markets within capital constraints?

## 2. Improving implementation speed

### A. Build a reusable simulation engine

The research line currently has separate runners for feasibility, price
attribution, entry filters, exit policies, portfolio simulation, stop policies,
sizing models and risk sizing, each with its own registration and artifacts.
Retain the independent registrations but introduce a shared simulation layer:

- **Canonical market data** — normalised trades, token transfers, wallet inventories, market state.
- **Precomputed signal and execution events** — signal timestamps, delayed entries, execution prices, subsequent market events.
- **Entry policies** — wallet selection, signal interpretation.
- **Exit policies** — settlement, stops, wallet reductions.
- **Sizing policies** — fixed, volatility-adjusted, fractional.
- **Risk policies** — concurrency, exposure, portfolio constraints.
- **Shared portfolio simulation and reporting** — equity, drawdown, utilisation, turnover, net PnL.

Do not recalculate historical market events when only a stop-loss percentage or
sizing parameter changes: precompute price paths and execution events once, then
replay exit policies against them. Caveat: portfolio occupancy, capital
constraints and concurrency are path-dependent and still need a simulation per
policy combination, and execution prices cannot be reused across order sizes
when market impact changes the fill.

### B. Profile the simulator before optimising it

Do not start with Numba or Rust. Introduce timing instrumentation around: data
loading, feature construction, signal matching, execution, position management,
portfolio, and reporting. Record a benchmark JSON for each runner. Then optimise
the actual bottlenecks. Technical preferences: Polars lazy scans for filtering
and transforming large Parquet datasets; NumPy arrays for precomputed
chronological event data; Numba for hot sequential loops where profiling
justifies it; DuckDB for analytical queries and persistent datasets.
Investigate repeated Python-level iteration over historical prints and repeated
token/wallet lookups.

### C. Introduce caching and incremental execution

Dependency-aware cache key `K = H(D, R, C, E)` over input data version, registration
hash, code/engine version and execution configuration. Unchanged inputs reuse
previously generated intermediates: changing a stop-loss from 10% to 15% should
not rebuild wallet membership, market features or the historical event frame.
This preserves pre-registration discipline: a new registration still produces a
new experiment; caching only avoids repeating unchanged computation.

### D. Reduce unnecessary experiments

Whole-second timestamps make 0-second and 1-second execution delays identical;
drop the redundant 1-second experiment unless higher-resolution timing arrives.
More importantly, stop running large parameter grids to discover strategies: 42
entry-filter cells, multiple stop/take combinations, exit policies, sizing
models, seven delay settings and many execution-assumption combinations have
already been tested, and the program-wide multiple-testing problem is explicit.
Change the workflow to: exploratory analysis to form a hypothesis; one narrowly
defined pre-registered experiment; walk-forward training and testing; one
untouched prospective holdout; only then a larger parameter study.

## 3. What to implement next (four PRs)

**PR 1 — Inventory reconciliation (P0).** On-chain inventory ledger including
NegRisk conversions, transfers, splits, merges and redemptions. Acceptance:
wallet balances reconcile against on-chain checkpoints; no unexplained negative
inventory; conversion outputs correctly attributed; existing trade-tape data not
double-counted.

**PR 2 — Stateful copying (P1).** Replace transaction-level interpretation with
wallet position-state transitions. Acceptance: distinguish duplicate fills from
genuine position additions; track net exposure across related outcomes; identify
opening, adding, reducing and closing; produce a wallet exposure timeline.

**PR 3 — Simulation performance (P1).** Profiling, intermediate caching,
precomputed event paths and incremental research execution. Acceptance:
benchmark each major simulation component; avoid repeatedly loading unchanged
datasets; reuse execution calculations where assumptions match; preserve
deterministic artifacts and existing tests.

**PR 4 — New strategy validation (after PRs 1–3).** A small number of strategies
based on wallet net-exposure changes, with realistic execution assumptions and
new prospective data. Acceptance: actual fees included; execution assumptions
independently validated; strictly out-of-sample results; no selection of a
winning delay or parameter combination from the test period.

## 4. Overall assessment

1. **Data correctness.** The inventory issue could invalidate much of the
   existing strategy research. The NegRisk conversion mechanism is a concrete
   avenue to investigate.
2. **Position-state copying.** More research value in understanding how wallets
   change exposure over time than in modelling individual transactions;
   investigate whether copying incremental changes in net exposure beats copying
   every observed fill.
3. **Research infrastructure.** Build the shared, cached simulation framework
   before adding more models.

Do not interpret the positive fixed-sizing results at 15–30 seconds as evidence
of a reliable strategy; the monthly dispersion and bootstrap results do not
support that conclusion.

---

## Findings from the repository inspection

The reviewer inspected the ZIP, concentrating on `backend/data/copy_trade/`, the
runners, the execution engine and the tests, and found:

1. A potential issue with how exit simulations are bounded by market resolution time.
2. A limitation in the wallet-reduction signal: it counts sells but not subsequent purchases.
3. An expensive full-array reset performed for every simulation.
4. Considerable Python object creation inside the simulation and reporting loops.
5. A dependency structure between research scripts that makes extending the project harder.

### 1. P0 — Correct the exit-time boundary

In `model.py` the signals receive a `window_end` from the cohort membership
window (cohort A: end of the decision window; cohort B: end of the fixed cohort
period, `model.py:248–326`), while the market resolution time is stored
separately as `resolved_ts`.

In `sltp.py:684–746` the exit simulator uses `window_end` when constructing
price paths and searching for wallet sells:

```
path = price_paths.path(token_id, after_ts=entry_fill_ts, end_ts=window_end)
sells.first_after(wallet, token_id, after_ts=entry_fill_ts, before_ts=window_end)
```

and passes `resolved_ts` separately to settlement handling, so the exit search is
not explicitly capped at the market's resolution timestamp. It could recognise a
wallet sell or protective trigger after the market resolved. Introduce

```
effective_end = min(window_end, resolved_ts) if resolved_ts is not None else window_end
```

and use it consistently for price-path construction, sell lookups and exit
evaluation. The older `model._resolve_exit` has a related issue: it does not
explicitly reject a fill whose final print occurs after the evaluation window.

Required tests: wallet sells before resolution; exactly at resolution; after
resolution; stop-loss triggered after resolution; missing resolution timestamp;
partial fills extending beyond resolution. Preserve the existing registered
semantics where resolution is unknown.

### 2. P0 — Make wallet reductions measure net exposure

`exits.py:170–225` `select_reduction_trigger()` sums wallet SELL quantities:

    R_t = cumulative SELL quantity after signal / wallet holdings at signal

and triggers at the threshold, but later BUY transactions are not subtracted. A
wallet that sells 500 of 1,000, buys 400 and sells another 100 records 60% sold
while net exposure fell only 20%. The strategy being evaluated is de-risking, not
selling.

Create a new exposure-event index where `ΔQ_t = Q_t − Q_{t−1}` and
`R_t = max(0, Q_0 − Q_t) / Q_0`, with `Q_0` the reconstructed position at the
signal. The index should process BUY, SELL, transfers and conversions, with
separate treatment of increases and reductions, and can also measure gross
exposure, net directional exposure, reduction percentage, hedging activity,
position reversals and time spent reducing.

Do not simply replace the existing policy: preserve it as a separate experimental
baseline so gross sell-triggered exits and genuine net-exposure reductions can be
compared.

### 3. P0 — Reconcile the inventory ledger

`inventory.py` is a tape-based inventory book: `InventoryBook.apply()` accepts
only BUY and SELL, tracks YES and NO balances separately and clips unmatched
sells rather than generating negative balances. That is sensible for the current
dataset but does not reconstruct the complete on-chain inventory. Implement an
independent acquisition/reconciliation layer rather than complicating the
existing state machine:

    original trade tape  →  on-chain inventory events  →  canonical wallet ledger
    →  reconstructed wallet exposure  →  copy-trading simulation

Do not assume the missing inventory is entirely explained by conversions. The
reconciliation must identify how much is explained, how much remains unexplained,
and whether balances reconcile against on-chain checkpoints.

## Simulation performance findings

### 2.1 Fix the repeated full-array reset (best immediate win)

`backend/data/copy_trade/model.py:402–427`: `PrintIndex` maintains
`self.remaining = self.notionals.copy()` and `reset()` does
`np.copyto(self.remaining, self.notionals)` for every configuration in
`copy_trade_sizing_sltp.py:268–269`. With hundreds of configurations this
rewrites millions of values per run although each simulation consumes a small
proportion of the prints. Suggested sparse reset: track consumed indices with a
generation array, record an index before its first mutation, restore only those
indices at reset, and handle generation overflow.

### 2.2 Stop creating so many Python dictionaries

`sltp.py` and `model.py` build a dictionary per completed trade, per exit leg,
per execution-profile result and per monthly aggregation. `sltp.py:1114–1141`
calls `model.apply_profile(legs, source)` for every profile, and `_aggregate()`
loops over those dictionaries to build another dictionary indexed by trade id.
Proposed compact numerical simulation results: parallel arrays for trade id,
wallet id, token id, entry ts, exit ts, entry price, exit price, shares, exit
kind, entry cost and realised net; the same for execution legs; compute the three
execution profiles directly against the arrays; materialise dictionaries only
when `collect_trades=True` or a final artifact requires individual trades.

### 2.3 Optimise the stop/take-profit scanner

`exits.py:270–308` `_first_trigger()` iterates prints one at a time in Python.
Move the scan into a compiled function (Numba kernel over contiguous NumPy
arrays, preserving stop-before-take priority) or use NumPy boolean masks,
benchmarking both on representative paths. Also `_resolve_exit()` in `sltp.py`
constructs a `PricePath` for every trade even when the exit policy has no
protective levels; a wallet-only or hold-to-settlement policy does not need it.

**MFE/MAE**: `sltp.py:1037–1054` scans a price path per trade for maximum
favourable and adverse excursion. Useful diagnostics but not required to make the
decision: make excursion collection an explicit simulation option, preserved as
enabled whenever the frozen study's output contract requires the metrics.

### 2.4 Improve event indexing

`model.py:583–661` `SellIndex` builds groups after converting the whole sorted
DataFrame to a Python list (`keys = list(zip(ordered["wallet"].to_list(),
ordered["token_id"].to_list()))`), creating Python objects for every wallet/token
combination. Investigate integer wallet ids and NumPy boundary detection, look up
on a compact composite key rather than `(wallet_string, token_id)` tuples, and
share immutable index arrays between studies rather than rebuilding and sorting
them each time.

### 2.5 Optimise volatility feature construction

`scripts/copy_trade_risk_sizer.py:170–196`: for each signal `_sigma_by_signal()`
retrieves the preceding hour of prints, calls `estimate_volatility()`, builds
intermediate Python lists and iterates observations for EWMA volatility. Wallets
trading the same token at the same timestamp share identical market history, so
the market-dependent calculation should be cached on `(token_id, signal_ts)`
while the final price-dependent estimate uses the signal's own price. A further
improvement is a precomputed one-second last-price series per token with rolling
volatility statistics instead of rebuilding trailing-hour observations per signal.

## Research architecture findings

### 3.1 Avoid scanning the event dataset twice

`scripts/copy_trade_feasibility.py:233–258` `load_events()` scans the same
Parquet file twice (all-wallet BUYs, then SELLs restricted to the cohort wallets).
Combine into one lazy scan filtered on `(side == "BUY") | ((side == "SELL") &
wallet.is_in(wallets))` and split in memory. Later studies reuse this loader, so
the benefit multiplies.

### 3.2 Cache prepared research datasets

Introduce a persistent cache under `var/cache/copy_trade/{prepared,indexes,features,benchmarks}`
keyed on `K = H(event version, membership version, settlement version, schema version)`.
Normalised BUY/SELL frames, token-id mappings, frozen cohort signals, sorted
print arrays, wallet-history features and historical volatility features should
not be rebuilt for every study. Keep mutable liquidity state separate from
immutable cached arrays, and never treat outputs derived from an unreconciled
inventory ledger as authoritative: provenance must name the ledger version.

### 3.3 Improve portfolio reporting

`portfolio.py:386–445`: `build_report()` computes the equity curve and then calls
`_summary()`, which computes it again, and repeatedly regenerates concurrency and
utilisation series. Combine into one event-driven pass: sort entries and exits,
process exits first at each timestamp, process entries, maintain realised equity,
open cost and concurrency, update drawdown and utilisation, append daily results.

## Consolidating the research scripts

Research scripts dynamically import each other with
`importlib.util.spec_from_file_location`, so the scripts are used as libraries and
a change to an older runner can affect several newer studies. Proposed
architecture:

- `backend/data/copy_trade/` core library: `model.py`, `indexes.py`, `inventory.py`,
  `exits.py`, `engine.py`, `execution.py`, `metrics.py`, `features.py`.
- `backend/data/copy_trade/research/`: `cohorts.py`, `loaders.py`,
  `registrations.py`, `artifacts.py`, `benchmarks.py`.
- `scripts/`: one thin runner per registered study.

Do not rewrite every file at once: extract cohort loading, registration
validation, data-version validation, artifact generation and shared simulation
configuration first, then remove the dynamic imports between scripts.

## Strategy direction

Do not add another 50 wallet filters or a more complex Kelly model. The report
already records a failed feasibility gate, no grid-wide significant entry
filters, holding to settlement outperforming every tested mirrored exit, a
negative out-of-sample ridge R², and Kelly/risk-overlay sizing underperforming
fixed sizing.

### A. Test predictive information before copy profitability

Build an event study over every wallet exposure change:
`M_{i,h} = log(P_{i,t+h} / P_{i,t})` for `h` in 1, 5, 15, 30 minutes, split by
opening, increasing, reducing, closing, hedging and reversing exposure. Report
mean and median forward markout, win rate, dispersion, cross-wallet consistency,
and performance by initial price, league and game state. Only then test portfolio
sizing and execution.

### B. Investigate multi-wallet agreement

Test `S_{m,t} = Σ_{w∈W} α_w ΔQ_{w,m,t}` over the point-in-time wallet cohort,
normalised by existing market exposure or traded volume. Be careful about
correlated wallets and coordinated activity, and check whether the signal is
already in the price by the time the copying delay expires.

### C. Introduce a proper execution-quality study

The current simulation uses a print-walking approximation with Book falling back
to Conservative. Collect best bid and ask, depth at each level, spread,
order-book changes, actual fees and the time between signal detection and
simulated order arrival. The 60-minute print-search window is a tape-based proxy,
not realistic immediate market-order execution, and needs independent validation.

## How to organise the implementation

Keep the existing parallel execution skill. Wave 0 (orchestrator): deterministic
benchmark harness, capture current outputs, define synthetic regression tests.
Wave 1: simulation performance (`model.py` sparse reset + benchmark), exit engine
(`exits.py`, `sltp.py`: resolution boundary, faster scans, net-exposure
reduction), portfolio reporting (`portfolio.py`). Wave 2: integration and
artifact comparison. Wave 3: inventory ledger and a small number of new
pre-registered experiments. Do not parallelise the inventory work before its
event schema and accounting rules are agreed.

Environment note: the SLTP and volatility runners request the `fork`
multiprocessing context, unavailable on Windows. Replacing `fork` with `spawn`
without addressing large-array sharing would add significant memory overhead.

## Priority ranking

| Priority | Improvement                          | Expected value               |
| -------- | ------------------------------------ | ---------------------------- |
| 1        | Resolution-time exit boundary        | Correctness                  |
| 2        | On-chain inventory reconciliation    | Research validity            |
| 3        | Net exposure-based wallet reductions | Better signal interpretation |
| 4        | Sparse `PrintIndex.reset()`          | Simulation speed             |
| 5        | Compact numerical trade/leg storage  | Speed and memory             |
| 6        | Compiled stop/take scanner           | Simulation speed             |
| 7        | Shared prepared-data cache           | Faster research iteration    |
| 8        | Consolidate dynamic script imports   | Faster development           |
| 9        | Single-pass portfolio reporting      | Reporting speed              |
| 10       | Prospective markout study            | Strategy discovery           |

## What to do first

1. Fix the resolution-time boundary (correctness).
2. Implement sparse print resetting (self-contained, easy to benchmark).
3. Replace gross sell-based reductions with net wallet exposure changes.

Then consolidate the reusable research infrastructure.

---

## Checked against the code (added by this repo)

These notes record where the static read above and the actual implementation
diverge, so later work is not built on a wrong premise. Line numbers are from
`78bf19d`.

- `exits.py` has no `price_paths.path(...)` call. It receives a `PricePath` from
  the caller: `sltp.py:708-718` builds it and `scan_exit` (`exits.py:69-99`)
  returns the terminal decision without reading it when no protective level is
  active. The wallet-sell lookup is `sells.sells_between`/`first_after` at
  `sltp.py:716-726`, both bounded by `window_end`.
- `select_reduction_trigger` (`exits.py:170-225`) is called from one place
  (`sltp.py:719`) with `before_ts=window_end` and the signal-time holding as the
  frozen denominator, as described.
- `_resolve_exit` exists twice: `sltp.py:684` (the live path) and `model.py:891`
  (the older tape path). Both bound the sell search by `window_end` and use
  `resolved_ts` only as the settlement stamp.
- `PrintIndex.reset()` at `78bf19d` is a full `np.copyto` over 7,791,455 prints
  (62 MB, 3.6 ms locally). A prototype sparse reset using a generation array and
  a write-tracking `ndarray` subclass measured 1.2 µs of added cost per consumed
  print and 11.9 ms to restore 200,000 touched prints, i.e. slower than the full
  copy in both the write path and the reset path. Recorded as refuted, not
  implemented: the reset is not the bottleneck.
- `SellIndex` keys are `(wallet_string, token_id)` tuples built from
  `to_list()` (`model.py:583-604`), as described.
- `load_events` did scan the tape twice; it now scans once (this programme).
