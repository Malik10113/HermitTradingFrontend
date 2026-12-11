# Copy-trade stop-only policies with portfolio reporting (2026-12-06)

## Re-run 2026-12-11 (code 0cbd4c6)

Audit context: `docs/COPY_TRADE_AUDIT_2026-12-10.md` (fix status, batch 2).

Method: the same runner (`scripts/copy_trade_stop_policy.py`) and the same membership and factor inputs, factor data version `sha256:73c737dd…`, on code 0cbd4c6. Artifacts are under `var/rerun_1211/stop_policy/`: `copy_trade_stop_policy.json` (sha256 `ee87723df6904a5f…`) and `copy_trade_stop_policy_note.md`.

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A, 30s, `first_sell_none` net $ | -4,568.17 | -5,107.35 |
| Cohort A, 30s, `first_sell_stop_500` net $ | -2,796.23 | -2,057.19 |
| Cohort B, 30s, `first_sell_none` net $ (published artifact, not in the original body) | -2,419.42 | +618.73 (sign change) |

Superseded statements (original body):

- `## Cohort A — 30 s`, policy table, row `first_sell_none`: net USD -4,568.17. Re-run: -5,107.35.
- `## Cohort A — 30 s`, policy table, row `first_sell_stop_500`: net USD -2,796.23. Re-run: -2,057.19.
- `## Cohort A — 30 s`, "Against the same wallet exit with no stop", row `first_sell_stop_500`: net delta USD +1,771.95. Re-run: +3,050.16 (`cohorts/A/delays[1]/policies[1]/delta_vs_no_stop/net_pnl_usd`).
- `## What this says, and what it does not`, bullet 2: "All three stop widths improve net there; the 5 % stop improves it most (+1,771.95)". Re-run: the 5 % stop net is -2,057.19 against -5,107.35 for no stop; the 10 % and 20 % nets are -3,051.09 and -2,757.90 (deltas +2,056.26 and +2,349.45); the 5 % stop still improves most.
- `## Cohort A — 30 s`, policy table, row `first_sell_none`: max drawdown USD 9,116.13. Re-run: 8,109.25 (`cohorts/A/delays[1]/policies[0]/max_drawdown_usd`).
- `## Cohort A — 30 s`, policy table, row `first_sell_stop_500`: max drawdown USD 3,137.01. Re-run: 4,208.39 (`cohorts/A/delays[1]/policies[1]/max_drawdown_usd`).
- `## What this says, and what it does not`, bullet 1: "Cohort A `first_sell` 9,116 → 3,137 USD at the 5 % stop". Re-run: 8,109 → 4,208 USD (same keys as above).
- `## Cohort B — hindsight, not a selector`, 30 s paragraph (common entries 1,284): common entries re-run 1,587 (`cohorts/B/delays[1]/common_n`). `hold_stop_2000` +2,807.09 vs `hold_none` −736.45 → re-run +4,527.29 vs +91.88 (`cohorts/B/delays[1]/policies`, `hold_stop_2000` and `hold_none` net). The 5 % `first_sell` stop +1,523.28 with drawdown 691.94 → re-run +5,540.07 with drawdown 1,944.77 (`first_sell_stop_500`).
- `## Cohort B — hindsight, not a selector`, 30 s paragraph: "the 20 % stop **raises** drawdown in that cell (9,348.36 vs 5,142.16)". No longer supported: the re-run shows the 20 % hold stop lowers drawdown (`hold_stop_2000` max drawdown 3,351.26 vs `hold_none` 5,142.16, `cohorts/B/delays[1]/policies`).

Partial exits with unknown settlement: 0 (USD 0.00)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> **Superseded numbers (2026-12-10).** The figures below were produced before audit fix A7
> (partial-exit remainders held a position slot until the evaluation-window end). A before/after
> re-run moves them materially; see `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`. The text below is
> kept unedited as the record of the original run.

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Cohort B is a hindsight set and is never pooled with Cohort A.

