# Capture curve — pre-registration (2026-12-09)

> Written **before** the measurement runs. Descriptive execution measurement, not a strategy test.
> The runner records this file's SHA-256 in its artifact.

## Question

For each signal, how much of the subsequent price move survives a delay of `d` seconds, given the
fill that is actually achievable at that delay? This separates the **information** in a wallet's
activity from the **execution** a copier can obtain, which the programme review asked for and the
existing delay grid conflated.

## Definition (frozen)

For a signal at `t` with entry VWAP `fill(t + d)` (the print walk at that delay) and horizon `h`:

```
raw(t, h)     = m(t + h) − fill(t + 0)
capture(t, d) = m(t + h) − fill(t + d)
ratio(d, h)   = mean(capture) / mean(raw)      # reported only when mean(raw) > 0 and non-trivial
```

with `m` the last traded price of the token, marks in basis points of `fill(t + 0)`, and
`ratio` accompanied by a stationary block bootstrap interval (2,000 resamples, block 20 signals,
seed 20261209).

A `ratio` above 1 is possible (a delay that enters at a better price than the zero-delay walk) and
must be reported as measured, not clipped.

## Data and universe

- Event panel built by `scripts/build_copy_trade_panel.py` from `var/factors/trader_tape_events.parquet`
  (schema `copy_trade_panel.v1`). No network.
- Cohorts as in the role-split pre-registration: consistency-cohort wallets (point-in-time) and
  the hindsight cohort, reported separately.
- Delays: `d ∈ {0, 5, 15, 30}` seconds. `d = 1` is **excluded** because the tape is whole-second and
  is identical to `d = 0`.
- Horizons: `h ∈ {5, 15, 30, 60, 300}` seconds, with `h > d` enforced.
- Segmentation: cohort, month, league, and price band at signal (`<0.2`, `0.2–0.8`, `>0.8`).

## Acceptance and stop rule (fixed before looking)

- The **execution delay** is the `d` with the highest lower bound of the 5% bootstrap interval for
  `ratio(d, 30 s)` within the primary cohort. Ties resolve to the smaller `d`.
- A delay is **usable** only if its ratio interval is entirely above 0.5, i.e. at least half the
  information survives; otherwise the capture curve reports "no usable delay" and no portfolio
  work follows.
- Cells with fewer than 200 signals are `null`, never estimated.
- No delay or horizon outside the frozen sets may be added after seeing results; a later addition
  is a new registration.

## Known limitations, stated now

- 2025 has no book, so `fill(t + d)` is a print walk (taker execution) there; the 2026 book-backed
  VWAP is a separate column and a separate comparison, not pooled.
- Whole-second resolution means `d = 0` includes fills from the same second as the signal (the
  optimistic end of the range) and `d = 5` is the first honest "after x seconds" number.
- `raw` is measured against the zero-delay walk, so a signal whose zero-delay walk is impossible
  (no print) is excluded from both numerator and denominator rather than imputed.
