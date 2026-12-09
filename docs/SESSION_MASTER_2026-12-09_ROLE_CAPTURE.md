# Session master — role split, event panel and capture curve (2026-12-09)

> Objective: pre-register and run the two descriptive measurements that decide whether the copy
> programme is about taker or maker fills, and how much of the edge survives a real execution
> delay. Base `57b77ac`-era `master`; every discrete change pushed.

## Landed

| Commit | Change |
|---|---|
| `01559f4` | two pre-registrations written before any measurement |
| `88c6304` | event panel (`panel.py`, `build_copy_trade_panel.py`), schema `copy_trade_panel.v1` |
| `ed0500e` | role split (`roles.py`, `copy_trade_role_split.py`) and the branch verdict |
| `57b77ac` | fetcher: resume boundaries advance to the next phase/date, not replay the finished one |
| `cbbaa90` | capture curve (`capture.py`, `copy_trade_capture.py`) |
| `2b6ffc0` | results doc, changelog, trail learnings |

## Results (pre-registered)

- **Role gate → taker.** Cohort A, 634,291 fills: taker markout at 30 s **+41.63 bp** [+24.97,
  +59.57], maker **−5.00 bp** [−14.82, +4.83]. The cohort is 89.3% maker by count, and the forward
  move sits in the 10.7% of fills where it takes liquidity.
- **Capture at a 30 s horizon.** 5 s delay **0.358** [0.091, 0.534], 15 s **0.332** [0.186, 0.472].
  No non-zero delay passes the pre-registered "half survives" rule.
- **Panel.** 1,361,013 rows, 44 columns, 11.85 s, byte-identical on re-run.
- **Maker branch not built.** Observed maker fills have no measurable markout, so a passive-entry
  model would be modelling an edge the fills do not show. The spread term is also unmeasurable on
  2025 (no book).

## Decisions and defects recorded

- The capture pre-registration's `d = 0` row is degenerate: capture equals raw by construction, so
  it always wins a "highest lower bound" rule with a zero-width interval. Recorded as a registration
  defect; **not** repaired after seeing the data. A corrected registration (exclude `d = 0`, usability
  `ci_lo > 0`) would read "5 s and 15 s usable, each retaining a third" — post hoc, not the result.
- The panel's VWAP columns are a single-signal upper bound (stateless walks, no shared pool) and are
  labelled as such; portfolio simulation must use the shared print pool.
- The fetcher was restarted under the fixed code. Position-based work stays gated on its
  reconciliation; per the owner's instruction it will be labelled ledger-dependent rather than
  blocked.

## Open work, in order

1. **Anticipation model** on the panel: predict the next fill (side, bucket) from pre-fill state,
  score with Brier and then costed markout. This is the only route to capturing more than the ~36%
   that survives a 5 s delay.
2. **Corrected capture registration** with a fresh holdout month, written before running.
3. **2026 book join** into the panel (`book_spread`, `book_depth_*` are null today), then the
   maker-spread term — only if the maker question is revisited.
4. **Reconciliation** when the fetch finishes; then exposure signals, labelled if the residual is
   large.
5. Nothing position-based, nothing PnL-selected from the tape, no new delay/stop/sizing grid.

## Added later in the day: anticipation and direction

| Commit | Change |
|---|---|
| `49ca2f8` | anticipation pre-registration |
| `5bbdf51` | anticipation model (`anticipate.py`, runner, tests) |
| `53c6161` / `d53a639` | direction pre-registration, then v2 after the first was blocked by missing panel features |
| `3f9a5d2` | direction model (`direction.py`, runner, tests) |
| `b3272ae` | results, changelog, learnings |

- **Timing is predictable**: pooled out-of-fold AUC **0.9297**, Brier skill 0.4665, 6/6 months,
  top-decile lift 4.22. Mostly burst detection, not information.
- **Direction is not**: AUC **0.5646**, decile Spearman **−0.82**, top decile 133 bp vs 618 bp
  overall. And the 0.56 is an upper bound because `m0_price` (the markout anchor) leaked into the
  registered feature set; markout in bp is fat-tailed enough to invert mean-based deciles.
- Consequence: you can know *when* a wallet acts but not *which way*, and the capture curve says
  ~64% of the 30 s move is already gone at a 5 s delay. That is the strongest evidence yet against
  the copy premise, and it came from pre-registered measurements rather than another grid.

## Next session, in order

1. A direction model **without** `m0_price`, winsorised or median-based, as a new registration —
   the current 0.56 is not evidence either way.
2. Ask whether *wallet-level* skill (not fill-level direction) predicts: bucket by trailing markout
   score, then measure the next fill's markout. That avoids the fill-direction framing entirely.
3. When the fetch lands: reconciliation, then exposure signals labelled ledger-dependent.
4. No portfolios until a direction signal exists and survives costs.

## Final state (end of the autonomous day)

- `03b2aa6` direction v3 (anchor removed, median deciles, winsorised): **not directional**, AUC
  0.5847, median Spearman −1.0, top decile 161.93 bp vs 367.46 bp overall. The inversion is recorded
  as unexplained, not sign-flipped.
- Fetch: restarted with wallets ordered **smallest-first by tape fill count**
  (`var/onchain/wallets_small_first.json`) because the sorted order began with multi-GB wallets and
  never completed one. Probe with three small wallets and one date completed end to end (activity
  786 KB, snapshots 10 KB), so the snapshot path is sound; the earlier failures were heavy-wallet
  page timeouts under the 2 h attempt cap.
- No portfolio work was started, by design: direction is not forecastable and the capture curve says
  two thirds of the move is gone at a 5 s delay.

## Wallet-level skill (added after the direction result)

Two pre-registered tests, both **not persistent**:

- v1 (30 s, median deciles) returned `not_persistent` **mechanically**: 64.8% of 30 s markouts are
  exactly 0 bp, so every decile median was 0 and Spearman was undefined.
- v2 (300 s, winsorised mean + hit-rate-among-movers, registered before fitting): Spearman **0.176**,
  top-minus-bottom **351.8 bp** [−22.8, 684.4], zero share 0.411, 112,170 scoreable fills.

Consequence: there is no trailing-markout signal to rank wallets by on this data. Combined with the
day's other results — taker edge exists, capture is ~a third at 5 s, timing is predictable, direction
is not — the copy line now has four independent pre-registered negatives/limits and no remaining
ungated route to a strategy. The next moves require new data (the ledger, the 2026 book) or a new
question, not another model on this panel.