Registration: `docs/copy_trade_stop_policy_preregistration_2026-12-06.json`,
canonical SHA-256
`sha256:5b227e52543cf9869b737456a1e937e8565bbc0c8b3b21b07ef1fc572aa46154`.
Written before the run. Artifact: `var/factors/copy_trade_stop_policy.json`
(SHA-256 `325b9a94467a73fcf62f2cfba3db799cde9f486799f92350971f2ee9f797bcb0`);
note: `var/factors/copy_trade_stop_policy_note.md` (SHA-256
`69bc59451626a5eaadf0a233c5326c48de4c2c056636abb3a6100603cd51657d`).
Code version of the observed run: `ac04555aa553eb1ed10f42a037facdee3e36d571`.
Both files are generated and untracked; two reruns reproduced them
byte-for-byte.

### Cause of the 2026-12-11 change

Measured, not inferred: the runner was run three times on the same inputs
(factor data version `sha256:73c737dd…`, membership data version
`sha256:044734f0…`, same registration SHA-256), at three code points. The
artifacts are copied to `var/rerun_1211b/c1_stop_policy/`:

| Point | Code | Artifact | SHA-256 (first 8) |
|---|---|---|---|
| C0 | `3f86663` (parent of `52ce2de`, before audit fix A7) | `C0.json` | `8740d018…` |
| C1 | `52ce2de` (audit fix A7 alone) | `C1.json` | `5da19a4e…` |
| C2 | `0cbd4c6` (batch-3 tip, this re-run) | `C2.json` | `6d856acf…` |

Key paths are under `cohorts/`; `delays[1]` is the 30 s delay and `policies[i]`
is the policy named in the row (`policies[0]` `first_sell_none`,
`policies[1]` `first_sell_stop_500`, `policies[4]` `hold_none`).

| Cell | Key | C0 | C1 | C2 |
|---|---|---:|---:|---:|
| Cohort B, 30 s, common entries | `B/delays[1]/common_n` | 1,284 | 1,587 | 1,587 |
| Cohort B, 30 s, `first_sell_none` net $ | `B/delays[1]/policies[0]/net_pnl_excl_fees_usd` | -2,419.42 | +618.73 | +618.73 |
| Cohort B, 30 s, `first_sell_stop_500` net $ | `B/delays[1]/policies[1]/net_pnl_excl_fees_usd` | +1,523.28 | +5,540.07 | +5,540.07 |
| Cohort B, 30 s, `hold_none` net $ | `B/delays[1]/policies[4]/net_pnl_excl_fees_usd` | -736.45 | +91.88 | +91.88 |
| Cohort A, 30 s, common entries | `A/delays[1]/common_n` | 8,881 | 9,114 | 9,114 |
| Cohort A, 30 s, `first_sell_none` net $ | `A/delays[1]/policies[0]/net_pnl_excl_fees_usd` | -4,568.17 | -5,107.35 | -5,107.35 |
| Cohort A, 30 s, `first_sell_stop_500` net $ | `A/delays[1]/policies[1]/net_pnl_excl_fees_usd` | -2,796.23 | -2,057.19 | -2,057.19 |
| Cohort A, 30 s, `hold_none` net $ | `A/delays[1]/policies[4]/net_pnl_excl_fees_usd` | -888.32 | -1,394.48 | -1,394.48 |

C0 reproduces the published cells (cohort B `first_sell_none` −2,419.42 and
cohort A `first_sell_none` −4,568.17 / `first_sell_stop_500` −2,796.23), so the
published values match the pre-A7 code on these inputs.

Cause: fix A7 (`52ce2de`) alone moves the cohort B 30 s cells. It raises the
common entry set from 1,284 to 1,587 and flips the sign of `first_sell_none`
from −2,419.42 to +618.73. Batch 3 (`52ce2de` to `0cbd4c6`) changes no numeric
value in the artifact: C1 and C2 differ only in `generated_from/code_version`.
So the sign change is caused by A7, and batch 3 does not change these figures.
This is historical simulation output on these inputs, not evidence that any
policy is profitable.

