# Copy-trade fee regimes — corrected preregistration (2026-12-09)

> **Status: `corrected_registration`.** The original text of this file was
> registered before the first fee computation. Review of that text against the
> runner found the defects listed under **Registration correction** below; the
> runner and the artifacts were corrected in full and this file is the corrected
> registration of record for the corrected artifacts. This is a **research-only**
> registration. It makes no profitability, significance, effectiveness or
> tradeability claim, and it does not change the frozen execution engine. No
> order is placed, no venue credential is used and no fund moves. "Net" in every
> downstream table means *gross minus modelled slippage and fees under one named
> regime*, nothing more.

- Relationship: a **new** registration for the fee layer. The role-split,
  capture-curve, direction and wallet-skill registrations are not edited.
- Inputs it sits on: `var/research/copy_trade_panel.parquet` (schema
  `copy_trade_panel.v1`) and
  `var/factors/copy_trade_entry_attribution_trades.parquet`.
- Reconciled with the published Polymarket fee schedule (docs `trading/fees`
  and `changelog`) as of this date.

## Registration correction (2026-12-09)

The original version of this registration was defective in the following
contract-level ways. Each defect is corrected in the section named:

1. §6 and §8 fixed the net identity as
   `wallet_leg_gross_usd − fees_usd`. `wallet_leg_gross_usd` is the copy's
   wallet-sell leg PnL, not the copy's net base; the runner subtracts fees from
   `net_pnl_excl_fees_usd = gross_pnl_usd − slippage_cost_usd`. Corrected in
   §6 and §8.
2. §9 named `copy_trade_fee_regime.json` (schema `copy_trade_fee_regime_v1`)
   and a per-trade parquet. The runner writes
   `copy_trade_fee_rescore.json` (schema `copy_trade_fee_rescore_v1`,
   `schema_version` 4) and `copy_trade_fee_rescore_note.md`, and it writes no
   per-trade parquet. Corrected in §9.
3. §2 and §5 said maker fills pay zero while the re-score charged every row,
   including makers. The panel runner now gates on `role`: taker rows are
   charged, maker rows carry fee 0 and `fee_status = "maker_exempt"`. The copied
   trades are taker by construction and are charged. Corrected in §2, §3
   and §6.
4. §1, §3 and §5 registered a `maker_rebate` regime and an unproduced rebate
   ledger. The runner refuses that regime and emits no rebate column. The rebate
   is out of scope for this artifact and is deferred to a separate registration.
   Corrected in §3 and §5.
5. §4 named the 2026-02-18 exception without the league codes the runner
   actually matches. Corrected in §4.
6. §6 and §8 treated a zero-rate regime as needing a priced leg and treated an
   unpriced exit as zero-filled. The zero-rate regime returns fee 0 without a
   price; `exit_unpriced` is counted and excluded from net, never zero-filled.
   Corrected in §6 and §8.

The correction changes contract wording, not the registered question or the
regime rates. The corrected runner and the regenerated artifacts were produced
together; this corrected text was fixed against that code before any corrected
result was read for reporting, and the corrected artifacts are a complete
re-run of every registered regime. No result was selected, no threshold was
tuned after a result, and every registered regime and every output row is
published in full. The original artifacts are superseded, not reinterpreted.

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

The maker rebate is **not** a fifth question here. It is a role-conditional
credit ledger, the runner does not accept it as a regime, and it is deferred to
a separate registration (§5).

**Non-claims.**

- No regime here is a forecast of the venue's future schedule.
- `historical` is **accounting only**: it describes what the published schedule
  would have charged, not what a copier could have known or paid.
- No fee is invented for a fill whose price is missing; such rows are null and
  counted, never filled with a plausible number. The one exemption is a
  zero-rate regime, whose fee is zero by definition and needs no price.
- A net number is not a PnL claim. It is gross markout minus modelled slippage
  and cost and is always shown with its regime badge.
- No claim that any wallet, delay, role or league is profitable after fees.
- No maker-rebate amount is reported, estimated or tabulated by this artifact.

