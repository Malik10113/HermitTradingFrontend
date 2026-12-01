# Workstream 2 — Microstructure evidence and execution-simulator specification

Status: research report (evidence + specification). Not a trading recommendation.
Every number below is computed from the tape by
`scripts/build_trader_microstructure.py` and stored, with its data version, in
`var/factors/trader_microstructure.json` (worktree-local artifact, not committed;
the builder writes it atomically and puts no wall clock, elapsed time or RSS in
it, so two runs over the same tape produce a byte-identical file — those go to
stdout). Cells that collapse several stored cells — the `all` rows, the phase
rows, any cell summed over tokens or phases — are sums or ratios of the stored
cells they name, never an independent estimate.
Where the data cannot support a figure the entry says **not available**.

## 1. Scope, source and provenance

| Item | Value |
|---|---|
| Tape | `var/factors/trader_tape_events.parquet` (read-only) |
| Data version | `sha256:a40267d9afc8bac54f219233ee530f5eea3b73cd44f08d14ee477a607cee0dd2` |
| Rows | 15,527,630 event rows = 7,763,815 fills (maker row + taker row each) |
| Markets | 5,781 distinct `condition_id` |
| Time coverage | 2024-10-08T15:52:23Z … 2026-10-04T23:59:28Z |
| Phases (fills) | `pre_match` 3,980,299 · `in_play` 3,369,006 · `post_match` 269,342 · `unknown` 145,168 |
| Settlement reference present | 7,759,117 of 7,763,815 fills (99.94 %) |
| L2 book cache | `/root/FundedBetBacktesting/data/cache/orderbooks_compact` (read-only, see §7) |

The tape's phase vocabulary is `pre_match | in_play | post_match | unknown`
(`backend/data/factors/tape.py:PHASES`); `unknown` means no lifecycle row, never
an inferred phase.

Reproduce (≈76 s wall, 2.3 GB peak RSS on this host):

```bash
uv run python scripts/build_trader_microstructure.py \
  --tape /root/HermitTradingFrontend/var/factors/trader_tape_events.parquet \
  --instrument-index /root/HermitTradingFrontend/var/instruments/instruments.parquet
```

## 2. Method

**Census, not sample.** Two streaming passes read projected columns only; every
statistic below is an exact aggregate over all 15.5 M rows.

* **Pass A** (one scan): `roi_by_regime` (`backend/data/microstructure/markouts.py:566`),
  `reconcile_price_bands` and `flow_imbalance` (`imbalance.py:118` / `:257`) per
  500 k-row batch, then merged by summing group numerators/denominators and
  recomputing ratios. Merging sums is exact because every module returns
  per-group sums; no mean is averaged.
* **Band reconciliation** is read off the same two exec_price-banded ROI frames
  the regime tables use (`band_key: exec_price`), so its `in_band` notional *is*
  that band's ROI denominator. The `price_yes`-banded reconciliation the module
  returns is kept as `price_band_reconciliation_price_yes` and is **not** used
  for the band decision (§6).
* **Pass B** (one scan): the tape is partitioned into 11 frames of *whole*
  conditions (1.41 M rows mean) so `compute_markouts`
  (`markouts.py:258`) computes forward prints inside one bounded frame; the
  tape's `(condition_id, timestamp, …)` sort (`tape.py:74-81`) is verified
  monotonic during the pass (`condition_order_monotonic: true`).
  `attach_imbalance(..., lag_buckets=1)` (`imbalance.py:193`) then joins each
  maker fill to the previous hour bucket.

Definitions used for every markout table:

