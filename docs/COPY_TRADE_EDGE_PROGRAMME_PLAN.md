# Copy-trade edge model — next-stage plan

> Plan only: nothing here is implemented, registered or measured. Historical simulation research; nothing
> here says a strategy is or will be profitable. Backtests only: no order placement, no venue credentials.

## 1. What this stage builds

A model that acts **before** skilled Polymarket wallets make a play, and is judged only on whether acting
earns a distinct edge after costs. It is built together with an attribution layer that explains why
copied and anticipated trades win or lose. Both read the same point-in-time data layers.

Why the design changes from anticipation v5:

- **v5 predicted *that* a fill would happen, not *which way*.** It scored AUC 0.5675, which says little
  about money. The next stage predicts a skilled **taker buy of a specific token**, so it carries a
  direction by construction.
- **Only taker trades carry information.** Cohort fills are 89% maker, and maker fills show no drift.
  Taker fills drift +41.6 bp at 30 s (95% interval 25.0–59.6 bp; `var/factors/copy_trade_role_split_note.md`).
- **Fees rule out short-horizon gains.** A ~41 bp move cannot pay a ~200 bp taker fee at a price near
  0.60, so value must come from edge that holds to settlement.
- **The hindsight cohort goes.** Wallet selection becomes a point-in-time model with a test against luck.

## 2. The bar: a distinct edge

### 2.1 Target

For each decision to buy token X at time t:

```
edge_settle = Y − a_t − fee(a_t)     per share; no fee is charged at settlement
```

| Term | Definition |
|---|---|
| `Y` | 1 if the token settles as the winner, else 0; from the mapped results table. Unresolved → excluded and counted. |
| `a_t` | Executable ask at `t + delay`: the latest L2 snapshot with `ts <= t + delay` and age `<= book_staleness_s` (60 s), walking asks up to 10 levels for the stake; otherwise Conservative slippage on the last print. `exec_source` recorded per row. |
| `fee(a)` | Dated taker fee per share, `rate × a × (1 − a)`, from `backend/data/copy_trade/fee_regime.py`. |

Positions are held to settlement: one position per token, no pyramiding, no exit trade.

**Supporting measure.** `edge_h = m_{t+h} − a_t − fee(a_t)`, where `m` is the price `h` later. It is less
noisy, and it equals the settlement edge only if `m_{t+h}` is calibrated, which is tested. It never
replaces the settlement verdict.

### 2.2 Three tests, all out of sample

| Test | Passes when |
|---|---|
| **T0 beats costs** | The mean `edge_settle` of acted decisions is > 0, and the lower bound of the match-cluster bootstrap 95% CI is > 0. |
| **T1 beats matched chance** | Same as T0, on (model edge − matched random entries on the same token, realised phase and price band). |
| **T2 adds information** | (a) Same rule against each baseline: price level only, momentum, copy-all-skilled-taker-buys. (b) Out-of-sample log-loss of `q` is lower than the log-loss of the market price. |

### 2.3 Power rule

The independent unit is the **match**: the outcome tokens of one match are dependent. Before any test
month is opened, the registration computes the minimum detectable edge (MDE) from the count of independent
test matches (per-share SD bounded by 0.5). If the MDE is larger than the registered effect size, the
verdict is `underpowered` and no test month is revealed.

## 3. Model structure

Three components plus one diagnostic, each a separate module with a frozen contract.

```
            ┌───────────── Skill model (who) ──────────────┐
            │ point-in-time skilled set + weights per month │
            └──────────────┬────────────────┬──────────────┘
                           │ labels         │ skill-weighted flow features
                           ▼                ▼
 market + match state ─► Play model (when, which token) ─► play hazard
                           │                │
                           └──────► Edge model q = P(Y=1 | x) ─► act if q − a − fee > θ
                                            │
                                            ▼
                              Attribution (why) ─► registered feature proposals ─┐
                                            ▲                                    │
                                            └────────────── next registration ◄──┘
```

### 3.1 Skill model: who counts as skilled

Computed at each month start, from lots resolved before that date only.

- **Per-lot edge:** `Y − entry_price` per share, on the wallet's taker buys. This replaces ROI, which
  confounds skill with price level and sizing.
- **Follower edge:** the same lot scored as we would have filled it, `Y − a_{t+delay} − fee`.
- **Test against luck:** a side-flip permutation null. Keep the wallet's real markets, times, prices and
  sizes, randomise direction, and compute a p-value for its mean edge.
