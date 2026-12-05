# Copy-trade wallet inventory — results (2026-12-05)

> Historical simulation output. This is **not evidence of profitability** and not a trading
> recommendation. No order was placed, no venue credential was used and no fund moved. Fees are
> unavailable in the tape and stay `null`; every money figure is **excluding fees**.

Study: `docs/copy_trade_wallet_inventory_preregistration_2026-12-05.json`
(`sha256:cbe54c13ad5ea09114f90fc77fc78adfb9a668b41e1f2e4c918956105e6582c9`).
Runner: `scripts/copy_trade_wallet_inventory.py`.
Artifacts: `var/factors/copy_trade_wallet_inventory.json`,
`var/factors/copy_trade_wallet_inventory_trades.parquet` and the generated note
`var/factors/copy_trade_wallet_inventory_note.md` (not committed).

## 1. What was built

Stage 2 of the 2026-12-04 research note: a per-`(wallet, condition)` inventory book.

- BUY adds shares on that token side; SELL reduces the side at its running average cost.
- YES and NO are tracked separately. **A complement purchase is a hedge, never an exit.**
- `net = YES − NO`, `gross = YES + NO`, hedge ratio = `min/max` when both sides are held.
- A sale larger than the held shares is clipped; the excess is counted in
  `unmatched_sell_shares`, never silently turned into a negative balance.
- At signal time the book includes every wallet trade with `timestamp <= signal_ts`.
  Post-signal behaviour uses `signal_ts < timestamp <= window_end` and is a **diagnostic
  label only**, never an entry feature. No settlement or future price is used.

The behaviour classes are: `reversed`, `closed`, `reduced`, `hedged`, `added`, `no_action`,
in that priority order. `reduction_fraction` is the share of the signal-time position sold,
capped at 1; the raw sold quantity stays in `same_side_sold`.

Reference execution is unchanged: Conservative, `wallet_only`, fixed stake, permanent
position, delays `0…30` s.

## 2. Validation

- Cohort A at 30 s still totals **−$7,591.25** (settlement −$12,642.52, wallet-sell
  +$5,051.27); Cohort B totals **+$618.73**. The inventory overlay does not change execution.
- 0 signal/trade join mismatches across all 14 cohort × delay runs.
- Two full runs produced byte-identical JSON, parquet and note.
- The generated note carries exactly one canonical hash.

## 3. The main finding: the loss sits where the wallet never reduced

Cohort A, 30 s, grouped by what the wallet did **after** the signal (post-hoc label):

| Wallet behaviour | n | Share | Settlement net | Wallet-sell net | Total net | Win rate |
|---|---:|---:|---:|---:|---:|---:|
| reversed | 1,783 | 16.8% | +$238.51 | +$1,423.72 | **+$1,662.22** | 0.437 |
| closed | 921 | 8.7% | +$59.17 | +$830.45 | **+$889.62** | 0.58 |
| reduced | 1,885 | 17.8% | +$291.53 | +$2,797.20 | **+$3,088.73** | 0.40 |
| hedged | 1,257 | 11.9% | −$794.58 | $0.00 | **−$794.58** | 0.535 |
| added | 2,100 | 19.8% | −$7,103.22 | $0.00 | **−$7,103.22** | 0.561 |
| no action | 2,651 | 25.0% | −$5,333.93 | −$0.09 | **−$5,334.02** | 0.57 |

The three classes where the wallet **reduced, closed or reversed** its position total
**+$5,640.57**. The three classes where it added, held or only hedged total **−$13,231.82**.
That is the whole −$7,591.25. `reversed` includes net flips driven by a complement purchase,
not only same-side sells.

The same pattern appears in Cohort B at 30 s: `reduced` +$3,522.49, `reversed` +$1,229.92,
`closed` +$71.26, against `hedged` −$1,578.53, `added` −$1,465.71 and `no action` −$1,160.70
(total +$618.73).

The win rates make the mechanism clear. `added` wins 56 % of trades and still loses $7,103
because every exit is a settlement; `reduced` wins only 40 % but makes $3,089 because the
wallet-sell exits are profitable. This is the same payoff asymmetry as Stage 1, now attached
to a behaviour class.

## 4. Not every reduction is equal

Cohort A, 30 s, by `reduction_fraction`:

| Reduction of the signal-time position | n | Settlement net | Wallet-sell net | Total net |
|---|---:|---:|---:|---:|
| none | 6,687 | −$12,908.72 | $0.00 | **−$12,908.72** |
| 0–25 % | 530 | −$103.69 | +$2,617.44 | **+$2,513.75** |
| 25–50 % | 228 | −$104.02 | +$458.30 | **+$354.28** |
| 50–99 % | 272 | +$9.58 | −$754.89 | **−$745.31** |
| 100 % or more | 2,879 | +$464.33 | +$2,730.50 | **+$3,194.83** |
| no signal-side holding | 1 | $0.00 | −$0.09 | **−$0.09** |

A simple “exit when the wallet sells anything” rule is not enough: the 50–99 % bucket is
negative. The strongest cells are the full reduction/close and the small 0–25 % trim. A Stage 4
policy must test thresholds and partial-exit sizing, not assume every sell is useful.

## 5. Hedging is not a rescue

A complement purchase is a hedge, not an exit, and the hedge-only class still loses
(−$794.58 at 30 s). It loses less than adding (−$7,103.22) or doing nothing (−$5,334.02), but
it is still a settlement-only loss.

Pre-signal inventory also shows the same shape but not a clean entry filter:

| Inventory at signal | n | Total net |
|---|---:|---:|
| net long YES | 3,683 | −$2,730.84 |
| net flat | 105 | −$136.04 |
| net short YES (more NO) | 6,809 | −$4,724.37 |
| no hedge | 8,115 | −$6,696.81 |
| partial hedge | 2,377 | −$758.40 |
| full hedge | 105 | −$136.04 |

Hedged books lose less, but every bucket is still negative. Pre-signal inventory is not a
standalone entry filter in this cut.

## 6. Data-quality caveat: unmatched sells

The tape does not show every way a wallet can acquire shares (mints, transfers, merges and
other non-trade paths are outside the event frame). When a sale exceeds the visible book, the
runner clips it in the signal-time book and counts the excess (post-signal sells are
not applied to a book, so they are reported raw in `same_side_sold`):

- Cohort A, 30 s: 2,183 signals with unmatched sell shares, **4,388,806** shares in total.
- One signal had no same-side holding at the signal timestamp.
- One event row was dropped for an unusable share quantity.

The inventory is therefore a **lower bound** for some wallets, especially market makers. The
unmatched counter is explicit rather than silently clamping, but it limits how literally the
absolute inventory levels should be read. The behaviour classification is less sensitive to
this than the raw share counts, because it asks whether the wallet bought or sold the same
side after the signal.

## 7. What this does and does not show

**Does inventory improve exit information?** Yes, descriptively. The copied trades separate
almost perfectly by whether the wallet later reduced or held: reductions make money, holds and
adds lose it. That is the strongest signal in the two studies so far.

**Is it an entry filter?** No. The behaviour is only known after the signal, so it cannot be
used to decide whether to enter. It is an **exit** signal: when the wallet reduces, the copy
has historically been in the profitable subset; when it adds or does nothing, the copy is
carrying a settlement position.

**Is a simple reduction mirror enough?** Not yet. The 50–99 % bucket loses money, so the
threshold and sizing matter. The next step is a registered exit-policy comparison, not a
tuning exercise on this artifact.

**What is still unavailable?** Fees; a scheduled match end; a complete acquisition ledger for
every wallet (hence the unmatched-sell caveat). No portfolio metrics (drawdown, utilisation,
concurrent positions) are in this diagnostic.

## 8. Limits

Descriptive only: no confidence intervals, no significance tests, one execution profile. The
behaviour class is post-hoc and correlates with the exit outcome by construction: a trade that
the wallet reduced is more likely to have a wallet-sell exit. The result therefore establishes
**where** the copy's PnL comes from, not that mirroring a reduction would realize the same PnL
after delay, slippage and partial fills. That is exactly what Stage 4 must test.

## 9. Reproduction

```bash
uv run python scripts/copy_trade_wallet_inventory.py
uv run python scripts/copy_trade_wallet_inventory.py --note-only
uv run pytest tests/data/test_copy_trade_inventory.py \
  tests/data/test_copy_trade_wallet_inventory.py \
  tests/data/test_copy_trade_wallet_inventory_preregistration.py \
  tests/data/test_copy_trade_inventory_contract.py -q
scripts/test_domains.sh --domain data
```

The full run takes about 50 s on the current tape.

## 10. Next step (Stage 4, new registration)

Compare exit policies against the frozen wallet-only benchmark:

1. current: exit on any wallet sell, full position;
2. inventory-aware: exit only when the wallet reduces at least 50 % (and 100 %) of the
   signal-time position, with full or proportional sizing;
3. hold to settlement as the control.

Report net/gross/slippage, exit mix, holding time and the 50–99 % caveat. Keep Cohort B
labelled hindsight and do not pool it with Cohort A.
