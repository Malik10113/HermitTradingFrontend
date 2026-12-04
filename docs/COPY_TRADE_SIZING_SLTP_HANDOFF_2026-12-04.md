# Handoff — position sizing + stop-loss / take-profit for copy trades (2026-12-04)

> **For an agent starting fresh. Read this whole note, then start at §12.**
> This is a **backtest research** handoff. No live orders, no venue credentials,
> no fund movement. The repository remains research-only.

## 1. One sentence

Add point-in-time position sizing and stop-loss/take-profit exits to the copy
trades, and compare a limit-at-trigger fill against a first-fill-past-threshold
fill, without using future data in any decision.

## 2. What already exists

- v2 feasibility study: `docs/COPY_TRADE_FEASIBILITY_RESULTS_2026-12-03.md`,
  `backend/data/copy_trade/model.py`, `scripts/copy_trade_feasibility.py`.
- Price-band / 0–30 s study: `docs/COPY_TRADE_PRICE_BAND_RESULTS_2026-12-04.md`,
  `backend/data/copy_trade/bands.py`, `scripts/copy_trade_price_band.py`.
- Current data: event frame `15,582,910` rows, `factor_data_version =
  73c737dd…`; membership panel `044734f0…`; settlement SHA-256 recorded in the
  artifacts. The event cache freshness is enforced by `validate_versions`.
- Current model: shared print liquidity, 10-print walks, `price_band` on entry
  and exit, first-sell-or-settlement exits, `apply_profile`, `summarise_run`.

### Why Cohort A loses (the reason this handoff exists)

At the 30 s, no-band, Conservative setting, Cohort A is **−$9,099 net**:

- mirrored sells: **+$2,472** on 3,714 trades;
- held to settlement: **−$11,572** on 7,082 trades;
- settlement outcomes: 3,169 at 0 cost −$59,719, 3,913 at 1 made +$48,147;
- NO positions are the main loss (NO net −$8,227; YES net −$3,344);
- losing NO positions averaged entry 0.473 / 63 shares; winning NO positions
  averaged 0.707 / 31 shares;
- three months (2026-05, 2026-01, 2025-12) account for almost the whole loss.

So the loss is **not fees** (slippage $496) and not only delay: the copy holds
the wallet’s residual losers to settlement. The next test is an exit policy, not
another entry band.

## 3. Question

Can point-in-time position sizing plus stop-loss/take-profit exits fix the
settlement tail, and does the answer depend on whether the exit fills at the
trigger price (limit) or at the first print beyond the trigger?

## 4. Frozen design to write before the run

Create `docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json` plus a
human note and a canonical hash **before** implementation. A change is a new
registration, never an edit.

### 4.1 Cohorts and base trades

- Cohort A: frozen Experiment C `consistency_primary` per decision month, same
  7-day-delayed windows and gap overrides.
- Cohort B: the five fixed wallets, same window, labelled
  **“hindsight set, not a tradeable selector.”**
- Primary base: the current no-band copy at delays `0, 1, 5, 10, 15, 20, 30`
  seconds. The price band is a separate study; do not carry a band selected on
  the full sample into this one.
- Secondary replication (optional, clearly labelled): the 30 s, 1¢ band for
  Cohort B only, using the price-band study’s rolling band selection. Do not
  pool it with the primary.

### 4.2 Sizing modes

All sizing is decided at the signal time, before the entry fill is known beyond
the past.

| Mode | Size rule |
|---|---|
| `fixed_stake` | `$1,000` per signal (baseline). |
| `fixed_fraction` | `1%` of bankroll at entry. |
| `risk_to_stop` | risk `0.5%` of bankroll between entry and stop: `shares = risk_budget / (entry - stop)`; `size_usd = shares * entry`. |
| `vol_scaled` (optional v1.1) | size inversely proportional to trailing 60-minute realized price volatility from prints strictly before the signal. |

`bankroll_at_entry = $100,000 + realized net PnL of closed trades` (closed only;
never mark open positions with future prices). Then apply all caps:

- max position `5%` of bankroll;
- signal notional cap `5%` of the copied wallet’s fill notional;
- per-token `$5,000`, per-market `$10,000`, total open cost `$50,000`;
- max 100 concurrent positions; cash floor `$0`;
- one position per `(wallet, condition_id, token_symbol)`, no pyramiding.

