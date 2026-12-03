# Copy-trade feasibility — frozen preregistration v2 (2026-12-03)

> **Status: frozen before the reported run.** v2 was written after the v1 review;
> it is the registration for the final run and supersedes v1. This is a feasibility scoping test, not a
> verdict, a significance claim, a profitability claim or a tradeable strategy.
> A change to any value below is a **new registration with a new canonical
> hash**, never an edit to this one.

- Canonical JSON: [`docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json`](copy_trade_feasibility_preregistration_v2_2026-12-03.json)
- Canonical hash: `sha256:f748187a3d97d6d6f50ea26caf667b4e0adc92e0803268be4da151c3235a4808`
- Machine-readable schema: `copy_trade_feasibility_preregistration_v1`
- **Supersedes:** `copy-trade-feasibility-2026-12-03` (`353546a8…5741aeae366f`). The v1 fill model did not conserve print liquidity or time exits after the delayed entry; v2 does, and is the registration for the reported run.

## 1. Question

Can a copy-trader capture either (A) the Experiment C consistency cohort or
(B) the original top-five wallets by forward PnL after realistic delay, fees,
slippage, position caps and capacity — and what does the net result look like,
including when it is not feasible?

## 2. Cohorts and windows

### Cohort A — consistency (point-in-time)

- Membership: `memberships.consistency_primary` in
  `var/factors/walkforward_consistency.json`, one frozen top-20 list per
  decision month, 13 months from `2025-04` to `2026-08`.
- A decision at month `m` uses only data through `m`. Its copy window is
  `[end(m) + 7 days, end(last outcome month))`, with the Experiment C gap
  overrides: `2025-05 → 2025-08, 2025-09` and `2026-05 → 2026-08, 2026-09`;
  otherwise the next two contiguous months.
- A fill matching two overlapping windows is copied once and attributed to the
  earliest decision month.
- Dropping out of the membership list does **not** force an exit.

### Cohort B — original top five (hindsight)

Fixed wallets, whole evaluation window `2025-04-01T00:00:00Z` …
`2026-09-01T00:00:00Z` (end exclusive):

| Wallet |
|---|
| `0xdc876e6873772d38716fda7f2452a78d426d7ab6` |
| `0x37e053beabee77acc15e641dfe8e395b2b2d024e` |
| `0x8b3234f9027f4e994e949df4b48b90ab79015950` |
| `0x2c335066fe58fe9237c3d3dc7b275c2a034a0563` |
| `0x71cd52a9bf9121cf8376ba13999468f5d659912d` |

Every Cohort B result is labelled **“hindsight set, not a tradeable selector.”**
It was chosen using full-period forward PnL and is not a selector.

## 3. Signals and delay ladder

A signal is one **BUY leg** of a copied wallet. The delay ladder is fixed:
`0 s`, `30 s`, `5 min`, `1 h`, next 1-minute bar open. `0 s` is an idealised
upper bound and is never the headline. The feasibility gate uses **5 minutes**.

For a signal at `t`, the copy may first trade at `t + delay` (or the next bar
open). The eligible print must satisfy `print_ts >= deadline` and
`print_ts > t`; the strict inequality excludes the signal fill itself. If no
print exists inside the 60-minute search window, the signal is a recorded miss,
never a zero-price fill.

## 4. Fill model and capacity

Market prints are event-frame rows with `side = BUY` (one row per fill). The
copy consumes the first eligible print in the same `(condition_id,
token_symbol)`, then subsequent prints in the same token inside the search
window, up to **10 prints**, until the copy target is filled.

- `raw_fill_price` = VWAP of consumed notional / consumed shares.
- `shares = cost_usd / exec_price` per consumed print.
- If the first print is smaller than the target, later prints are walked; if the
  window ends first, the signal is a partial fill and counted as
  capacity-capped.
- Same-timestamp, same-token buys are ordered by timestamp, wallet,
  `condition_id`, `token_symbol`, decision month, signal price ascending, signal
  cost ascending and window end; the event-frame row order is the final
  tie-break. This is frozen to make reruns byte-identical.
- Prints are a shared pool: consumed notional is removed so a later signal or
  the same position's exit cannot reuse it. Every delay run resets the pool to
  the full print set. Liquidity is allocated in signal order: a position's exit
  prints are reserved when its entry is processed, before later signals.
- The copy entry time is the timestamp of the **last** print consumed by the
  entry walk; a wallet sell at or before that time is not an exit.
- The copied wallet's own signal price is **not** used as the copy price.
- `delay_move_bps = (first eligible print price - signal price) / signal price ×
  10,000`, reported separately from profile slippage.

## 5. Sizing and caps

| Parameter | Frozen value |
|---|---:|
| Paper bankroll | $100,000 |
| Fixed stake per signal | $1,000 |
| Cap fraction of signal notional | 5% |
| Per-token cumulative cap | $5,000 |
| Per-market cumulative cap | $10,000 |
| Total open cost cap | $50,000 |
| Maximum concurrent positions | 100 |
| Cash floor | $0 |

