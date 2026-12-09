# Copy-trade — role split, event panel and capture curve (2026-12-09)

> Descriptive execution measurements, pre-registered before running. **Not a profitability,
> significance, effectiveness or tradeability claim.** No order was placed, no venue credential was
> used and no fund moved.

Pre-registrations: `docs/COPY_TRADE_ROLE_SPLIT_PREREGISTRATION_2026-12-09.md` and
`docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md`. Artifacts:
`var/factors/copy_trade_role_split.json`, `var/factors/copy_trade_capture_curve.json`,
`var/research/copy_trade_panel.parquet` (all gitignored).

## 1. Role split — the cohort's information is in its taker fills

Cohort A (point-in-time, 634,291 fills), notional-weighted forward markout at 30 s, basis points of
the fill price, stationary block bootstrap (2,000 resamples, block 20, seed 20261209):

| Role | Share of fills | Markout @ 30 s | 5% interval |
|---|---:|---:|---|
| taker | 10.7% | **+41.63 bp** | [+24.97, +59.57] |
| maker | 89.3% | −5.00 bp | [−14.82, +4.83] |

The pre-registered verdict is **taker**: the taker interval excludes zero and is more than half the
maker estimate, while the maker interval includes zero with a negative point estimate.

This is the opposite of the Polymarket literature's headline (top earners are liquidity providers)
and it is the more useful answer for this programme: these wallets *are* mostly makers by count, but
the price movement that follows them sits in the minority of fills where they take liquidity. A
copier who mirrors their resting orders is copying the 89% of activity that carries no measurable
markout; a copier who mirrors their aggressive fills is copying the 11% that does.

Cohort B (hindsight, not out of sample) flips sign: taker −36.35 bp [−70.97, +0.93], maker
−18.10 bp [−27.74, −9.12]. Recorded, not used — it is the hindsight cohort.

Consequence for the maker thread: observed maker fills show no positive markout at 30 s, so the
passive-entry pivot is **not supported** by the data. The maker economics model (fill hazard, queue
sweep) is therefore not built; it would be modelling an edge that the fills do not show.

## 2. Event panel

`var/research/copy_trade_panel.parquet`, schema `copy_trade_panel.v1`, 1,361,013 cohort buy fills,
44 columns: identity and context, `role`, forward marks at 5/15/30/60/300 s, `markout_bp_*`,
stateless print-walk VWAPs at 0/5/15/30 s, causal wallet state (60 s and 300 s signed flow, fill
counts, time since previous fill, trailing maker share), settlement fields, and book columns left
null for the later 2026 join. Byte-identical on re-run; 11.85 s and ~3.8 GB RSS on the real tape.

Its known bias is stated in the code: the VWAP columns are a **single-signal upper bound** — each
walk consumes nothing, so it ignores the competition between many simultaneous copies. The portfolio
stage uses the shared pool; the panel measures per-signal capture.

## 3. Capture curve — about a third of the 30 s move survives 5–15 s

Cohort A, taker fills, horizon 30 s, `ratio = mean(capture) / mean(raw)`:

| Delay | Ratio | 5% interval | n |
|---:|---:|---|---:|
| 0 s | 1.000 | [1.000, 1.000] | 101,741 |
| 5 s | **0.358** | [0.091, 0.534] | 101,728 |
| 15 s | **0.332** | [0.186, 0.472] | 101,693 |
| 30 s | not defined | — | 0 |

Reading: copying five seconds after the signal keeps roughly 36% of the move the wallet captured,
fifteen seconds keeps roughly 33%. The intervals are wide, and under the pre-registered "usable
delay" rule (`ci_lo > 0.5`, at least half the information survives) **no non-zero delay is usable**.

### Pre-registration defect, recorded rather than repaired

The pre-registered choice rule is degenerate: at `d = 0` capture equals raw by construction, so its
ratio is 1.0 with a zero-width interval and it can never lose "highest lower bound". The rule should
have excluded `d = 0`. This is a defect in the registration, not in the data, and it is reported as
such. A corrected registration would (a) exclude `d = 0`, (b) set the usability bar at `ci_lo > 0`
rather than `> 0.5`. Under those rules the measured numbers would read "5 s and 15 s are usable but
each retains only about a third" — **that reading is post hoc and is not the registered result**.

No v2 registration was written today. Writing one after seeing these numbers is legitimate only if
it is labelled exploratory and a fresh holdout month confirms it; that is tomorrow's decision, not
today's.

## 4. Fetcher

Two resume holes were fixed and are covered by tests: a failure on the first snapshot request
replayed every activity page, and a failure on the first date of the snapshot phase replayed the
previous date. Both boundaries now advance the checkpoint to the *next* phase/date before the
request. The running acquisition is restarted under the fixed code; its reconciliation is still the
gate for anything position-based.

## 5. Where this leaves the programme

- The taker branch is confirmed by its own pre-registered gate, and the capture curve now puts a
  number on the delay cost for the first time: ~64% of the 30 s move is gone by the time a copy can
  execute at 5 s.
- The maker branch is not supported: the cohort's maker fills have no measurable markout.
- Anything position-based (exposure signals, PnL-based selection, inventory-aware sizing) still
  waits on the reconciliation, and will be labelled as ledger-dependent even if the residual is
  large, per the owner's instruction.
