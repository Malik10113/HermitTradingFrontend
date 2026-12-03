"""Consistency-first wallet selection over the point-in-time panel.

The consistency experiment asks a narrow, pre-registered question: at each
decision month, do the ``active_10k`` wallets with a long, frequently positive,
bounded-downside monthly record earn more forward than the whole ``active_10k``
pool?  This module is the pure, deterministic core of that procedure.

It is deliberately split from the walk-forward engine:

* :func:`consistency_statistics` turns a long ``(wallet, month, roi)`` return
  frame into the expanding-history statistics at one decision month;
* :func:`build_consistency_table` joins those statistics to the panel's
  ``active_10k`` universe at every decision month, strictly point in time;
* :func:`select_consistency_members` applies the frozen eligibility floors and
  ranks a cohort with a deterministic tie-break;
* :func:`forward_returns_with_gaps` is the contiguous + ``next_trading`` merge
  the adaptive runner already uses for the ``-05`` gap months;
* :func:`monthly_metrics`, :func:`placebo_summary`, :func:`concentration` and
  :func:`holds_gate` report the result without turning it into a verdict.

Conventions
-----------
* The monthly return is derived from the panel's cumulative fields: a month's
  return is the change in cumulative PnL over the change in cumulative
  notional between two **consecutive** observed months.  A first observed month
  or the first month after a gap cannot be isolated and is skipped; a month
  with no notional change is skipped.  Nothing is ever filled with zero.
* Statistics at month ``t`` use only returns whose month is at or before ``t``.
  Changing a value at or after ``t`` cannot change the selection at ``t``.
* Downside deviation is ``sqrt(mean(min(roi, 0)^2))`` over the active months,
  floored at :data:`DEFAULT_DOWNSIDE_FLOOR` before it divides the median.
* There is no module-level mutable state, no I/O, no wall-clock read and no
  randomness outside the explicit placebo seed.
"""

from __future__ import annotations

import math
import numbers
import random
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

import polars as pl

# ---------------------------------------------------------------------------
# Frozen experiment constants (mirrored by the preregistration JSON)
# ---------------------------------------------------------------------------

HISTORY_START: Final[str] = "2024-10"
DEFAULT_MIN_ACTIVE_MONTHS: Final[int] = 4
DEFAULT_MIN_POSITIVE_SHARE: Final[float] = 0.60
DEFAULT_COHORT_SIZE: Final[int] = 20
DEFAULT_DOWNSIDE_FLOOR: Final[float] = 0.01
SENSITIVITY_MIN_ACTIVE_MONTHS: Final[int] = 6
DEFAULT_RANDOM_SEED: Final[int] = 20261203
DEFAULT_PLACEBO_DRAWS: Final[int] = 1000
GAP_SUFFIX: Final[str] = "-05"

PRIMARY_SCORE: Final[str] = "consistency_score"
MEDIAN_SCORE: Final[str] = "median_monthly_roi"
MEAN_MINUS_HALF_SD_SCORE: Final[str] = "mean_minus_half_sd"
BASELINE_COHORT: Final[str] = "active_10k"

STARTUP_MONTHS: Final[tuple[str, ...]] = (
    "2024-10",
    "2024-11",
    "2024-12",
    "2025-01",
    "2025-02",
    "2025-03",
)

EVALUATION_MONTHS: Final[tuple[str, ...]] = (
    "2025-04",
    "2025-05",
    "2025-08",
    "2025-09",
    "2025-10",
    "2025-11",
    "2025-12",
    "2026-01",
    "2026-02",
    "2026-03",
    "2026-04",
    "2026-05",
    "2026-08",
)

EXCLUDED_MONTHS: Final[tuple[str, ...]] = (
    "2025-06",
    "2025-07",
    "2026-06",
    "2026-07",
    "2026-09",
    "2026-10",
)

GAP_OVERRIDES: Final[dict[str, tuple[str, str]]] = {
    "2025-05": ("2025-08", "2025-09"),
    "2026-05": ("2026-08", "2026-09"),
}

FORWARD_HORIZON_MONTHS: Final[int] = 2
DECISION_DELAY_DAYS: Final[int] = 7
HOLDS_GATE_MIN_MONTHS: Final[int] = 6
HOLDS_GATE_MAX_CONCENTRATION: Final[float] = 0.5
HOLDS_GATE_ALPHA: Final[float] = 0.05

_MONTH_LABEL: Final[re.Pattern[str]] = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

