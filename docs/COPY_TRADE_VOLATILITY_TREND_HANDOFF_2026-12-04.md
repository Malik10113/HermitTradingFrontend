# Handoff — volatility/trend-aware exits + wallet-behavior replication (2026-12-04)

> **For an agent starting fresh.** This is a **backtest research** handoff. No
> live orders, no venue credentials, no fund movement. The repository remains
> research-only. Read this whole note, then start at §6 and §12.

## 1. One sentence

Replace the noisy “best stop/take pair from last month” selection with a
per-trade volatility- and trend-aware stop/take model, and add wallet-behavior
filters so the copy stops blindly replicating the first buy of every token.

## 2. What already exists

- Result note: `docs/COPY_TRADE_SIZING_SLTP_RESULTS_2026-12-04.md`.
- Fixed-grid study: `backend/data/copy_trade/sltp.py`,
  `scripts/copy_trade_sizing_sltp.py`, `backend/data/copy_trade/sizing.py`,
  `exits.py`, `selection.py`, `sltp_contracts.py`.
- Frozen registration:
  `docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json` and its note.
- Prior studies: `docs/COPY_TRADE_FEASIBILITY_RESULTS_2026-12-03.md`,
  `docs/COPY_TRADE_PRICE_BAND_RESULTS_2026-12-04.md`.
- Data: 15,582,910 event rows; `factor_data_version = 73c737dd…`; membership
  panel `044734f0…`; settlement SHA-256 recorded in the artifacts.

### What the fixed-grid study found

At 30 s Conservative, Cohort A is negative under every prior-month selection;
the best risk-to-stop cell is −$1,176. At 0/5/10 s the best cells are −$2,693 /
−$7,996 / −$7,573. The **gross PnL is already negative** before slippage:
−$1,869 / −$7,155 / −$6,772. Slippage is ~$800, roughly a tenth of the loss.

The fixed 5–50% grid is also geometrically wrong for a probability:

- at 50¢, a 5% stop is 2.5¢, smaller than a normal 15-minute move;
- at 98¢, a 5% stop is 4.9¢, while the entire remaining uncertainty is about
  1.4¢ — the stop can never trigger before settlement.

That is why the next design should use **probability variance**, not fixed
percentages.

## 3. Why this handoff exists — the wallet-behavior finding

A read-only signal-level diagnostic (284,938 Cohort A wallet buys, 142,676
wallet sells, 127 wallets) looked for the wallet’s next sell of the same token
after each buy. At 30 s:

| Class | Share of signals |
|---|---:|
| Wallet sold **before** the copy could enter (inside the delay) | 0.8% |
| Wallet sold **after** the copy entry (copy can mirror) | 46.9% |
| No wallet sell before the window end | 52.3% |

Among the copy’s **filled** positions, 7,082 of 10,796 (65.6%) were held to
settlement and only 3,714 were mirrored sells. The mirrored-sell subset made
**+$2,472**; the settlement subset lost **−$11,572**. The copy filled only
3.8% of signals; 263,899 signals were skipped as duplicate positions and 8,609
on the max-position cap. The mean absolute move from the wallet’s fill to the
copy’s entry at 30 s is **20.8% of price** (median 0, so a minority of signals
move a lot).

Conclusion: the wallet is **not** exiting most of these losers before the copy.
It holds them to settlement too. The copy’s loss comes from four differences:

1. **Entry price.** The copy is late; the wallet’s information is already in
   the price.
2. **Exit subset.** The wallet’s sell subset is the profitable part; the
   settlement subset is the drag. The copy’s filled book is biased toward the
   settlement subset.
3. **Position policy.** The copy takes only the first buy per `(wallet, token)`,
   cannot add to a winner, and a held position blocks later signals. The wallet
   can add, hedge, and hold a portfolio.
4. **Unmodeled exits.** A wallet exit via the complement token or a merge/redeem
   is not treated as an exit; the copy holds to settlement.

So a better stop alone is not enough. The next study needs **entry filters**
(chase, wallet-sold, trend, volatility regime) and a **position policy** review,
plus the volatility-adaptive stop/take geometry.

## 4. Research basis

### Prediction-market volatility is structural

A binary contract’s remaining variance budget is `p(1-p)`, maximised at 50¢ and
collapsing near 0/1. The 2026 structural paper (Xi, Moallemi, Pai & Wang,
arXiv:2607.08199) models one-step conditional variance as:

