# Copy-trade stop-only policies v2: risk-to-stop and full metrics (2026-12-06)

## Re-run 2026-12-11 (code 0cbd4c6)

Method: the same runner (`scripts/copy_trade_stop_policy_v2.py`) and the same frozen inputs, re-executed on code `0cbd4c6` with factor data version `sha256:73c737dd…`. Artifact (untracked): `var/rerun_1211/stop_policy_v2/copy_trade_stop_policy_v2.json`, SHA-256 `cf4a3f33cb597b6c…`.

Audit context: docs/COPY_TRADE_AUDIT_2026-12-10.md (fix status, batch 2).

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A 30 s, fixed stake, `first_sell`, no stop, net USD | −4,568.17 | −5,107.35 |
| Cohort A 30 s, fixed stake, `first_sell`, 5 % stop, net USD | −2,796.23 | −2,057.19 |
| Cohort A 30 s, fixed stake, `first_sell`, 10 % stop, net USD | −3,714.24 | −3,051.09 |
| Cohort A 30 s, fixed stake, `hold`, no stop, net USD | −888.32 | −1,394.48 |
| Cohort A 30 s, risk-to-stop, `first_sell`, 5 % stop, net USD | −2,694.69 | −1,955.66 |
| Cohort A 30 s, risk-to-stop, `first_sell`, 10 % stop, net USD | −3,994.63 | −3,331.47 |
| Cohort A 30 s, risk − fixed, `first_sell`, 5 / 10 / 20 % stop, USD | +101.53 / −280.38 / −280.36 | unchanged (+101.53 / −280.38 / −280.36) |
| Cohort B 30 s, fixed stake, 5 % stop, net USD | +1,523.28 | +5,540.07 |
| Cohort B 30 s, risk-to-stop, 5 % stop, net USD | +4,837.92 | +4,937.78 |
| Common entries, Cohort A, 30 s | 8,881 | 9,114 |
| Common entries, Cohort B, 30 s | 1,284 | 1,587 |

**Superseded statements** (original sentence, then the re-run figure):

- §"Fixed-stake stops (v1 replication)": "Cohort A 30 s `first_sell` net −4,568.17 … becomes −2,796.23 … at the 5 % stop" → no stop −5,107.35; 5 % stop −2,057.19.
- §"Full metric set", row "Net USD": "−4,568.17 | −888.32" → −5,107.35 | −1,394.48.
- §"Cohort B": "`risk_first_sell_stop_500` +4,837.92 vs fixed +1,523.28 … but its drawdown is 881.42 vs 691.94" → net +4,937.78 vs +5,540.07, so the risk arm is now below the fixed arm. Drawdown is now 5,405.56 (risk) vs 1,944.77 (fixed); the earlier 881.42 vs 691.94 is superseded (artifact `cohorts/B/delays[1]/policies`, `max_drawdown_usd`).
- §"What v2 adds": "Common entries: A 8,904 at 10 s and 8,881 at 30 s; B 1,258 and 1,284." → A 9,124 at 10 s and 9,114 at 30 s; B 1,591 and 1,587.

Not re-measured in this pass: the 10 s rows (except common-entry counts), average position and realised-risk figures, Cohort B drawdowns other than the 5 % first_sell pair above, and the rest of the metric set, and the monthly path.

Partial exits with unknown settlement: 0 (0.00 USD)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> **Superseded numbers (2026-12-10).** The figures below were produced before audit fix A7
> (partial-exit remainders held a position slot until the evaluation-window end). A before/after
> re-run moves them materially; see `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`. The text below is
> kept unedited as the record of the original run.

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Cohort B is a hindsight set and is never pooled with Cohort A.

Registration: `docs/copy_trade_stop_policy_v2_preregistration_2026-12-06.json`,
canonical SHA-256
`sha256:8ad0dcdf4847ca10c1900ee0291edcf66183d92731d14c64a3ea94b34a92dda6`.
Written before the run; v1 (`sha256:5b227e52…6154`) stays frozen and its
artifact is not rerun. Artifact: `var/factors/copy_trade_stop_policy_v2.json`
(SHA-256 `90539f89deda0fae51efb7a78b8c04fe3a838ecb72ecdbece5b9862afe6b82a1`);
note: `var/factors/copy_trade_stop_policy_v2_note.md` (SHA-256
`29c64073964a4c908d8d1c1fa07d3f92c41b65f0b4a7be8e8cba3c79e229ee31`).
Code version of the observed run: `07ebff0057768e796dc62d04ebecce2ad95ab613`.
Two reruns reproduced both files byte-for-byte.

## What v2 adds

1. **`risk_to_stop` sizing** (0.5 % of bankroll between entry and stop) at the
   same stop widths, alongside the v1 fixed-stake arms.
2. **The stop/take handoff §7 metric set**: gross, slippage, ROI, cost bps,
   turnover, exit counts and hit rates, holding time, MFE/MAE, position and
   risk size, cap reasons, concentration and the monthly path.

Fourteen policies: two wallet anchors × (four fixed-stake stops: none, 5, 10,
20 %) and (three risk-to-stop stops: 5, 10, 20 %). Fills `first_fill_past`,
Conservative profile, 10 s and 30 s, cohorts A/B, common-entry intersection
across all 14 policies. Common entries: A 8,904 at 10 s and 8,881 at 30 s;
B 1,258 and 1,284.

## Headline: risk sizing is mostly neutralised by the caps