_STATISTIC_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "active_months",
    "positive_months",
    "positive_share",
    "median_monthly_roi",
    "mean_monthly_roi",
    "sd_monthly_roi",
    "downside_deviation",
    "consistency_score",
    MEAN_MINUS_HALF_SD_SCORE,
)


def _validate_month(label: Any, *, field: str) -> str:
    if not isinstance(label, str) or _MONTH_LABEL.match(label) is None:
        raise ValueError(f"{field} must be a 'YYYY-MM' label; got {label!r}")
    return label


def month_index(label: str) -> int:
    """The integer calendar index of a validated ``YYYY-MM`` label."""

    _validate_month(label, field="month")
    year, month = label.split("-")
    return int(year) * 12 + int(month) - 1


def _require_columns(frame: pl.DataFrame, columns: Sequence[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} is missing required columns: {sorted(missing)}")


def _empty_statistics() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "wallet": pl.Utf8,
            "active_months": pl.Int64,
            "positive_months": pl.Int64,
            "positive_share": pl.Float64,
            "median_monthly_roi": pl.Float64,
            "mean_monthly_roi": pl.Float64,
            "sd_monthly_roi": pl.Float64,
            "downside_deviation": pl.Float64,
            "consistency_score": pl.Float64,
            MEAN_MINUS_HALF_SD_SCORE: pl.Float64,
        }
    )


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def consistency_statistics(
    returns: pl.DataFrame,
    *,
    through_month: str,
    history_start: str = HISTORY_START,
    downside_floor: float = DEFAULT_DOWNSIDE_FLOOR,
) -> pl.DataFrame:
    """Per-wallet consistency statistics over ``history_start .. through_month``.

    ``returns`` carries ``wallet``, ``month`` (``YYYY-MM``) and ``roi`` (a
    fraction).  Only rows with a finite, non-null ``roi`` and a month inside the
    window enter; a missing month is not an observation and is never zero.

    Returns one row per wallet with at least one active month, sorted by wallet:
    ``active_months, positive_months, positive_share, median_monthly_roi,
    mean_monthly_roi, sd_monthly_roi, downside_deviation, consistency_score``
    and ``mean_minus_half_sd``.  Every statistic that is undefined is null --
    never ``NaN`` and never a fabricated zero.
    """

    _validate_month(through_month, field="through_month")
    _validate_month(history_start, field="history_start")
    if history_start > through_month:
        raise ValueError("history_start must not be after through_month")
    if isinstance(downside_floor, bool) or not isinstance(
        downside_floor, numbers.Real
    ):
        raise ValueError("downside_floor must be a positive real number")
    floor = float(downside_floor)
    if not math.isfinite(floor) or floor <= 0.0:
        raise ValueError("downside_floor must be a positive finite number")

    _require_columns(returns, ("wallet", "month", "roi"), "returns")
    if returns.height == 0:
        return _empty_statistics()

    frame = returns.select(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("month").cast(pl.Utf8).alias("month"),
        pl.col("roi").cast(pl.Float64, strict=False).alias("roi"),
    )
    frame = frame.filter(
        pl.col("roi").is_not_null()
        & pl.col("roi").is_finite()
        & (pl.col("month") >= history_start)
        & (pl.col("month") <= through_month)
    )
    if frame.height == 0:
        return _empty_statistics()

    grouped = (
        frame.group_by("wallet")
        .agg(
            pl.len().cast(pl.Int64).alias("active_months"),
            (pl.col("roi") > 0.0).sum().cast(pl.Int64).alias("positive_months"),
            pl.col("roi").median().alias("median_monthly_roi"),
            pl.col("roi").mean().alias("mean_monthly_roi"),
            pl.when(pl.len() >= 2)
            .then(pl.col("roi").std(ddof=1))
            .otherwise(None)
            .alias("sd_monthly_roi"),
            (
                pl.min_horizontal(pl.col("roi"), pl.lit(0.0))
                .pow(2)
                .mean()
                .sqrt()
            ).alias("downside_deviation"),
        )
        .with_columns(
            (pl.col("positive_months") / pl.col("active_months")).alias(
                "positive_share"
            )
        )
        .with_columns(
            pl.max_horizontal(
                pl.col("downside_deviation"), pl.lit(floor, dtype=pl.Float64)
            ).alias("_downside_used")
        )
        .with_columns(
            (pl.col("median_monthly_roi") / pl.col("_downside_used")).alias(
                PRIMARY_SCORE
            ),
            (
                pl.col("mean_monthly_roi") - 0.5 * pl.col("sd_monthly_roi")
            ).alias(MEAN_MINUS_HALF_SD_SCORE),
        )
        .drop("_downside_used")
    )
    grouped = grouped.with_columns(
        *[
            pl.col(column).fill_nan(None)
            for column in (
                "positive_share",
                "median_monthly_roi",
                "mean_monthly_roi",
                "sd_monthly_roi",
                "downside_deviation",
                PRIMARY_SCORE,
                MEAN_MINUS_HALF_SD_SCORE,
            )
        ]
    )
    return grouped.select(*_STATISTIC_COLUMNS).sort("wallet")