```
h² = p(1-p)/τ  +  K · ν(V) · s²/4
     └ deadline ┘   └ order-flow ┘
```

where `p` is the price, `τ` time to resolution, `s` the bid-ask spread, `V`
volume, and `K` one scale parameter. The paper finds the structural
specification beats plain GARCH(1,1) out of sample, that volatility is highest
near 50¢ and rises near resolution, and that **sports contracts are more
event-concentrated and jump-like** than economics contracts. Earlier work
(Archak & Ipeirotis 2010; Majumder et al. 2009) reaches the same qualitative
conclusion: volatility depends on the price level and time to expiration.

### Adaptive exits are conditional, not universally better

- Kaminski & Lo (2014), *When do stop-loss rules stop losses?*: under a random
  walk the “stopping premium” is negative; under momentum it can be positive;
  under mean reversion stops can hurt.
- Kang (2026), JRFM 19(8):554: ATR-based TP/SL improvements are **conditional**
  on the entry model and regime; they reinforce a well-specified entry, they do
  not rescue a weak one.
- Clare et al. (2013): popular stop-loss rules added little to an S&P trend
  rule; “a change of trend is the best stop loss.”

### The robust part: volatility-scaled sizing

Time-series momentum research (Moskowitz/Ooi/Pedersen; Barroso & Santa-Clara;
Daniel & Moskowitz) shows that scaling position size inversely to volatility
improves risk-adjusted returns and cuts tail risk. The risk-to-stop formula
already does this if the stop distance is proportional to forecast volatility:

```
shares = risk_budget / (entry - stop)
```

Sources:

- <https://arxiv.org/abs/2607.08199> — structural prediction-market volatility.
- <https://ipeirotis.org/wp-content/uploads/2012/01/ec2009.pdf> — Archak &
  Ipeirotis, *Modeling Volatility in Prediction Markets*.
- <https://pmc.ncbi.nlm.nih.gov/articles/PMC2630077/> — Majumder et al., price
  dynamics in political prediction markets.
- <https://www.sciencedirect.com/science/article/pii/S138641811300030X> —
  Kaminski & Lo, *When do stop-loss rules stop losses?*
- <https://doi.org/10.3390/jrfm19080554> — Kang (2026), ATR-based TP/SL.
- <https://www.mdpi.com/1911-8074/11/3/56> — ATR stop/take comparison.
- <https://www.assymetrix.com/learn/volatility-in-prediction-markets> —
  practitioner summary of the structural model (log-odds, p(1-p), spreads).
- <https://blog.quantinsti.com/average-true-range-atr> — ATR/chandelier and
  risk-based position sizing.

## 5. Frozen design to write before the implementation

Create a **new** registration, never an edit of the fixed-grid one:

- `docs/copy_trade_volatility_trend_preregistration_2026-12-04.json`
- `docs/COPY_TRADE_VOLATILITY_TREND_PREREGISTRATION_2026-12-04.md`
- canonical hash over the JSON (sorted keys, no spaces) in the note.

Freeze at least:

### 5.1 Cohorts, delays, profiles

- Cohort A: frozen Experiment C `consistency_primary`, same 7-day-delayed
  windows and gap overrides.
- Cohort B: the five fixed wallets, same window, labelled **“hindsight set, not
  a tradeable selector.”**
- Delays: `0, 1, 5, 10, 15, 20, 30` seconds.
- Profiles: `frictionless`, `conservative`, `stress`. Fees are `null`, never 0.
- Fill models: `trigger_limit` and `first_fill_past`, same priority
  (stop → take → wallet sell → settlement).

### 5.2 Volatility model

Work in log-odds for the realised component and in probability points for the
structural component. For a signal at `t`, with `p = signal_price`:

```
L = log(p / (1-p))
σ_L = EWMA(ΔL, λ=0.94) over a 60-minute trailing window   # per √minute
σ_realized(H) = σ_L · sqrt(H) · p(1-p)
σ_deadline(H) = sqrt(p(1-p) · min(H, τ) / τ)
σ_orderflow(H) = sqrt(K · ν(V) · s²/4 · H/60)             # only if s exists
σ_H = sqrt(σ_realized² + σ_deadline² + σ_orderflow²)
```

- `H` = 15 minutes primary; 5 and 30 as sensitivity.
- `τ` from the market resolution timestamp or the sports lifecycle
  (`end-regular-time`); missing `τ` disables the deadline term and is recorded.
