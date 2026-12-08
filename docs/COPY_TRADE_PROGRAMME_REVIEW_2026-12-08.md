# Copy-trade programme — comprehensive review (2026-12-08)

> Written for an external reviewer with no prior context. It states what was
> built, what was measured, what holds up, what does not, and where the
> evidence is too weak to decide. **Nothing here is a profitability,
> significance, effectiveness or tradeability claim.** No order was placed, no
> venue credential was used and no fund moved.

## 1. Executive verdict

**Engineering: works.** The copy-trade research line is a deterministic,
pre-registered, test-covered simulation pipeline. Every stage has a frozen
registration hash, a pinned data version, a generated artifact, a note rendered
from that artifact, and offline tests. Re-runs are byte-identical.

**Evidence: no demonstrated net edge.** The consistency cohort fails its
feasibility gate; entry filters do not survive a grid-wide correction; holding
to settlement is the least-negative exit at every delay; stop-losses reduce
drawdown but do not produce a robust net gain; a learned return model has
negative out-of-sample R²; and the fractional-Kelly/risk-overlay sizer is
negative at four of six delay groups and never beats fixed sizing.
The strongest descriptive signal — post-signal wallet reductions separate
winners from losers — is an **exit** signal, not an entry filter, and does not
beat holding after execution.

**Most important caveat:** the tape does not record conversions, merges or
transfers, and 68.6 % of `(wallet, token)` pairs sell more tokens than the tape
records them buying. Any position-based PnL is biased for affected wallets.
This is upstream of every copy-trade result and is the first thing an external
reviewer should assess.

## 2. Scope, constraints and non-claims

- Single-user research instrument; read-only sibling data at
  `/root/FundedBetBacktesting/data`; generated state under `var/`.
- Polymarket binary contracts priced 0–1; no live trading, no venue
  credentials, no account management.
- Fees are **not available** in the tape. Every net figure is
  `net_pnl_excl_fees`; no fee is assumed zero.
- Open positions are never marked; equity is realised only.
- Cohort B is a **hindsight** five-wallet set, never pooled with Cohort A.
- The tape stops on **2026-10-05**; late-2026 matches have no in-play fills.
- No profitability, significance, effectiveness or tradeability claim is made
  anywhere. The program reports historical simulation output.

## 3. Data and provenance

### 3.1 Sources

| Dataset | Role |
|---|---|
| `polymarket/football/football_moneyline_tape.parquet` | 7,791,455 fills; YES-normalised; one row per fill |
| `polymarket/sii/markets.parquet` | condition, slug, token1/token2, end date, outcome prices |
| `results/polymarket_markets.parquet` | settlement/resolution results |
| `results/polymarket_events.parquet` | match spine (match_key, league, date, teams) |
| `var/lifecycle/match_lifecycle.parquet` | ESPN `keyEvents` kickoff / end-regular-time wallclock |
| `var/settlement/settlement.parquet` | derived YES/NO settlement per condition |
| `var/factors/trader_tape_events.parquet` | derived 2× fill event frame, 15,582,910 rows |

### 3.2 Versions used throughout

| Item | Value |
|---|---|
| Factor/event-frame version | `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2` |
| Membership/panel version | `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a` |
| Settlement version | `sha256:3e424f2d9fa0e4b83c0889004396f17c7ace4f59889fc84ef68ce9743fd36aa9` |
| Stage 1 trade rows | 85,057 rows, `sha256:d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1` |
| Event-frame file | `sha256:9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1` |

The membership and factor versions are **different namespaces**, not stale
copies: the panel uses `walk_forward_cohorts_v3` over tape/settlement/lifecycle/
results/markets, while the factor version uses `trader_factors_v2` over the
event-frame inputs. The Stage 1 registration pins the panel version
`044734f0…`; a runner that compared it to `73c737dd…` would reject the frozen
cohort on every run. That false-staleness bug was fixed and is documented in
`docs/SESSION_MASTER_2026-12-06_MEMBERSHIP_PROVENANCE.md`.

### 3.3 Known data defects and gaps

