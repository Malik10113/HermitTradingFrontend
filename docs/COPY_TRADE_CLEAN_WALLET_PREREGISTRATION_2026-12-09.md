# Copy-trade clean-wallet sensitivity — frozen preregistration (2026-12-09)

> **Status: `frozen_before_run`.** Written before the bucket table is computed.
> **Research-only**: no profitability, significance, effectiveness or
> tradeability claim, no order placed, no venue credential used, no fund moved.
> This is a **diagnostic** about *who* carries the taker markout, not a selector
> and not a strategy.

- Relationship: a **new** registration. It reuses the role-split / capture-curve
  panel (`var/research/copy_trade_panel.parquet`, schema `copy_trade_panel.v1`)
  and the `wallet_inventory_completeness` arithmetic in
  `backend/data/factors/tape.py`, but it changes nothing in them.
- It exists because the programme's only surviving signal is a **taker**
  markout (+41.63 bp at 30 s), and a taker fill by a wallet whose sells exceed
  its recorded buys may be reading inventory that came from off-tape transfers
  or conversions, not from information the copier can see.

## 1. Question

Is the cohort's taker markout **concentrated in wallets whose tape inventory is
not covered by recorded buys?**

Restated as the falsifiable form: split Cohort A taker fills by a strictly
causal, per-fill measure of how much of the wallet's sold inventory was never
bought on the tape, and ask whether the 30 s markout rises with that measure.
If the markout is the same in fully covered and uncovered wallets, the
inventory-coverage story carries no information and the taker result stands on
its own. If it is concentrated in uncovered wallets, the taker result is
partly a measurement of off-tape inventory moves and must be labelled as such.

**Non-claims.**

- Coverage is **not** a proxy for skill, honesty or profitability. An uncovered
  sell can be a legitimate conversion or transfer; the tape cannot say which,
  and the code's `cause` is the constant `'unknown'`.
- A high-naked wallet is not excluded from anything. No wallet is dropped by
  this study.
- The result is a description of the panel, not a re-estimate of the programme.
- "Clean" means *fully covered on the tape*, nothing else.

## 2. Coverage definition

Per fill, two numbers, both from the same arithmetic as
`wallet_inventory_completeness` in `backend/data/factors/tape.py`:

- **Grouping:** `(wallet, condition_id, token_symbol)` — YES and NO are separate
  token inventories, and a complement buy never covers a same-side sell.
- **Ordering:** `(timestamp, log_index, tie_break)` within the group, exactly as
  the clamp already sorts. The tie-break is the existing `_order_tie_break`
  helper; it is not re-invented here.
- **Clamp:** cumulative signed tokens, with a **reflecting barrier at zero**:
  `position = cumulative − min(cum_min(cumulative), 0)`. A sell larger than the
  recorded buys sells what is held and contributes the remainder to the
  uncovered amount; the balance never goes negative.
- **Uncovered remainder per fill:** `uncovered = delta − quantity`, where
  `delta` is the step the clamped position actually took and `quantity` is the
  signed fill. A buy or a fully covered sell has `delta == quantity`; a refused
  sell pulls the position to zero and leaves `uncovered > 0`. The floating-point
  guard is the existing relative epsilon, `|quantity| × 1e-12`, far below the
  venue's 1e-6 token precision.
- **Naked notional:** `naked_notional_usd = uncovered × exec_price`.

Wallet-level share (the registered evaluand):

```
naked_share = naked_notional_usd / sell_notional_usd
```

where `sell_notional_usd` is the sum of `|signed_tokens| × exec_price` over the
wallet's priced sells. `naked_share` is **null when the wallet has no priced
sell** — a wallet that only buys has nothing to be naked and is not "clean", it
is *not applicable*, and it is never coerced to 0 or 1.

### 2.1 Causal, per-fill coverage

The wallet-level share is a whole-history summary and is retrospective. The
study therefore also computes a **row-level** flag that only looks backward:

- At each fill, run the same clamp over the same group using only events whose
  ordering key is `<=` the fill's own key (inclusive of the fill).