If `risk_to_stop` has no stop, or `entry <= stop`, skip the signal with
`invalid_risk`. If the risk-sized position exceeds a cap, take the cap and
record `size_capped`. Never produce a negative or zero size.

### 4.3 Stop-loss / take-profit levels

At the entry fill, with the entry token price `p`:

```
stop = clamp(p * (1 - stop_bps / 10_000), tick, 1 - tick)
take = clamp(p * (1 + take_bps / 10_000), tick, 1 - tick)
```

`tick = 0.001`; stop must be below `p`, take above `p`. The levels are fixed at
entry; no trailing stop in v1.

Parameter grid:

| Stop | Take |
|---|---|
| 5%, 10%, 20%, 30% | 5%, 10%, 20%, 30%, 50% |

Every pair is reported. If a headline pair is selected, select it **only from
prior months**:

- `rolling_1m`: prior month’s best pair by Conservative net, minimum 10 closed
  trades;
- `expanding`: best cumulative pair over months strictly before the current
  month, minimum 10 trades;
- `full_sample`: one pair over the whole sample, **in-sample upper bound only**;
- fallback when nothing qualifies: no SL/TP (wallet-mirror/settlement only).

Tie-break: wider stop first, then wider take, then no SL/TP. Selection is per
cohort and per delay, as in the price-band study.

### 4.4 Exit priority

After the entry fill timestamp, scan prints in time order. The first event wins:

1. stop-loss;
2. take-profit;
3. copied-wallet sell;
4. settlement.

If two triggers occur on the same print, the stop wins (conservative). A wallet
sell before the copy entry is not an exit. A wallet sell before any trigger
closes the position under the existing mirrored-sell rule. No trigger and no
wallet sell → hold to settlement. This priority is frozen; a different priority
is a new registration.

### 4.5 Fill models

**Baseline `wallet_only`:** existing first-sell-or-settlement, no SL/TP. Run it
with every sizing mode for comparison.

**b) `trigger_limit` — “stay at the trigger price”**

- The trigger is the first print at or beyond the stop/take level.
- At the trigger, place a limit sell at the trigger price.
- For a take-profit, a resting sell limit at `take` fills when a print is at or
  above `take`; model the fill at `take` (or better is not claimed).
- For a stop-loss, a sell limit at `stop` can only fill when a print is at or
  above `stop` after the trigger. If the market gaps below `stop` and never
  comes back, the limit does **not** fill; hold to settlement and record
  `limit_unfilled`.
- This is a stop-limit, not a native Polymarket stop. Label it hypothetical.
- Consume print liquidity; partial fills are explicit.

**c) `first_fill_past` — “first fill past the threshold”**

- The trigger is the first print strictly beyond the stop/take level.
- Fill at that print’s price: worse than the stop for a stop-loss, better than
  the take for a take-profit.
- This is the stop-market / marketable-order model. Walk subsequent prints up
  to the existing 10-print cap if the first print is too small.
- Record the slippage between the trigger price and the realized fill.

Do not call either model “native Polymarket automation.” They are execution
models.

## 5. (a) Can this be set up automatically on Polymarket?

**Prediction-market CLOB: no native stop-loss or take-profit order type.** The
official order lifecycle says all orders are limit orders, with `GTC`, `GTD`,
`FOK` and `FAK` only. There is no stop/conditional order and no bracket for
outcome tokens.

Consequences:

- A **take-profit** can be a native resting `GTC` sell limit at the target.
- A **stop-loss** cannot rest on the book as a stop: a sell below market would
  execute immediately. It requires an **external watcher** that detects the
  trigger and submits a market or limit sell. That watcher needs a clock, a
  price feed, idempotency, retries, partial-fill handling and a kill switch.
- There is **no native bracket** for prediction-market outcome tokens. Entry
  and exit are separate orders.
- **Polymarket Perps** (a separate product) does have native TP/SL and bracket
  orders, but that is not the prediction-market venue used here. Do not mix the
  two in the result note.
- Third-party services (for example Bravado) offer `STOP_LOSS`,
  `TAKE_PROFIT`, trailing stops and brackets for prediction markets. Their
  stop-loss is held off-book until triggered, take-profit rests on the book,
  and brackets are best-effort. They do not protect against resolution: if a
  market resolves against the position, there may be no bid to fill the stop.
  These services are **out of scope** for this repository because it has no
  live-trading or credential path.

Sources (accessed 2026-12-04):