1. **Missing acquisition ledger (critical).** 68.6 % of `(wallet, token)` pairs
   sell more tokens than the tape records them buying; 30,084 forward fills
   carry unmatched sell quantity. The tape has no conversion, merge, transfer
   or CTF record; `neg_risk=1` for all 5,781 conditions. Position-based PnL is
   therefore biased low for affected wallets. The P0A reconciliation (2026-12-01)
   made the exposure explicit rather than booking an invented acquisition:
   3,622,175 pairs, 2,235,128 no-buy, ≈323,097 both-legs-naked; 2,314,326 naked
   sells excluded from the factor panel.
2. **123 resolved-but-unsettled conditions** (2.13 % of markets, $324.9k
   notional). P0A found **no settlement-mapping gap**: 17,032 conditions,
   15,316 settled, 1,716 unsettled, 0 closed-but-unsettled.
3. **Lifecycle unknowns.** 80 matches remain `phase = unknown` (26 unmatched
   ESPN events, 53 summaries without kickoff/end wallclock, 1 missing summary);
   1.87 % of rows / 81 tape matches. No nominal 90-minute duration is ever
   substituted.
4. **No scheduled end per signal.** `time_to_scheduled_end_s` is null for all
   85,057 Stage 1 rows (`time_to_scheduled_end_reason = no_scheduled_end_source`).
   Any horizon-based risk model must use a fixed assumption and say so.
5. **Tape ends 2026-10-05.** 50 late-2026 matches have no in-play fills.
6. **No fees.** No fee/rebate column; Book has no L2 coverage and resolves to
   Conservative with `no_book_coverage`.

## 4. Simulation model

- One Nautilus `BinaryOption` per outcome token; prices are 0–1 probabilities.
- Explicit intents: open long = BUY token; close long = SELL token; open short
  YES = BUY NO; close short = SELL NO. Buying NO is **not** an exit for YES.
  No naked short is ever simulated.
- Orders are market orders: buys walk asks, sells walk bids and are
  fill-and-kill; default fill timing is the next bar's open. Prints are walked
  up to a 10-print cap inside a 60-minute window.
- Caps: max position 5 % of bankroll, signal notional 5 % of the copied fill
  (removed only in the later sizing studies), token 5,000 USD, market 10,000
  USD, total open cost 50,000 USD, 100 concurrent positions, cash floor 0.
- Exit priority: stop → take → copied-wallet sell → settlement. A wallet sell
  before the copy's entry is not an exit. No trigger and no wallet sell means
  hold to settlement.
- Fill models: `wallet_only` (no protective level), `trigger_limit` (resting
  limit; a stop that gaps through is `limit_unfilled` and holds), and
  `first_fill_past` (marketable; fills at the first print past the level).
- Execution profiles: Frictionless, Optimistic, Conservative, Stress, Book.
  Book falls back to Conservative, never Frictionless. The research line uses
  Conservative unless stated.
- Settlement is 0 or 1 from the mapped results; an unresolved exit books zero
  net and is counted, never zeroed.

## 5. Method discipline

- **Pre-registration first.** Every study has a JSON registration written and
  hashed before the run; the runner pins the canonical hash and refuses a
  changed document. A changed grid, delay, sizing, exit or metric set is a new
  registration, never an edit.
- **Cohorts.** A = frozen Experiment C `consistency_primary` top-20 per decision
  month, point-in-time. B = five fixed wallets chosen after the fact; labelled
  hindsight and never pooled.
- **Delays.** 0, 1, 5, 10, 15, 20, 30 seconds. The tape timestamp is whole
  seconds, so 0 s and 1 s are identical.
- **Common entries.** Exit/sizing policies change occupancy, so comparisons use
  the intersection of signals entered by every policy at the same cohort and
  delay. All-entry numbers are reported separately.
- **Out-of-sample.** Model studies fit on strictly prior decision months and
  replay only later months, starting fresh with 100,000 USD.
- **Determinism.** Atomic writes under `var/`; artifacts and notes are
  byte-identical on rerun. Test groups: `entry-filters`, `portfolio`,
  `entry-filter-grid`, `stop-policy`, `sizing-model`, `risk-sizer`; `--all` is
  the pre-push gate.

## 6. Stage-by-stage findings

### S0 — Data reconciliation (2026-12-01)