- `s` from L2 snapshots if available; otherwise the order-flow term is omitted
  and recorded. **Never invent a spread.** A documented proxy (Roll implied
  spread or effective spread from consecutive prints) is allowed only if it is
  written into the registration.
- `ν(V)` ∈ {`log(1+V)`, `sqrt(V)`}; `K` estimated on prior months only, or set
  to a conservative constant from a training window.
- All inputs are strictly before the signal; no print at or after the signal
  timestamp.

### 5.3 Stop and take

```
d_stop = clamp(k_s · σ_H, tick, c_max · p(1-p))
d_take = r · d_stop
stop   = clamp(p_entry - d_stop, tick, 1-tick)
take   = clamp(p_entry + d_take, tick, 1-tick)
```

- `k_s` = 2.0 primary; 1.5 / 2.5 / 3.0 sensitivity.
- `r` = 2.0 primary; 1.5 / 3.0 sensitivity.
- `c_max` = 1.0: a stop can never be wider than the remaining variance budget.
- Levels fixed at entry. Trailing stops are a **v1.1 separate registration**.
- No partial take-profit in v1.

### 5.4 Trend, chase and regime gates

```
trend_z = (EMA_5m(L) - EMA_30m(L)) / (σ_L · sqrt(30))
chase_z = (p_now - p_signal) / σ_H
```

- Skip a long entry if `chase_z > 1.5` (1.0 / 2.0 sensitivity): the copy is
  buying after the move.
- Skip if `trend_z < -1` (0 / -0.5 sensitivity): the token’s own trend is
  strongly against the position.
- Skip if `σ_H` is above the trailing 30-day 90th percentile: event-jump
  regime where stops gap.
- These are **entry filters**, not stop multipliers. They are the part most
  likely to change the sign, because the current loss is negative before costs.

### 5.5 Wallet-behavior filters

For each signal, use only wallet trades strictly **before** the copy decision:

- Skip if the wallet already sold the same token after its buy (the copy would
  be entering after the wallet left). The diagnostic says this is small at
  30 s (0.8%), but it is cheap to enforce.
- Detect a wallet exit via the **complement token** or a merge/redeem. v1
  records it as `complement_exit_unmodeled` and does **not** treat it as an
  exit; a later registration may model it.
- Record whether the wallet **added** to the position after the first buy. The
  copy cannot add in v1; this is a diagnostic, not a filter, until the position
  policy is settled.

### 5.6 Position policy (open question — see §13.5)

The current permanent one-position-per-`(wallet, token)` rule biases the copy
toward the no-sell/settlement subset. The next study must test at least:

- **A (default):** one position per token at a time; allow **re-entry after the
  position closes**; no simultaneous pyramiding.
- **B:** allow one add-on up to a pre-registered cap, mirroring the wallet’s
  add-on size.
- **C:** keep the current permanent block (baseline for comparison).

A change here is a new registration, not an edit.

### 5.7 Selection and evaluation

- No monthly “best pair” selection. The stop/take is computed per trade.
- Only `K` and the volatility percentile are estimated, on **prior months
  only** (expanding window). No full-sample tuning.
- Report all seven delays, both cohorts, all three profiles, both fill models.
- Ablations: wallet-only; fixed grid (current); volatility stops without gates;
  volatility + chase; volatility + chase + trend + regime; position-policy
  variants.
- Metrics: net/gross/slippage, exit-reason mix, stop/take hit rates, holding
  time, position size and risk, max drawdown, top-wallet and top-month
  concentration, skip rates per gate, and the wallet-behavior class mix.

## 6. First implementation atom — wallet-behavior diagnostic

Before any new stop model, reproduce the classification in §3 as a committed,
tested analysis:

- For each signal: first wallet sell in `(signal_ts, signal_ts + delay]`
  (`sold_before_entry` proxy), first sell after the delay but before
  `window_end` (`sold_after_entry`), no sell before `window_end` (`no_sell`).
- For each **filled** position: settlement vs mirrored sell vs unresolved, with
  PnL by class (join the fixed-grid artifact or recompute from the engine).
- Record the mean/median delay move from signal price to entry price.
- Add a test with synthetic buys/sells covering each class.
- Output a small table by cohort/delay; no per-trade dump.

This is read-only analysis; it must not change the frozen fixed-grid study.

## 7. Implementation contract

Create these files; keep pure logic out of the runner.

### `backend/data/copy_trade/volatility.py`

