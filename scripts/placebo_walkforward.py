#!/usr/bin/env python
"""Matched-random-selection placebo for the registered A2/A3 walk-forward test.

Pre-registration: ``docs/PLACEBO_PREREGISTRATION_2026-12-03.md``. The procedure
is fixed there: for each hypothesis, use its registered paired months, sample
``k_m`` active-10k wallets without replacement for each month, and compare the
observed paired mean difference with the distribution of the same statistic
over ``K`` matched random selections. This is a descriptive randomization
check; it does not create a new hypothesis or change the v2 registration.

Output: ``var/factors/trader_walkforward_placebo.json`` (disposable, gitignored).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.factors.preregistration import load_preregistration  # noqa: E402
from backend.data.factors.walkforward import forward_returns  # noqa: E402
from backend.data.factors.walkforward_stats import (  # noqa: E402
    newey_west_paired_t,
)

SEED = 20261203
DRAWS = 1000
LAG = 1
COHORTS = ("a2_scalable_sharp", "a3_whale_sharp", "active_10k")


def _wide(forward: pl.DataFrame) -> pl.DataFrame:
    """One row per forward row with boolean cohort flags (as the verdict uses)."""
    return forward.select(
        pl.col("month_end").dt.strftime("%Y-%m").alias("month"),
        pl.col("forward_roi"),
        *[(pl.col("cohort") == name).alias(name) for name in COHORTS],
    )


def _values(wide: pl.DataFrame, month: str, flag: str) -> list[float]:
    return [
        float(value)
        for value in wide.filter(
            (pl.col("month") == month)
            & pl.col(flag)
            & pl.col("forward_roi").is_not_null()
        )["forward_roi"].to_list()
    ]


def _quantile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * q
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return sorted_values[low]
    weight = position - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def _t_stat(differences: list[float]) -> float | None:
    if len(differences) < 2:
        return None
    return newey_west_paired_t(differences, lag=LAG)["t_stat"]


def _hypothesis_placebo(
    wide: pl.DataFrame,
    *,
    hypothesis: dict[str, Any],
    cohort: str,
    draws: int,
    seed: int,
) -> dict[str, Any]:
    months = [str(month) for month in hypothesis["paired_month_ends"]]
    pools: dict[str, list[float]] = {}
    sizes: dict[str, int] = {}
    observed_differences: list[float] = []
    for month in months:
        pool = _values(wide, month, "active_10k")
        members = _values(wide, month, cohort)
        if not pool or not members:
            raise SystemExit(
                f"{hypothesis['id']}: month {month} has no pool or no cohort rows"
            )
        if len(members) > len(pool):
            raise SystemExit(
                f"{hypothesis['id']}: month {month} cohort size {len(members)} "
                f"exceeds the active pool {len(pool)}"
            )
        pools[month] = pool
        sizes[month] = len(members)
        observed_differences.append(
            statistics.fmean(members) - statistics.fmean(pool)
        )

    observed_mean = statistics.fmean(observed_differences)
    observed_t = _t_stat(observed_differences)
    expected_mean = float(hypothesis["mean_diff_pp"]) / 100.0
    expected_t = hypothesis["t_stat"]
    if not math.isclose(observed_mean, expected_mean, rel_tol=1e-9, abs_tol=1e-12):
        raise SystemExit(
            f"{hypothesis['id']}: recomputed mean {observed_mean} does not match "
            f"the artifact {expected_mean}"
        )
    if expected_t is None or observed_t is None or not math.isclose(
        observed_t, float(expected_t), rel_tol=1e-9, abs_tol=1e-12
    ):
        raise SystemExit(
            f"{hypothesis['id']}: recomputed t {observed_t} does not match the "
            f"artifact {expected_t}"
        )

    rng = random.Random(seed)
    placebo_means: list[float] = []
    placebo_ts: list[float] = []
    for _ in range(draws):
        differences = []
        for month in months:
            pool = pools[month]
            subset = rng.sample(pool, sizes[month])
            differences.append(statistics.fmean(subset) - statistics.fmean(pool))
        placebo_means.append(statistics.fmean(differences))
        t_value = _t_stat(differences)
        if t_value is not None:
            placebo_ts.append(float(t_value))

    ordered = sorted(placebo_means)
    p_left = (sum(1 for value in placebo_means if value <= observed_mean) + 1) / (
        draws + 1
    )
    p_right = (sum(1 for value in placebo_means if value >= observed_mean) + 1) / (
        draws + 1
    )
    p_two = min(1.0, 2.0 * min(p_left, p_right))
    ordered_ts = sorted(placebo_ts)
    return {
        "id": hypothesis["id"],
        "cohort": cohort,
        "months": months,
        "cohort_size_by_month": sizes,
        "pool_size_by_month": {month: len(pool) for month, pool in pools.items()},
        "observed": {
            "mean_diff_pp": 100.0 * observed_mean,
            "t_stat": observed_t,
            "n_months": len(months),
        },
        "placebo": {
            "draws": draws,
            "seed": seed,
            "mean_pp": 100.0 * statistics.fmean(placebo_means),
            "sd_pp": 100.0 * statistics.stdev(placebo_means),
            "q025_pp": 100.0 * _quantile(ordered, 0.025),
            "q05_pp": 100.0 * _quantile(ordered, 0.05),
            "q50_pp": 100.0 * _quantile(ordered, 0.50),
            "q95_pp": 100.0 * _quantile(ordered, 0.95),
            "q975_pp": 100.0 * _quantile(ordered, 0.975),
            "p_left": p_left,
            "p_right": p_right,
            "p_two_sided": p_two,
            "t_q025": _quantile(ordered_ts, 0.025),
            "t_q50": _quantile(ordered_ts, 0.50),
            "t_q975": _quantile(ordered_ts, 0.975),
        },
        "decision": (
            "beyond_random_selection"
            if p_right <= 0.05
            else "consistent_with_selection_variance"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifact",
        default="var/factors/trader_walkforward.json",
        help="registered v2 artifact (default: var/factors/trader_walkforward.json)",
    )
    parser.add_argument(
        "--panel-cache",
        default="var/cache/walkforward/panel.parquet",
        help="panel cache built by --panel-only",
    )
    parser.add_argument(
        "--preregistration",
        default="docs/p0b_v2_preregistration.json",
        help="registration used by the artifact",
    )
    parser.add_argument(
        "--draws",
        type=int,
        default=DRAWS,
        help=f"matched random selections (pre-registered: {DRAWS})",
    )
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument(
        "--output",
        default="var/factors/trader_walkforward_placebo.json",
        help="output JSON",
    )
    args = parser.parse_args(argv)

    artifact = json.loads(Path(args.artifact).read_text())
    spec = load_preregistration(args.preregistration)
    evaluation = spec.get("evaluation") or {}
    window_mode = str(evaluation.get("window_mode", "contiguous"))
    outcome_months = evaluation.get("outcome_months")

    panel = pl.read_parquet(args.panel_cache)
    forward = forward_returns(
        panel,
        config.FOOTBALL_TAPE,
        horizon_months=2,
        decision_delay_days=7,
        window_mode=window_mode,
        outcome_months=outcome_months,
        settlement_path=config.SETTLEMENT_PATH,
        lifecycle_path=config.LIFECYCLE_PATH,
        markets_path=config.MARKETS_RESULTS,
    )
    wide = _wide(forward)
    data_versions = sorted(
        str(value)
        for value in forward["data_version"].drop_nulls().unique().to_list()
    )

    results: list[dict[str, Any]] = []
    for index, hypothesis in enumerate(artifact["verdict"]["hypotheses"]):
        cohort = "a2_scalable_sharp" if hypothesis["id"] == "p0b-a2" else "a3_whale_sharp"
        results.append(
            _hypothesis_placebo(
                wide,
                hypothesis=hypothesis,
                cohort=cohort,
                draws=args.draws,
                seed=args.seed + index,
            )
        )

    payload = {
        "schema": "walkforward_placebo_v1",
        "pre_registration": "docs/PLACEBO_PREREGISTRATION_2026-12-03.md",
        "artifact": args.artifact,
        "preregistration": args.preregistration,
        "data_version": data_versions,
        "pool": "active_10k",
        "sampling": "without_replacement",
        "lag": LAG,
        "draws": args.draws,
        "seed": args.seed,
        "hypotheses": results,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    for item in results:
        observed = item["observed"]
        placebo = item["placebo"]
        print(
            f"{item['id']}: observed {observed['mean_diff_pp']:.2f} pp "
            f"(t={observed['t_stat']:.3f}), placebo q95 "
            f"{placebo['q95_pp']:.2f} pp, p_right={placebo['p_right']:.3f}, "
            f"p_two={placebo['p_two_sided']:.3f} -> {item['decision']}"
        )
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
