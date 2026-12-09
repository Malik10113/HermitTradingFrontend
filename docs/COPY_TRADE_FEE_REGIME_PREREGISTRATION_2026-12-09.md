# Copy-trade fee regimes — frozen preregistration (2026-12-09)

> **Status: `frozen_before_run`.** Written before any fee-adjusted computation is
> run. This is a **research-only** registration. It makes no profitability,
> significance, effectiveness or tradeability claim, and it does not change the
> frozen execution engine. No order is placed, no venue credential is used and
> no fund moves. "Net" in every downstream table means *gross minus modelled
> fees under one named regime*, nothing more.

- Relationship: a **new** registration for the fee layer. The role-split,
  capture-curve, direction and wallet-skill registrations are not edited.
- Inputs it sits on: `var/research/copy_trade_panel.parquet` (schema
  `copy_trade_panel.v1`) and
  `var/factors/copy_trade_entry_attribution_trades.parquet`.
- Reconciled with the published Polymarket fee schedule (docs `trading/fees`
  and `changelog`) as of this date.

## 1. Question and non-claims

**Question.** How much of the cohort's measured taker markout survives published
Polymarket fees, under a constant-rate view and under the historical dated
schedule?

Four separate questions, answered separately and never averaged together:

1. `gross` — the markout with zero fees. This is the reference the programme
   already reports.
2. `cost_5pct` — every taker fill charged the current top sports taker rate.
3. `cost_3pct` — every taker fill charged the pre-2026-07-10 sports rate.
4. `historical` — each fill charged the rate that was in force at its own UTC
   timestamp, under the schedule in §4.
5. `maker_rebate` — a role-conditional ledger: the share of fees a wallet would
   have earned back had its maker fills been its own, reported separately from
   1–4 and never netted against a taker fill.

**Non-claims.**

- No regime here is a forecast of the venue's future schedule.
- `historical` is **accounting only**: it describes what the published schedule
  would have charged, not what a copier could have known or paid.
- No fee is invented for a fill whose price is missing; such rows are null and
  counted, never filled with a plausible number.
- A net number is not a PnL claim. It is gross markout minus a modelled cost and
  is always shown with its regime badge.
- No claim that any wallet, delay, role or league is profitable after fees.

## 2. Published fee facts (source of truth)

Polymarket charges a **taker fee only**; maker fills pay zero. The published
formula, in dollars, is:

```
fee_usd = C × rate × p × (1 − p)
```

where `C` is the number of shares (contracts) traded, `rate` is the taker rate
for the market's category, and `p` is the **price of the traded token**, in
0–1 probability units.

Consequences that the implementation must preserve:

- The fee is **symmetric in dollars** around `p = 0.5`: `p(1−p)` is the same for
  a token at 0.3 and its complement at 0.7. There is no "cheap leg is free"
  shortcut, and no directional bias from fees.
- As a fraction of the traded **notional** (`C × p`), the fee is
  `rate × (1 − p)`. It vanishes at `p → 1` and is largest at `p = 0.5`.
- The rate is per market category, not per wallet. A wallet's role (maker or
  taker) selects whether the fee applies, not its rate.

Published dates (UTC):

- Sports taker rate **0.03** from **2026-03-30**.
- Sports taker rate **0.05** from **2026-07-10**.
- **Serie A** and **NCAAB** carried the taker fee from **2026-02-18**.
- Maker rebate: **25%** of collected taker fees before **2026-07-10**; **15%**
  after. Current Nov-2026 tiering is 3/7/10/15% by volume (recorded, not used in
  the base case; see §5).

## 3. Regimes

One user-facing regime label per table. A table carries exactly one label.

| Regime | Taker rate | Effective dates | Purpose |
|---|---|---|---|
| `gross` | 0 | all | reference markout, no cost |
| `cost_5pct` | 0.05 | all fills | constant worst-current-cost view |
| `cost_3pct` | 0.03 | all fills | constant earlier-rate view |
| `historical` | dated (§4) | per fill `ts` | accounting only |
| `maker_rebate` | per role (§5) | all fills | role-conditional ledger |

`cost_5pct` and `cost_3pct` are **constant-rate counterfactuals**: the same rate
is applied to every fill regardless of its timestamp, category or league. They
exist so that a model can be trained and tested under one fixed cost without
leaking the schedule. `historical` is the only regime that varies by date, and
it is never a training target.