```python
@dataclass(frozen=True)
class VolatilitySpec:
    horizon_seconds: int
    window_seconds: int
    ewma_lambda: float
    order_flow_k: float | None
    use_spread: bool

@dataclass(frozen=True)
class VolatilityEstimate:
    sigma_price: float
    sigma_logit: float
    realized_component: float
    deadline_component: float
    order_flow_component: float | None
    observations: int
    reason: str | None          # missing_tau | missing_spread | insufficient_history

def estimate_volatility(
    *,
    times, prices, signal_ts: int, price: float,
    tau_seconds: int | None, spread: float | None,
    volume_usd: float | None, spec: VolatilitySpec,
) -> VolatilityEstimate: ...
```

### `backend/data/copy_trade/adaptive.py`

```python
@dataclass(frozen=True)
class AdaptiveSpec:
    stop_multiple: float
    reward_risk: float
    max_stop_fraction: float
    chase_threshold: float
    trend_threshold: float
    vol_percentile: float | None

@dataclass(frozen=True)
class AdaptiveLevels:
    stop_price: float
    take_price: float
    stop_distance: float
    take_distance: float
    sigma_price: float
    trend_z: float
    chase_z: float
    skip_reason: str | None    # chase | trend | vol_regime | invalid_levels

def compute_levels(
    *, entry_price: float, estimate: VolatilityEstimate,
    trend_z: float, chase_z: float, spec: AdaptiveSpec,
) -> AdaptiveLevels: ...
```

### `backend/data/copy_trade/wallet_behavior.py`

```python
@dataclass(frozen=True)
class WalletBehavior:
    kind: str                  # sold_before_entry | sold_after_entry | no_sell | complement_exit | added
    sell_ts: int | None
    sell_price: float | None
    added_after_first_buy: bool
    reason: str | None

def classify_wallet_behavior(
    *, buys, sells, wallet: str, token_id: int,
    signal_ts: int, decision_ts: int, window_end: int,
    complement_token_id: int | None,
) -> WalletBehavior: ...
```

### `backend/data/copy_trade/sltp.py`

Extend the engine with an adaptive-level path and gate counters. Keep the
fixed-grid path intact for the ablation. Do not change the frozen contract
signatures of `sizing.size_position` / `exits.scan_exit`; adapt them only if a
new registration explicitly freezes the change.

### `scripts/copy_trade_volatility_trend.py`

- Load the new registration and validate versions through the existing base
  runner.
- Build signals and one immutable `PricePath`/`PrintIndex` per cohort.
- Compute volatility, levels, gates, and wallet behavior at signal time.
- Run cohorts × delays × sizing × profiles × ablations.
- Write `var/factors/copy_trade_volatility_trend.json` and the generated note
  source. No wall-clock reads except the git SHA; deterministic.
- Add the runner and test to the `data` mapping in `scripts/test_domains.sh`.

### Tests

- `tests/data/test_copy_trade_volatility.py`
- `tests/data/test_copy_trade_adaptive.py`
- `tests/data/test_copy_trade_wallet_behavior.py`
- `tests/data/test_copy_trade_volatility_trend.py`

## 8. No-leakage checklist (release blocker)

1. Volatility, trend, spread, volume and `τ` use only prints strictly before
   the signal.
2. Stop/take levels are fixed at the entry fill; no future high/low,
   settlement, MFE or MAE in the decision.
3. The trigger scan starts strictly after the entry fill.
4. `K` and the volatility percentile use only prior months.
5. Wallet behavior uses only trades strictly before the copy decision; a wallet
   sell after the copy entry is an exit, never a filter.
6. MFE/MAE are evaluation-only.
7. Missing `τ` or spread is explicit (`reason`), never replaced by a nominal
   duration or an invented spread.

## 9. Required tests

- Volatility: `p(1-p)` peaks at 0.5; deadline term rises as `τ` shrinks; log-odds
  near 0/1; missing `τ`/spread fallback; no future prints; deterministic.
- Adaptive: stop/take geometry at 0.50 / 0.90 / 0.98; clamp; stop never wider
  than `p(1-p)`; chase/trend/regime gates; no negative or zero size.
- Wallet behavior: sold before/after entry; no sell; complement exit; add-on;
  no future sells.
- Integration: adaptive vs fixed grid vs wallet-only; re-entry policy; partial
  fills; unresolved excluded; no naked short and no complement exit; deterministic
  artifact; registration hash and exactly one `sha256:` token in the note.
- A synthetic fixture must show the fixed 5% stop is too tight at 0.50 and too
  wide at 0.98, while the volatility stop is consistent.

