# Copy-trade exit-policy comparison — Stage 4 results (2026-12-05)

> Latest re-run (2026-12-12, `remainder_kind`): partial exits with unknown settlement = 0 (0.00 USD) per config. See [Re-run 2026-12-12 (remainder_kind)](#re-run-2026-12-12-remainder_kind).

## Re-run 2026-12-12 (remainder_kind)

Method: the same runner (`scripts/copy_trade_exit_policy.py`) and the same frozen inputs, re-executed at code `b0708df` (master). This is not a new registration. The runner now writes the `remainder_kind` column (commits `8d9ec49`, `b6032b7`), so the partial-exit settlement count below is measured for the first time. Registration `docs/copy_trade_exit_policy_preregistration_2026-12-05.json` (`sha256:e03767e0dc1e413b6423ff29bba54e40686c0fc8f42bebe0a6fc51b4e177ee35`). Data version `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`. Artifacts (untracked): `var/rerun_1211b/exit_policy/copy_trade_exit_policy.json` (SHA-256 `c175e8fcc7e77f580adee0e0841c74c0ac63c203a9e52fc2b79b51a738ee4280`) and `copy_trade_exit_policy_trades.parquet` (SHA-256 `03106c0db606e69f5fa7c2e1b044b2569ee619ffa10a56b207636cee32485fc2`, 416,012 rows).

The headline figures equal the 2026-12-11 re-run. Cohort A, 30 s. Key paths: common entries `cohorts.A.delays[delay_seconds=30].common_entry.policies[policy=…].total_net_usd` (n: `common_entry.common_n`); all entries `cohorts.A.delays[delay_seconds=30].policy_summary[policy=…].total_net_usd`.

| Figure | 2026-12-11 re-run | 2026-12-12 re-run |
|---|---:|---:|
| Common entries, n | 9,153 | 9,153 |
| Common, `any_sell_full`, net USD | −5,393.47 | −5,393.47 |
| Common, `reduce_50_full`, net USD | −3,634.75 | −3,634.75 |
| Common, `reduce_50_proportional`, net USD | −3,494.71 | −3,494.71 |
| Common, `reduce_100_full`, net USD | −4,542.46 | −4,542.46 |
| Common, `hold_to_settlement`, net USD | −1,860.36 | −1,860.36 |
| All entries, `any_sell_full`, net USD | −6,496.99 | −6,496.99 |
| All entries, `reduce_50_full`, net USD | −4,059.75 | −4,059.75 |
| All entries, `reduce_50_proportional`, net USD | −5,065.34 | −5,065.34 |
| All entries, `reduce_100_full`, net USD | −4,855.96 | −4,855.96 |
| All entries, `hold_to_settlement`, net USD | −695.70 | −695.70 |

**Partial exits with unknown settlement, per config**

- Rule: rows with `remainder_kind = 'unresolved'` and `exit_kind != 'unresolved'`; stake = `signal_cost_usd`.
- Result: **0 rows, 0.00 USD** in every policy, cohort and delay (416,012 rows scanned). `remainder_kind` takes only `null` (407,178 rows) and `settlement` (8,834 rows) in this artifact; no row carries `unresolved`.
- Not a partial exit: 105 rows have `exit_kind = unresolved` (`signal_cost_usd` sum 22,804.95 USD), all with `policy_partial = False`. These are unresolved primary exits.

Only the figures in this section were checked against the artifact for this run; the other rows of the 2026-12-11 section were not re-checked here.

## Re-run 2026-12-11 (code 0cbd4c6)

Method: the same runner (`scripts/copy_trade_exit_policy.py`) and the same frozen inputs, re-executed on code `0cbd4c6` with factor data version `sha256:73c737dd…`. Artifacts (untracked): `var/rerun_1211/exit_policy/copy_trade_exit_policy.json`, SHA-256 `6427bd557f82bbae…`, and the trades parquet.

Audit context: docs/COPY_TRADE_AUDIT_2026-12-10.md (fix status, batch 2).

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A 30 s, common entries, n | 7,120 | 9,153 |
| Cohort A 30 s, common entries, `any_sell_full`, net USD | −3,260.28 | −5,393.47 |
| Cohort A 30 s, common entries, `reduce_50_full`, net USD | −729.49 | −3,634.75 |
| Cohort A 30 s, common entries, `reduce_50_proportional`, net USD | −878.14 | −3,494.71 |
| Cohort A 30 s, common entries, `reduce_100_full`, net USD | −1,697.96 | −4,542.46 |
| Cohort A 30 s, common entries, `hold_to_settlement`, net USD | −257.01 | −1,860.36 |
| Cohort A 30 s, all entries, `any_sell_full`, net USD | −7,591.25 | −6,496.99 |
| Cohort A 30 s, all entries, `reduce_50_full`, net USD | −5,392.39 | −4,059.75 |
| Cohort A 30 s, all entries, `reduce_50_proportional`, net USD | −3,612.77 | −5,065.34 |
| Cohort A 30 s, all entries, `reduce_100_full`, net USD | −5,674.25 | −4,855.96 |
| Cohort A 30 s, all entries, `hold_to_settlement`, net USD | −695.70 | unchanged |

**Superseded statements** (original sentence, then the re-run figure):

- §3: "Holding to settlement is the least-negative policy. Among the sell policies, the 50 % full-position exit is the least bad at 30 s, but it still trails holding by $472.49." → Holding is still the least negative policy at 30 s. The least-negative sell policy is now the 50 % proportional exit (−3,494.71), ahead of the 50 % full exit (−3,634.75).
- §3 table and the 30 s row of §4: the common-entry n and net values → see the table above.
- §6 table, Cohort A 30 s rows: the all-entry net values → see the table above.
- §7: "the policy total is negative (−$729.49)" → −$3,634.75 for `reduce_50_full`.

Not re-measured in this pass: §4 rows other than 30 s, all of §5 (Cohort B), the Cohort B line of §6, the §7 trigger buckets, and holding-time means. The §8 ordering claims were checked at 30 s, Cohort A only. The 2026-12-12 re-run (above) covers the 30 s Cohort A figures and the partial-exit count only.

Partial exits with unknown settlement: 0 rows, 0.00 USD per config on the 2026-12-12 run; see `## Re-run 2026-12-12 (remainder_kind)`.

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> **Superseded numbers (2026-12-10).** The figures below were produced before audit fix A7
> (partial-exit remainders held a position slot until the evaluation-window end). A before/after
> re-run moves them materially; see `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`. The text below is
> kept unedited as the record of the original run.

> Historical simulation output. This is **not evidence of profitability** and not a trading
> recommendation. No order was placed, no venue credential was used and no fund moved. Cohort B is
> a hindsight set and is never pooled with Cohort A.

## 1. What was tested

Five frozen exit policies, applied to the same signal universe as the Stage 2 wallet-inventory
study, under the Conservative execution profile with the `wallet_only` fill model, fixed-stake
sizing and the `permanent` position policy:

| Policy id | Wallet exit |
|---|---|
| `any_sell_full` | first wallet sell, entire position (control) |
| `reduce_50_full` | first cumulative same-side reduction ≥ 50 %, entire position |
| `reduce_50_proportional` | at the same trigger, sell the same cumulative fraction of the copy |
| `reduce_100_full` | first cumulative same-side reduction = 100 %, entire position |
| `hold_to_settlement` | wallet sells ignored |

Registration: `docs/copy_trade_exit_policy_preregistration_2026-12-05.json`
(`sha256:e03767e0dc1e413b6423ff29bba54e40686c0fc8f42bebe0a6fc51b4e177ee35`).
Data version: `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`.
Artifact code version: `8c745e5`. Cohorts, delays (`0, 1, 5, 10, 15, 20, 30` seconds), execution
and the fee-null rule are copied from the Stage 2 registration.

## 2. Comparison basis

Each policy is applied to the same **signal universe**, but the entered trades are not identical:
an exit frees the `(wallet, token)` slot at a different time, so occupancy, `max_positions` and the
`permanent` duplicate guard change the entry sample. The artifact therefore reports:

- each policy's operational result on **all entries** it made, and
- a **common-entry intersection** — the trades entered by all five policies at that delay — for
  the like-for-like comparison.

The intersection removes the entry-selection difference. It does not remove every liquidity
interaction: entry fills can still differ because the shared print pool is consumed in
policy-specific order. That residual is a limitation, not a matched-pair design.

## 3. Cohort A — common entries at 30 s

| Policy | n | wallet sells | settlements | gross USD | slippage USD | net USD | win rate | mean hold (h) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `any_sell_full` | 7,120 | 2,249 | 4,868 | −2,897.66 | 362.62 | −3,260.28 | 0.5145 | 20.72 |
| `reduce_50_full` | 7,120 | 1,832 | 5,285 | −408.15 | 321.35 | −729.49 | 0.5245 | 18.60 |
| `reduce_50_proportional` | 7,120 | 1,832 | 5,285 | −564.90 | 313.24 | −878.14 | 0.5299 | 64.30 |
| `reduce_100_full` | 7,120 | 1,599 | 5,518 | −1,390.81 | 307.15 | −1,697.96 | 0.5263 | 18.37 |
| `hold_to_settlement` | 7,120 | 0 | 7,117 | +24.39 | 281.40 | −257.01 | 0.5480 | 19.60 |

Three unresolved exits in every row; they are counted and excluded from net and win rate, never
zeroed. Fees are unavailable.

**Holding to settlement is the least-negative policy.** Among the sell policies, the 50 %
full-position exit is the least bad at 30 s, but it still trails holding by $472.49. The 100 %
threshold is worse than 50 %: waiting for a full reduction sells later and keeps more of the
settlement drag.

## 4. Cohort A — common entries by delay (net USD)

| Delay (s) | common n | any sell | reduce 50 full | reduce 50 prop. | reduce 100 full | hold |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 7,086 | −3,483.97 | −2,487.79 | −2,016.12 | −2,403.93 | −657.05 |
| 1 | 7,086 | −3,483.97 | −2,487.79 | −2,016.12 | −2,403.93 | −657.05 |
| 5 | 7,090 | −6,502.04 | −5,100.31 | −5,086.59 | −5,904.84 | −4,309.77 |
| 10 | 7,106 | −8,444.87 | −6,987.94 | −6,930.38 | −7,149.59 | −6,220.10 |
| 15 | 7,124 | −4,346.09 | −2,569.26 | −2,512.04 | −2,659.09 | −1,772.95 |
| 20 | 7,116 | −4,970.78 | −3,529.13 | −3,400.63 | −3,632.58 | −2,713.52 |
| 30 | 7,120 | −3,260.28 | −729.49 | −878.14 | −1,697.96 | −257.01 |

The ordering is stable: holding is least negative at every delay, and the 0 s and 1 s rows are
identical because the tape timestamp is whole seconds.

## 5. Cohort B (hindsight, not a selector) — common entries at 30 s

| Policy | n | gross USD | slippage USD | net USD | win rate |
|---|---:|---:|---:|---:|---:|
| `any_sell_full` | 773 | −2,116.64 | 68.50 | −2,185.13 | 0.4088 |
| `reduce_50_full` | 773 | −1,877.45 | 63.29 | −1,940.74 | 0.4217 |
| `reduce_50_proportional` | 773 | −1,629.09 | 61.39 | −1,690.48 | 0.4321 |
| `reduce_100_full` | 773 | −1,198.15 | 60.14 | −1,258.28 | 0.4321 |
| `hold_to_settlement` | 773 | −595.40 | 54.86 | −650.26 | 0.4502 |

The same ordering holds at every delay, including the only positive delay (15 s): holding +$955.33,
100 % reduction +$339.52, 50 % proportional −$94.48, 50 % full −$333.12, any sell −$614.81. Cohort B
is shown separately and is not pooled.

## 6. Operational (all-entry) numbers differ — and that matters

| Cohort A, 30 s | filled | max-position rejections | net USD (all entries) |
|---|---:|---:|---:|
| `any_sell_full` | 10,597 | 18,359 | −7,591.25 |
| `reduce_50_full` | 10,556 | 19,027 | −5,392.39 |
| `reduce_50_proportional` | 7,433 | 91,055 | −3,612.77 |
| `reduce_100_full` | 10,388 | 23,402 | −5,674.25 |
| `hold_to_settlement` | 9,211 | 56,306 | −695.70 |

Cohort B, 30 s: any sell +$618.73, 50 % full +$363.90, 50 % proportional −$1,678.89, 100 % full
−$561.09, hold +$91.88 (1,587 / 1,587 / 778 / 1,587 / 1,587 filled).

The Cohort B sign flips between all entries (+$618.73 for any sell) and the common entries
(−$2,185.13). The all-entry figure is the operational result of that policy on its own sample; the
common-entry figure is the like-for-like comparison. Neither is a forecast, and the difference is
exactly why the comparison basis is stated.

## 7. The 50–99 % caveat

On Cohort A common entries at 30 s, the `reduce_50_full` trigger buckets are:

| Trigger bucket | n | net USD |
|---|---:|---:|
| no trigger (`not_applicable`) | 5,248 | −3,299.40 |
| 50–99 % | 547 | +579.09 |
| 100 % | 1,325 | +1,990.81 |

The triggered subsets are positive, but the policy total is negative (−$729.49) because the
non-triggered majority is carried to settlement at a loss. The 50–99 % bucket is not a clean exit
signal: in Cohort B it is −$89.90 for the full policy and +$160.35 for the proportional policy, and
the proportional variant's designed remainder changes the result. A threshold crossing inside that
band should not be read as evidence of an edge.

Mean holding time for `reduce_50_proportional` is inflated (64.3 h in A, 956 h in B) because the
trade's exit timestamp is the last leg — the designed remainder settles at the window end — not the
sell leg.

## 8. What this does and does not show

- **Does an inventory-aware exit beat the current any-sell control on a like-for-like sample?**
  Yes, descriptively: every 50 %/100 % policy is less negative than `any_sell_full` at every delay
  in both cohorts.
- **Does any wallet-exit policy beat simply holding to settlement?** No, not on the common-entry
  sample: holding is least negative at every delay in both cohorts.
- **Does the Stage 2 diagnostic's "reductions make money" survive execution?** Only for the
  triggered subset. The full policy still carries the non-triggered settlement positions, and after
  delay, slippage and partial fills the policy total trails holding. This is a descriptive
  decomposition, not a causal claim.
- **Is this a strategy?** No. It is a registered historical comparison with one execution profile,
  no confidence intervals, no significance tests, no scheduled match end and no fees. Do not read
  it as evidence that any policy should be traded.

## 9. Limits

1. Common-entry is an intersection, not a matched pair; shared print-pool consumption can still
   make entry fills differ across policies.
2. Fees are unavailable (`fees_usd` is null); a scheduled match end is unavailable, so the
   settlement timestamp is the window end.
3. Cohort B is hindsight; it is never pooled.
4. Unresolved exits are counted, never zeroed (three in Cohort A).
5. A partially unresolved remainder is not separately excluded from the resolved holding mean; no
   such row was found in this run, but the accounting does not prove its absence.
6. The 50–99 % bucket is reported with a caveat; it is not an entry filter and not an exit rule.
7. One execution profile (Conservative), fixed-stake sizing, no position pyramiding.

## 10. Reproduction

```bash
uv run python scripts/copy_trade_exit_policy.py          # ~104 s, 386,849 trade rows
uv run python scripts/copy_trade_exit_policy.py --note-only
uv run pytest tests/data/test_copy_trade_exit_policy.py \
  tests/data/test_copy_trade_exit_policy_preregistration.py \
  tests/data/test_copy_trade_exits.py \
  tests/data/test_copy_trade_sizing_sltp.py -q
scripts/test_domains.sh --domain data
```

Artifacts: `var/factors/copy_trade_exit_policy.json`,
`var/factors/copy_trade_exit_policy_trades.parquet`,
`var/factors/copy_trade_exit_policy_note.md`. The run is deterministic: the canonical JSON, the
typed parquet and the note are byte-identical on repeated runs, and `--note-only` reproduces the
note from the artifact.

## 11. Next steps

1. **Stage 3 — entry filters.** Test price-bucket and wallet-history filters one at a time with
   chronological/expanding-window estimation and clustered market-level evaluation. Do not use
   post-signal behaviour as an entry filter.
2. Portfolio reporting: drawdown, capital utilisation, concurrent positions and daily returns are
   still absent.
3. A fee source and a scheduled match end would change the holding and settlement comparison; add
   them as a new registration, never by editing this one.
4. **Stop-only follow-up (2026-12-06).** `docs/COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md`
   layers fixed 5/10/20 % stops on `first_sell` and `hold_to_settlement` and reports realised
   drawdown and utilisation on common entries. On Cohort A at 30 s every stop lowers drawdown and
   the mirrored-sell net loss; at 10 s the net effect is roughly neutral. Descriptive only.