def build_consistency_table(
    panel: pl.DataFrame,
    returns: pl.DataFrame,
    *,
    decision_months: Sequence[str],
    history_start: str = HISTORY_START,
    downside_floor: float = DEFAULT_DOWNSIDE_FLOOR,
) -> pl.DataFrame:
    """Join each decision month's stats to its ``active_10k`` universe.

    Only wallets that are ``active_10k`` in the panel at the decision month are
    kept; the statistics still use every return month up to that point, so a
    wallet's pre-eligibility history is not discarded.  The result is a long
    frame keyed by ``(month, wallet)`` with the statistics columns.  A decision
    month with no eligible wallet contributes no rows.
    """

    _require_columns(panel, ("wallet", "month", "active_10k"), "panel")
    _require_columns(returns, ("wallet", "month", "roi"), "returns")
    months = list(decision_months)
    if not months:
        raise ValueError("decision_months must not be empty")
    seen: set[str] = set()
    previous: str | None = None
    for position, label in enumerate(months):
        _validate_month(label, field=f"decision_months[{position}]")
        if label in seen:
            raise ValueError(f"decision_months contains a duplicate: {label!r}")
        if previous is not None and label <= previous:
            raise ValueError("decision_months must be strictly ascending")
        seen.add(label)
        previous = label

    frames: list[pl.DataFrame] = []
    for label in months:
        universe = (
            panel.filter((pl.col("month") == label) & pl.col("active_10k").fill_null(False))
            .select(pl.col("wallet").cast(pl.Utf8).alias("wallet"))
            .unique()
        )
        if universe.height == 0:
            continue
        stats = consistency_statistics(
            returns,
            through_month=label,
            history_start=history_start,
            downside_floor=downside_floor,
        )
        if stats.height == 0:
            joined = universe.with_columns(
                *[
                    pl.lit(None, dtype=dtype).alias(column)
                    for column, dtype in (
                        ("active_months", pl.Int64),
                        ("positive_months", pl.Int64),
                        ("positive_share", pl.Float64),
                        ("median_monthly_roi", pl.Float64),
                        ("mean_monthly_roi", pl.Float64),
                        ("sd_monthly_roi", pl.Float64),
                        ("downside_deviation", pl.Float64),
                        ("consistency_score", pl.Float64),
                        (MEAN_MINUS_HALF_SD_SCORE, pl.Float64),
                    )
                ]
            )
        else:
            joined = universe.join(stats, on="wallet", how="left")
        frames.append(joined.with_columns(pl.lit(label).alias("month")))

    if not frames:
        return pl.DataFrame(
            schema={
                "month": pl.Utf8,
                "wallet": pl.Utf8,
                "active_months": pl.Int64,
                "positive_months": pl.Int64,
                "positive_share": pl.Float64,
                "median_monthly_roi": pl.Float64,
                "mean_monthly_roi": pl.Float64,
                "sd_monthly_roi": pl.Float64,
                "downside_deviation": pl.Float64,
                "consistency_score": pl.Float64,
                MEAN_MINUS_HALF_SD_SCORE: pl.Float64,
            }
        )
    return pl.concat(frames, how="vertical").select(
        "month", *_STATISTIC_COLUMNS
    )


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def select_consistency_members(
    table: pl.DataFrame,
    *,
    month: str,
    min_active_months: int = DEFAULT_MIN_ACTIVE_MONTHS,
    min_positive_share: float = DEFAULT_MIN_POSITIVE_SHARE,
    cohort_size: int = DEFAULT_COHORT_SIZE,
    score_column: str = PRIMARY_SCORE,
) -> list[str]:
    """The frozen eligibility floors and the top-``cohort_size`` ranking.

    ``table`` is the output of :func:`build_consistency_table` filtered (or
    filterable) to one decision month.  The universe is already restricted to
    ``active_10k`` wallets by that builder.

    Eligibility: ``active_months >= min_active_months``,
    ``positive_share >= min_positive_share`` and ``median_monthly_roi > 0``.
    Ranking: ``score_column`` descending, ``wallet`` ascending.  A null or
    non-finite score is never selected.
    """

    _validate_month(month, field="month")
    if isinstance(min_active_months, bool) or not isinstance(
        min_active_months, numbers.Integral
    ):
        raise ValueError("min_active_months must be a non-negative integer")
    if int(min_active_months) < 0:
        raise ValueError("min_active_months must be non-negative")
    if isinstance(cohort_size, bool) or not isinstance(cohort_size, numbers.Integral):
        raise ValueError("cohort_size must be a positive integer")
    if int(cohort_size) < 1:
        raise ValueError("cohort_size must be positive")
    if isinstance(min_positive_share, bool) or not isinstance(
        min_positive_share, numbers.Real
    ):
        raise ValueError("min_positive_share must be a real number in [0, 1]")
    share = float(min_positive_share)
    if not math.isfinite(share) or not 0.0 <= share <= 1.0:
        raise ValueError("min_positive_share must be in [0, 1]")
    if score_column not in table.columns:
        raise ValueError(f"score_column is not a column of table: {score_column!r}")

    scoped = table.filter(pl.col("month") == month)
    if scoped.height == 0:
        return []
    eligible = scoped.filter(
        pl.col("active_months").is_not_null()
        & (pl.col("active_months") >= int(min_active_months))
        & pl.col("positive_share").is_not_null()
        & (pl.col("positive_share") >= share)
        & pl.col("median_monthly_roi").is_not_null()
        & (pl.col("median_monthly_roi") > 0.0)
        & pl.col(score_column).is_not_null()
        & pl.col(score_column).is_finite()
    )
    ranked = eligible.sort(
        [score_column, "wallet"], descending=[True, False], nulls_last=True
    )
    return [str(wallet) for wallet in ranked.head(int(cohort_size))["wallet"].to_list()]