- <https://docs.polymarket.com/concepts/order-lifecycle> — all orders are limit
  orders; `GTC`, `GTD`, `FOK`, `FAK`.
- <https://docs.polymarket.com/api-reference/trade/post-a-new-order> —
  `orderType` enum is `GTC`, `FOK`, `GTD`, `FAK`.
- <https://docs.polymarket.com/perps/trading> — Perps TP/SL and brackets,
  separate product.
- <https://docs.bravadotrade.com/guides/stop-loss-take-profit> — third-party
  prediction-market stops/takes; “Polymarket’s native API has none of these
  order types.”

So: **b and c are simulation models; a is an external watcher or a third-party
service, not a native prediction-market order.** The repository must not place
orders.

## 6. No-leakage checklist (release blocker)

1. Sizing uses only the current signal, entry price, stop level, bankroll from
   **closed** trades, and trailing prints strictly before the signal.
2. Stop/take levels are fixed at the entry fill. No future high/low, no
   settlement outcome, no MFE/MAE in the decision.
3. Trigger scan starts **strictly after** the entry fill timestamp. The entry
   print and the signal print are not eligible triggers.
4. Parameter selection uses only months before the current month for
   `rolling_1m` and `expanding`; `full_sample` is labelled in-sample and never
   the headline.
5. MFE/MAE are evaluation-only; they may use the future path but must never
   feed a sizing or exit decision.
6. Any change to priority, grid, fill model or sizing is a new registration.

## 7. Metrics

Per cohort × delay × sizing mode × fill model × parameter selection:

- net, gross, slippage, fees (`null`), ROI, cost bps, turnover;
- exit-reason counts: `wallet_sell`, `stop_loss`, `take_profit`, `settlement`,
  `limit_unfilled`, `unresolved`;
- stop and take hit rates, average holding time, MFE/MAE (analysis only);
- average/median position USD, % of bankroll, risk per trade, cap reasons;
- max drawdown, top-wallet and top-month absolute concentration;
- monthly path and per-wallet/per-month contributions;
- comparison against `wallet_only` with the same sizing;
- all parameter pairs, not only the best.

No feasibility gate in v1; this is an exit-policy comparison. Do not describe
any result as profitable, significant, effective, working or tradeable.

## 8. Code to reuse

| Concern | Path |
|---|---|
| Copy signals, windows, print pool, profiles | `backend/data/copy_trade/model.py` |
| Prior-month/expanding/full-sample selection pattern | `backend/data/copy_trade/bands.py` |
| Artifact/note/version-gate pattern | `scripts/copy_trade_price_band.py`, `scripts/copy_trade_feasibility.py` |
| Test style | `tests/data/test_copy_trade_price_band.py` |
| Data versions and settlement hash | `scripts/copy_trade_feasibility.py#validate_versions` |
| Existing exit and settlement rules | `backend/data/copy_trade/model.py#_resolve_exit` |

## 9. Implementation contract

Create these files; keep the pure logic out of the runner.

### `backend/data/copy_trade/sizing.py`

```python
@dataclass(frozen=True)
class SizingSpec:
    mode: str                 # fixed_stake | fixed_fraction | risk_to_stop | vol_scaled
    fixed_stake_usd: float
    fraction: float
    risk_fraction: float
    max_position_fraction: float
    signal_notional_fraction: float

@dataclass(frozen=True)
class SizingDecision:
    size_usd: float
    shares: float
    reason: str | None        # invalid_risk | capped | ok
    risk_usd: float | None

def size_position(
    *,
    entry_price: float,
    stop_price: float | None,
    signal_notional_usd: float,
    bankroll_usd: float,
    open_cost_usd: float,
    token_used_usd: float,
    market_used_usd: float,
    cash_usd: float,
    spec: SizingSpec,
) -> SizingDecision: ...
```

### `backend/data/copy_trade/exits.py`

```python
@dataclass(frozen=True)
class ExitSpec:
    stop_bps: int | None
    take_bps: int | None
    fill_model: str           # trigger_limit | first_fill_past
    priority: str = "stop_then_take_then_wallet"

@dataclass(frozen=True)
class ExitDecision:
    kind: str                 # stop_loss | take_profit | wallet_sell | settlement | limit_unfilled | unresolved
    trigger_ts: int | None
    trigger_price: float | None
    fill_ts: int | None
    fill_price: float | None
    shares_sold: float
    reason: str | None

def scan_exit(
    *,
    price_path,                # immutable prints: times, prices, notionals
    entry_fill_ts: int,
    stop_price: float | None,
    take_price: float | None,
    wallet_sell,               # first sell after entry, or None
    settlement_price: float | None,
    settlement_known: bool,
    evaluation_end: int,
    spec: ExitSpec,
) -> ExitDecision: ...
```