- **Multiplicity:** BH-FDR across all eligible wallets, with dependence handled by permuting at the match
  level.
- **Exclusions:** wallets above the bidirectional-share cut (market-making or wash flow). The cut is tuned
  by an expanding window (§8, decision 7). There is no minimum lot count; shrinkage handles low counts.
- **Output per month:** the skilled set, each wallet's shrunk follower edge (empirical-Bayes toward the
  price-implied rate), and its weight.

### 3.2 Play model: when a skilled wallet will buy which token

- **Unit:** (token, grid instant t) on the §8 decision grid: a 60 s base plus dense windows, with sampling
  weights.
- **Label:** 1 if any wallet in that month's skilled set makes a taker BUY of the token in `(t, t + Δ]`.
- **Sampling:** the full decision grid, or negatives subsampled with recorded weights. Unlike v5's
  case-control design, this keeps real base rates, so the hazard is a probability, not only a ranking.
- **Model:** fixed L2 logistic first (comparable with v5); a tree model only as a later registered variant.
- **Role:** its output is a feature of the edge model. Its AUC is a diagnostic, never a verdict.

### 3.3 Edge model: is acting worth it

- **Unit:** the same grid instants on every token.
- **Model:** `q = sigmoid(logit(m_t) + f(x))`. The market price is an offset, so `f` learns only the
  deviation from the market. `f` is L2 logistic; its features are listed in §4.
- **Decision rule:** act at the first instant where `q − a_t − fee(a_t) > θ`, then hold the token to
  settlement. `θ` is fixed in the registration.
- **Variant (registered, counted):** act only when the play hazard exceeds a set percentile. This tests
  "front-run the skilled buy" against "trade the state directly".

### 3.4 Attribution: why trades win or lose

This is diagnostic only and never selects trades. It covers three trade sets on the same target: copied
trades, the edge model's acted decisions, and matched random entries.

- **Decomposition:** a per-trade regression of `edge_settle` on logit price, league, phase, exit kind and
  the anticipated-vs-surprise flag, with random effects for wallet and match.
- **Cost split:** delay, spread and impact, unfilled opportunity cost, and fee.
- **Markout curves:** at 30 s, 60 s, 5 min and 15 min, by state.
- **Error bars:** cluster bootstrap by match and by wallet on every number.
- **Output:** a ranked list of *candidate* features and states for the next registration. Nothing is added
  to a model automatically.

## 4. Data layers and feature catalogue

All features use data strictly before t. Every layer table carries a version hash (inputs + builder
version) and is written under `var/edge/<layer>/<version>/`.

| Layer | Feature / field | Definition | Source | Used by |
|---|---|---|---|---|
| L0 spine | fill | wallet, token, match, ts, side, role, price, size | `trader_tape_events`, panel | all |
| L0 | `Y`, lifecycle | settlement; observed kickoff | results; `match_lifecycle` | target, state |
| L0 | book quote | as-of ask/bid/mid, top-10 depth, snapshot age | `polymarket_orderbooks_compact` (2026-01-01..2026-10-21) | target, state |
| L0 | match events | goals, cards, VAR, penalties with wallclock | `espn_match_events` | state |
| L1 state | price | last print, mid, 60 s / 300 s change | spine, book | play, edge |
| L1 | liquidity | spread, depth each side, depth imbalance, secs since last print | book, spine | play, edge, attribution |
| L1 | market flow | all-wallet taker buy/sell USD and print count, 60 s / 300 s | spine | play, edge |
| L1 | match clock | secs since observed kickoff, pre-match flag | lifecycle | play, edge |
| L1 | match events | secs since last goal/red card/VAR/penalty; running goal difference from the token's side | ESPN events + token→team map | play, edge |
| L2 skill | skilled flow | skilled-set taker buy USD on this token and on rival tokens of the match, 60 s / 300 s / 30 min | skill + spine | play, edge |
| L2 | skilled presence | distinct skilled wallets active in the match; secs since last skilled taker buy | skill + spine | play, edge |
| L2 | skilled maker share | skilled-set maker share on the token, 30 min | skill + spine | play, edge |
| L4 | play hazard | output of §3.2 | play model | edge, attribution |

Excluded by rule: any sampling or isolation rule applied to one label class but not the other (the
anticipation A3 leakage). The decision grid is sampled the same way whatever the label, so skilled-flow
features such as seconds since the last skilled fill are not conditioned by sampling. Also excluded:
anything derived from realised match end or from the current token's outcome; scheduled
kickoff in place of observed; any value after t. A missing book or event value is null with a reason, and
nulls are imputed only with training-fold medians.