`copy_notional = min(fixed stake, 5% × signal notional, remaining token cap,
remaining market cap, remaining total cap, cash)`. One position per
`(wallet, condition_id, token_symbol)`; later buys on an open or previously
closed copy position are `duplicate_position` and skipped. No pyramiding.
Signals are processed in ascending timestamp order (then wallet, condition,
token); caps and cash are path-dependent. Skips are recorded by reason.

## 6. Exits

- The first SELL by the same wallet in the same token strictly after the copy
  entry time and before the evaluation end closes the copy position in full, at
  that sell's next print under the same delay ladder.
- A partial wallet sell still closes the copy position in full; this is a
  declared simplification.
- A mirrored sell with no eligible print is a **missed exit**: the position is
  held to settlement and counted as `exit_missed`, never priced at a fabricated
  print.
- A copied-wallet SELL in a token the copy never held is a **missed close**,
  counted, and never treated as a short.
- If the copied wallet never sells, the position is held to settlement and pays
  `token_settlement` per share. Settlement is used only when no mirrored sell
  exists.
- A token whose `settlement_known` is false, or whose `token_settlement` is
  null, is **unresolved**: excluded from PnL and counted.
- A partial exit whose remainder cannot be priced excludes the whole trade from
  PnL and counts it unresolved; no blended price is invented.
- Settlement PnL is booked in the UTC month of `resolved_ts_utc` when present,
  otherwise the month of the evaluation end.
- A copied SELL with no copy position is a **missed close**, never a short.
  Buying NO is never an exit for YES.

## 7. Fees, slippage and profiles

The tape has **no fee or rebate column**. Fees are reported as
`"not available"` and are never assumed zero. Every net figure is
`net_excl_fees`. Frictionless is a labelled upper bound only.

| Profile | Effective cost |
|---|---|
| Frictionless | 0 slippage, fees not available; upper bound |
| Optimistic | 0 slippage, fees not available |
| Conservative | 10 bps, minimum absolute 0.001 |
| Stress | 25 bps, minimum absolute 0.002 |
| Book | Conservative, `reason: no_book_coverage` |

The profile formula is the brief's formula:

```
slip      = max(c * slippage_bps / 10_000, min_abs_slippage)
buy_fill  = clamp(c + slip, tick, 1 - tick)
sell_fill = clamp(c - slip, tick, 1 - tick)
```

`tick = 0.001`, the observed tape price grid. Book's fallback is Conservative,
never Frictionless. An invalid profile parameter rejects the run.

## 8. Metrics

Per `(cohort, delay, profile)`:

- signals, filled, missed, partial fills, capacity-capped fraction, duplicate
  and cap skips, unresolved positions;
- gross PnL, slippage cost, net PnL excluding fees, net ROI on bankroll, cost in
  bps, turnover, max drawdown in USD and % of bankroll;
- top-wallet and top-month share of total absolute net PnL;
- per-wallet and per-month contributions;
- mean and median `delay_move_bps`.

Monthly path: closed trades by exit month (gross, slippage, net, ROI, trade
count). Aggregate: mean, sample sd, Newey–West lag-1 t, power at α = 0.05 and
minimum detectable effect; null when fewer than six months have a closed trade.
Cohorts are reported side by side and are never pooled.

## 9. Gate

The gate is a pre-declared **scoping** gate at the 5-minute delay, not a
verdict. All checks must hold:

| Check | Threshold |
|---|---|
| Net positive under Conservative | `net_excl_fees > 0` |
| Net positive under Stress | `net_excl_fees > 0` |
| Capacity-capped fraction | ≤ 0.25 |
| Top wallet absolute share | ≤ 0.50 |
| Top month absolute share | ≤ 0.50 |
| Months with a closed trade | ≥ 6 |
| Filled signals | ≥ 30 |

Result labels: `feasible_under_assumptions`,
`not_feasible_under_assumptions`, `inconclusive`, or
`inconclusive_insufficient_signals`. A Cohort B pass does not validate Cohort A;
they are different selection mechanisms.

## 10. Data and change control

- Fills come from a **freshly rebuilt** event frame whose sidecar
  `data_version` equals the current `factor_data_version()` and whose row count
  equals `2 ×` the current tape fill count. A stale event cache is a hard
  failure.
- Cohort A membership is taken frozen from Experiment C and is never
  recomputed. The membership panel (`044734f0…`) and the current tape
  (`73c737dd…`) are different versions; that difference is recorded in
  the artifact and the note, never hidden.
- A missing settlement file, a foreign panel version, or a version mismatch is
  a hard failure naming the dataset. Nothing silently falls back to another
  source.
- Any change to cohorts, windows, delays, fill model, sizing, exits, profiles,
  metrics or gate is a new registration with a new hash.

## 11. Forbidden claims

Do not describe any result as profitable, significant, effective, working or
tradeable. Do not use Cohort B as a selector. Do not use Frictionless as the
headline. Do not add live orders or venue credentials.