### `scripts/copy_trade_sizing_sltp.py`

- Load the frozen registration and validate versions through
  `validate_versions`.
- Build signals once; build one immutable `PricePath` and one execution
  `PrintIndex` per cohort/delay run.
- Simulate sizing + exits; apply Conservative/Stress/Frictionless profiles.
- Select parameter pairs per month with `rolling_1m`/`expanding`; report
  `full_sample` only as an in-sample upper bound.
- Write `var/factors/copy_trade_sizing_sltp.json` and
  `docs/COPY_TRADE_SIZING_SLTP_RESULTS_2026-12-04.md`.
- No wall-clock reads except the git SHA; deterministic.

### `tests/data/test_copy_trade_sizing_sltp.py`

Required tests:

- sizing: fixed stake, fixed fraction, risk-to-stop, caps, invalid risk,
  no negative size, bankroll uses closed PnL only;
- trigger scan ignores the entry print and all prints at or before entry;
- stop/take directions for YES and NO tokens;
- stop/take/wallet priority on the same print;
- `trigger_limit` no-fill in a gap; `first_fill_past` fills at the worse print;
- partial fills and capacity;
- selection uses prior months only; min-trades fallback; full-sample label;
- unresolved/null settlement stays null and is excluded;
- deterministic rerun;
- no naked short and no complement exit;
- registration hash and one `sha256:` token in the note.

## 10. Acceptance

```bash
scripts/test_domains.sh --domain data
uv run pytest tests/data/test_copy_trade_sizing_sltp.py -q
uv run python scripts/copy_trade_sizing_sltp.py
scripts/test_domains.sh --all
```

Green `--all`, deterministic artifact, one canonical hash in the note, a
clean-context review, and a `trail check` before commit. Commit and push after
the gate.

## 11. Do not

- Place orders, use API keys, or add a live watcher to this repo.
- Claim Polymarket prediction-market CLOB has native stop-loss/take-profit.
- Use future prints, future settlement, future MFE/MAE, or full-sample
  parameters in a decision.
- Use the full-sample selection as the headline.
- Modify v2 or the price-band registration/artifacts.
- Write to `/root/FundedBetBacktesting/`; `var/` is the only generated state.
- Tune after seeing output; a change is a new registration.

## 12. Suggested order

1. Read this handoff and the two prior result notes.
2. Freeze the JSON/note/hash: cohorts, delays, sizing modes, stop/take grid,
   fill models, priority, selection windows, metrics.
3. Implement `sizing.py`, `exits.py` and their tests; run them before the
   runner.
4. Implement the runner; run the primary once.
5. Write the result note from the artifact; report every parameter pair and
   every fill model.
6. Clean-context review; fix blockers; run `--all`.
7. Commit, push, write the session master and trail learning.

## 13. Open questions for the owner

The defaults below are frozen unless you choose differently. Each question
states why it matters, the options, the default, and what changes if you pick a
different answer. Reply with the question numbers; no need to restate the
context.

### 13.1 Which sizing modes should v1 test?

**Why it matters.** The current copy sizes at `min($1,000, 5% of the copied
wallet’s fill)`. The loss decomposition shows the losing NO positions had larger
average cost than the winning NO positions, so sizing is not neutral: it changes
which trades dominate the PnL. Fixed stake, fixed fraction and risk-to-stop
answer three different questions:

- fixed stake: does the exit policy work per trade?
- fixed fraction: does compounding/equity sizing change the path?
- risk-to-stop: does equalising risk per trade fix the settlement tail?

`vol_scaled` is a fourth, different hypothesis: size down when the token’s
trailing price volatility is high. It needs a trailing window and a target-vol
parameter, and it can interact with the stop distance, so it is not a clean
addition to the first comparison.

**Options.**

- **A (default):** fixed stake, fixed fraction, risk-to-stop. Three sizing
  modes; no volatility model.
- **B:** A plus `vol_scaled` using trailing 60-minute realized price volatility
  from prints strictly before the signal, with a target-vol and a floor.