## 4. Historical schedule

Rate resolution is by the fill's `entry_ts` (UTC), falling back to `signal_ts`
if `entry_ts` is null. Dates are inclusive-start, exclusive-end. `league` is the
attribution file's league field; the venue category is football/sports unless
the row is Serie A or NCAAB.

| From (UTC) | To (UTC, exclusive) | Serie A / NCAAB | All other sports | Maker |
|---|---|---|---|---|
| open | 2026-02-18 | 0.00 | 0.00 | 0.00 |
| 2026-02-18 | 2026-03-30 | 0.03 | 0.00 | 0.00 |
| 2026-03-30 | 2026-07-10 | 0.03 | 0.03 | 0.00 |
| 2026-07-10 | open | 0.05 | 0.05 | 0.00 |

Rules for the schedule:

- The interval lookup uses **UTC only**. A naive datetime is a bug, not a
  default.
- A fill exactly on a boundary date uses the later rate (inclusive start).
- A row with an unparseable or missing timestamp cannot be placed on the
  schedule: it is `regime = historical` with `fees_usd = null` and is counted in
  `fee_unpriced_rows`. It is not assigned the latest rate.
- A row whose `league` is unknown takes the all-other-sports column. The
  exception list is literal: `Serie A`, `NCAAB` (case- and punctuation-normalised
  exactly as the attribution file stores them) and nothing else.

## 5. Maker rebate (role-conditional ledger)

The rebate is distribution of collected taker fees to makers, so it only exists
where a wallet's fills are makers and the venue actually collected the fee.

- A **maker** fill pays `0` and *earns* `taker_counterfactual_fee × rebate_share`,
  where `taker_counterfactual_fee` is `C × rate × p × (1−p)` at the same price
  and rate and `rebate_share` is 0.25 before 2026-07-10 and 0.15 on or after.
- A **taker** fill pays its fee and **never** receives a rebate. A rebate is an
  attributed credit to a resting order; applying it to the aggressive fill that
  generated it would double-count and is forbidden.
- The rebate is a **ledger**, not a reduction of the taker markout. It is
  reported as its own column/table (`maker_rebate_usd`, `maker_rebate_share`)
  and is **not** added to `net_pnl_after_fees_usd` of any taker table.
- The Nov-2026 tiering (3/7/10/15% by wallet volume) is recorded but **not**
  modelled: wallet volume on the tape is not the venue's rebate basis, and
  inventing a tier from tape volume would be a fake number. Tier modelling stays
  deferred; the flat 25%/15% split is the only registered rebate.

## 6. Legs and accounting

Per copied trade, the entry and exit are costed separately:

- **Entry leg:** a copy taker buy pays
  `shares × rate × entry_price × (1 − entry_price)`, using `copy_entry_vwap`
  (or `entry_cost_usd / shares` when `copy_entry_vwap` is null and both are
  priced).
- **Wallet-sell exit leg:** when the followed wallet sells and the copy exits by
  selling (`exit_kind` a sell), the taker fee is charged on the sold notional at
  the exit price: `shares_sold × rate × exit_price × (1 − exit_price)`.
- **Settlement exit leg:** when the position settles (`shares_settled > 0`), the
  settlement leg is **fee-free** in the base case, because settlement is a
  redemption, not a trade. This is an assumption, not a published certainty: if
  a venue fee on settlement is later confirmed, the registration is superseded,
  not silently edited.
- `entry_cost_usd` is the notional basis; the entry fee is an **additional**
  cost and is never folded into `entry_cost_usd`. Gross stays gross.
- **No fee is invented for a missing price.** If `copy_entry_vwap` /
  `entry_cost_usd` / `shares` cannot produce a price for a leg, that leg's
  `fees_usd` is null, the row is flagged `fee_price_missing`, and it is excluded
  from net aggregates while remaining visible in counts.
- Fees are computed per leg in **dollars** first, then summed; `fee_bps` is
  `10000 × fees_usd / gross_notional_usd` and is null when the notional is zero.

Identity that must hold to the cent of the stored precision:

```
net_pnl_after_fees_usd = wallet_leg_gross_usd − fees_usd
```

## 7. Model rule

The fee is a cost applied to a decision, not a signal.

- Train on the **gross** target. The gross markout is the label; fees are not
  part of it.