## What was tested

Eight **stop-only** policies: two wallet anchors (`first_sell`,
`hold_to_settlement`) crossed with no stop or a 5 %, 10 % or 20 % stop fixed at
the realised entry VWAP. No take-profit, no trailing stop, no partial stop.
Fills are `first_fill_past` under the Conservative profile with a 1,000 USD
fixed stake and 100,000 USD base capital.

Delays: 10 s and 30 s. Cohorts: A (primary) and B (hindsight, descriptive).
Every policy is applied to the same signal universe; the like-for-like set is
the **common-entry intersection** across all eight policies at each cohort and
delay, and all portfolio metrics are computed on that set.

Engine cross-check: `first_sell_none` fills 10,597 at 30 s and `hold_none`
9,211, exactly the Stage 4 `any_sell_full` and `hold_to_settlement` all-entry
counts. The new study reuses that engine path unchanged; only the stop level
and the portfolio reporting are new.

## Cohort A — 30 s (common entries 8,881)

| Policy | Net USD | Mean USD | Win rate | Max DD USD | DD % base | Peak util. | Peak conc. | Exit mix |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `first_sell_none` | −4,568.17 | −0.515 | 0.517 | 9,116.13 | 9.12 % | 9.81 % | 95 | settlement 5,913, wallet_sell 2,965, unresolved 3 |
| `first_sell_stop_500` | −2,796.23 | −0.315 | 0.263 | 3,137.01 | 3.14 % | 12.83 % | 79 | settlement 1,538, stop 6,069, wallet_sell 1,274 |
| `first_sell_stop_1000` | −3,714.24 | −0.418 | 0.319 | 5,846.95 | 5.85 % | 14.26 % | 87 | settlement 1,929, stop 5,343, wallet_sell 1,607, unresolved 2 |
| `first_sell_stop_2000` | −2,993.72 | −0.337 | 0.368 | 5,267.72 | 5.27 % | 14.51 % | 90 | settlement 2,266, stop 4,709, wallet_sell 1,904, unresolved 2 |
| `hold_none` | −888.32 | −0.100 | 0.552 | 7,988.06 | 7.99 % | 4.23 % | 100 | settlement 8,878, unresolved 3 |
| `hold_stop_500` | −4,711.87 | −0.531 | 0.240 | 5,017.31 | 5.02 % | 12.57 % | 82 | settlement 2,013, stop 6,868 |
| `hold_stop_1000` | −2,177.98 | −0.245 | 0.300 | 5,815.04 | 5.82 % | 13.93 % | 95 | settlement 2,578, stop 6,301, unresolved 2 |
| `hold_stop_2000` | −984.16 | −0.111 | 0.356 | 5,119.39 | 5.12 % | 14.32 % | 98 | settlement 3,118, stop 5,761, unresolved 2 |

Against the same wallet exit with no stop:

| Policy | Net delta USD | Max DD delta USD |
|---|---:|---:|
| `first_sell_stop_500` | +1,771.95 | −5,979.12 |
| `first_sell_stop_1000` | +853.93 | −3,269.18 |
| `first_sell_stop_2000` | +1,574.46 | −3,848.42 |
| `hold_stop_500` | −3,823.55 | −2,970.75 |
| `hold_stop_1000` | −1,289.66 | −2,173.02 |
| `hold_stop_2000` | −95.84 | −2,868.67 |

## Cohort A — 10 s (common entries 8,906)