def add_membership_column(
    panel: pl.DataFrame,
    *,
    members_by_month: Mapping[str, Sequence[str]],
    out_column: str,
) -> pl.DataFrame:
    """Append one boolean membership column from ``{month: [wallet, ...]}``.

    Only the exact ``(month_index, wallet)`` pairs are true.  The order and
    every other column of ``panel`` are preserved.  A month absent from the
    mapping contributes no members; it never borrows another month's list.
    """

    if not isinstance(out_column, str) or not out_column:
        raise ValueError("out_column must be a non-empty string")
    for column in ("wallet", "month_index"):
        if column not in panel.columns:
            raise ValueError(f"panel is missing required column: {column}")
    if out_column in panel.columns:
        raise ValueError(f"out_column already exists: {out_column}")

    label_to_index: dict[str, int] = {}
    for index, label in (
        panel.select("month_index", "month")
        .unique(subset=["month_index"], keep="first")
        .iter_rows()
    ):
        label_to_index.setdefault(str(label), int(index))

    selected: set[tuple[int, str]] = set()
    for label, wallets in members_by_month.items():
        index = label_to_index.get(str(label))
        if index is None:
            continue
        for wallet in wallets:
            selected.add((index, str(wallet)))

    flags = [
        (int(index), str(wallet)) in selected
        for index, wallet in zip(
            panel["month_index"].to_list(), panel["wallet"].to_list()
        )
    ]
    return panel.with_columns(
        pl.Series(name=out_column, values=flags, dtype=pl.Boolean)
    )


# ---------------------------------------------------------------------------
# Forward windows
# ---------------------------------------------------------------------------


def _gap_mapping(
    panel_months: Sequence[str],
    overrides: Mapping[str, Sequence[str]],
) -> dict[str, list[str]]:
    """Resolve the frozen gap overrides against the panel.

    An override whose decision month is absent from the panel is irrelevant:
    that month has no members and no forward rows.  An override whose decision
    month **is** in the panel but whose listed outcome month is missing is a
    contract violation: falling back to the contiguous window would silently
    score a different window than the frozen one, so it raises instead.
    """

    present = set(panel_months)
    mapping: dict[str, list[str]] = {}
    for decision, outcomes in overrides.items():
        if decision not in present:
            continue
        ordered = [str(label) for label in outcomes]
        if not ordered:
            raise ValueError(
                f"gap override for {decision} names no outcome months"
            )
        missing = [label for label in ordered if label not in present]
        if missing:
            raise ValueError(
                f"gap override for {decision} names outcome month(s) absent from "
                f"the panel: {missing}; refusing to fall back to the contiguous "
                "window"
            )
        mapping[decision] = ordered
    return mapping