- Apply the chosen **constant** fee at decision time, after the model has
  scored. The constant regimes (`cost_5pct`, `cost_3pct`) are the only ones
  eligible for model evaluation.
- **Never train on the dated schedule.** `historical` mixes cost levels across
  the sample and would leak the calendar into the label.
- If a net target is used at all, train and test under the **same** constant
  fee. A model trained on `cost_3pct` and tested on `cost_5pct` is a different
  experiment and must be labelled as such.
- No threshold, cut or bucket may be re-tuned after seeing a net result. The
  regime is chosen before the run and named in the artifact.

## 8. Acceptance

A fee result is accepted only if all of the following hold:

1. `net = gross − fees` exactly, for every row and every aggregate, in the
   stored precision (dollars, 1e-6; bp, 1e-2).
2. Every table carries a **regime badge** naming one of `gross`,
   `cost_5pct`, `cost_3pct`, `historical`, `maker_rebate`.
3. **No mixed-regime table.** A table that shows gross and net together keeps
   them in separate, labelled columns; it never averages across regimes.
4. `historical` is labelled **accounting only** wherever it appears.
5. `fees_usd` is null, never zero, where the price is missing; the null count is
   reported.
6. The `maker_rebate` ledger is separate and is never netted into a taker net.
7. Determinism: same inputs, same regime, same code → identical artifact bytes.
8. Re-run equality: the fee layer adds no nondeterminism to the gross layer
   (gross columns are byte-identical to the pre-fee artifact).

## 9. Artifacts

- `var/factors/copy_trade_fee_regime.json` — schema
  `copy_trade_fee_regime_v1`: per-regime aggregates, fee totals, unpriced-row
  counts, schedule table echo, git SHA, Nautilus-agnostic.
- `var/factors/copy_trade_fee_regime_trades.parquet` — one row per copied trade
  per regime, with at minimum:
  - `regime` (string, one of the five labels),
  - `fees_usd` (float, null when unpriced),
  - `fee_bps` (float, null when notional is zero or fees are null),
  - `net_pnl_after_fees_usd` (float, `wallet_leg_gross_usd − fees_usd`),
  - plus `wallet`, `condition_id` / market key, `league`, `role`,
    `signal_ts`, `entry_ts`, `exit_ts`, `decision_month`,
    `copy_entry_vwap`, `shares`, `entry_cost_usd`, `exit_kind`,
    `shares_sold`, `shares_settled`, `wallet_leg_gross_usd`,
    `fee_price_missing` (bool), `maker_rebate_usd` (float, null for takers).
- `var/factors/copy_trade_fee_regime_note.md` — a short human note, no new
  numbers beyond the JSON.

Schemas are additive: a later field may be appended, an existing field's meaning
may not change. A changed meaning is a **new** schema version and a new
registration.

## 10. Reconciled input facts

Recorded so the upcoming run does not re-derive them, and so a mismatch is a
named failure rather than a silent join:

- `var/research/copy_trade_panel.parquet` carries `token_symbol`, `exec_price`,
  `shares`, `cost_usd`, `league`, `timestamp`, `role`, and the forward markout
  columns.
- `var/factors/copy_trade_entry_attribution_trades.parquet` carries
  `copy_entry_vwap`, `shares`, `entry_cost_usd`, `exit_kind`, `shares_sold`,
  `shares_settled`, `wallet_leg_gross_usd`, `signal_ts`, `entry_ts`, `exit_ts`,
  `decision_month`, `league`.
- The current artifacts set `fees_usd = null` everywhere and no fee column
  exists yet. That is the state this registration fills: the gross layer is
  unpriced, and every fee number from here is explicitly modelled.
- Join key for the panel is the wallet fill identity (`wallet`, `condition_id`,
  `token_symbol`, `timestamp`); the attribution file is keyed by copied trade.
  A fill that matches no attribution row is unpriced, not zero-fee.

## 11. Frozen edges

- Regime labels and their rates are frozen as written.
- Bucket edges, if a fee table buckets by `p` or by `fee_bps`, are `0`,
  `0.5`, `1`, `2`, `5` percent of notional; they are not tuned after a result.
- The bootstrap, where a fee-adjusted interval is reported, is by wallet, seed
  `20261209`, 2,000 resamples, matching the programme's existing convention.
- Any change to §2, §4 or §5 is a **new dated registration**. This file is not
  edited after a result; it is superseded and the superseding file is named.
