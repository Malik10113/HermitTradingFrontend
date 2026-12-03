# Experiment B — rolling top-q% cohort pilot (protocol, frozen 2026-12-03)

> **Descriptive pilot, no verdict.** No p-value from this pilot may be quoted as a
> result. The pilot is a scoping result and stops at the pilot: it may only say
> whether a monthly cohort of measurable size exists, what its forward spread
> looks like, and what the implied power is. It does not test the hypothesis, it
> does not register one, and it cannot promote any `q`, window or metric.

## Question

Does a rule-construction procedure re-derived point-in-time (rolling top-q% by
shrunk ROI) select wallets with higher forward ROI than `active_10k` and than a
same-size random top-q% control, at a monthly cohort size large enough to
measure?

## Data

- Sources: the football moneyline tape, the SII/results markets, and the
  lifecycle table; all read-only, as registered in
  [`docs/DATA_REGISTER.md`](DATA_REGISTER.md).
- Panel: built by
  `backend/data/factors/walkforward.py#build_wallet_month_panel`. The panel is
  point-in-time at month granularity: every feature column sums only fills and
  market resolutions dated at or before the decision month end. The forward
  window starts 7 days after that month end, so no fill admitted to an outcome
  window can enter the ranking.
- Data version: recorded by the run in its own manifest/artifact. This protocol
  does not fix a data version; the reproduction below records whichever one the
  panel was built from.
- Coverage limits, stated up front so they are not later mistaken for findings:
  - **The panel starts at 2024-08**, the earliest month with a stored
    market/tape row. There is no 2024 May→August pair: EPL Polymarket markets
    begin in 2024-08 and the other three Big-4 league prefixes have no
    pre-2025 rows; 2023 has no data.
  - **June and July are structurally empty** for football because the Big-4
    season is off; those months carry no usable forward window and are not
    treated as missing data.

## Frozen procedure

Everything in this section is fixed before any result is inspected.

**Eligibility** — a wallet is in the pool for decision month `m` when, at `m`:

- it has traded within the last **31 days**;
- it has at least **20 resolved markets**;
- it has at least **$10,000** cumulative resolved notional.

**Score** — ranking uses `shrunk_roi` **only**. `notional_shrunk_roi` and CLV
are **not** used for the primary ranking. ROI-only is frozen now, before any
result, so that a later switch cannot be presented as the pre-registered choice.

**Cohort size** — per month, over the eligible pool of size `n`:

```
k_m = max(1, int(round(q * n)))
```

for the diagnostic grid `q ∈ {0.05, 0.10, 0.20}`. The grid exists to describe how
cohort size and spread move with `q`; it is part of the multiplicity story and
**no `q` may be promoted to a verdict** from this pilot.

**Baseline** — `active_10k`, selected at the **same** decision month `m`.

**Control** — a deterministic random top-q% of the same eligible pool, seed
`20261201`, ordered by `blake2b` over `(seed, month_index, wallet)` taking the
first `k_m`. Same size, same pool, same month as the rolling cohort.

**Window** — the next **2 trading months**, with a **7-day decision delay**, and
gap-aware: a May decision maps to August + September (June/July are skipped, not
filled). The window is applied identically to the rolling cohort, the
`active_10k` baseline and the random control — no side gets a different horizon.

**Burn-in** — the first **12** panel month-ends are design-only and are excluded
from every reported evaluation statistic. Evaluation months are the remaining
month-ends.

**Metrics per `q` and per side (rolling, random)**:

- monthly cohort size;
- monthly mean forward ROI;
- monthly paired difference vs `active_10k` (same month);
- sd of that paired difference;
- wallet turnover between consecutive months, `1 − retained / previous`;
- implied power and MDE at `α = 0.05` using the Student-t reference. No
  multiplicity correction is applied to or quoted from the pilot.

**Missing data** — no zero imputation: an empty window stays `null`, and
unresolved markets are censored rather than filled.

## Stop rule

- Stop at the pilot. Freezing a verdict specification (one `q`, one window, one
  metric, one evaluation window) is a **separate pre-registered document** with
  exactly one registration hash; this pilot produces no hash and registers
  nothing.
- Do not lower the 6-month evaluation floor or `α` after seeing the pilot.
- Do not choose `q`, window or metric after seeing the result. The pilot may
  narrow what a later registration is *worth* attempting; it may not pick the
  winning setting.

## What this does not do

- No verdict, and no p-value quoted as a result.
- No profitability claim, and no statement that a strategy works or should be
  traded.
- No claim to remove threshold-discovery bias by itself: it measures the
  candidate cohort's spread and power, not whether the selection rule survives
  an out-of-sample test.
- No replacement for the registered v2 holdout, its `α`, or its six-month floor.

## Reproduction

The frozen command:

```
uv run python scripts/rolling_cohort_pilot.py --q 0.05 0.10 0.20 --metric shrunk_roi --min-notional-usd 10000 --min-resolved-markets 20 --horizon-months 2 --decision-delay-days 7 --burn-in-months 12 --seed 20261201 --panel-cache var/factors/rolling_cohort_panel.parquet --output var/factors/rolling_cohort_pilot.json
```

The JSON artifact is gitignored under `var/factors/`; the results note cites it
by path and by the data version recorded inside it. Nothing under `var/` is
committed.

Precedents: [`docs/P0B_V2_HANDOFF.md`](P0B_V2_HANDOFF.md) §8 sets out Experiment
B as pilot → freeze → verdict, and
[`docs/PLACEBO_PREREGISTRATION_2026-12-03.md`](PLACEBO_PREREGISTRATION_2026-12-03.md)
is the matched-random control precedent this pilot reuses.