def forward_returns_with_gaps(
    panel: pl.DataFrame,
    *,
    decision_months: Sequence[str],
    cohort_names: Sequence[str],
    gap_overrides: Mapping[str, Sequence[str]] = GAP_OVERRIDES,
    horizon_months: int = FORWARD_HORIZON_MONTHS,
    decision_delay_days: int = DECISION_DELAY_DAYS,
    tape_path: Any = None,
    settlement_path: Any = None,
    lifecycle_path: Any = None,
    markets_path: Any = None,
) -> pl.DataFrame:
    """The contiguous forward frame with the ``-05`` months swapped for gaps.

    This is the same contiguous + ``next_trading`` merge the adaptive runner
    applies: every decision month uses the contiguous next ``horizon_months``
    months, except a month named by ``gap_overrides`` whose listed outcome
    months all exist in the panel.  A gap month absent from the panel keeps the
    contiguous rule rather than silently shortening its window.
    """

    from .walkforward import forward_returns

    _require_columns(panel, ("wallet", "month_index", "month_end"), "panel")
    for name in cohort_names:
        if name not in panel.columns:
            raise ValueError(f"cohort_names entry {name!r} is not a panel column")
        if panel.schema[name] != pl.Boolean:
            raise ValueError(f"cohort_names entry {name!r} is not boolean")

    months = list(decision_months)
    for position, label in enumerate(months):
        _validate_month(label, field=f"decision_months[{position}]")
    labels = {
        str(label) for label in panel["month"].unique().to_list() if label is not None
    }
    mapping = _gap_mapping(labels, gap_overrides)

    common = dict(
        horizon_months=horizon_months,
        decision_delay_days=decision_delay_days,
        settlement_path=settlement_path,
        lifecycle_path=lifecycle_path,
        markets_path=markets_path,
        cohort_names=tuple(cohort_names),
    )
    contiguous = forward_returns(
        panel, tape_path, window_mode="contiguous", **common
    )
    if not mapping:
        return contiguous
    next_trading = forward_returns(
        panel,
        tape_path,
        window_mode="next_trading",
        outcome_months=mapping,
        **common,
    )
    mapped_indexes = [month_index(label) for label in mapping]
    return pl.concat(
        [
            contiguous.filter(~pl.col("month_index").is_in(mapped_indexes)),
            next_trading.filter(pl.col("month_index").is_in(mapped_indexes)),
        ],
        how="vertical",
    ).sort(["month_index", "cohort", "wallet"])


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def _mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    total = math.fsum(float(value) for value in values)
    return total / len(values)


def _weighted_mean(values: Sequence[float], weights: Sequence[float]) -> float | None:
    pairs = [
        (float(value), float(weight))
        for value, weight in zip(values, weights)
        if math.isfinite(float(value))
        and math.isfinite(float(weight))
        and float(weight) > 0.0
    ]
    if not pairs:
        return None
    weight_sum = math.fsum(weight for _, weight in pairs)
    if weight_sum <= 0.0:
        return None
    return math.fsum(value * weight for value, weight in pairs) / weight_sum


def _quantile(sorted_values: Sequence[float], q: float) -> float | None:
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * q
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return float(sorted_values[low])
    weight = position - low
    return float(
        sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight
    )