* **print** — last same-token `exec_price` in `(fill_ts, fill_ts + window]`;
  null if nothing printed (`markouts.py:127-185`). Windows 60 s, 300 s, 1,800 s,
  3,600 s, 21,600 s plus `settlement` (the token's own `token_settlement`).
* **edge** — `(print − fill) × side_sign`, `+1` for a BUY and `−1` for a SELL.
  Raw prints are not comparable across YES and NO; the signed edge is.
* **price band** — the fill's own `exec_price` on the pinned edges
  `[≤0.05, (0.05,0.30), [0.30,0.65], (0.65,0.95], >0.95]`
  (`markouts.py:57-62`, mid band inclusive at both ends).
* **imbalance** — `I_t = (V_yes_buy − V_no_buy) / (V_yes_buy + V_no_buy)` per
  `(condition, 1 h bucket)`, BUY-side notional only (`imbalance.py:118-190`).
* **adverse-selection proxy** — share of maker fills whose signed edge over the
  60 s window is negative, i.e. the first forward print is worse than the fill.
  It is a proxy: the tape has no quote or cancel events, so "the next print the
  maker could have hit" is not observable.

## 3. Q1 — Regime ROI (held to settlement)

Realised PnL per fill held to settlement, `roi = pnl_usd / notional_usd`,
grouped by role × band × phase × token (`markouts.py:566-661`). Maker and taker
PnL are exact mirror images (every fill has one of each), so the taker row is
the same trade from the other side; it is reported separately because the
*taker* column is what the current backtest engine actually pays.

### 3.1 By price band (all phases)

| Role | Band | Notional (USD) | PnL (USD) | ROI | Fills |
|---|---|---:|---:|---:|---:|
| maker | ≤0.05 | 1.2 M | +0.14 M | **+11.90 %** | 251,126 |
| maker | (0.05,0.30) | 66.1 M | −8.66 M | **−13.10 %** | 1,651,084 |
| maker | [0.30,0.65] | 526.9 M | +17.30 M | **+3.28 %** | 3,281,223 |
| maker | (0.65,0.95] | 298.1 M | −3.88 M | **−1.30 %** | 2,062,651 |
| maker | >0.95 | 222.9 M | −0.02 M | **−0.01 %** | 517,731 |
| maker | all | 1,115.2 M | +4.87 M | +0.44 % | 7,763,815 |

The mid band carries 47.2 % of all notional and is the only *large* band with a
material maker edge; the long-shot band `(0.05,0.30)` is the largest loser for
the maker (−13.1 % on $66.1 M) and the largest winner for the taker.

*Coverage of the `Fills` column:* notional, PnL and ROI cover only **resolved,
side-known** fills — 7,759,117 of the 7,763,815 fills (99.94 %); 4,698 fills
(0.06 %) have no `token_settlement` and are excluded from the money columns, and
`n_unknown_side` is 0 in every cell (no fill lacks a side). The `Fills` column
counts *every* fill in the cell, so it is 4,698 larger than the population the
notional and ROI are computed over, in total. Both counters are stored per cell
(`n_resolved`, `n_unresolved`, `n_unknown_side`) in `regime_roi`.

### 3.2 By phase

| Role | Phase | Notional | PnL | ROI | Fills |
|---|---|---:|---:|---:|---:|
| maker | pre_match | 666.1 M | +4.22 M | **+0.63 %** | 3,980,299 |
| maker | in_play | 299.7 M | −0.19 M | **−0.06 %** | 3,369,006 |
| maker | post_match | 136.4 M | +0.71 M | +0.52 % | 269,342 |
| maker | unknown | 13.0 M | +0.14 M | +1.04 % | 145,168 |

The same coverage note as §3.1 applies: `Fills` counts every fill, the money
columns cover the resolved, side-known subset. The 4,698 unresolved fills split
2,589 `pre_match` and 2,109 `unknown`, with none in `in_play` or `post_match`;
per band they are 2,553 in the mid band and 994 / 921 / 153 / 77 in
`(0.05,0.30)`, `(0.65,0.95]`, `>0.95` and `≤0.05`.

### 3.3 The mid band is phase- and token-dependent

| Role | Phase | Token | Notional | ROI | Fills |
|---|---|---|---:|---:|---:|
| maker | pre_match | NO | 291.3 M | **+6.36 %** | 1,448,401 |
| maker | pre_match | YES | 144.3 M | **−1.81 %** | 699,712 |
| maker | in_play | NO | 49.3 M | **+7.72 %** | 578,371 |
| maker | in_play | YES | 36.9 M | **−7.33 %** | 488,820 |
| taker | pre_match | NO | 291.3 M | −6.36 % | 1,448,401 |
| taker | pre_match | YES | 144.3 M | +1.81 % | 699,712 |
| taker | in_play | NO | 49.3 M | −7.72 % | 578,371 |
| taker | in_play | YES | 36.9 M | +7.33 % | 488,820 |

**The in-play taker trap.** Inside the mid band, a taker who buys NO in play and
holds to settlement loses 7.72 % of notional, and a taker who buys YES in play
gains 7.33 %. The mirror maker trade has the opposite sign. The NO/YES split
inside one band is larger than any band-level or phase-level average, which
means *the token side, not the price level, is the first-order regime driver*.
The asymmetry survives in pre_match (+6.36 % maker-NO vs −1.81 % maker-YES) but
shrinks by more than half, so in-play is where it is concentrated.

Caveat: post_match and small-band cells with tiny notional (for example
`post_match` `(0.05,0.30)` NO: $634 notional, 93 fills, +41.8 %) are noise; they
are kept in the artifact and flagged here, not used in any conclusion.

## 4. Q2 — Markout decay: spread capture or direction?

Mean signed edge (probability points) per fill, by role, phase and band. `fill`
is the mean fill price, `adv60` the adverse-selection proxy of §2.

| Role | Phase | Band | n | fill | edge 60 s | 300 s | 1,800 s | 3,600 s | 21,600 s | settlement | adv60 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| maker | pre_match | [0.30,0.65] | 2,148,113 | 0.473 | **+0.0003** | +0.0003 | +0.0005 | +0.0012 | +0.0075 | **+0.0189** | 0.111 |
| maker | in_play | [0.30,0.65] | 1,067,191 | 0.472 | **−0.0020** | −0.0016 | +0.0002 | +0.0046 | +0.0107 | **+0.0067** | 0.329 |
| maker | pre_match | (0.05,0.30) | 779,870 | 0.209 | +0.0007 | +0.0008 | +0.0003 | −0.0012 | +0.0002 | −0.0011 | 0.099 |
| maker | in_play | (0.05,0.30) | 835,279 | 0.171 | +0.0015 | +0.0036 | +0.0092 | +0.0118 | +0.0154 | +0.0101 | 0.397 |
| maker | pre_match | (0.65,0.95] | 992,253 | 0.761 | −0.0002 | −0.0003 | +0.0003 | +0.0008 | +0.0006 | **−0.0057** | 0.114 |
| maker | in_play | (0.65,0.95] | 1,036,408 | 0.804 | −0.0033 | −0.0037 | −0.0036 | −0.0038 | −0.0041 | **−0.0045** | 0.259 |
| taker | pre_match | [0.30,0.65] | 2,148,113 | 0.473 | −0.0003 | −0.0003 | −0.0005 | −0.0012 | −0.0075 | −0.0189 | 0.139 |
| taker | in_play | [0.30,0.65] | 1,067,191 | 0.472 | +0.0020 | +0.0016 | −0.0002 | −0.0046 | −0.0107 | −0.0067 | 0.337 |

Reading the decay curve:

1. **Pre-match mid band: the maker edge at one minute is ~0** (+0.0003
   probability points, ≈6 bps of the 0.473 fill price). The next print is the
   fill price — this is **spread
   capture**, not prediction. Only 11.1 % of maker fills are adversely printed
   within 60 s, the lowest of any large cell, and the edge then grows slowly
   (+1.89 pp by settlement) as the market resolves toward the outcome the maker
   was already holding.
2. **In-play mid band: the first print is adverse** (−0.0020 at 60 s, 32.9 %
   adverse). A fill taken in play starts behind, recovers to +0.67 pp only at
   settlement, i.e. the in-play maker is paid for *carrying* the position
   through the match, not for queue placement.
3. **Long-shot band in play `(0.05,0.30)`**: 39.7 % of maker fills print
   adversely inside a minute, yet the same fills average +1.54 pp by 6 h and
   +1.01 pp at settlement. High adverse-selection frequency with a positive
   settlement edge is the signature of selling lottery tickets to impatient
   takers; the −13.1 % band ROI in §3.1 comes from the *other* cells of that
   band (pre_match −28.95 % maker-NO), not from this one.
4. **Favourite band in play `(0.65,0.95]`**: the maker edge is negative at every
   horizon, including settlement (−0.45 pp, −1.30 % ROI). Buying the favourite
   as a *maker* in play is a losing trade in this sample; the taker on the other
   side is the winner.

## 5. Q3 — Order-flow imbalance and maker outcomes

Bucket distribution over 364,820 `(condition, 1 h)` buckets (364,676 with any
buy volume): mean `I = −0.370`; **45.31 % of buckets are pure NO-buy (I = −1)**
and **19.08 % are pure YES-buy (I = +1)**. Quantiles are therefore degenerate at
the bottom: q25 = −1.000, q50 = −0.959, q75 = +0.499. The quartile split below
uses those empirical thresholds; **q3 is wide** (from ≈−0.96 to +0.50) and
contains 5,213,633 of the 7,763,815 maker fills (67.2 %: 2,978,106 NO +
2,235,527 YES) — read q1/q2/q4 as the informative tails, not as equal-mass bins.

Maker fills matched to the **previous** bucket's imbalance (`lag_buckets=1`).
`lagI` is the mean lagged imbalance of the cell; `e60`, `e1h`, `e_settle` are
mean signed edges.

| Quartile | Token | Fills | lagI | fill | e60 | e1h | e_settle |
|---|---|---:|---:|---:|---:|---:|---:|
| q1_lowest | NO | 531,518 | −1.000 | 0.538 | +0.0012 | +0.0007 | **+0.0085** |
| q1_lowest | YES | 151,962 | −1.000 | 0.421 | −0.0016 | +0.0005 | **−0.0095** |
| q2 | NO | 354,689 | −0.983 | 0.637 | +0.0009 | +0.0017 | **+0.0145** |
| q2 | YES | 169,488 | −0.981 | 0.325 | −0.0024 | −0.0051 | **−0.0170** |
| q3 | NO | 2,978,106 | −0.432 | 0.556 | −0.0001 | +0.0051 | **+0.0177** |
| q3 | YES | 2,235,527 | −0.379 | 0.448 | −0.0009 | +0.0004 | **−0.0054** |
| q4_highest | NO | 408,747 | +0.777 | 0.464 | −0.0005 | −0.0030 | **−0.0001** |
| q4_highest | YES | 528,848 | +0.822 | 0.596 | −0.0005 | +0.0035 | **+0.0049** |
| unavailable (no prior bucket) | NO | 245,992 | n/a | 0.623 | +0.0007 | +0.0015 | +0.0077 |
| unavailable (no prior bucket) | YES | 158,938 | n/a | 0.336 | −0.0029 | −0.0013 | +0.0035 |

**Does the NO bias survive as "market selection"?** A pure-selection reading says
"NO is simply the winning token more often; nothing about flow matters". If that
were true, ordering maker fills by the *preceding* flow would leave the
settlement edge flat. It does not:

* NO maker settlement edge peaks in the middle of the flow distribution and
  collapses when flow turns YES-heavy: +0.85 pp (q1) → +1.45 pp (q2) → +1.77 pp
  (q3) → **−0.01 pp** (q4). It is not monotone in the quantile; the sign flip at
  q4 is the point.
* YES maker settlement edge is negative everywhere flow is NO-heavy and turns
  positive only in the YES-heavy tail: −0.95 pp (q1) → −1.70 pp (q2) →
  −0.54 pp (q3) → **+0.49 pp** (q4).
* The NO−YES spread by quartile is 3.15 pp (q2), 2.31 pp (q3), −0.50 pp (q4) —
  it changes sign exactly where the flow changes sign.

So the unconditional maker-NO edge is not a constant token premium: it is the
contrarian side of one-directional buying pressure. The reading "maker fills on
NO always win because NO wins more often" is falsified.

What survives is weaker but real: at `I = −1` (all NO buys, no YES buys at all in
the previous hour) the maker-NO settlement edge is only **+0.85 pp**, less than
half the mid-band unconditional +1.89 pp. Extreme one-sided flow is *worse* for
the maker on that side, consistent with informed takers arriving in the same
direction.

Residual confound (stated, not resolved): `I` is a coarse 1 h proxy that mixes
in-play and pre-match trading, and the tape carries no play-by-play, so "flow
direction" and "game state" cannot be separated. A play-by-play join is the next
experiment, not something this artifact can answer.

## 6. Q4 — Band reconciliation: 0.30–0.65 vs 0.35–0.65

Both definitions are banded on **one key: each fill's own traded-token
`exec_price`** — the `_price_band` predicate of `markouts.py:303-323`, which is
what `roi_by_regime` and every markout table in §3–§4 use. A NO fill is banded
on the price its trader actually paid, never on the market's YES probability:
for a NO token `price_yes = 1 − exec_price`, so a `price_yes` partition moves
the same fill to a different band. The reconciliation is read off the same two
exec_price-banded ROI frames as §3 (artifact key `price_band_reconciliation`,
`band_key: exec_price`), so the `in_band` notional below *is* that band's ROI
denominator — one population, one key, no re-banding.

| Definition | Slice | Notional (USD) | Share | Fills |
|---|---|---:|---:|---:|
| 0.30–0.65 `[0.30, 0.65]` | in band | 526.9 M | **47.24 %** | 3,281,223 |
| 0.30–0.65 | out of band | 588.4 M | 52.76 % | 4,482,592 |
| 0.35–0.65 `(0.35, 0.65]` | in band | 470.7 M | **42.20 %** | 2,774,110 |
| 0.35–0.65 | out of band | 644.6 M | 57.80 % | 4,989,705 |

The strip between the two in-band rows is **$56.2 M and 507,113 taker fills**
(10.7 % of the base band's notional). It is a population in its own right — base
band minus narrow band on the same key, not an inferred remainder — and its
maker ROI (artifact `core_band_strip`) is higher than either band it is built
from:

| Scope | 0.30–0.65 maker ROI | 0.35–0.65 maker ROI | Strip `[0.30,0.35]` notional | Strip PnL | Strip maker ROI | Strip fills |
|---|---:|---:|---:|---:|---:|---:|
| all phases | +3.28 % | +2.01 % | 56.2 M | +7.84 M | **+13.95 %** | 507,113 |
| pre_match | +3.65 % | +2.34 % | 46.4 M | +6.81 M | **+14.69 %** | 305,083 |
| in_play | +1.28 % | +0.39 % | 9.3 M | +0.80 M | **+8.59 %** | 192,640 |

Boundary counts on that key: **47,127** taker fills ($2.59 M) print at exactly
`exec_price = 0.30` and **85,034** ($11.41 M) at exactly `0.35` — 132,161 fills
and $14.0 M that every boundary convention has to place explicitly. The base
band is closed at both ends; the alternative is open on its low edge. So the
0.30 prints are inside the base band and outside the alternative, and the 0.35
prints are inside the base band and dropped from the alternative by the open
edge. (The `price_yes`-keyed reconciliation the module returns — kept as
`price_band_reconciliation_price_yes` for audit only — reports 86,709 fills and
$10.29 M at `price_yes = 0.35`. That is a different fill set, which is exactly
why it cannot be compared against an `exec_price`-banded ROI.)

**Conclusion for the P0 band decision**: 0.35–0.65 keeps 89.3 % of the base
band's notional, but it gives up 45.3 % of the base band's maker PnL and 72.7 %
of its in-play maker PnL. The strip `[0.30,0.35]` earns +13.95 % all phases,
+14.69 % pre-match and +8.59 % in play, so the wider band does not merely scale
an edge: it adds the most profitable price slice of the core band. Choosing
0.35–0.65 would discard that slice, not trim noise. Limit of the claim: these
are gross, settlement-held returns; the maker side is not reachable by crossing
the spread (§8.4).

## 7. Q5 — L2 book coverage and what it can support

From `books.book_coverage` (`backend/data/books.py:65-104`) over a sample, plus a
descriptive scan of the cache (read-only).

| Month | Snapshots | Conditions | YES side | NO side | missing best_bid | missing best_ask | First … Last (UTC) |
|---|---:|---:|---:|---:|---:|---:|---|
| 2026-01 | 2,881,462 | 1,921 | 1,440,732 | 1,440,730 | 63,131 | 63,134 | 2026-01-01T00:00:40 … 2026-01-31T22:59:59 |
| 2026-02 | 2,956,737 | 2,162 | 1,478,370 | 1,478,367 | 66,830 | 66,829 | 2026-01-31T23:00:04 … 2026-02-28T22:59:54 |
| 2026-03 | 2,894,944 | 2,363 | 1,447,467 | 1,447,477 | 60,476 | 60,463 | 2026-02-28T23:00:09 … 2026-03-31T21:59:59 |
| 2026-04 | 2,488,822 | 2,736 | 1,244,345 | 1,244,477 | 66,921 | 66,917 | 2026-03-31T22:00:02 … 2026-04-30T21:59:52 |
| 2026-05 | 2,623,603 | 1,937 | 1,311,722 | 1,311,881 | 66,749 | 66,751 | 2026-04-30T22:00:13 … 2026-05-30T05:50:32 |
| 2026-08 | 1,044,540 | 2,128 | 522,265 | 522,275 | 20,033 | 20,037 | 2026-08-02T06:00:17 … 2026-08-31T21:59:47 |
| 2026-09 | 1,396,791 | 2,954 | 698,388 | 698,403 | 29,692 | 29,685 | 2026-08-31T22:00:13 … 2026-09-30T21:59:28 |
| 2026-10 | 895,565 | 1,716 | 447,779 | 447,786 | 50,830 | 50,830 | 2026-09-30T22:00:51 … 2026-10-21T08:22:27 |

* 17,182,464 snapshots, 12,847 distinct conditions in the cache; both sides
  (`token1`/`token2`) are recorded in near-equal numbers.
* **Tape coverage**: 2,937 of 5,781 tape conditions (50.80 %) have any snapshot;
  11,516,752 of 15,527,630 tape rows (74.17 %) fall in a month the cache covers.
* **Gaps**: no cache at all for the 13 tape months 2024-10 … 2025-12. There is
  also no tape for 2025-06/07 or 2026-06/07, so "no 2026-06/07 books" is a
  non-gap in practice — neither series exists there.
* **Missing top of book**: 1.92 % (2026-08) to 5.68 % (2026-10) of snapshots
  in a month have a null `best_bid` or `best_ask` (2026-01: 2.19 %); a book walk
  must treat those as "no book" for that fill, not as a zero spread.
* **Cadence**: ≈1,500 snapshots per condition-month, i.e. roughly one snapshot
  per 8–10 minutes of wall clock on average (a 13-day instrument in the sample
  had 1,203 snapshots). The cache is a state-change stream, not a per-second
  book.
* **API check** (2 instruments, 2026-03, `has_coverage: true`): window
  2026-03-09T21:10:44Z … 2026-03-22T23:03:57Z, 1,203 snapshots, months
  `2026-01, 2026-02, 2026-03`, lookup 0.12 s. The 2026-06 stratum contains no
  instruments in the shipped index, which is consistent with the missing months.

## 8. Execution-simulator specification (P0 deliverable)

### 8.1 What the shipped five profiles already model

`backend/engine/execution.py:43-78` defines one vocabulary with an internal cost
source recorded in the manifest:

| Profile | Cost source | Fee | Slippage | Minimum absolute |
|---|---|---|---|---|
| `frictionless` | none | 0 | 0 | 0 |
| `optimistic` | fixed | venue | 0 | 0 |
| `conservative` | fixed | venue | 10 bps | 0.001 |
| `stress` | fixed | venue | 25 bps | 0.002 |
| `book` | dynamic | venue | L2 walk, `max_depth_levels=10`, `book_staleness_s=60`, fallback `conservative` |

Fill price for a token at `c`:

```
slip      = max(c * slippage_bps / 10_000, min_abs_slippage)
buy_fill  = clamp(c + slip, tick, 1 - tick)
sell_fill = clamp(c - slip, tick, 1 - tick)
```

The model is **taker-only**. There is no maker path, no queue, no cancel. Two
gaps found while reading it: `resolve_profile` is called without
`venue_fee_bps` (`backend/engine/runner.py:144`), so the fee resolves to the
`0.0` default (`execution.py:142`) unless a run sets `fee_bps` explicitly —
Polymarket's fee is therefore **assumed zero, nowhere justified**; and the book
walk prices impact as `(VWAP − mid) / mid` and *does* record partial fills
(`last_filled_quantity` / `last_unfilled_quantity`, `execution.py:644-660`), so
an order larger than the visible book fills only to the visible depth and the
remainder is recorded as unfilled rather than silently clipped. What it still
cannot do is the maker half of the problem: it holds no queue position and has
no quote or cancel data, so it cannot say whether a resting order at that level
would have been ahead of or behind the prints that consumed it, and the
unfilled remainder is never rested or retried — a partial fill is an end state,
not a working order. The two quantities are also recorded on the model but not
surfaced in `diagnostics()` (`execution.py:536-546`), so a run cannot yet report
its own fill ratio.

### 8.2 What a realistic maker/queue model must include

1. **Order lifecycle** — the simulator must simulate *resting* orders: submit at
   a quoted price, remain until filled, cancelled, or the decision horizon ends.
   The current engine only prices marketable orders.
2. **Queue position** — for each price level, the quantity ahead of our order at
   submission time. This needs the L2 depth at submission (available, coarse)
   *and* the trade prints that consume it (available: the tape). Without queue
   position, every simulated maker fill is optimistic: §3 shows the maker/taker
   split is a near-perfect mirror of ±0.44 % on $1.1 B, so a 1 pp mis-modelled
   fill rate moves the result by more than the whole edge.
3. **Fill probability and partial fills** — a resting bid at the best bid is
   filled only when a seller crosses it; the model must decide, per print,
   how much of the print was available to us given queue position. Required
   output: filled quantity per order, not a boolean. The shipped taker model
   already records the quantity from visible depth (`last_filled_quantity`);
   the maker model must additionally attribute it to specific prints through
   queue position.
4. **Cancel / replace** — maker strategies must be able to reprice. The tape has
   **no quote or cancel events**; cancel/replace therefore has to be driven by
   the strategy's own decision clock, with the cost of stale quotes expressed
   through adverse selection (§8.3), not through a modelled cancellation race.
5. **Spread capture vs adverse selection, separately reported** — §4 shows both
   exist and have opposite signs in play. A simulator must report
   `spread_capture = fill_price − mid_at_fill` and
   `adverse_selection = mid_after − fill_price`, so a positive result cannot be
   produced by netting the two into one number.
6. **Fees** — the venue fee schedule must be an explicit, cited input. Today it
   is 0 bps by default with no citation; the simulator must refuse to run with
   an unjustified fee rather than silently assume zero.
7. **Settlement** — maker positions held past the match settle at the token's
   own `token_settlement`; the simulator must consume that field, never the YES
   price.
8. **Rejection of the frictionless fallback** — as with the current profiles,
   a maker simulation with missing book data must fall back to a *conservative
   taker* benchmark and say so, never to zero cost.

### 8.3 Data that does not exist (feasibility limits)

| Missing input | Consequence |
|---|---|
| Quote/cancel events (only fills are in the tape) | Queue position at our price cannot be observed; it can only be bounded. Any "queue front" assumption is a model choice that must be stress-tested, not measured. |
| Book coverage 2024-10 … 2025-12 (13 tape months, 25.8 % of tape rows) | The maker model can only run on 2026-01…05 and 2026-08…10; out-of-sample history pre-2026 is taker-only. |
| Snapshot cadence ≈1 per 8–10 min | Intra-minute spread and depth are unobserved; the book walk is a coarse estimate and must be labelled as such in every result. |
| 2–5 % of snapshots with a null top of book | Those fills must fall back to Conservative, mirroring `execution.py`'s per-fill fallback rule. |
| No play-by-play join in this artifact | Flow (Q3) and game state are confounded; a maker edge conditional on in-play flow cannot yet be separated from an edge conditional on the score. |

### 8.4 Conservative interim benchmark (until the simulator lands)

Until a queue model exists, the defensible benchmark is the **taker-side** result
of the same strategy:

* a strategy that must cross the spread pays the taker column of §3 — maker ROI
  is not available to it, and the mirror is exact (±0.44 % of notional overall);
* the *upper bound* on any maker edge is the 60 s signed edge of §4, not the
  settlement edge: pre-match mid band +0.03 pp, in-play mid band **−0.20 pp**.
  A candidate maker strategy that only looks attractive at the settlement
  horizon is a directional bet, not a market-making edge;
* require the `stress` profile (25 bps + 0.002 absolute) to remain positive
  before a maker strategy is even considered, because the ±0.2 pp in-play
  markout is smaller than the stress slippage;
* any result from the future simulator must carry the fallback rate, the book
  coverage window and the queue assumption in its manifest, as the existing
  execution profiles already do for taker fills.

## 9. Falsification

Hypotheses as posed by the WS2 plan, and what the full-data run did to them.

**H2 — "the maker edge is spread capture".**
*Pre-match mid band:* survived in the narrow sense: the 60 s edge is +0.0003
(+3 bps of price) and only 11.1 % of fills print adversely within a minute, so
the next print is essentially the fill. But the settlement edge is +1.89 pp, 60×
larger, so "spread capture" explains almost none of the realised return.
*In play:* **falsified** — the first print is adverse (−0.20 pp, 32.9 % adverse)
and the edge only turns positive at the settlement horizon. A maker model that
assumes `fill ≈ next print` in play will overstate returns. Kill criterion for
any future claim: a maker PnL that vanishes when the 60 s markout is substituted
for the settlement reference is a directional bet, not spread capture.

**H3 — "the NO bias is just market selection".**
*Falsified as stated.* Maker-NO settlement edge falls from +1.77 pp (q3) to
−0.01 pp (q4) and the NO−YES spread flips sign with the flow (§5). The bias is
conditional on one-directional buying, not a static token premium. What would
kill the *replacement* reading (maker edge = contrarian flow compensation): a
play-by-play join showing that flow only proxies for game state, or a
within-match fixed-effect test where flow variation at constant score has no
effect. Neither is available here — that is the open question, not a settled
result.

**H4 — "the 0.35–0.65 band is a safe narrowing of 0.30–0.65".**
*Falsified for returns, neutral for volume.* On the same `exec_price` key it
keeps 89.3 % of the notional ($470.7 M of $526.9 M) but gives up 45.3 % of the
maker PnL and cuts the maker ROI from +3.28 % to +2.01 %, the pre-match ROI from
+3.65 % to +2.34 % and the in-play ROI from +1.28 % to +0.39 % (§6). The cut
strip `[0.30,0.35]` is itself the most profitable slice (+13.95 % maker ROI on
$56.2 M), so the narrowed band discards the profitable part rather than noise.

**H5 — "book data is sufficient for a maker simulator".**
*Falsified for pre-2026 and coarse even where present.* Half the conditions and
a quarter of the rows have no snapshot; the cadence is minutes, not seconds; the
tape has no quote or cancel events at all. A queue model can be built for
2026-01…05 and 2026-08…10 only, and only as a bounded estimate (§8.3).

Open questions this run cannot answer: queue position at the touch; whether the
in-play adverse markout (−0.20 pp) is informed flow or stale-quote picking;
whether the long-shot in-play edge (+1.54 pp at 6 h, 39.7 % adverse) is
compensation for settlement risk or for the 2–5 % of snapshots with no top of
book; and the fee schedule the venue actually charges, which the engine currently
assumes is zero.

## 10. Numbers that are not available

* Queue position, quote and cancel events: absent from the tape by construction.
* Per-fill spread and mid at fill time: no quote stream joined at fill timestamps;
  the book cache is minutes-coarse and covers 50.8 % of conditions.
* Maker fill probability for a hypothetical resting order: requires the queue
  model of §8.2; nothing here estimates it.
* Fees: engine default is 0 bps with no cited schedule (`execution.py:142`,
  `runner.py:144`); the artifact therefore reports **gross** regime ROI only.