The handoff asks for risk 0.5 % of bankroll, i.e. about **500 USD** of risk per
signal. Under the frozen caps, the signal-notional cap (5 % of the copied
wallet's fill) binds almost every time: average position is about **19 USD**
(Cohort A, 30 s) and average realised risk is about **1 USD**, not 500.

`risk_to_stop` therefore behaves almost like fixed stake for most signals; it
differs only where a copied fill is large enough for the risk-sized position to
exceed the fixed 1,000 USD stake. The arm still changes a subset:

| Cohort A 30 s | Fixed stake | Risk-to-stop | Δ (risk − fixed) |
|---|---:|---:|---:|
| `first_sell`, 5 % stop, net | −2,796.23 | −2,694.69 | +101.53 |
| `first_sell`, 10 % stop, net | −3,714.24 | −3,994.63 | −280.38 |
| `first_sell`, 20 % stop, net | −2,993.72 | −3,274.08 | −280.36 |
| `hold`, 5 % stop, net | −4,711.87 | −4,610.34 | +101.53 |
| `hold`, 10 % stop, net | −2,177.98 | −2,458.36 | −280.38 |
| `hold`, 20 % stop, net | −984.16 | −1,264.52 | −280.36 |

At 10 s the risk arm is materially worse: `first_sell`/5 % is −9,461.50 vs
−7,563.24 fixed (−1,898.26), and `hold`/5 % is −10,467.38 vs −8,569.12.
Where it differs, larger risk-sized positions amplify the same losing path.

This is a property of the frozen design, not a coding error: the signal-notional
cap is part of the Stage 2 specification. The practical reading is that
`risk_to_stop` cannot express a 500 USD risk budget on this tape.

## Fixed-stake stops (v1 replication)

The fixed-stake arms reproduce the v1 result on the (slightly smaller) common
set: Cohort A 30 s `first_sell` net −4,568.17 with drawdown 9,116.13 becomes
−2,796.23 / 3,137.01 at the 5 % stop, −3,714.24 / 5,846.95 at 10 %,
−2,993.72 / 5,267.72 at 20 %. The no-stop fills remain 10,597 (`first_sell`)
and 9,211 (`hold`), matching Stage 4.

## Full metric set (Cohort A 30 s, no-stop controls)

| Metric | `fixed_first_sell_none` | `fixed_hold_none` |
|---|---:|---:|
| Net USD | −4,568.17 | −888.32 |
| Gross USD | −4,114.91 | −539.18 |
| Slippage USD | 453.26 | 349.14 |
| ROI (net / entry cost) | −2.68 % | −0.52 % |
| Cost bps | 26.60 | 20.49 |
| Turnover (entry cost / base) | 1.704 | 1.704 |
| Average position USD | 19.19 | 19.19 |
| Median position USD | 1.40 | 1.40 |
| Average position % bankroll | 0.019 % | 0.019 % |
| Mean holding | 20.47 h | 19.16 h |
| Median holding | 7.54 h | 9.38 h |
| MFE mean USD | 9.44 | 11.26 |
| MAE mean USD | 9.61 | 11.47 |
| Top wallet abs. share | 25.87 % | 25.87 % |
| Top month abs. share | 28.99 % | 28.99 % |

Adding a stop raises cost bps (26.6 → 34–36) because the stop adds a second
exit fill; it also shortens mean holding to about 22–25 h and lowers MFE/MAE
because the path ends earlier. Peak utilisation rises from 9.8 % to 12.6–14.5 %
as earlier exits free slots and the equity denominator falls.

The monthly path is concentrated: at 30 s the no-stop `first_sell` control is
positive in 2025-04, 2025-05, 2025-12, 2026-01 and negative in most other
months, with 2026-01 at +3,427.66 and 2026-04 at −3,961.80. That is the same
time concentration already reported in the portfolio study.

## Cohort B

Hindsight only. At 30 s the risk arm looks better on net (`risk_first_sell_stop_500`
+4,837.92 vs fixed +1,523.28) but its drawdown is 881.42 vs 691.94 and the
sample is five wallets; `risk_hold_stop_2000` is +3,826.11 with drawdown
10,593.72. These are not a selector and are never pooled.

## What this says

- `risk_to_stop` is not a usable second arm on this tape: the caps make the
  risk budget about 1 USD per trade instead of 500 USD, so the mode collapses
  toward fixed stake and, where it differs, increases losses.
- The fixed-stake stop findings from v1 hold with the full metric set: stops cut
  drawdown, cost slippage, and at 30 s reduce the mirrored-sell net loss.
- The metric set also makes the capacity story explicit: average positions are
  ~19 USD on a 100,000 USD bankroll, turnover ~1.7×, and concentration is
  temporal (top month ~29 % of absolute net).

No profitability, significance, effectiveness or tradeability claim is made.

## Limits

- Fees are unavailable and stay `null`; every figure is before fees.
- Equity is realised only; open positions are never marked.
- Common entries remove entry-selection differences, not every liquidity
  interaction.
- MFE/MAE use the future path for evaluation only.
- The signal-notional cap is the binding constraint on sizing; changing it is
  a new registration, not an edit.
- Cohort B is hindsight and never pooled.

## Reproduce

```bash
uv run python scripts/copy_trade_stop_policy_v2.py
uv run python scripts/copy_trade_stop_policy_v2.py --note-only
uv run pytest tests/data/test_copy_trade_stop_policy_v2.py -q
scripts/test_domains.sh --group stop-policy
```

The runner pins the v2 registration hash, the membership data version and the
factor data version; it fails closed before reading cohorts on a mismatch. The
note is rendered from the artifact only.