def monthly_metrics(
    forward: pl.DataFrame,
    *,
    cohort: str,
    months: Sequence[str],
    baseline: str = BASELINE_COHORT,
) -> list[dict[str, Any]]:
    """Per-month cohort / baseline / paired metrics from a forward frame.

    ``cohort_size`` counts the cohort's member rows that month; ``measured``
    counts those with a non-null ``forward_roi``.  Means are null when no member
    has a measured return.  The paired difference is in percentage points and
    is null whenever either mean is null.
    """

    _require_columns(
        forward,
        ("month_index", "cohort", "wallet", "forward_roi", "forward_notional_usd", "forward_pnl_usd"),
        "forward",
    )
    label_by_index = {
        month_index(label): label for label in months
    }
    rows: list[dict[str, Any]] = []
    for index, label in label_by_index.items():
        scoped = forward.filter(pl.col("month_index") == index)
        cohort_rows = scoped.filter(pl.col("cohort") == cohort)
        baseline_rows = scoped.filter(pl.col("cohort") == baseline)
        measured = cohort_rows.filter(pl.col("forward_roi").is_not_null())
        base_measured = baseline_rows.filter(pl.col("forward_roi").is_not_null())
        cohort_values = [float(value) for value in measured["forward_roi"].to_list()]
        base_values = [
            float(value) for value in base_measured["forward_roi"].to_list()
        ]
        cohort_mean = _mean(cohort_values)
        baseline_mean = _mean(base_values)
        difference = (
            None
            if cohort_mean is None or baseline_mean is None
            else 100.0 * (cohort_mean - baseline_mean)
        )
        cohort_weighted = _weighted_mean(
            measured["forward_roi"].to_list(),
            measured["forward_notional_usd"].to_list(),
        )
        base_weighted = _weighted_mean(
            base_measured["forward_roi"].to_list(),
            base_measured["forward_notional_usd"].to_list(),
        )
        weighted_difference = (
            None
            if cohort_weighted is None or base_weighted is None
            else 100.0 * (cohort_weighted - base_weighted)
        )
        rows.append(
            {
                "month": label,
                "month_index": index,
                "cohort_size": int(cohort_rows.height),
                "measured_count": int(measured.height),
                "cohort_mean_forward_roi": cohort_mean,
                "baseline_mean_forward_roi": baseline_mean,
                "paired_difference_pp": difference,
                "cohort_notional_weighted_forward_roi": cohort_weighted,
                "baseline_notional_weighted_forward_roi": base_weighted,
                "notional_weighted_difference_pp": weighted_difference,
                "cohort_forward_pnl_usd": (
                    None
                    if cohort_rows["forward_pnl_usd"].null_count()
                    == cohort_rows.height
                    else float(cohort_rows["forward_pnl_usd"].sum())
                ),
            }
        )
    return rows