The conversion/naked-sell question cannot be booked from the tape. Exposure is
now explicit (naked tokens/USD/share, no-buy counts, both-legs-naked pairs,
`cause=unknown`). The 123 resolved-but-unsettled conditions are not a mapping
gap. Phase `unknown` remains explicit. This is the foundation caveat for every
later result.

### S1 — Copy-trade feasibility (2026-12-03)

- Cohort A: 284,938 signals, 10,636 filled, 1,579 missed, 261,442 skipped as
  duplicate position, 10,888 skipped by max concurrency, 393 below the $0.01
  minimum, 2,079 missed closes, 101 unresolved.
- Gate: **`not_feasible_under_assumptions`** for Cohort A and B.
  `net_positive_conservative` and `net_positive_stress` both fail; capacity,
  wallet concentration, month concentration, enough months and enough signals
  pass.
- Drop-largest-month mean monthly net ROI: **−0.0019**.
- The membership panel and current tape have different version namespaces; that
  difference is recorded, not hidden.

**Verdict:** the consistency cohort does not pass the frozen feasibility gate.
That gate was a scoping result, not a prohibition; later stages tested whether
exits, filters or sizing could change it, and none did.

### S1b — Entry attribution and price bands (2026-12-04)

- Entry-price deterioration is **not monotone** with outcome: settlement win
  rate rises across deciles while PnL does not. Late entry alone does not
  explain the loss.
- Price-band filters do not rescue Cohort A: every rolling, expanding and
  full-sample result is negative at every delay.
- Cohort B's rolling result is positive only at 30 s (+1,880.49) and is carried
  by one month (`2026-05`, +7,560.37, larger than the total). Full-sample
  positives are in-sample.
- `time_to_scheduled_end_s` is null on every row; no nominal duration is used.

**Verdict:** no entry-band edge; the only positive cohort-B cell is a
single-month, hindsight artifact.

### S2 — Sizing and stop/take grid (2026-12-04)

- Full grid: 4 stops × 5 takes × 7 delays × 3 sizing modes × 2 fill models.
- At 30 s, `fixed_stake` / `first_fill_past`:
  - `rolling_1m`: −2,422.51 USD (11,498 closed)
  - `expanding`: −5,533.89 USD (11,321 closed)
  - `full_sample`: +120.58 USD, labelled `in_sample_upper_bound_only`
- `risk_to_stop` / `first_fill_past` at 30 s: rolling −1,175.80, expanding
  −1,974.92, full-sample +485.79 (in-sample only).
- `trigger_limit` is more negative than `first_fill_past` in the selected cells.
- `risk_to_stop` with `wallet_only` is `invalid_risk` (no stop).

**Verdict:** no stop/take pair is robust out of sample; the positive cells are
in-sample upper bounds. The later stop-only study isolates the drawdown effect.

### S2b — Wallet inventory (2026-12-05)

- The loss sits where the wallet never reduced. Cohort A at 30 s:
  - reduced/closed/reversed: **+$5,640.57**
  - added/held/hedged: **−$13,231.82**
  - total: −$7,591.25
- `reduced` wins only 40 % of trades but makes +$3,088.73 because wallet-sell
  exits are profitable; `added` wins 56 % and loses −$7,103.22 because every
  exit is a settlement.
- The 50–99 % reduction bucket is negative; threshold and sizing matter.
- This is a **post-signal exit signal**, not an entry filter.

**Verdict:** strongest descriptive signal in the program, but not tradeable as
an entry rule and not yet an exit policy that beats holding.

### S3 — Entry filters (2026-12-06)

- One family at a time: price bands and point-in-time wallet ROI; 42 cells
  (family × cohort × delay × mode), 231 spec tests (154 evaluable; 77 cohort-B
  nulls).
- Within-cell Holm: only two expanding survivors at 10 s
  (`p000_010` p_adj 0.017171; `p090_100` p_adj 0.018945).
- Grid-wide follow-up: Holm over 154 evaluable tests gives **0.440716** and
  **0.575916**; BH q **0.194498**; zero rejections. Cell-minima sensitivity also
  rejects nothing.