## 2. Published fee facts and the role gate (source of truth)

Polymarket charges a **taker fee only**; maker fills pay zero. The published
formula, in dollars, is:

```
fee_usd = C × rate × p × (1 − p)
```

where `C` is the number of shares (contracts) traded, `rate` is the taker rate
for the market's category, and `p` is the **price of the traded token**, in
0–1 probability units.

Role gate, which the implementation must preserve:

- The **copy side is taker**: every copied trade in the re-scored trade layer is
  an aggressive fill and is charged the regime's taker rate. The trade table
  therefore carries no maker rows and no role column.
- The **event panel carries both roles**. The panel re-score charges
  `role = "taker"` rows only. A `role = "maker"` row pays exactly 0, is labelled
  `fee_status = "maker_exempt"`, and keeps its raw markout unadjusted. A row
  with no role is `role_missing` and is not charged.
- A maker rebate is not a regime and is not modelled here (§5).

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
- Maker rebate, recorded for provenance only and **not modelled**: 25% of
  collected taker fees before 2026-07-10 and 15% after; the current Nov-2026
  tiering is 3/7/10/15% by volume. None of these enters this artifact.

## 3. Regimes

One user-facing regime label per table. A table carries exactly one label. The
runner accepts exactly these four names and raises on any other, including
`maker_rebate`.

| Regime | Taker rate | Effective dates | Purpose |
|---|---|---|---|
| `gross` | 0 | all | reference markout, no cost |
| `cost_5pct` | 0.05 | all fills | constant worst-current-cost view |
| `cost_3pct` | 0.03 | all fills | constant earlier-rate view |
| `historical` | dated (§4) | per fill `ts` | accounting only |

`cost_5pct` and `cost_3pct` are **constant-rate counterfactuals**: the same rate
is applied to every taker fill regardless of its timestamp, category or league.
They exist so that a model can be trained and tested under one fixed cost
without leaking the schedule. `historical` is the only regime that varies by
date, and it is never a training target. `gross` is the zero-rate regime: its
fee is 0 for every row, including a row with no usable price.

## 4. Historical schedule

Rate resolution is by the fill's `entry_ts` (UTC), falling back to `signal_ts`
if `entry_ts` is null. Dates are inclusive-start, exclusive-end. `league` is the
attribution file's stored tape code, matched after normalisation: lower-case,
with every non-alphanumeric run collapsed to one space.

- **Serie A** codes: `ita1`, `serie a`, `seriea`.
- **NCAAB** codes: `ncaab`, `ncaa b`, `ncaab mens`.
- The **2026-02-18** exception applies **only** to those mapped codes. Any
  other league — including an unknown or missing league — follows the
  all-sports column and is charged 0 before 2026-03-30.
- The current attribution and panel artifacts carry only the codes `epl`, `lal`,
  `bun` and `fl1`; no current row matches the 2026-02-18 exception. NCAAB is
  mapped in the runner for a future dataset but is absent from this one.

| From (UTC) | To (UTC, exclusive) | Serie A / NCAAB codes | All other sports |
|---|---|---|---|
| open | 2026-02-18 | 0.00 | 0.00 |
| 2026-02-18 | 2026-03-30 | 0.03 | 0.00 |
| 2026-03-30 | 2026-07-10 | 0.03 | 0.03 |
| 2026-07-10 | open | 0.05 | 0.05 |

Rules for the schedule:

- The interval lookup uses **UTC only**. A naive datetime is a bug, not a
  default.
- A fill exactly on a boundary date uses the later rate (inclusive start).
- A row with an unparseable or missing timestamp cannot be placed on the
  schedule: its rate is `null`, so its fee is `null` and the row is counted
  under the relevant `*_unpriced` status. It is not assigned the latest rate.
- League matching is literal on the normalised codes above and nothing else.

## 5. Maker rebate (out of scope)

The rebate is distribution of collected taker fees to makers. It is a separate
role-conditional ledger, not a taker fee regime:

- It is **not** one of the four regimes in §3, the runner refuses
  `maker_rebate`, and this artifact emits no `maker_rebate_usd`,
  `maker_rebate_share` or rebate table.
- An all-zero rebate table is **not** registered or produced. A zero table
  would falsely assert that no rebate was earned and would invite a later run to
  read it as a result.
- The 25%/15% shares and the Nov-2026 tiering are recorded only so that a future
  role-conditional registration can name them; no tier is inferred from tape
  volume and no rebate is netted into a taker net.
- A maker fill in the panel still pays 0 under every regime of §3; that is a
  fee exemption, not a rebate.

## 6. Legs and accounting

Per copied trade, the entry and exit are costed separately. The copied trade is
a taker fill (§2), so every copied trade is charged under a positive-rate
regime.

- **Entry leg:** a copy taker buy pays
  `shares × rate × entry_price × (1 − entry_price)`, using `copy_entry_vwap`
  (or `entry_cost_usd / shares` when `copy_entry_vwap` is null and both are
  priced).
- **Wallet-sell exit leg:** when the followed wallet sells and the copy exits by
  selling (`exit_kind` a sell), the taker fee is charged on the sold notional at
  the derived exit price:

  ```
  exit_price = copy_entry_vwap + wallet_leg_gross_usd / shares_sold
  ```

  where `wallet_leg_gross_usd` is the copy's wallet-sell leg **PnL** (gross PnL
  minus the settlement leg), not the followed wallet's proceeds. The implied
  price must be a probability: if `shares_sold <= 0` or the result is outside
  `(0, 1]`, the exit fee is `null`, the row's status names the unpriced exit,
  and the row is excluded from the net aggregate. It is never clamped or
  guessed.
- **Settlement exit leg:** when the position settles (`shares_settled > 0`), the
  settlement leg is **fee-free** in the base case (`settlement_fee_rate = 0`),
  because settlement is a redemption, not a trade. This is an assumption, not a
  published certainty: if a venue fee on settlement is later confirmed, the
  registration is superseded, not silently edited. A positive rate would be
  charged on `shares_settled × 1.0` and would be a new registration.
- `entry_cost_usd` is the notional basis; the entry fee is an **additional**
  cost and is never folded into `entry_cost_usd`. Gross stays gross.
- **No fee is invented for a missing price.** If `copy_entry_vwap` /
  `entry_cost_usd` / `shares` cannot produce a price for a leg, that leg's fee
  is `null`, the row's `fee_status` names why, and the row is excluded from net
  aggregates while remaining visible in counts. The exception is a zero-rate
  regime: it returns fee 0 without requiring a price, because the fee is zero by
  definition.
- **Unresolved trades** have no observed exit leg. Their fee covers the entry
  only, the row is labelled `unresolved`, and no exit fee is invented.

**Fee bps, each with its own denominator:**

- `fee_bps_entry = 10,000 × fee_entry_usd / (shares × entry_price)`, null when
  the denominator is missing or zero.
- `fee_bps_exit = 10,000 × fee_exit_usd / exit_notional_usd`, where
  `exit_notional_usd = shares_sold × derived_exit_price + shares_settled × 1.0`;
  null when the notional is non-positive or the fee is null.