def placebo_summary(
    forward: pl.DataFrame,
    *,
    cohort: str,
    months: Sequence[dict[str, Any]],
    baseline: str = BASELINE_COHORT,
    seed: int = DEFAULT_RANDOM_SEED,
    draws: int = DEFAULT_PLACEBO_DRAWS,
) -> dict[str, Any]:
    """Matched-random placebo over the evaluated months.

    For every draw, each usable month samples ``k`` ``active_10k`` wallets
    without replacement, where ``k`` is the cohort's measured count that month,
    and forms ``mean(subset) - mean(pool)``.  The draw's statistic is the mean
    of those monthly differences.  The distribution of that statistic over
    ``draws`` draws is what the observed aggregate mean is compared with.
    """

    if isinstance(seed, bool) or not isinstance(seed, numbers.Integral):
        raise ValueError("seed must be an integer")
    if isinstance(draws, bool) or not isinstance(draws, numbers.Integral):
        raise ValueError("draws must be a non-negative integer")
    if int(draws) < 1:
        raise ValueError("draws must be positive")

    usable: list[tuple[str, list[float], int]] = []
    per_month_observed: dict[str, float | None] = {}
    for row in months:
        index = int(row["month_index"])
        label = str(row["month"])
        scoped = forward.filter(pl.col("month_index") == index)
        pool = [
            float(value)
            for value in scoped.filter(
                (pl.col("cohort") == baseline) & pl.col("forward_roi").is_not_null()
            )["forward_roi"].to_list()
        ]
        selected = scoped.filter(
            (pl.col("cohort") == cohort) & pl.col("forward_roi").is_not_null()
        )
        k = int(selected.height)
        observed = row["paired_difference_pp"]
        per_month_observed[label] = (
            None if observed is None else float(observed)
        )
        if k == 0 or not pool:
            continue
        if k > len(pool):
            raise ValueError(
                f"{label}: cohort measured count {k} exceeds the baseline pool "
                f"{len(pool)}; the control cannot be size-matched"
            )
        usable.append((label, pool, k))

    per_month: dict[str, dict[str, Any]] = {
        label: {
            "observed_pp": observed,
            "placebo_mean_pp": None,
            "placebo_q025_pp": None,
            "placebo_q975_pp": None,
            "observed_percentile": None,
        }
        for label, observed in per_month_observed.items()
    }
    if not usable:
        return {
            "draws": int(draws),
            "seed": int(seed),
            "months_used": 0,
            "aggregate_observed_pp": None,
            "placebo": {
                "mean_pp": None,
                "sd_pp": None,
                "q025_pp": None,
                "q05_pp": None,
                "q50_pp": None,
                "q95_pp": None,
                "q975_pp": None,
                "p_left": None,
                "p_right": None,
                "p_two_sided": None,
            },
            "per_month": per_month,
        }

    rng = random.Random(int(seed))
    per_month_draws: dict[str, list[float]] = {label: [] for label, _, _ in usable}
    aggregates: list[float] = []
    for _ in range(int(draws)):
        differences: list[float] = []
        for label, pool, k in usable:
            subset = rng.sample(pool, k)
            difference = _mean(subset)
            pool_mean = _mean(pool)
            if difference is None or pool_mean is None:  # pragma: no cover - defensive
                continue
            value = difference - pool_mean
            differences.append(value)
            per_month_draws[label].append(value)
        aggregate = _mean(differences)
        if aggregate is None:  # pragma: no cover - usable is non-empty
            continue
        aggregates.append(aggregate)

    observed_values = [
        float(value)
        for value in per_month_observed.values()
        if value is not None
    ]
    observed_aggregate_pp = _mean(observed_values)
    # The monthly rows carry percentage points; the placebo draws are ROI
    # fractions.  Compare like with like, and report the observed aggregate in
    # the same unit the draws are converted to below.
    observed_aggregate = (
        None if observed_aggregate_pp is None else observed_aggregate_pp / 100.0
    )
    ordered = sorted(aggregates)
    if observed_aggregate is None:
        p_left = None
        p_right = None
        p_two = None
    else:
        p_left = (
            sum(1 for value in aggregates if value <= observed_aggregate) + 1
        ) / (int(draws) + 1)
        p_right = (
            sum(1 for value in aggregates if value >= observed_aggregate) + 1
        ) / (int(draws) + 1)
        p_two = min(1.0, 2.0 * min(p_left, p_right))
    mean_placebo = _mean(aggregates)
    sd_placebo = None
    if len(aggregates) >= 2 and mean_placebo is not None:
        variance = math.fsum((value - mean_placebo) ** 2 for value in aggregates) / (
            len(aggregates) - 1
        )
        sd_placebo = math.sqrt(variance)

    for label, values in per_month_draws.items():
        ordered_month = sorted(values)
        month_mean = _mean(values)
        per_month[label]["placebo_mean_pp"] = (
            None if month_mean is None else 100.0 * month_mean
        )
        per_month[label]["placebo_q025_pp"] = (
            None
            if _quantile(ordered_month, 0.025) is None
            else 100.0 * _quantile(ordered_month, 0.025)
        )
        per_month[label]["placebo_q975_pp"] = (
            None
            if _quantile(ordered_month, 0.975) is None
            else 100.0 * _quantile(ordered_month, 0.975)
        )
        observed = per_month_observed[label]
        if observed is not None and values:
            below = sum(1 for value in values if 100.0 * value <= observed)
            per_month[label]["observed_percentile"] = below / len(values)

    return {
        "draws": int(draws),
        "seed": int(seed),
        "months_used": len(usable),
        "aggregate_observed_pp": (
            None if observed_aggregate_pp is None else observed_aggregate_pp
        ),
        "placebo": {
            "mean_pp": None if mean_placebo is None else 100.0 * mean_placebo,
            "sd_pp": None if sd_placebo is None else 100.0 * sd_placebo,
            "q025_pp": (
                None if _quantile(ordered, 0.025) is None else 100.0 * _quantile(ordered, 0.025)
            ),
            "q05_pp": (
                None if _quantile(ordered, 0.05) is None else 100.0 * _quantile(ordered, 0.05)
            ),
            "q50_pp": (
                None if _quantile(ordered, 0.50) is None else 100.0 * _quantile(ordered, 0.50)
            ),
            "q95_pp": (
                None if _quantile(ordered, 0.95) is None else 100.0 * _quantile(ordered, 0.95)
            ),
            "q975_pp": (
                None if _quantile(ordered, 0.975) is None else 100.0 * _quantile(ordered, 0.975)
            ),
            "p_left": p_left,
            "p_right": p_right,
            "p_two_sided": p_two,
        },
        "per_month": per_month,
    }