- Condition-hash holdout: both keep the sign but collapse; paired means
  73.34 / 260.85 USD/month vs 905.32 / 1,028.06 full-sample; raw p 0.7776 /
  0.2931; within-cell Holm 1.0 → `sign_only`.

**Verdict:** no entry filter survives the grid-wide correction or the held-out
market check.

### S4 — Exit-policy comparison (2026-12-05)

Common entries, Cohort A at 30 s:

| Policy | Net USD |
|---|---:|
| `any_sell_full` | −3,260.28 |
| `reduce_50_full` | −729.49 |
| `reduce_50_proportional` | −878.14 |
| `reduce_100_full` | −1,697.96 |
| `hold_to_settlement` | **−257.01** |

Holding is least negative at **every** delay in both cohorts. Every 50 %/100 %
policy is less negative than any-sell, but none beats holding. The 50–99 %
trigger bucket is not a clean signal.

**Verdict:** mirrored exits improve on any-sell but do not beat holding; no
exit policy is a strategy.

### S4b — Portfolio reporting (2026-12-06)

Cohort A `fixed_stake` on the frozen matrix: final equity **92,962.22 USD**
(−7.04 % of base), max drawdown **9,070.19 USD** (9.07 % of base, 8.90 % of
peak), peak utilisation 11.12 %, time-weighted mean 0.90 %, peak concurrency
100. Cohort B `fixed_stake` (hindsight): 100,910.75 USD (+0.91 %), drawdown
5,837.86 USD. Fees null; equity realised only.

**Verdict:** the portfolio diagnostic confirms the negative realised path and
adds drawdown/utilisation; it does not create an edge.

### S4c — Volatility/trend adaptive exits (2026-12-04)

Adaptive stop/take geometry with chase/trend/volatility gates was tested on
both cohorts. At 30 s, the representative fixed-grid ablation is −1,778.76 USD
for Cohort A; the adaptive full-gates ablation is **−9,198.32 USD**. Cohort B is
+1,088.32 vs +877.18. No adaptive cell is a headline; trend is unavailable on
15,407 Cohort A signals and treated as neutral.

**Verdict:** adaptive exits do not improve on the fixed grid here; complexity
made Cohort A worse.

### S5 — Stop-only policies and v2 sizing (2026-12-06)

- Eight stop-only policies (two wallet anchors × no stop / 5 / 10 / 20 %),
  `first_fill_past`, Conservative, fixed stake, common entries.
- Cohort A 30 s `first_sell`: −4,568.17 / DD 9,116.13 becomes
  −2,796.23 / 3,137.01 at 5 %, −3,714.24 / 5,846.95 at 10 %,
  −2,993.72 / 5,267.72 at 20 %.
- `hold` 30 s: −888.32 / 7,988.06; with a 20 % stop −984.16 / 5,119.39.
- At 10 s the first-sell stops are roughly net-neutral while cutting drawdown.
- v2 added `risk_to_stop` and the full §7 metric set. The frozen 5 %
  signal-notional cap binds: average position ~19.19 USD and average realised
  risk ~0.96 USD, not the intended 500 USD. Risk vs fixed at 30 s:
  +101.53 / −280.38 / −280.36 USD for 5/10/20 %. At 10 s risk is materially
  worse (`first_sell` 5 % −9,461.50 vs −7,563.24 fixed).

**Verdict:** stops reduce realised drawdown and can reduce the mirrored-sell
net loss at 30 s, but they are a risk control, not an edge. `risk_to_stop` is
mostly neutralised by the caps.

### S6 — Expanding-window ridge sizing model (2026-12-07)

- Target: per-dollar trade return `net / entry_cost`, winsorised 1/99.
- Ten point-in-time features: trailing 60-minute sigma, token volume,
  size-to-volume, time-to-scheduled-end (null → missing flag), logit price,
  wallet ROI, wallet Brier, prior buys, two missing flags.
- Monthly refits on strictly prior months; 0.5–5 % bankroll fraction from the
  prediction; signal cap removed.
- Out-of-sample R²: **−0.0090** at 10 s, **−0.0115** at 30 s (worse than the
  training mean). Returns: model +8.88 % / −2.36 % vs fixed stake +14.71 % /
  +27.93 %; fixed fraction +12.15 % / +9.42 %.
