# Copy-trade clean-wallet sensitivity — corrected preregistration (2026-12-09)

> **Status: `corrected_registration`.** The original text of this file was
> registered before the bucket table was computed. Review of that text against
> the runner found the defects listed under **Registration correction** below;
> the runner and the artifacts were corrected in full and this file is the
> corrected registration of record for the corrected artifacts. **Research-only**:
> no profitability, significance, effectiveness or tradeability claim, no order
> placed, no venue credential used, no fund moved. This is a **diagnostic** about
> *who* carries the taker markout, not a selector and not a strategy.

- Relationship: a **new** registration. It reuses the role-split / capture-curve
  panel (`var/research/copy_trade_panel.parquet`, schema `copy_trade_panel.v1`)
  and the `wallet_inventory_completeness` arithmetic in
  `backend/data/factors/tape.py`, but it changes nothing in them.
- It exists because the programme's only surviving signal is a **taker**
  markout (+41.63 bp at 30 s), and a taker fill by a wallet whose sells exceed
  its recorded buys may be reading inventory that came from off-tape transfers
  or conversions, not from information the copier can see.

## Registration correction (2026-12-09)

The original version of this registration was defective in the following ways.
Each defect is corrected in the section named:

1. §3 and §6 fixed the labels `clean` / `near_clean` / `partial` / `naked`, but
   the implementation and the first artifact used `zero` / `le_5pct` /
   `le_20pct` / `gt_20pct`. The runner now uses the registered labels and the
   registered edges 0, 0.05 and 0.2. Corrected in §3 and §6.
2. §4 defined `clean_set_empty` on the wallet-level strict zero set, while the
   first runner also required the row-level covered subset to be non-empty. The
   flag is now wallet-level only: `clean_set_empty = (strict_zero_wallets ==
   0)`. The covered subset is reported separately. Corrected in §4 and §6.
3. §2.1 said the running clamp was over `(wallet, condition_id, token_symbol)`
   while the first runner accumulated over the wallet only, so a naked sell in
   one market marked every later fill in every other market uncovered. The
   cumulative naked USD is now per `(wallet, condition_id, token_symbol)`.
   Corrected in §2.1.
4. §2.1 and §8 said a row-level flag was null when `log_index` / tie-break was
   missing, but the panel carries no `log_index`, so the flag could not be
   evaluated at the registered ordering key. The runner now states the
   timestamp-key approximation and its "strictest matching fill decides" rule,
   and returns null where it cannot evaluate. Corrected in §2.1 and §8.
5. §5 registered a "5–95% percentile interval", while the first runner took the
   2.5/97.5 percentiles of a 95% two-sided interval. The runner now uses
   `CI_LEVEL = 0.90`, i.e. the 5th and 95th percentiles. Corrected in §5.
6. §5/§6 fixed the contrast as `naked − clean`, while the first artifact
   computed `clean − naked`. The bootstrap statistic is now `naked − clean`, so
   a positive estimate means the naked bucket carries a higher taker markout.
   Corrected in §5 and §6.
7. §7 promised a per-fill parquet and covered / per-wallet tables the first
   runner did not write. The runner now writes the JSON tables and
   `copy_trade_clean_wallet_trades.parquet` with `wallet_bucket` and
   `row_covered`. Corrected in §7.
8. §2.2/§3 required null-share wallets to be `not_applicable`, but the first
   runner labelled them `unknown` and dropped them from the bucket summary. The
   labels are now `not_applicable` (no priced sell) and `unknown` (no coverage
   row), both carried in the counts and never coerced to clean or naked.
   Corrected in §2 and §3.
9. §5 required capture ratios, a full-panel reference row and per-bucket
   intervals, none of which the first runner produced. All three are now in the
   artifact. Corrected in §5 and §7.
10. §3 promised a `naked_share_gt_1_rows` data-defect count, which the first
    artifact did not carry. It is now emitted in `counts`. Corrected in §3.