def concentration(
    forward: pl.DataFrame, *, cohort: str
) -> dict[str, Any]:
    """Share of the cohort's total absolute forward PnL by wallet and month.

    Each row contributes ``|forward_pnl_usd|`` to one common denominator, so the
    wallet shares and the month shares are normalised on the same total and each
    set sums to 1.0.  Summing signed PnL inside a group before taking the
    absolute value would let offsetting months shrink the denominator and make
    the two share sets disagree.
    """

    _require_columns(
        forward, ("month_index", "cohort", "wallet", "forward_pnl_usd"), "forward"
    )
    scoped = forward.filter(
        (pl.col("cohort") == cohort) & pl.col("forward_pnl_usd").is_not_null()
    ).select(
        pl.col("wallet"),
        pl.col("month_index"),
        pl.col("forward_pnl_usd").abs().alias("_abs_pnl"),
    )
    if scoped.height == 0:
        return {
            "total_abs_pnl_usd": None,
            "top_wallet_share": None,
            "top_month_share": None,
            "wallet_hhi": None,
            "month_hhi": None,
        }
    total = float(scoped["_abs_pnl"].sum())
    if total <= 0.0 or not math.isfinite(total):
        return {
            "total_abs_pnl_usd": 0.0,
            "top_wallet_share": None,
            "top_month_share": None,
            "wallet_hhi": None,
            "month_hhi": None,
        }
    by_wallet = scoped.group_by("wallet").agg(
        pl.col("_abs_pnl").sum().alias("_abs_pnl")
    )
    by_month = scoped.group_by("month_index").agg(
        pl.col("_abs_pnl").sum().alias("_abs_pnl")
    )
    wallet_shares = [
        float(value) / total for value in by_wallet["_abs_pnl"].to_list()
    ]
    month_shares = [
        float(value) / total for value in by_month["_abs_pnl"].to_list()
    ]
    return {
        "total_abs_pnl_usd": total,
        "top_wallet_share": max(wallet_shares),
        "top_month_share": max(month_shares),
        "wallet_hhi": math.fsum(share * share for share in wallet_shares),
        "month_hhi": math.fsum(share * share for share in month_shares),
    }


def summarise_differences(values: Sequence[float | None]) -> dict[str, Any]:
    """Aggregate paired monthly differences (pp) with the shared helpers."""

    from .adaptive import summarise_adaptive

    fractions = [
        float(value) / 100.0
        for value in values
        if value is not None and math.isfinite(float(value))
    ]
    return summarise_adaptive(fractions, alpha=HOLDS_GATE_ALPHA)


def drop_largest_month(values: Sequence[float | None]) -> dict[str, Any]:
    """Summary after removing the single largest finite difference."""

    finite = [
        float(value)
        for value in values
        if value is not None and math.isfinite(float(value))
    ]
    if not finite:
        return summarise_differences([])
    largest = max(finite)
    removed = False
    kept: list[float] = []
    for value in finite:
        if not removed and value == largest:
            removed = True
            continue
        kept.append(value)
    return summarise_differences(kept)


def holds_gate(
    *,
    summary: dict[str, Any],
    drop_largest_summary: dict[str, Any],
    placebo: dict[str, Any],
    concentration_result: dict[str, Any],
    n_months: int,
) -> dict[str, Any]:
    """Apply the pre-registered scoping gate; never a profitability verdict."""

    mean = summary.get("mean_diff_pp")
    dropped = drop_largest_summary.get("mean_diff_pp")
    p_two = (placebo.get("placebo") or {}).get("p_two_sided")
    top_wallet = concentration_result.get("top_wallet_share")
    top_month = concentration_result.get("top_month_share")
    checks = {
        "positive_primary_mean": mean is not None and float(mean) > 0.0,
        "survives_drop_largest_month": dropped is not None and float(dropped) > 0.0,
        "beyond_matched_random_control": p_two is not None
        and float(p_two) <= HOLDS_GATE_ALPHA,
        "not_concentrated": (
            top_wallet is not None
            and top_month is not None
            and float(top_wallet) <= HOLDS_GATE_MAX_CONCENTRATION
            and float(top_month) <= HOLDS_GATE_MAX_CONCENTRATION
        ),
        "enough_months": int(n_months) >= HOLDS_GATE_MIN_MONTHS,
    }
    return {
        **checks,
        "n_months": int(n_months),
        "result": (
            "meets_scoping_gate" if all(checks.values()) else "inconclusive"
        ),
    }
