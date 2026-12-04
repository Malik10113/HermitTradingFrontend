# Session master — copy-trade price-band / 0–30 second study (2026-12-04)

## Objective

Owner request: replace the earlier 5-minute/1-hour delay ladder with
`0s, 1s, 5s, 10s, 15s, 20s, 30s`, add a price band around the copied wallet’s
own fill, and select the band month by month by:

1. the best band from the previous month;
2. the best band over prior data (expanding);
3. the best band over the full dataset (in-sample upper bound).

This is a **new study**, not an edit to the v2 feasibility registration.

## Parallel gate

No multi-worktree dispatch. The work is one serial numerical study with a
frozen registration, shared model changes and one result note; the gate’s
“two independently mergeable atoms” condition does not hold. No worktrees were
created.

## Registration

- JSON: `docs/copy_trade_price_band_preregistration_2026-12-04.json`
- Note: `docs/COPY_TRADE_PRICE_BAND_PREREGISTRATION_2026-12-04.md`
- Canonical hash: `sha256:e071f0cfed9fb12de345f958fc6b01d29c025947632b39433e7c14aeea656bc4`
- v2 feasibility registration is unchanged.

## Method

- Cohorts unchanged: frozen Experiment C `consistency_primary` (A) and the five
  hindsight wallets (B).
- Delays: `0, 1, 5, 10, 15, 20, 30` seconds. The tape is whole-second
  granular, so `0s` and `1s` produce identical buckets.
- Bands: no filter, `0.0025, 0.005, 0.01, 0.02, 0.05, 0.10` absolute
  probability. Entry reference is the copied wallet’s BUY price; exit reference
  is its SELL price. Out-of-band prints are skipped without consuming the
  shared liquidity pool.
- Selection is per cohort and per delay, on Conservative net, with at least 10
  closed trades and a no-filter fallback.
- Fees unavailable; all net figures are `net_excl_fees`.

## Result

| Cohort | Delay | Rolling 1m | Expanding | Full sample (in-sample) |
|---|---|---:|---:|---:|
| A | 0s | −$9,203.88 | −$7,526.50 | −$5,146.06 |
| A | 5s | −$10,079.23 | −$10,107.01 | −$8,683.01 |
| A | 10s | −$10,498.14 | −$11,534.92 | −$9,631.55 |
| A | 20s | −$7,710.01 | −$6,668.85 | −$5,243.83 |
| A | 30s | −$7,455.00 | −$7,424.73 | −$6,547.22 |
| B | 0s | −$1,092.64 | −$2,178.25 | +$1,967.84 |
| B | 5s | −$2,604.54 | −$1,458.93 | +$1,158.72 |
| B | 10s | −$4,438.35 | −$3,859.63 | −$2,125.20 |
| B | 20s | −$2,312.93 | −$1,999.43 | +$120.14 |
| B | 30s | **+$1,880.49** | **+$2,303.18** | **+$3,564.91** |

Key reading:

- Cohort A is negative under all three selection modes at every delay. The
  band does not rescue it.
- Cohort B is positive under rolling only at 30 seconds; every 0–20 s rolling
  result is negative. The 30 s result is carried by `2026-05` (+$7,560.37),
  which is larger than the total net. The full-sample positive is in-sample and
  not a tradeable selector.
- `0.01` is the best fixed band for B at 30 s (+$3,564.91), but that is the
  in-sample best; rolling selection only reaches +$1,880.49.

## Landed commits

| Commit | Content |
|---|---|
| `6982e09` | price-band registration, `bands.py`, runner, tests, result note, CHANGELOG |

## Verification

- `uv run pytest tests/data/test_copy_trade_price_band.py tests/data/test_copy_trade_feasibility.py -q`
  → 46 passed.
- `scripts/test_domains.sh --all` green
  (`data indicators engine api frontend tooling`; e2e skipped).
- Clean-context reviewer: **APPROVE**. It independently replayed the selection
  rule from the artifact (0 mismatches), checked band filtering, prior-month
  isolation, null handling, preregistration hash, v2 isolation and artifact
  determinism.
- Artifact `var/factors/copy_trade_price_band.json` is byte-identical across
  two runs; `provenance.code_version` matches `6982e09`.

## Files

- `backend/data/copy_trade/model.py` — optional `price_band` on entry/exit walks.
- `backend/data/copy_trade/bands.py` — rolling/expanding/full-sample selection.
- `scripts/copy_trade_price_band.py` — runner, artifact and note.
- `tests/data/test_copy_trade_price_band.py` — 11 tests.
- `docs/COPY_TRADE_PRICE_BAND_RESULTS_2026-12-04.md` — result note.

## Open items / next

- Cohort B 30 s is one-month dependent; do not present it as an edge.
- `full_sample` is an in-sample upper bound, never a real-time selector.
- A price band is not a live limit order; it only skips observed prints and can
  leave a signal unfilled.
- Fees remain unavailable in the tape.
- For a different primary delay or band set, freeze a new registration; do not
  tune this one after the result.

## Session boundary

This objective is complete. Start a fresh session before unrelated work.