- `naked_notional_at_fill_usd` is the running uncovered notional accumulated up
  to and including that fill.
- `covered` is `true` exactly when `naked_notional_at_fill_usd == 0` **and** the
  group has at least one priced prior event; it is `false` when the running
  uncovered notional is `> 0`, and null when the ordering key is incomplete
  (missing `log_index`/tie-break) so the clamp cannot be evaluated.
- No forward fill, no interpolation, no using a later row to label an earlier
  one. A row whose coverage cannot be computed causally is null and is counted,
  never guessed.

Both the wallet-level bucket (retrospective, the registered primary split) and
the row-level `covered` flag (causal, the registered sensitivity) are reported.
They are different questions and are never mixed into one column.

## 3. Fixed buckets

Wallet-level `naked_share` buckets, frozen before the run:

| Bucket | Label | Meaning |
|---|---|---|
| exactly `0` | `clean` | every priced sell fully covered by tape buys |
| `(0, 0.05]` | `near_clean` | at most 5% of sold notional uncovered |
| `(0.05, 0.2]` | `partial` | 5–20% uncovered |
| `(0.2, 1]` | `naked` | more than 20% uncovered |

Rules:

- Edges are inclusive on the upper bound, as written: a share of exactly 0.05 is
  `near_clean`, exactly 0.2 is `partial`.
- A share `> 1` (possible only through a data defect, since uncovered sells
  cannot exceed sold notional by construction) is clamped to the `naked` bucket
  and counted in `naked_share_gt_1_rows`; the clamping is reported, not hidden.
- Null-share wallets (no priced sell) form their own `not_applicable` row in the
  wallet-count table and contribute **no** fill to the bucket markout table,
  because the study asks about sold inventory. Their fill count is still
  reported.
- Assignment is per wallet, so a wallet appears in exactly one bucket. The
  bucket table's fill counts must sum to the priced-sell wallets' taker fills,
  and that identity is an acceptance check.

## 4. Decision rule (fixed in advance)

The primary question is answered at the **wallet** level:

- If at least one wallet has `naked_share == 0`, the `clean` bucket exists and
  the comparison in §5 is run as registered.
- If **no** wallet has `naked_share == 0`, report the verdict
  **`clean_set_empty`**, state the wallet and fill counts, and report the
  **row-level** `covered` subset as the registered fallback sensitivity. Do not
  merge the lowest non-zero bucket into `clean`, do not widen the edge, do not
  lower the threshold, and do not retry with a different clamp. The threshold is
  not a tunable.

This rule is registered **after** a prior observation on a 304-wallet subset:
strict `naked_share == 0` wallets were **empty** on that subset. That
observation is the reason the fallback exists and is recorded here so it cannot
be mistaken for a post-hoc concession. If the full panel reproduces it, the
primary wallet-level question is **unanswerable as posed** and the honest
result is `clean_set_empty` plus the causal row-level subset — that outcome is a
finding, not a failure of the run.

## 5. Metrics

Per bucket, and for the full panel as reference:

- **Primary:** notional-weighted forward taker markout at **30 s**, in basis
  points of the fill price, as already defined in the role-split registration.
- **Capture:** mean capture ratio at **5 s** and **15 s** against the 30 s raw
  move (`mean(capture) / mean(raw)`), same construction as the capture curve.
- **Role split:** taker and maker share of fills in the bucket, with each role's
  30 s markout, so the bucket is not confounded with the cohort's 89%-maker mix.
- **Counts:** wallets, fills, and priced-sell wallets per bucket.
- **Interval:** bootstrap **by wallet**, seed `20261209`, **2,000 resamples**,
  resampling wallets with replacement and re-weighting their fills. The
  interval is a 5–95% percentile interval. Fills are clustered in wallets, so a
  fill-level bootstrap would overstate precision and is not used.

The primary contrast is `naked` minus `clean` on the 30 s taker markout; the
registered reading is the sign and whether the interval excludes zero, with the
`clean_set_empty` rule of §4 taking precedence over the contrast.