The correction changes contract wording, not the registered question or the
bucket edges. The corrected runner and the regenerated artifacts were produced
together; this corrected text was fixed against that code before any corrected
result was read for reporting, and the corrected artifacts are a complete
re-run. No result was selected, no edge was moved, and every bucket and both
splits are published in full. The original artifact is superseded, not
reinterpreted.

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
  helper; it is `tx_fingerprint` when the tape carries it, otherwise
  `transaction_hash`, and it is absent for a frame with neither.
- **Clamp:** cumulative signed tokens, with a **reflecting barrier at zero**:
  `position = cumulative − min(cum_min(cumulative), 0)`. A sell larger than the
  recorded buys sells what is held and contributes the remainder to the
  uncovered amount; the balance never goes negative.
- **Uncovered remainder per fill:** `uncovered = delta − quantity`, where
  `delta` is the step the clamped position actually took and `quantity` is the
  signed fill. A buy or a fully covered sell has `delta == quantity`; a refused
  sell pulls the position to zero and leaves `uncovered > 0`. The floating-point
  guard is the existing relative epsilon,
  `max(|quantity|, 1) × 1e-12`, far below the venue's 1e-6 token precision.
- **Naked notional:** `naked_notional_usd = uncovered × exec_price`.

Wallet-level share (the registered evaluand):

```
naked_share = naked_notional_usd / sell_notional_usd
```

where `sell_notional_usd` is the sum of `|signed_tokens| × exec_price` over the
wallet's priced sells. `naked_share` is **null when the wallet has no priced
sell** and also **null when any of the wallet's sells has a null price**: the
sold notional is then incomplete, so a priced ratio would be a lower bound
masquerading as the registered share. Unpriced sells are counted in
`unpriced_sell_fills` and are never read as zero. A wallet that only buys has
nothing to be naked and is not "clean", it is *not applicable*, and it is never
coerced to 0 or 1.

A panel row whose wallet has no coverage row at all is `unknown` — missing is
not clean, and it is never imputed.

### 2.1 Causal, per-fill coverage

The wallet-level share is a whole-history summary and is retrospective. The
study therefore also computes a **row-level** flag that only looks backward:

- At each fill, run the same clamp over the same
  `(wallet, condition_id, token_symbol)` group using only events whose ordering
  key is `<=` the fill's own key (inclusive of the fill). A naked sell in one
  market never marks a fill in another market uncovered.
- `cum_naked_usd` is the running uncovered notional in that group up to and
  including the fill. `covered` is `true` exactly when `cum_naked_usd == 0`.
  It is `false` when the running uncovered notional is `> 0`. It is null when
  the cumulative figure is unknown — the group contains an unpriced naked sell
  — because unknown is not zero.
- **Timestamp-key approximation.** The panel does not carry `log_index`, so a
  panel row joins the tape on `(wallet, condition_id, token_symbol, timestamp)`.
  Fills that share that key share one flag, and the **strictest matching fill
  decides**: true only when every matching tape fill has a non-null cumulative
  figure of exactly zero; null if any is null; false otherwise. A panel key that
  matches no tape fill is null and is counted as unmatched — missing is not
  covered.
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
  cannot exceed sold notional by construction) lands in the `naked` bucket
  rather than being silently clamped, and is counted in
  `naked_share_gt_1_rows`; the defect is reported, not hidden.
- Null-share wallets (no priced sell, or an incomplete priced sell) form their
  own `not_applicable` row in the wallet-count table and contribute **no** fill
  to the bucket markout table, because the study asks about sold inventory.
  Their fill count is still reported. A panel wallet with no coverage row at all
  is `unknown`, separately.
- Assignment is per wallet, so a wallet appears in exactly one bucket. The
  bucket wallet counts must sum to the priced-sell wallet count, and that
  identity is an acceptance check.
- The wallet bucket table covers **all fills** of those wallets, both taker and
  maker. The markout table breaks the role out per bucket; the taker fill count
  is a subset of the bucket's total, not the whole identity.