- Cap removal raised average position from ~19 to 394–569 USD and turnover from
  ~1.7× to 7.8–9.1×.

**Verdict:** the model has no out-of-sample return signal; learned sizing
underperforms simple fixed sizing.

### S7 — Two-stage risk sizer (2026-12-07)

Stage 1: wallet-calibrated win probability `q` in the same price bucket,
smoothed two levels (wallet → pool with k=20, pool → price with alpha=10);
0.25× Kelly; skip if `q <= price`. Stage 2: volatility × liquidity overlay at a
fixed 60-minute horizon (no scheduled end exists), prior-month medians, final
fraction 0–5 % of bankroll. Signal cap removed.

Full delay stack (0/1, 5, 10, 15, 20, 30 s), returns:

| Delay | Fixed 1k | Fixed 2 % | Kelly | Kelly + overlay | Vol-only |
|---:|---:|---:|---:|---:|---:|
| 0/1 s | +28.69 % | +23.34 % | +6.84 % | −14.82 % | +7.26 % |
| 5 s | +17.37 % | +3.13 % | −17.67 % | −30.89 % | +1.07 % |
| 10 s | +14.71 % | +12.15 % | −1.29 % | −15.14 % | +11.70 % |
| 15 s | +19.20 % | +29.89 % | +24.71 % | +3.96 % | +19.71 % |
| 20 s | +28.56 % | +29.54 % | +25.73 % | +14.86 % | +20.78 % |
| 30 s | +27.93 % | +9.42 % | −2.80 % | −30.75 % | +16.16 % |

Kelly-only changes sign by delay; the overlay is negative at four delays and
never has the smallest drawdown. Fixed sizing is positive at every delay, and
a fixed-sizing arm has the smallest drawdown at each delay; vol-only is also
positive at every delay but with larger drawdowns.

**20 s is not a stable outlier.** Fixed 1k monthly net:
`[+7,907, +20,339, +9,538, −643, −6,475, −2,110]`; mean +4,759, sd ~9,778,
t ≈ 1.19, 3/6 positive, top month 43.3 % of absolute net. A bootstrap over the
six months gives a 95 % interval of roughly **−1,895 to +12,270** (fixed 2 %:
−2,784 to +12,630). The 15–30 s region is similar; selecting the best of seven
correlated delays is a multiple-comparison problem.

**Verdict:** no stable sizing edge; the risk overlay cannot rescue a
negative-edge baseline.

## 7. Cross-cutting findings

### 7.1 Delay and window sensitivity

The arm ordering changes with delay. 0/1 s, 15 s and 20 s can look good while
5 s and 30 s look bad; a two-delay study would have reported the wrong sign for
some delays. Six out-of-sample months on one tape are not enough to separate a
delay effect from window luck.

### 7.2 Multiplicity across the program

The program has tested dozens of cells: 42 entry-filter cells, 20 stop/take
pairs × 7 delays × 3 sizing modes × 2 fill models, 5 exit policies × 7 delays,
8 stop policies, 14 sizing policies, 7 delays × 5 arms for the risk sizer.
Within-study corrections exist for the entry filters; there is no program-level
correction. The external reviewer should treat every “best” cell as a candidate
for replication, not a finding.

### 7.3 Capacity and cap binding

The 5 % signal-notional cap makes average positions ~19 USD on a 100,000 USD
bankroll. Removing it raises average positions to 394–569 USD and turnover to
7.8–9.1×; results are not comparable across the two regimes. `risk_to_stop`
cannot express a 500 USD risk budget while the cap binds.

### 7.4 Data defect

The missing acquisition ledger is the largest threat to validity. If a wallet’s
positions appear without a recorded BUY (conversions, merges, transfers), the
copy simulation’s entry/exit accounting is wrong for that wallet. The program
clamps and records unmatched sells rather than inventing profit, but it cannot
recover the true ledger. Any positive result should be re-tested on a reconciled
ledger before it is believed.

### 7.5 Missing cost and state data

No fees; no marked equity; no scheduled end; phase `unknown` where lifecycle is
missing. These are explicit gaps, not zeros.

## 8. What works