| Policy | Net USD | Max DD USD | DD % base | Peak util. | Net Δ vs no stop | DD Δ |
|---|---:|---:|---:|---:|---:|---:|
| `first_sell_none` | −7,972.16 | 9,953.65 | 9.95 % | 9.25 % | — | — |
| `first_sell_stop_500` | −7,563.49 | 7,753.80 | 7.75 % | 13.17 % | +408.67 | −2,199.84 |
| `first_sell_stop_1000` | −7,907.66 | 8,099.18 | 8.10 % | 13.55 % | +64.49 | −1,854.47 |
| `first_sell_stop_2000` | −6,624.86 | 6,861.27 | 6.86 % | 14.03 % | +1,347.29 | −3,092.37 |
| `hold_none` | −5,331.04 | 9,388.95 | 9.39 % | 5.14 % | — | — |
| `hold_stop_500` | −8,569.36 | 8,760.12 | 8.76 % | 14.52 % | −3,238.33 | −628.84 |
| `hold_stop_1000` | −7,880.03 | 8,094.61 | 8.09 % | 13.13 % | −2,548.99 | −1,294.34 |
| `hold_stop_2000` | −5,395.33 | 6,701.51 | 6.70 % | 13.79 % | −64.30 | −2,687.44 |

## Cohort B — hindsight, not a selector

At 30 s (common entries 1,284) the stops improve net against both anchors —
for example `hold_stop_2000` +2,807.09 vs `hold_none` −736.45 — but the 20 %
stop **raises** drawdown in that cell (9,348.36 vs 5,142.16), and the 5 %
`first_sell` stop is +1,523.28 with drawdown 691.94. At 10 s (common entries
1,258) the deltas are also mixed and `hold_stop_2000` is the only positive row
(+86.89). Cohort B was selected on full-period outcomes; these numbers describe
that hindsight set, not a tradeable rule.

## What this says, and what it does not

- **A protective stop lowers realised drawdown in every Cohort A cell.** The
  reduction is large at 30 s (Cohort A `first_sell` 9,116 → 3,137 USD at the
  5 % stop) and still material at 10 s.
- **At 30 s it also reduces the net loss for the mirrored first sell.** All
  three stop widths improve net there; the 5 % stop improves it most
  (+1,771.95) with the lowest drawdown.
- **At 10 s the first-sell stops are roughly net-neutral** (+64 to +1,347)
  while still cutting drawdown. On the hold anchor, stops usually cost net
  because they sell before settlement gains.
- **Peak utilisation rises with stops** (Cohort A `first_sell` 9.81 % → 12.8–14.5 %).
  Earlier exits free `(wallet, token)` slots and the equity denominator falls;
  this is a capacity observation, not a risk reduction.
- **This is a descriptive, in-sample contrast on common entries.** There is no
  hypothesis test, no multiplicity correction and no fee model. It does not
  establish an edge, a best stop width, or a reason to trade any of these
  policies.

## Limits

- Fees are unavailable and stay `null`; every figure is before fees.
- Equity is realised only; open positions are never marked.
- Common entries remove entry-selection differences, not every liquidity
  interaction: the shared print pool is consumed in policy-specific order.
- Stops are simple percentage levels fixed at entry; a 5 % stop on a low-priced
  token can be a fraction of a cent and clamp to the tick. The artifact keeps
  the stop price and exit mix per trade.
- Cohort B is a hindsight set; it is shown separately and never pooled.

## Reproduce

```bash
uv run python scripts/copy_trade_stop_policy.py
uv run python scripts/copy_trade_stop_policy.py --note-only
uv run pytest tests/data/test_copy_trade_stop_policy.py -q
scripts/test_domains.sh --group stop-policy
```

The runner pins the registration hash, the membership data version and the
factor data version; it fails closed before reading cohorts on a mismatch. The
note is rendered from the artifact only; `--note-only` rejects a foreign
registration digest or an incomplete artifact.

## v2 follow-up

`docs/COPY_TRADE_STOP_POLICY_V2_RESULTS_2026-12-06.md` adds the `risk_to_stop`
sizing arm and the full stop/take handoff metric set under a new registration.
The risk arm is mostly neutralised by the frozen 5 % signal-notional cap
(average position ~19 USD, average realised risk ~1 USD, not 500 USD); where it
differs it usually increases the loss. The fixed-stake stop results above are
reproduced.