## 10. Acceptance

```bash
scripts/test_domains.sh --domain data
uv run pytest tests/data/test_copy_trade_volatility.py \
  tests/data/test_copy_trade_adaptive.py \
  tests/data/test_copy_trade_wallet_behavior.py \
  tests/data/test_copy_trade_volatility_trend.py -q
uv run python scripts/copy_trade_volatility_trend.py
scripts/test_domains.sh --all
```

Green `--all`, deterministic artifact, one canonical hash in the note, a
clean-context review, and `trail check` before commit. Commit and push after the
gate.

## 11. Do not

- Place orders, use API keys, or add a live watcher.
- Use future prints, settlement, MFE/MAE, or full-sample parameters in a
  decision.
- Use full-sample selection as the headline.
- Modify the fixed-grid registration or its artifacts.
- Invent a spread, a `τ`, or a nominal match duration.
- Claim profitability, significance, effectiveness or tradeability.
- Write to `/root/FundedBetBacktesting/`; `var/` is the only generated state.

## 12. Suggested order

1. Read this handoff, the result note, and the fixed-grid handoff.
2. Reproduce the wallet-behavior diagnostic (§6) and commit it.
3. Freeze the new registration JSON/note/hash.
4. Implement `volatility.py`, `adaptive.py` and their tests; run them before the
   runner.
5. Implement `wallet_behavior.py` and its tests.
6. Extend the engine/runner; run the ablations once.
7. Write the result note from the artifact; report every ablation and delay.
8. Clean-context review; fix blockers; `--all`.
9. Commit, push, write the session master and trail learning.

## 13. Open questions for the owner

Defaults are frozen unless the owner chooses otherwise. Reply with the question
numbers.

### 13.1 Holding horizon `H`

- **A (default):** 15 minutes; 5 and 30 as sensitivity.
- **B:** 5 minutes (shorter, tighter stops, more turnover).
- **C:** 30 minutes (wider, fewer exits).

### 13.2 Stop multiple `k_s`

- **A (default):** 2.0; 1.5 / 2.5 / 3.0 sensitivity.
- **B:** 1.5 (tighter; more stop-outs).
- **C:** 2.5 (wider; fewer stop-outs, larger losses).

### 13.3 Reward:risk `r`

- **A (default):** 2.0; 1.5 / 3.0 sensitivity.
- **B:** 1.5 (higher hit rate, smaller wins).
- **C:** 3.0 (lower hit rate, larger wins).

### 13.4 Gate thresholds

- **A (default):** chase 1.5σ, trend −1, vol 90th percentile.
- **B:** looser (chase 2.0σ, trend −0.5, vol 95th): fewer skips.
- **C:** tighter (chase 1.0σ, trend −1.5, vol 80th): more skips.

### 13.5 Position policy — the most important choice

- **A (default):** one position per token at a time; allow re-entry after close;
  no simultaneous pyramiding.
- **B:** allow one add-on up to a pre-registered cap, mirroring the wallet’s
  add-on size.
- **C:** keep the current permanent block (baseline only).

### 13.6 Wallet-sell replication

- **A (default):** full exit at the first eligible wallet sell (current).
- **B:** proportional partial exit, mirroring the wallet’s sold fraction; needs
  the wallet’s position size and a position ledger.
- **C:** full exit plus a second exit if the wallet sells again.

### 13.7 Complement / merge exits

- **A (default):** detect and record `complement_exit_unmodeled`; do not treat
  it as an exit in v1.
- **B:** treat a complement buy as a synthetic exit at the observed complement
  price.
- **C:** model merge/redeem at $1 when both sides are held.

### 13.8 Spread / L2 data

- **A (default):** use L2 if coverage is sufficient; otherwise omit the
  order-flow term and record `missing_spread`.
- **B:** use a documented Roll implied-spread proxy from prints.
- **C:** drop the order-flow term entirely in v1.

### 13.9 Trailing stops

- **A (default):** no trailing in v1; separate v1.1 registration.
- **B:** add a chandelier trail (`max(previous stop, high since entry − k_s·σ_t)`)
  as a v1 variant.

### 13.10 Cohort B

- **A (default):** report separately with the hindsight label; never pool with
  Cohort A.

## 14. First action

Start at §6: reproduce the wallet-behavior diagnostic, then freeze the
registration at §5. Do not write the adaptive simulator before the registration
exists. Do not use the future.