- Deterministic, pinned, auditable pipeline: registration hash, data version,
  artifact hash, note rendered from artifact only, byte-identical reruns.
- Correct instrument/intent semantics: one BinaryOption per token, explicit
  open/close intents, no naked short, complement purchase never treated as an
  exit.
- Explicit missing-data handling: unresolved counted, never zeroed; no nominal
  duration; no invented fees.
- Portfolio metrics (realised equity, drawdown against base and peak,
  event-tick utilisation, concurrency, daily returns).
- Stop-loss risk control: drawdown falls materially in every Cohort A cell.
- Test discipline: offline unit tests, pinned registrations, domain/group test
  runner, `--all` gate.
- Negative results are recorded and stop lines from being extended on noise.

## 9. What does not work

- No demonstrated net edge in Cohort A. The feasibility gate fails.
- Entry filters: no survivor after grid-wide correction or holdout.
- Exit policies: holding is least negative at every delay; mirrored exits do
  not beat it.
- Adaptive volatility/trend exits: worse than the fixed grid at 30 s.
- Stop/take parameter selection: rolling/expanding negative; full-sample
  positive only in-sample.
- Ridge return model: negative out-of-sample R²; underperforms fixed sizing.
- Fractional-Kelly/risk-overlay sizer: negative at four of six delay groups
  (0/1, 5, 10, 30 s), positive but below fixed at 15/20 s; the overlay usually
  makes Kelly worse and never has the smallest drawdown.
- Delay/window sensitivity: “best delay” is not stable; 20 s is not an outlier
  after dispersion and multiplicity.
- `risk_to_stop` sizing: cap-bound, not a real 500 USD risk budget.

## 10. Code and artifact map

| Area | Path |
|---|---|
| Instrument/print/caps engine | `backend/data/copy_trade/model.py` |
| Sizing, exits, stop/take | `sizing.py`, `exits.py`, `sltp.py`, `sltp_contracts.py` |
| Attribution / inventory | `attribution.py`, `inventory.py`, `wallet_history.py`, `wallet_behavior.py` |
| Entry filters / grid | `entry_filters.py`, `entry_filter_contracts.py`, `entry_filter_grid.py` |
| Portfolio metrics | `portfolio.py` |
| Stop policies | `stop_policy.py` |
| Ridge model | `sizing_model.py` |
| Two-stage risk sizer | `risk_sizer.py` |
| Volatility | `volatility.py`, `adaptive.py` |
| Stage runners | `scripts/copy_trade_*.py` |
| Registrations | `docs/copy_trade_*_preregistration_*.json` |
| Results notes | `docs/COPY_TRADE_*_RESULTS_*.md` |
| Session masters | `docs/SESSION_MASTER_*.md` |

Key artifacts (generated under `var/factors/`, not committed):

`copy_trade_feasibility.json`, `copy_trade_entry_attribution.json` +
`_trades.parquet`, `copy_trade_price_band.json`, `copy_trade_sizing_sltp.json`,
`copy_trade_wallet_inventory.json`, `copy_trade_entry_filters.json`,
`copy_trade_entry_filter_grid.json`, `copy_trade_exit_policy.json` +
`_trades.parquet`, `copy_trade_portfolio.json` + `_trades.parquet`,
`copy_trade_stop_policy.json` / `_v2.json`, `copy_trade_sizing_model.json`,
`copy_trade_risk_sizer.json` / `_full_delays.json`.

Primary evidence notes, one per stage:

- `docs/COPY_TRADE_FEASIBILITY_RESULTS_2026-12-03.md`
- `docs/COPY_TRADE_ENTRY_ATTRIBUTION_RESULTS_2026-12-04.md`
- `docs/COPY_TRADE_PRICE_BAND_RESULTS_2026-12-04.md`
- `docs/COPY_TRADE_SIZING_SLTP_RESULTS_2026-12-04.md`
- `docs/COPY_TRADE_VOLATILITY_TREND_RESULTS_2026-12-04.md`
- `docs/COPY_TRADE_WALLET_INVENTORY_RESULTS_2026-12-05.md`
- `docs/COPY_TRADE_EXIT_POLICY_RESULTS_2026-12-05.md`
- `docs/COPY_TRADE_ENTRY_FILTER_RESULTS_2026-12-06.md`
- `docs/COPY_TRADE_ENTRY_FILTER_GRID_RESULTS_2026-12-06.md`
- `docs/COPY_TRADE_PORTFOLIO_RESULTS_2026-12-06.md`
- `docs/COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md`
- `docs/COPY_TRADE_STOP_POLICY_V2_RESULTS_2026-12-06.md`
- `docs/COPY_TRADE_SIZING_MODEL_RESULTS_2026-12-07.md`
- `docs/COPY_TRADE_RISK_SIZER_RESULTS_2026-12-07.md`
- `docs/COPY_TRADE_RISK_SIZER_FULL_DELAYS_RESULTS_2026-12-07.md`

## 11. Reproduction

```bash
# data and factor build (upstream, read-only sibling)
uv run python scripts/build_trader_walkforward.py
uv run python scripts/copy_trade_entry_attribution.py

# stage runners (each writes only under var/)
uv run python scripts/copy_trade_feasibility.py
uv run python scripts/copy_trade_price_band.py
uv run python scripts/copy_trade_sizing_sltp.py
uv run python scripts/copy_trade_wallet_inventory.py
uv run python scripts/copy_trade_entry_filters.py
uv run python scripts/copy_trade_entry_filter_grid.py
uv run python scripts/copy_trade_exit_policy.py
uv run python scripts/copy_trade_portfolio.py
uv run python scripts/copy_trade_stop_policy.py
uv run python scripts/copy_trade_stop_policy_v2.py
uv run python scripts/copy_trade_sizing_model.py
uv run python scripts/copy_trade_risk_sizer.py
uv run python scripts/copy_trade_risk_sizer.py \
  --registration docs/copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json \
  --output var/factors/copy_trade_risk_sizer_full_delays.json \
  --note var/factors/copy_trade_risk_sizer_full_delays_note.md

# gates
scripts/test_domains.sh --all
```

Each runner pins its registration and data versions; a mismatch fails closed
before writing an artifact. Artifacts and notes are byte-identical on rerun.

## 12. Questions for the external reviewer

1. **Is the missing acquisition ledger fatal?** Can conversions/merges/transfers
   be reconstructed from on-chain CTF events or another source, and re-run the
   copy simulation on a reconciled ledger? This is the highest-priority
   validity question.
2. **Does anything survive a true prospective holdout?** The tape stops
   2026-10-05. Extend it and test a small, pre-registered candidate set (not a
   grid) on unseen matches.
3. **Fees.** Obtain the venue fee/rebate schedule and re-run the least-negative
   configurations; no fee model is currently invented.
4. **Lifecycle phase and scheduled end.** Map condition → match → kickoff/end
   per signal; `time_to_scheduled_end_s` is null for every row. Does a real
   phase feature change exits or sizing?
5. **Marked equity.** Last-trade marks with a staleness rule would change
   drawdown and utilisation; is the realised-only drawdown materially
   understated?
6. **Program-level multiplicity.** With dozens of cells across stages, what
   correction or replication protocol would make any single cell credible?
7. **Cohort B.** It is hindsight and not usable as a selector; is there any
   legitimate role for it beyond a descriptive probe?
8. **Stop or pivot?** Given the data defect and the absence of a net edge,
   should the copy-trade line stop, pivot to a different signal, or wait for a
   reconciled ledger and new data?

## 13. One-paragraph summary for the reviewer

The copy-trade pipeline is well engineered and honest about missing data, but
the evidence is negative. Cohort A fails feasibility; entry filters do not
survive a grid-wide correction; holding to settlement is the least-negative
exit; stop-losses cut drawdown but do not create a net edge; a learned return
model has negative out-of-sample R²; and the fractional-Kelly risk sizer is
negative at four of six delay groups and never beats fixed sizing. The strongest descriptive signal is that wallets which reduce after the
signal are in the profitable subset, but that is an exit signal and does not
beat holding after execution. The missing conversion/merge ledger biases
position-based PnL and is the main threat to validity. The next credible step
is a reconciled ledger plus new out-of-sample data, not another grid or model
variant on the same six months.
