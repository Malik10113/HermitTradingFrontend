#!/usr/bin/env python
"""Descriptive pilot for a rolling top-``q`` wallet cohort.

The selector in :mod:`backend.data.factors.rolling` flags the wallets whose
backward-looking metric sits in the top ``q`` fraction of each month's eligible
pool, and a size-matched hash-random control of the same headcount.  This
runner asks the descriptive question only: what did those two cohorts earn
forward, month by month, relative to the ``active_10k`` baseline?

Nothing here is a verdict.  The artifact reports per month the cohort size, the
mean forward ROI, its difference against the baseline in percentage points and
the membership turnover, and per series the paired-month mean difference, its
sample spread, the power of the paired t-test and the minimum detectable
effect.  A month with no admitted fill keeps a null ROI — a gap, never a zero —
and is excluded from the summary series.

The forward horizon is two months.  Decision months that end in ``-05`` are
scored against the next two *trading* months (``-08`` and ``-09`` of the same
year) when both exist in the panel, because the summer break sits between them;
every other month keeps the contiguous calendar window.

Output: ``var/factors/rolling_cohort_pilot.json`` (disposable, gitignored).  The
panel is cached at ``var/factors/rolling_cohort_panel.parquet`` so a later run
without ``--panel-cache`` misses can reuse it; both paths are overridable.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.factors.rolling import (  # noqa: E402
    monthly_turnover,
    select_random_cohort,
    select_rolling_cohort,
)
from backend.data.factors.walkforward import (  # noqa: E402
    build_wallet_month_panel,
    forward_returns,
)
from backend.data.factors.walkforward_stats import (  # noqa: E402
    paired_mde_pp,
    paired_power,
)

PILOT_SCHEMA = "rolling_cohort_pilot_v1"
PILOT_BUILDER_VERSION = "rolling_cohort_pilot_v1"
ALPHA = 0.05

#: Columns the pilot needs on a panel before it can score anything.
REQUIRED_PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "month_index",
    "month",
    "month_end",
    "shrunk_roi",
    "resolved_markets_count",
    "cum_notional_usd",
    "active_within_31d",
    "active_10k",
    "data_version",
)

#: The baseline every series is differenced against.
BASELINE_COHORT = "active_10k"

#: Decision months whose label ends in this suffix take the gap-aware window.
GAP_SUFFIX = "-05"


def _q_label(prefix: str, q: float) -> str:
    """The frozen column label of one ``q``: ``rolling_q05`` for ``0.05``."""
    return f"{prefix}_q{int(round(q * 100)):02d}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--q",
        type=float,
        nargs="+",
        default=[0.05, 0.10, 0.20],
        help="top-q fractions to select (default: 0.05 0.10 0.20)",
    )
    parser.add_argument(
        "--metric",
        choices=("shrunk_roi", "notional_shrunk_roi"),
        default="shrunk_roi",
        help="backward-looking metric the cohort is ranked by",
    )
    parser.add_argument(
        "--min-notional-usd",
        type=float,
        default=10_000.0,
        help="eligibility floor on cumulative resolved notional (USD)",
    )
    parser.add_argument(
        "--min-resolved-markets",
        type=int,
        default=20,
        help="eligibility floor on resolved markets",
    )
    parser.add_argument(
        "--horizon-months",
        type=int,
        default=2,
        help="forward horizon in trading months (fixed at 2)",
    )
    parser.add_argument(
        "--decision-delay-days",
        type=int,
        default=7,
        help="days after the month end the forward window starts",
    )
    parser.add_argument(
        "--burn-in-months",
        type=int,
        default=12,
        help="leading panel months excluded from the summary",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=20261201,
        help="seed of the size-matched random control",
    )
    parser.add_argument(
        "--panel-cache",
        type=Path,
        default=config.FACTORS_DIR / "rolling_cohort_panel.parquet",
        help="cached wallet-month panel (built when absent)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=config.FACTORS_DIR / "rolling_cohort_pilot.json",
        help="artifact path",
    )
    parser.add_argument(
        "--tape", default=None, help="football moneyline tape (default: config)"
    )
    parser.add_argument(
        "--settlement",
        default=None,
        help="settlement parquet (default: config)",
    )
    parser.add_argument(
        "--lifecycle",
        default=None,
        help="match lifecycle parquet (default: config)",
    )
    parser.add_argument(
        "--markets",
        default=None,
        help="Polymarket results/markets table (default: config)",
    )
    return parser


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_args(args: argparse.Namespace) -> list[float] | None:
    """Validate the CLI contract; return the ``q`` list or ``None`` on error.

    Runs before any frame is read or built, so an invalid invocation never
    touches the filesystem and never creates an output file.
    """
    qs: list[float] = []
    raw_qs = args.q if isinstance(args.q, (list, tuple)) else [args.q]
    for raw in raw_qs:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            _fail(f"--q must be a real number in (0, 1]; got {raw!r}")
            return None
        value = float(raw)
        if not math.isfinite(value) or not 0.0 < value <= 1.0:
            _fail(f"--q must lie in (0, 1]; got {raw!r}")
            return None
        qs.append(value)
    labels = [_q_label("rolling", value) for value in qs]
    if len(set(labels)) != len(labels):
        _fail("--q values collide on the same cohort column label")
        return None
    if not _is_int(args.horizon_months) or args.horizon_months != 2:
        _fail("--horizon-months must be 2 (the gap mapping is two trading months)")
        return None
    if not _is_int(args.decision_delay_days) or args.decision_delay_days < 0:
        _fail("--decision-delay-days must be a non-negative integer")
        return None
    if not _is_int(args.burn_in_months) or args.burn_in_months < 0:
        _fail("--burn-in-months must be a non-negative integer")
        return None
    if not _is_int(args.min_resolved_markets) or args.min_resolved_markets < 0:
        _fail("--min-resolved-markets must be a non-negative integer")
        return None
    if (
        isinstance(args.min_notional_usd, bool)
        or not isinstance(args.min_notional_usd, (int, float))
        or not math.isfinite(float(args.min_notional_usd))
        or float(args.min_notional_usd) < 0.0
    ):
        _fail("--min-notional-usd must be a non-negative real")
        return None
    return qs


def _atomic_write_parquet(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        frame.write_parquet(temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _atomic_write_json(payload: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _load_panel(args: argparse.Namespace) -> pl.DataFrame:
    """Read the cached panel, or build it once and cache it atomically."""
    cache = Path(args.panel_cache)
    if cache.exists():
        return pl.read_parquet(cache)
    panel = build_wallet_month_panel(
        tape_path=args.tape,
        lifecycle_path=args.lifecycle,
        settlement_path=args.settlement,
        markets_path=args.markets,
    )
    _atomic_write_parquet(panel, cache)
    return panel


def _month_maps(panel: pl.DataFrame) -> tuple[list[int], dict[int, str]]:
    """Ascending decision month indexes and their ``YYYY-MM`` labels."""
    months = (
        panel.select("month_index", "month")
        .unique(subset=["month_index"], keep="first")
        .sort("month_index")
    )
    indexes = [int(value) for value in months["month_index"].to_list()]
    labels = {
        int(index): str(label)
        for index, label in zip(
            months["month_index"].to_list(), months["month"].to_list()
        )
    }
    return indexes, labels


def _gap_mapping(labels: Mapping[int, str]) -> dict[str, list[str]]:
    """Decision months ending ``-05`` mapped to the next two trading months."""
    present = set(labels.values())
    mapping: dict[str, list[str]] = {}
    for index in sorted(labels):
        label = labels[index]
        if not label.endswith(GAP_SUFFIX):
            continue
        outcomes = [f"{label[:4]}-08", f"{label[:4]}-09"]
        if all(outcome in present for outcome in outcomes):
            mapping[label] = outcomes
    return mapping


def _mean(values: Sequence[float]) -> float | None:
    """Simple mean of a non-empty sequence, else ``None``."""
    if not values:
        return None
    return math.fsum(values) / len(values)


def _sample_sd(values: Sequence[float]) -> float | None:
    """Sample standard deviation (``ddof=1``); ``None`` below two values."""
    if len(values) < 2:
        return None
    centre = math.fsum(values) / len(values)
    variance = math.fsum((value - centre) ** 2 for value in values) / (
        len(values) - 1
    )
    return math.sqrt(variance)


def _series(
    *,
    q: float,
    cohort: str,
    flag: str,
    forward: pl.DataFrame,
    evaluation: Sequence[int],
    labels: Mapping[int, str],
    turnover: Mapping[str, float | None],
    counts: Mapping[int, int],
) -> dict[str, Any]:
    """One monthly table plus its paired summary for a single cohort."""
    rows: list[dict[str, Any]] = []
    baseline_means: dict[int, float | None] = {}
    for index in evaluation:
        baseline_rows = forward.filter(
            (pl.col("month_index") == index)
            & (pl.col("cohort") == BASELINE_COHORT)
        )["forward_roi"].drop_nulls()
        baseline_means[index] = (
            float(baseline_rows.mean()) if baseline_rows.len() else None
        )

    for index in evaluation:
        label = labels[index]
        cohort_rows = forward.filter(
            (pl.col("month_index") == index) & (pl.col("cohort") == flag)
        )["forward_roi"].drop_nulls()
        mean_cohort = float(cohort_rows.mean()) if cohort_rows.len() else None
        mean_baseline = baseline_means[index]
        diff: float | None
        if mean_cohort is None or mean_baseline is None:
            diff = None
        else:
            diff = 100.0 * (mean_cohort - mean_baseline)
        rows.append(
            {
                "month": label,
                "cohort_size": int(counts.get(index, 0)),
                "mean_forward_roi": mean_cohort,
                "mean_diff_vs_baseline_pp": diff,
                "turnover": turnover.get(label),
            }
        )

    paired = [
        row["mean_diff_vs_baseline_pp"]
        for row in rows
        if row["mean_diff_vs_baseline_pp"] is not None
    ]
    n_months = len(paired)
    mean_diff = _mean(paired)
    sd_diff = _sample_sd(paired)
    power: float | None = None
    mde: float | None = None
    if mean_diff is not None and sd_diff is not None:
        power = paired_power(mean_diff / 100.0, sd_diff / 100.0, n_months, alpha=ALPHA)
        mde = paired_mde_pp(mean_diff / 100.0, sd_diff / 100.0, n_months, alpha=ALPHA)
    turnover_values = [
        row["turnover"] for row in rows if row["turnover"] is not None
    ]
    sizes = [row["cohort_size"] for row in rows]
    summary = {
        "n_months": n_months,
        "mean_diff_vs_baseline_pp": mean_diff,
        "sd_diff_pp": sd_diff,
        "power": power,
        "mde_pp": mde,
        "mean_turnover": _mean(turnover_values),
        "mean_cohort_size": _mean(sizes),
    }
    return {"q": q, "cohort": cohort, "months": rows, "summary": summary}


def build_pilot(args: argparse.Namespace) -> dict[str, Any]:
    """Build the pilot artifact payload for a validated namespace."""
    qs = [float(value) for value in args.q]
    panel = _load_panel(args)

    missing = [
        column for column in REQUIRED_PANEL_COLUMNS if column not in panel.columns
    ]
    if missing:
        raise ValueError(f"panel is missing required columns: {missing}")

    versions = sorted(
        {
            str(value)
            for value in panel["data_version"].to_list()
            if value is not None
        }
    )
    if len(versions) != 1:
        raise ValueError(
            "panel carries "
            f"{len(versions)} distinct non-null data_version value(s); "
            "exactly one is required"
        )
    data_version = versions[0]

    flag_columns: list[str] = []
    flagged = panel
    for q in qs:
        rolling_label = _q_label("rolling", q)
        random_label = _q_label("random", q)
        flagged = select_rolling_cohort(
            flagged,
            q=q,
            metric=args.metric,
            min_notional_usd=args.min_notional_usd,
            min_resolved_markets=args.min_resolved_markets,
            out_column=rolling_label,
        )
        flagged = select_random_cohort(
            flagged,
            q=q,
            metric=args.metric,
            min_notional_usd=args.min_notional_usd,
            min_resolved_markets=args.min_resolved_markets,
            seed=args.seed,
            out_column=random_label,
        )
        flag_columns.extend([rolling_label, random_label])

    cohort_names = (BASELINE_COHORT, *flag_columns)
    common = dict(
        horizon_months=args.horizon_months,
        decision_delay_days=args.decision_delay_days,
        settlement_path=args.settlement,
        lifecycle_path=args.lifecycle,
        markets_path=args.markets,
        cohort_names=cohort_names,
    )
    contiguous = forward_returns(
        flagged, tape_path=args.tape, window_mode="contiguous", **common
    )

    month_indexes, labels = _month_maps(flagged)
    gap_decisions = _gap_mapping(labels)
    if gap_decisions:
        mapped_indexes = [
            index for index in month_indexes if labels[index] in gap_decisions
        ]
        next_trading = forward_returns(
            flagged,
            tape_path=args.tape,
            window_mode="next_trading",
            outcome_months=gap_decisions,
            **common,
        )
        forward = pl.concat(
            [
                contiguous.filter(~pl.col("month_index").is_in(mapped_indexes)),
                next_trading.filter(pl.col("month_index").is_in(mapped_indexes)),
            ],
            how="vertical",
        )
    else:
        forward = contiguous

    duplicates = forward.select("wallet", "month_index", "cohort").is_duplicated()
    if bool(duplicates.any()):
        raise RuntimeError(
            "forward frame has duplicate (wallet, month_index, cohort) rows"
        )

    burn_in = [labels[index] for index in month_indexes[: args.burn_in_months]]
    evaluation = list(month_indexes[args.burn_in_months :])

    series: list[dict[str, Any]] = []
    for q in qs:
        for side in ("rolling", "random"):
            flag = _q_label(side, q)
            turnover = {
                str(item["month"]): item["turnover"]
                for item in monthly_turnover(flagged, member_column=flag)
            }
            counts = {
                int(row["month_index"]): int(row["members"])
                for row in flagged.group_by("month_index")
                .agg(pl.col(flag).sum().alias("members"))
                .iter_rows(named=True)
            }
            series.append(
                _series(
                    q=q,
                    cohort=side,
                    flag=flag,
                    forward=forward,
                    evaluation=evaluation,
                    labels=labels,
                    turnover=turnover,
                    counts=counts,
                )
            )

    month_labels = [labels[index] for index in month_indexes]
    artifact: dict[str, Any] = {
        "schema": PILOT_SCHEMA,
        "generated_by": "scripts/rolling_cohort_pilot.py",
        "builder_version": PILOT_BUILDER_VERSION,
        "code_version": config.code_version(),
        "data_version": data_version,
        "sources": {
            "tape": str(args.tape if args.tape is not None else config.FOOTBALL_TAPE),
            "settlement": str(
                args.settlement
                if args.settlement is not None
                else config.SETTLEMENT_PATH
            ),
            "lifecycle": str(
                args.lifecycle
                if args.lifecycle is not None
                else config.LIFECYCLE_PATH
            ),
            "markets": str(
                args.markets
                if args.markets is not None
                else config.MARKETS_RESULTS
            ),
            "panel_cache": str(args.panel_cache),
            "output": str(args.output),
        },
        "panel": {
            "rows": flagged.height,
            "wallets": flagged["wallet"].n_unique(),
            "months": len(month_indexes),
            "first_month": month_labels[0] if month_labels else None,
            "last_month": month_labels[-1] if month_labels else None,
        },
        "settings": {
            "metric": args.metric,
            "min_notional_usd": float(args.min_notional_usd),
            "min_resolved_markets": int(args.min_resolved_markets),
            "horizon_months": int(args.horizon_months),
            "decision_delay_days": int(args.decision_delay_days),
            "burn_in_months": int(args.burn_in_months),
            "seed": int(args.seed),
            "alpha": ALPHA,
            "qs": qs,
            "gap_decisions": gap_decisions,
        },
        "burn_in_months": burn_in,
        "evaluation_months": [labels[index] for index in evaluation],
        "series": series,
    }
    return artifact


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if _validate_args(args) is None:
        return 2

    try:
        artifact = build_pilot(args)
    except Exception as error:  # noqa: BLE001 - one clean line, exit 2
        return _fail(f"rolling cohort pilot failed: {error}")

    try:
        _atomic_write_json(artifact, Path(args.output))
    except Exception as error:  # noqa: BLE001 - one clean line, exit 2
        return _fail(f"rolling cohort pilot could not write the artifact: {error}")

    print(
        f"wrote {args.output} schema={PILOT_SCHEMA} "
        f"months={len(artifact['evaluation_months'])} "
        f"series={len(artifact['series'])} data_version={artifact['data_version']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