## 6. Acceptance and falsification

**Acceptance.**

1. The four bucket labels are exactly `clean`, `near_clean`, `partial`,
   `naked`; edges are `0`, `0.05`, `0.2`, `1` and no others.
2. Every priced-sell wallet lands in exactly one bucket; bucket wallet counts
   sum to the priced-sell wallet count.
3. Every row's `covered` flag is either a causal evaluation or null with a
   recorded reason; no row uses future fills.
4. `naked_share` is null exactly when the wallet has no priced sell.
5. The full-panel reference markout is reproduced; a mismatch with the
   role-split artifact is a named failure, not a new baseline.
6. Both the wallet-level bucket table and the row-level `covered` table are
   present, each labelled with which split it is.
7. Determinism: same panel, same code → identical bytes. No wall-clock input
   except the git SHA.

**Falsification (registered in advance).**

- The inventory-coverage hypothesis is **not supported** if the `naked` bucket's
  30 s taker markout interval overlaps the `clean` bucket's, or if the
  `naked`-minus-`clean` difference interval includes zero. In that case the
  taker markout is not a function of tape-inventory coverage and the programme
  reads the taker result without an inventory caveat.
- It is **supported** only if the `naked` bucket is higher and the difference
  interval excludes zero, *and* the `clean` bucket is non-empty under §4. If
  the clean set is empty, no support claim is made at the wallet level; the
  row-level subset is reported as a descriptive sensitivity only.
- A bucket whose fill count is below **200** is reported but carries no verdict;
  the bucket is pooled into the adjacent one only if that pooling was registered
  here — it was not, so the bucket is shown sparse.
- Any post-hoc re-bucketing, edge change or wallet exclusion voids the
  registration and must be written as a **new** dated file.

## 7. Artifacts

- `var/factors/copy_trade_clean_wallet.json` — schema
  `copy_trade_clean_wallet_v1`: bucket aggregates, wallet/fill counts, the
  `covered` row-level table, `clean_set_empty` bool, bootstrap settings echoed,
  git SHA, panel `data_version`.
- `var/factors/copy_trade_clean_wallet_trades.parquet` — one row per panel fill
  with at minimum: `wallet`, `condition_id`, `token_symbol`, `timestamp`,
  `role`, `exec_price`, `shares`, `notional_usd`, `covered` (bool/null),
  `naked_notional_at_fill_usd`, `wallet_naked_share` (null when no priced sell),
  `coverage_bucket`, `markout_bp_30s`, `markout_bp_5s`, `markout_bp_15s`,
  `capture_5s`, `capture_15s`, `league`, `decision_month`.
- `var/factors/copy_trade_clean_wallet_note.md` — short human note; no number
  that is not in the JSON.

Every table carries the split it belongs to (`wallet_bucket` or
`row_covered`) and the regime it was measured under (`gross`, per the fee
registration); no net table is produced by this study.

## 8. Reconciled input facts

- `var/research/copy_trade_panel.parquet` carries `token_symbol`,
  `exec_price`, `shares`, `cost_usd`, `league`, `timestamp`, `role`, and the
  forward markout columns at 5/15/30 s used here.
- The clamp needs `condition_id`, `log_index` and the tie-break column; where a
  panel row lacks them, its row-level coverage is null (recorded above), never
  approximated from `timestamp` alone.
- Prior observation, recorded verbatim: strict `naked_share == 0` wallets are
  empty on the 304-wallet panel. This study does not tune that away; §4 handles
  it as a registered verdict.
- The panel's `fees_usd` is null everywhere and no fee column exists; this study
  is measured **gross** only, and its markout columns must be byte-identical to
  the role-split artifact's.

## 9. Frozen edges

- Buckets, decision rule, metrics, bootstrap seed and resample count are frozen
  as written.
- The study is measured on the cohort as already defined; it adds no wallet
  filter, no price band and no delay.
- A change to §2, §3 or §4 is a **new dated registration**. This file is not
  edited after a result; it is superseded and the superseding file is named.