## 4. Decision rule (fixed in advance)

The primary question is answered at the **wallet** level:

- `clean_set_empty` is **wallet-level only**:
  `clean_set_empty = (strict_zero_wallets == 0)`, where `strict_zero_wallets`
  counts wallets whose `naked_share` is exactly `0`. The row-level covered
  subset never enters this boolean.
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

On the 304-wallet panel the strict clean set is **empty**
(`strict_zero_wallets = 0`, `clean_set_empty = true`), and the row-level
`covered` subset is **not** a clean-wallet subset: it is a set of individual
fills whose cumulative naked USD is zero at that fill, and it contains fills
from wallets that are themselves `partial` or `naked`. It is reported as a
descriptive sensitivity only and never substitutes for the wallet-level clean
bucket.

## 5. Metrics

Per bucket, and for the full panel as reference:

- **Primary:** notional-weighted forward taker markout at **30 s**, in basis
  points of the fill price, as already defined in the role-split registration.
- **Capture:** mean capture ratio at **5 s** and **15 s** against the 30 s raw
  move (`mean(capture) / mean(raw)`), same construction as the capture curve,
  reported only when the mean raw move is strictly positive and the cell has
  the capture curve's minimum signal count.
- **Role split:** taker and maker share of fills in the bucket, with each role's
  30 s markout, so the bucket is not confounded with the cohort's 89%-maker mix.
- **Counts:** wallets, fills, and priced-sell wallets per bucket.
- **Interval:** wallet-cluster bootstrap, seed `20261209`, **2,000 resamples**,
  resampling wallets with replacement and re-weighting their fills. The interval
  is the **5–95% percentile interval** (`alpha = 0.05`, `CI_LEVEL = 0.90`).
  Fills are clustered in wallets, so a fill-level bootstrap would overstate
  precision and is not used. Intervals are reported for the `clean` and `naked`
  difference, for every bucket's taker markout, and for the covered row-level
  mean.

The primary contrast is **`naked` minus `clean`** on the 30 s taker markout; a
positive estimate means the naked bucket is higher. The registered reading is
the sign and whether the interval excludes zero, with the `clean_set_empty` rule
of §4 taking precedence over the contrast.

## 6. Acceptance and falsification

**Acceptance.**

1. The four bucket labels are exactly `clean`, `near_clean`, `partial`,
   `naked`; edges are `0`, `0.05`, `0.2` and no others. Null-share wallets are
   `not_applicable`, not a fifth bucket and never coerced to clean or naked.
2. Every priced-sell wallet lands in exactly one bucket; bucket wallet counts
   sum to the priced-sell wallet count.
3. Every row's `covered` flag is either a causal evaluation or null with a
   recorded reason; no row uses future fills. The panel's timestamp-key
   approximation and the "strictest matching fill decides" rule are stated, not
   hidden.
4. `naked_share` is null exactly when the wallet has no priced sell or has an
   unpriced sell; no price is imputed and no unpriced sell is read as zero.
5. The full-panel reference markout is reproduced; a mismatch with the
   role-split artifact is a named failure, not a new baseline.
6. Both the wallet-level bucket table and the row-level `covered` table are
   present, each labelled with which split it is, and the two are never one
   column.
7. Determinism: same panel, same code, same tie-break → identical bytes. The
   `data_version` includes the code version and the tie-break column; no
   wall-clock input is used.
8. The artifact paths and schema named in §7 exist and match.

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
- A bucket whose taker fill count is below **200** is reported but carries no
  verdict; the bucket is pooled into the adjacent one only if that pooling was
  registered here — it was not, so the bucket is shown sparse. The note owns the
  verdict; the JSON records `clean_set_empty`, the bucket intervals and the
  sparse counts that the verdict is read from.
- Any post-hoc re-bucketing, edge change or wallet exclusion voids the
  registration and must be written as a **new** dated file.

## 7. Artifacts