- **C:** only fixed stake and risk-to-stop; drop fixed fraction to keep the
  matrix smaller.

**What changes.** B adds a volatility estimator, a target/floor parameter, one
more result dimension, and tests for trailing-window leakage. C removes the
equity-compounding question but keeps the risk-per-trade comparison.

**Answer:** ______________________

### 13.2 On a tie, should the stop, the take, or the copied wallet’s sell win?

**Why it matters.** The trigger and a wallet sell can occur on the same print or
the same second. The priority changes stop/take hit rates and PnL, especially on
fast moves. It also encodes an assumption about what is live in the market: a
resting protective order fires intrabar; a copied sell is observed after the
wallet’s fill and then submitted.

**Options.**

- **A (default):** stop-loss → take-profit → wallet sell → settlement. Treats
  the protective exit as already live and is conservative on risk.
- **B:** wallet sell → stop-loss → take-profit → settlement. Treats the copied
  signal as the primary exit and the protective order as secondary.
- **C:** test A as primary and B as a robustness cut. More output, but it shows
  whether the conclusion depends on the tie rule.

**What changes.** A and B are one field in `ExitSpec`; C adds a second exit pass
for the same sizing/parameter matrix. The result note must state the rule; it is
not allowed to pick the tie rule after seeing PnL.

**Answer:** ______________________

### 13.3 Should v1 include trailing stops or partial take-profits?

**Why it matters.** A fixed stop/take is one exit level set at entry and is easy
to audit for leakage. A trailing stop depends on the high-water mark after
entry; a partial take-profit needs a position ledger, multiple exit tranches,
and more cash/cap accounting. Both can improve the path but also add parameters
and overfitting risk. The request was stop-loss/take-profit, not trailing or
scaled exits.

**Options.**

- **A (default):** fixed stop and fixed take, full exit only. No trailing, no
  partial take.
- **B:** add a trailing stop as a v1.1 variant with a trailing offset (e.g.,
  5/10/20%) from the high-water mark since entry.
- **C:** add partial take-profit (e.g., sell 50% at the first target, leave the
  rest for a second target or settlement).

**What changes.** B needs a path high-water scan and a trailing state machine;
C needs a position ledger and two exit events per position. Either is a new
registration, not an edit to v1.

**Answer:** ______________________

### 13.4 What is the pre-declared headline delay?

**Why it matters.** All seven delays (`0,1,5,10,15,20,30 s`) will be reported.
A single headline is still needed so the result is not chosen after seeing the
ladder. `0 s` is an upper bound: it still pays the next observed print, not the
copied wallet’s own price. `0 s` and `1 s` are identical because the tape is
second-granular. `30 s` is the most conservative point in the requested ladder,
but it is still optimistic because the copy must first observe the wallet’s
fill.

**Options.**

- **A (default):** no single headline. Report all seven; label `0 s` the upper
  bound and `30 s` the conservative reference. No delay is used to select the
  others.
- **B:** pre-declare `30 s` as the headline and use the rest as robustness.
- **C:** pre-declare `5 s` or `10 s` as the realistic latency and use the rest as
  robustness.

**What changes.** A is the least post-hoc; B/C require a justification before
the run, not after. The parameter selection is still per delay, so a headline
does not change the runs, only which table is read first.

**Answer:** ______________________

### 13.5 Should the 30 s / 1¢ band replication be included?

**Why it matters.** The price-band study found Cohort B positive only at 30 s,
and the best fixed band was 1¢. That 1¢ result is in-sample and carried by
2026-05. If the SL/TP study also applies a band, an improvement could come from
the band, the exits, or their interaction. Mixing them would not isolate the
exit policy.

**Options.**

- **A (default):** no band in the primary SL/TP study. Use the no-band copy so
  the exit policy is isolated.
- **B:** a clearly separate secondary run using the **rolling band selection**
  from the price-band study, point-in-time, not the in-sample 1¢ band. Report it
  side by side, never pooled.
- **C:** a descriptive secondary run with the fixed 1¢ band, labelled
  in-sample, for comparison only.

**What changes.** A keeps the matrix smaller and the causal question clean. B
adds a band dimension and a second selection layer; C is cheaper but cannot be
called a result.

**Answer:** ______________________

## 14. First action

Start at §4: freeze the registration and hash. Do not start the simulator until
the registration exists. Do not use the future.