Token-to-team mapping: confirmed. Every tape fill carries `leg` (home, away, draw), which joins to ESPN's
home and away score.

## 5. Evaluation protocol

- **Walk-forward:** by month. Each test month trains on all earlier months. Training rows whose match
  overlaps the test month are purged, followed by an embargo whose length R1 fixes.
- **Registrations, in order:**
  - **R1:** target, harness and baselines. Reference numbers on training months only; no test reveal.
  - **R2:** skill model, with one reveal.
  - **R3:** play and edge models, `θ`, delay and horizons, with one reveal.
- **Holdout ledger:** append-only, keyed (universe, registration hash, split). A second reveal warns. Every
  variant counts.
- **Manifest per run:** registration hash, layer versions, data version, code SHA and dirty flag, fee
  regime, `exec_source` mix and fallback rate, book coverage window, MDE, verdict.
- **Reporting:** net is never shown without its execution profile. `underpowered`, `no_skilled_set` and
  `not_available` are first-class outcomes.

## 6. Build plan (parallel)

New package `backend/data/copy_trade/edge/`. Existing modules are imported, never edited (`anticipate.py`
sampler, `fee_regime.py`, `research/`). Each atom owns its module, `tests/data/test_edge_<name>.py` and at
most one `scripts/edge_<name>.py`. Orchestrator-only: `edge/__init__.py`, `edge/contracts.py`,
`tests/data/fixtures/edge/`, `docs/DATA_REGISTER.md`, `docs/CHANGELOG.md`, registrations.

```
W0 S0 ─► W1 {A1 … A7} ─► G1/R1 ─► W2 {B1 … B4} ─► G2/R2 ─► W3 {C1 … C4} ─► G3/R3 ─► W4 (optional)
```

### Wave 0: frozen skeleton (1 atom)

**S0 Contracts:** schemas and units for every table in §4, plus `PlayLabel`, `Decision`, `EdgeRow` and
`EvalResult`. Also null semantics, the layer-hash signature, stub signatures for every public function
below, a synthetic fixture (two matches, three wallets, maker and taker fills, a goal, a stale book, an
unresolved token), and a registration template. Exit when the contracts are frozen; any change after that
is a versioned orchestrator decision.

### Wave 1: spine and harness (7 atoms, parallel)

| Atom | Module | Acceptance |
|---|---|---|
| A1 Spine | `edge/spine.py` | Reconciles with `trader_tape_events`; unresolved counted; byte-identical rebuild |
| A2 Book | `edge/book.py` | Never reads after ts; outside coverage gives null + reason; depth walk matches hand fixture |
| A3 Match events | `edge/match_events.py` | Missing match gives `unknown`; running score correct on fixture |
| A4 Harness | `edge/harness.py` | Purged walk-forward, cluster bootstrap, BH-FDR, MDE; known-answer tests; seeded |
| A5 Ledger | `edge/ledger.py` | Append-only; reveal count; second-reveal warning |
| A6 Target | `edge/target.py` | `a_t`, fee, `edge_settle`, `edge_h`, calibration test; never falls back to Frictionless |
| A7 Baselines | `edge/baselines.py` | Matched random entries (zero phase mismatches), price-level, momentum, copy-all |

**Gate G1:** integrate, run `scripts/test_domains.sh --domain data`, register R1, and compute reference
numbers on training months only.

### Wave 2: state, skill, labels, attribution (4 atoms, parallel)

| Atom | Module | Acceptance |
|---|---|---|
| B1 State | `edge/state.py` | Every §4 L1 feature; strict `< t` test; book-less rows null, not borrowed |
| B2 Skill | `edge/skill.py` | §3.1 outputs; uses only lots resolved before the month start |
| B3 Attribution | `edge/attribution.py` | Reproduces the existing entry-attribution trade set, then adds §3.4 outputs |
| B4 Plays | `edge/plays.py` | §3.2 labels from the B2 contract; grid sampling with weights |

**Gate G2:** register R2 and reveal once.

### Wave 3: models, feedback, evaluator (4 atoms, parallel)