- The trade aggregate's `fee_bps_of_notional = 10,000 × Σ fees_usd /
  Σ |entry_cost_usd|` over the same **priced row set** as the money columns
  below; null when the aggregate notional is non-positive.
- The panel's `fee_bps_entry` is `rate × (1 − p) × 10,000` for a charged taker
  row and 0 for a maker/zero-rate row; the panel aggregate weights it by fill
  notional.

**Net basis.** The identity is:

```
net_pnl_excl_fees_usd = gross_pnl_usd − slippage_cost_usd
net_pnl_after_fees_usd = net_pnl_excl_fees_usd − fees_usd
```

The artifact labels this `net_basis = "gross - slippage - fees"`. Gross and
slippage are read from the frozen artifact and are never recomputed. The
gross, slippage and net-excl columns are summed over the **price-valid row
set**, and the fee and net columns over the subset of those rows that also
carry a fee and a stored net. An aggregate row therefore satisfies the identity
except for a membership split (which fails closed) or a retained stored-slippage
departure (which is counted and bounded, never overwritten). The full-population
gross and net-excl sums are published
separately as `gross_pnl_all_rows_usd` and `net_pnl_excl_all_rows_usd`, and a
fee charged to a row with no stored net is published as
`fees_without_net_usd`, never folded into the identity.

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

1. `gross_pnl_usd − slippage_cost_usd = net_pnl_excl_fees_usd` and
   `net_pnl_excl_fees_usd − fees_usd = net_pnl_after_fees_usd` for every priced
   row, and within **1e-6 USD** on every aggregate, including `gross`, except
   in the two documented cases. (a) A null-fee or null-net row moves the gross
   and net-excl sums without moving the fee and net sums; that is a membership
   split and it **fails closed**. (b) A row whose stored slippage is
   authoritative moves the gross sum away from the published slippage sum by
   exactly `(gross_pnl_usd − net_pnl_excl_fees_usd) − stored_slippage`; that
   departure is counted per regime, bounded by
   `trades_identity_max_abs_stored_slippage_departure_usd` and subtracted before
   the tolerance test, so it **does not fail**. An arithmetic residual beyond
   the tolerance on a group whose membership is clean **fails closed**, and the
   artifact is not written. The all-rows gross and net-excl sums are published
   separately and are not expected to satisfy the identity when a null-fee row
   exists.
2. Every table carries a **regime badge** naming one of `gross`, `cost_5pct`,
   `cost_3pct`, `historical`.
3. **No mixed-regime table.** A table that shows gross and net together keeps
   them in separate, labelled columns; it never averages across regimes.
4. `historical` is labelled **accounting only** wherever it appears.
5. `fees_usd` is null, never zero, where a positive-rate price is missing or
   invalid; the null count is reported through `fee_status_counts`. Under a
   zero-rate regime the fee is 0 by definition and needs no price.
6. Maker panel rows pay exactly 0, carry `maker_exempt`, and are never charged
   a taker fee or credited a rebate. Copied-trade rows are all taker and are all
   charged under a positive-rate regime.
7. Determinism: same inputs, same regime, same code → identical artifact bytes.
8. Re-run equality: the per-group `gross_pnl_usd`,
   `net_pnl_excl_fees_usd` and `gross_pnl_all_rows_usd` are identical across the
   four regimes, and the `gross` regime's net-after equals its net-excl. Gross
   and slippage are read from the frozen attribution artifact, not recomputed.
9. The artifact path, schema id and `schema_version` named in §9 exist and
   match. No per-trade parquet is required and none is claimed. The artifact
   also exports `trades_identity_mismatch_count`,
   `trades_identity_membership_mismatch_count`,
   `trades_identity_arithmetic_mismatch_count`,
   `trades_stored_slippage_mismatch_count`,
   `trades_identity_max_abs_delta_usd`,
   `trades_identity_max_abs_residual_usd`,
   `trades_identity_max_abs_stored_slippage_departure_usd` and
   `trades_identity_tolerance_usd`. A non-zero published-basis identity delta on
   a group whose membership is clean fails the run closed (F1G-001). The
   tolerated class is the stored-slippage departure: it is counted per regime,
   bounded by `trades_identity_max_abs_stored_slippage_departure_usd` and never
   fails, while a membership split or an arithmetic residual beyond the
   tolerance always does.

## 9. Artifacts

- `var/factors/copy_trade_fee_rescore.json` — schema
  `copy_trade_fee_rescore_v1`, `schema_version` 4. It carries:
  - `regimes` (the four accepted labels) and `regime_badges`;
  - `trades`: per regime, per `(cohort, delay_seconds, decision_month)` rows
    with `n_trades`, `n_fees_present`, `n_fees_null`, `n_money_priced`,
    `n_price_valid`, `stored_slippage_mismatch_count`, `n_membership_split`,
    `gross_pnl_usd`, `slippage_cost_usd`, `net_pnl_excl_fees_usd`,
    `fees_usd`, `net_pnl_after_fees_usd`, `identity_delta_usd`,
    `expected_stored_slippage_delta_usd`,
    `max_abs_stored_slippage_departure_usd`, `net_basis`,
    `gross_pnl_all_rows_usd`, `net_pnl_excl_all_rows_usd`,
    `fees_without_net_usd`, `fees_charged_usd`, `fee_bps_of_notional`,
    `net_roi_on_notional` and `regime_badge`;
  - the trade identity summary per regime:
    `trades_identity_mismatch_count`,
    `trades_identity_membership_mismatch_count`,
    `trades_identity_arithmetic_mismatch_count`,
    `trades_stored_slippage_mismatch_count`,
    `trades_identity_max_abs_delta_usd`,
    `trades_identity_max_abs_residual_usd`,
    `trades_identity_max_abs_stored_slippage_departure_usd` and
    `trades_identity_tolerance_usd`;
  - `panel`: per regime and `role`, fill counts, notional, `fee_bps_entry`,
    `markout_bp_<h>`, `net_markout_bp_<h>` (entry fee subtracted once),
    `net_markout_roundtrip_bp_<h>` (fee subtracted twice, a labelled upper
    bound) and null counts;
  - `fee_status_counts` for the trade layer, using the status vocabulary
    `priced`, `unresolved`, `exit_unpriced`, `entry_unpriced`, `entry_invalid`,
    `exit_invalid`, `entry_and_exit_unpriced`; the panel additionally labels
    `maker_exempt` and `role_missing`;
  - `inputs` (path, `sha256_16`, rows), `settlement_fee_rate`,
    `settlement_fee_source`, `code_version` (`git_sha` and
    `script_sha256_16`), `artifact_paths` and `limitations`.
- `var/factors/copy_trade_fee_rescore_note.md` — a note rendered from the JSON
  alone. It prints the per-regime trade table, the panel table, the fee-status
  and slippage-source counts, the stored-slippage count with its departure and
  residual bounds, the limitations verbatim, and the provenance block (input
  paths and `sha256_16`, `git_sha`, schema id and version). Every number and
  every label in it is read from the artifact; the note computes and types
  none.
- **No per-trade parquet is produced** by this artifact. The earlier
  registration's `copy_trade_fee_regime_trades.parquet` requirement is
  withdrawn: the runner writes JSON and the note only, and the audit is against
  the JSON aggregates and `fee_status_counts`. A per-row fee table would be a
  new artifact under a new schema, not a promise this registration can make.
- The JSON does not echo the historical schedule table; the schedule is frozen
  by §4 in `backend/data/copy_trade/fee_regime.py` and the artifact records the
  code version (`code_version.git_sha`) that applied it. A later run proves
  which schedule it used from the git SHA and the frozen module, not from an
  echo.

Schemas are additive: a later field may be appended, an existing field's meaning
may not change. A changed meaning is a **new** schema version and a new
registration.

## 10. Reconciled input facts

Recorded so the run does not re-derive them, and so a mismatch is a named
failure rather than a silent join:

- `var/research/copy_trade_panel.parquet` carries `token_symbol`, `exec_price`,
  `shares`, `cost_usd`, `league`, `timestamp`, `role`, and the forward markout
  columns. Its leagues are `epl`, `lal`, `bun` and `fl1`.
- `var/factors/copy_trade_entry_attribution_trades.parquet` carries
  `copy_entry_vwap`, `shares`, `entry_cost_usd`, `exit_kind`, `shares_sold`,
  `shares_settled`, `wallet_leg_gross_usd`, `gross_pnl_usd`,
  `net_pnl_excl_fees_usd`, `signal_ts`, `entry_ts`, `exit_ts`, `decision_month`,
  `league`.
- The gross artifacts set `fees_usd = null` everywhere; the fee layer is the
  only producer of fee and net-after-fee columns. Gross and slippage are read
  from the attribution artifact and are not recomputed.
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
