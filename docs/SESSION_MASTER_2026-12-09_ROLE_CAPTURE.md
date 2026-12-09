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