| Atom | Module | Acceptance |
|---|---|---|
| C1 Play model | `edge/play_model.py` | Hazard per (token, t); diagnostics only |
| C2 Edge model | `edge/q_model.py` | Offset logistic; decision rule; one position per token held to settlement |
| C3 Feedback | `edge/feedback.py` | Anticipated vs surprise attribution; candidate feature list (document only) |
| C4 Evaluator | `edge/evaluate.py` + `scripts/edge_evaluate.py` | T0/T1/T2, MDE rule, ledger reveal, manifest, note read from artifact |

**Gate G3:** register R3, reveal once, write the results doc.

### Wave 4: extensions on the same target (optional)

Maker entry (no fee, but uncertain fills and adverse selection), sizing from `q`, and a Runs-page view.
These change only the cost or sizing term; the bar does not move.

## 7. Stop rules

| Point | Condition | Consequence |
|---|---|---|
| G1 | MDE exceeds the registered effect size | `underpowered`; no reveal; extend data or months first |
| G2 | No wallet survives FDR in any test month | `no_skilled_set`; R3 runs with market and match features only, as a registered variant |
| G3 | T0 fails | No Wave 4; attribution and feedback still published |
| G3 | T0 passes but T1 or T2 fails | Reported as edge explained by chance or baselines, not as a distinct edge |

## 8. Owner decisions (made 2026-12-15)

| # | Decision | Answer |
|---|---|---|
| 1 | Decision grid | Base: every token every 60 s, pre-match and in-play. **Dense windows** at critical moments: 1 s instants for 60 s after a trigger, then 5 s instants for 4 min; overlapping windows merge. Triggers, all from data before t: observed kickoff; ESPN goal, red card, VAR decision or penalty, visible only after a registered observation lag; an all-wallet price move above a registered size within 60 s; a skilled taker fill on the match. Each row carries a sampling weight (grid step ÷ 60 s); evaluation counts decisions, so dense rows can move an entry earlier but never double-count it. Registered variants: 60 s only, and 60 s + dense. |
| 2 | Delay | Primary 5 s; sensitivity 1, 15 and 30 s. Dense windows use the same delay. |
| 3 | Play window and horizons | Δ = 60 s. `edge_h` horizons: +15 min and, for pre-match decisions, observed kickoff. |
| 4 | Months | Training: every settled month up to 2025-12, EPL-only 2024/25 included. Test: 2026-01 to 2026-05, 2026-08 and 2026-09, about 1,300 matches, all with book data. 2026-10 is unsettled and excluded. Walk-forward adds each test month to training after it is scored. |
| 5 | Effect size and `θ` | Registered effect size 4 cents per share; the MDE from the test-match count must reach it. `θ = 0`, fixed: act whenever the estimated net edge is positive. |
| 6 | Months without book data (before 2026-01-01) | Conservative fallback on the last print, flagged in `exec_source`. These months are training only. |
| 7 | Skill thresholds | Minimum lot count removed as a hard cut: empirical-Bayes shrinkage gives low-count wallets little weight. Bidirectional cut tuned at each month start with an expanding window, one level inside the walk-forward, over a small registered grid (10/25/50%), using past months only. It uses a registered default until enough history exists, and the choice is smoothed over recent months. FDR fixed by policy at 10%, never tuned. The skill weight is the shrunk follower edge. |
| 8 | Stake | Fixed $10 per decision for the depth walk (median taker fill on the tape is $8.43). |

Still to fix in R1: the ESPN observation lag, the price-move trigger size, the pre-match grid start, the
embargo length, and the burn-in length of the skill default.

## 9. Next session objective (set 2026-12-15)

The owner's instruction is that the **next session delivers this whole plan**: Waves 0 through 3, registrations
R1–R3 with their reveals, and the results document. Wave 4 is optional.

- Start from this file. All eight decisions in §8 are made; do not re-ask them.
- Before freezing R1, ask the owner for the five open items listed under §8: the ESPN observation lag,
  the price-move trigger size, the pre-match grid start, the embargo length, and the skill burn-in length.
  Do not guess any of them.
- Run the waves in parallel as in §6, with gates G1–G3 and the stop rules in §7. A stop rule that fires
  ends the programme at that point and is reported as the outcome. It is not a failure to work around.
- Each reveal goes through the holdout ledger (A5) and happens once.
- Commit and push after each gate, with `trail check` clean. End with a session master and trail learnings.

## 10. Known limits

- L2 book coverage is 2026-01-01..2026-10-21; earlier rows fall back to Conservative, and the rate is
  reported.
- The tape has whole-second timestamps.
- Book snapshots have depth but no queue position, so maker entry needs its own model.
- Each registration is one reveal; variants are counted in the ledger.