- `var/factors/copy_trade_clean_wallet.json` — schema
  `copy_trade_clean_wallet_v1`. It carries:
  - `data_version` and `provenance` (`code_version`, `git_sha`,
    `tie_break_column`, `bucket_labels`, `bucket_edges`,
    `not_applicable_label`, `ci_level`, `interval`);
  - `inputs` (panel and event tape: path, `sha256_16`, rows);
  - `counts`: panel fills and wallets, coverage wallets, priced-sell wallets,
    `strict_zero_wallets`, `not_applicable_wallets`, unpriced-sell wallets and
    fills, `naked_share_gt_1_rows`, `covered_fill_count`,
    `covered_subset_empty`, `row_covered_null`, `unmatched_fill_coverage`,
    `null_fill_coverage`, `join_status`, `clean_bucket_fills`;
  - `clean_set_empty` (wallet-level, §4);
  - `wallet_buckets`: counts per label, including `not_applicable` and
    `unknown`;
  - `buckets`: per bucket × role fills, wallets, notional and notional-weighted
    markouts at 5/15/30/300 s with null counts;
  - `reference`: full-panel 30 s taker markout;
  - `capture`: 5 s and 15 s ratios against the 30 s raw move for `clean`,
    `naked` and `all`, with the reporting gate;
  - `bootstrap`: `method`, `ci_level`, `interval`, `draws`, `seed`, `horizon`,
    `naked_minus_clean_30s_taker`, `covered_30s_taker` and
    `bucket_intervals` for every registered bucket;
  - `limitations`, `artifact_path` and `trades_path`.
- `var/factors/copy_trade_clean_wallet_trades.parquet` — one row per panel fill
  with at minimum: `wallet`, `condition_id`, `token_symbol`, `timestamp`,
  `role`, `exec_price`, `shares`, `notional_usd`, `wallet_bucket`,
  `wallet_covered`, `row_covered` (bool/null), `naked_notional_at_fill_usd`,
  `wallet_naked_share`, `markout_bp_30s`, `markout_bp_5s`, `markout_bp_15s`,
  `capture_5s`, `capture_15s`, `league`, `decision_month`.
- `var/factors/copy_trade_clean_wallet_note.md` — short human note rendered
  from the JSON; no number that is not in the JSON.

Every table carries the split it belongs to (`wallet_bucket` or `row_covered`)
and the regime it was measured under (`gross`, per the fee registration); no net
table is produced by this study.

## 8. Reconciled input facts

- `var/research/copy_trade_panel.parquet` carries `token_symbol`, `exec_price`,
  `shares`, `cost_usd`, `league`, `timestamp`, `role`, the forward markout
  columns at 5/15/30/300 s, and the `vwap_0s`/`vwap_5s`/`vwap_15s`/`mark_30s`
  columns used for capture. It does **not** carry `log_index`, which is why the
  row-level flag uses the timestamp key and the strictest-fill rule of §2.1.
- `var/factors/trader_tape_events.parquet` carries `wallet`, `condition_id`,
  `token_symbol`, `timestamp`, `log_index`, `signed_tokens`, `exec_price` and
  the tie-break column when present (`tx_fingerprint` in the corrected run).
- Only wallets that appear in the frozen panel are clamped; the tape slice is
  not the full event frame.
- Prior observation, recorded verbatim: strict `naked_share == 0` wallets are
  empty on the 304-wallet panel. This study does not tune that away; §4 handles
  it as a registered verdict.
- The panel's `fees_usd` is null everywhere; this study is measured **gross**
  only, and its markout columns must be byte-identical to the role-split
  artifact's.

## 9. Frozen edges

- Buckets, decision rule, metrics, bootstrap seed, resample count and interval
  level are frozen as written.
- The study is measured on the cohort as already defined; it adds no wallet
  filter, no price band and no delay.
- A change to §2, §3 or §4 is a **new dated registration**. This file is not
  edited after a result; it is superseded and the superseding file is named.
