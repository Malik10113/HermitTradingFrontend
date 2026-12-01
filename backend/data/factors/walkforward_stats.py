"""Clustered inference and concentration statistics for walk-forward validation.

The validation panel is not independent.  Its unit is the wallet-month: one
wallet contributes many observation rows inside a month, and a month's rows
share whatever the market did that month.  A naive row-level standard error
treats those rows as fresh evidence and shrinks every interval, which is how a
17-transition uplift measurement turns into a confident-looking result.

This module therefore resamples and pairs at the level the evidence actually
varies at:

* :func:`clustered_bootstrap_ci` is a block bootstrap by cluster.  It draws
  whole clusters with replacement, so all rows of a resampled wallet move
  together and the interval carries the intra-cluster correlation it should.
* :func:`paired_month_uplift` compares two cohorts month by month and treats
  the *month* as the observation: the paired difference is formed inside a
  month, then the t-statistic and the positive-month hit rate are computed
  across the shared months only.  A month in which one cohort has no rows is
  not a transition and never enters the count.
* :func:`concentration_stats` quantifies how much of the forward PnL sits with
  the few wallets at the top, because a mean driven by five wallets is not a
  property of the selection rule.

Conventions
-----------
* Null (and non-finite) values in the measured column are dropped before any
  arithmetic, and a row without a cluster/wallet label is dropped too: it
  cannot be assigned to a block.
* An input that leaves nothing to compute raises :class:`WalkforwardStatsError`
  (a ``ValueError``).  Nothing here ever returns a placeholder 0.
* Every resample draws from ``numpy.random.default_rng(seed)``; the same frame,
  seed and ``n_boot`` give the same interval on every machine and every run.
* No function reads the clock, the disk or an environment variable.
* No function returns ``inf`` or ``NaN``.  A statistic that has no finite value
  (a t-statistic over a zero-spread paired sample, an interval of a degenerate
  bootstrap) is reported as ``None``; it is never clipped, and never serialised
  as the invalid JSON literals ``Infinity``/``NaN``.

Nothing in this module is a claim of profitability: it reports how uncertain a
historical estimate is, not what a strategy will earn.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

import numpy as np
import polars as pl

__all__ = [
    "WalkforwardStatsError",
    "clustered_bootstrap_ci",
    "concentration_stats",
    "paired_month_uplift",
]


class WalkforwardStatsError(ValueError):
    """A frame or parameter that cannot support the requested statistic."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _require_frame(frame: Any) -> pl.DataFrame:
    if not isinstance(frame, pl.DataFrame):
        raise WalkforwardStatsError(
            f"frame must be a polars DataFrame; got {type(frame).__name__}"
        )
    return frame


def _require_columns(frame: pl.DataFrame, columns: Iterable[str]) -> None:
    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise WalkforwardStatsError(
            "frame is missing column(s) " + ", ".join(repr(name) for name in missing)
        )


def _require_numeric(frame: pl.DataFrame, column: str, *, what: str) -> None:
    dtype = frame[column].dtype
    if not dtype.is_numeric():
        raise WalkforwardStatsError(
            f"{what} column {column!r} must be numeric; got dtype {dtype}"
        )


def _measure() -> pl.Expr:
    """The running measurement column as ``Float64`` (nulls survive the cast)."""

    return pl.col("__value__").cast(pl.Float64, strict=False)


def _clean(work: pl.DataFrame, *labels: str) -> pl.DataFrame:
    """Drop rows with a null label or a null/non-finite measurement.

    A row without the label cannot be placed in a block, and a row without a
    number carries no evidence; both are excluded rather than imputed.
    """

    return work.drop_nulls([*labels, "__value__"]).filter(_measure().is_finite())


def _quantile(values: np.ndarray, probability: float) -> float:
    return float(np.quantile(values, probability, method="linear"))


def _finite(value: float | None) -> float | None:
    """A finite float, or ``None`` — no result carries NaN or an infinity."""
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# clustered bootstrap
# ---------------------------------------------------------------------------


def clustered_bootstrap_ci(
    frame: pl.DataFrame,
    value_col: str,
    cluster_col: str,
    *,
    n_boot: int = 1000,
    seed: int = 0,
    alpha: float = 0.05,
) -> dict[str, float | None]:
    """Percentile confidence interval for a mean, resampling whole clusters.

    Parameters
    ----------
    frame
        Observation rows.  ``value_col`` is the measured quantity (an uplift in
        probability points, a return, a PnL); ``cluster_col`` groups the rows
        that are not independent of each other (a wallet, a wallet-month).
    value_col, cluster_col
        Column names.  ``value_col`` must be numeric; a row with a null or
        non-finite value, or with a null cluster label, is dropped.
    n_boot
        Number of cluster draws.  Every draw resamples ``n_clusters`` clusters
        with replacement and takes the mean of the pooled rows, so a cluster
        drawn twice contributes twice.
    seed
        Seed of a ``numpy.random.default_rng`` stream.  Same seed, same frame
        and same ``n_boot`` reproduce the interval exactly.
    alpha
        Two-sided miscoverage; the interval is the ``alpha/2`` and
        ``1 - alpha/2`` percentiles of the bootstrap distribution.

    Returns
    -------
    dict[str, float | None]
        ``mean`` (the observed pooled mean), ``ci_low``, ``ci_high`` and
        ``n_clusters``.  ``n_clusters`` is returned as a float so the whole
        result is one numeric mapping.

    Raises
    ------
    WalkforwardStatsError
        On a missing column, a non-numeric value column, fewer than two usable
        clusters, ``n_boot < 1`` or an ``alpha`` outside ``(0, 1)``.

    Notes
    -----
    The interval is the plain percentile interval of the cluster bootstrap; it
    is deliberately not recentred on the point estimate, because a skewed
    cluster distribution is exactly the case worth showing.  With one cluster
    there is no resampling distribution at all, which is why two are required
    rather than widened silently.
    """

    frame = _require_frame(frame)
    _require_columns(frame, (value_col, cluster_col))
    _require_numeric(frame, value_col, what="value")
    if n_boot < 1:
        raise WalkforwardStatsError(f"n_boot must be >= 1; got {n_boot!r}")
    if not 0.0 < alpha < 1.0:
        raise WalkforwardStatsError(f"alpha must lie in (0, 1); got {alpha!r}")

    work = frame.select(
        [
            pl.col(cluster_col).cast(pl.Utf8, strict=False).alias("__cluster__"),
            pl.col(value_col).alias("__value__"),
        ]
    )
    work = _clean(work, "__cluster__")
    if work.height == 0:
        raise WalkforwardStatsError(
            f"no usable row: {value_col!r} and {cluster_col!r} are empty or null-only"
        )

    grouped = (
        work.group_by("__cluster__")
        .agg(
            pl.col("__value__").sum().alias("__sum__"),
            pl.col("__value__").len().alias("__count__"),
        )
        .sort("__cluster__")
    )
    n_clusters = grouped.height
    if n_clusters < 2:
        raise WalkforwardStatsError(
            f"need at least 2 usable clusters in {cluster_col!r} for a bootstrap "
            f"interval; got {n_clusters}"
        )

    # Whole clusters are the resampling unit: a draw carries every row of the
    # cluster it picks, so the within-cluster correlation survives the resample.
    sums = grouped["__sum__"].to_numpy().astype(float)
    counts = grouped["__count__"].to_numpy().astype(float)
    values = work["__value__"].to_numpy().astype(float)
    point = float(values.mean())

    rng = np.random.default_rng(seed)
    draws = np.empty(n_boot, dtype=float)
    for index in range(n_boot):
        picked = rng.integers(0, n_clusters, size=n_clusters)
        draws[index] = float(sums[picked].sum() / counts[picked].sum())

    return {
        "mean": _finite(point),
        "ci_low": _finite(_quantile(draws, alpha / 2.0)),
        "ci_high": _finite(_quantile(draws, 1.0 - alpha / 2.0)),
        "n_clusters": _finite(float(n_clusters)),
    }


# ---------------------------------------------------------------------------
# paired month uplift
# ---------------------------------------------------------------------------


def paired_month_uplift(
    frame: pl.DataFrame,
    month_col: str,
    cohort_a: str,
    cohort_b: str,
    value_col: str,
    *,
    min_months: int = 6,
) -> dict[str, float | None]:
    """Paired month-to-month uplift of cohort A over cohort B.

    Each month is reduced to one number per cohort: the mean of ``value_col``
    over the rows whose flag is true.  The paired difference is then formed
    inside the month, and the reported statistics are computed across the
    months present in *both* cohorts.  A month in which only one side has a
    row is not a transition: it is skipped and does not count toward
    ``n_months``, so a sparse cohort cannot inflate the sample.

    Parameters
    ----------
    frame
        Rows flagged by two boolean columns on the same frame.  A row may be
        flagged by both, by one, or by neither; the means are computed per flag
        independently.  A row with a null month or a null/non-finite value is
        dropped.
    month_col
        Month key: a string (``"2026-01"``), an integer, a date or a datetime.
        It is only grouped and sorted on.
    cohort_a, cohort_b
        Boolean column names.  Any other dtype is rejected instead of being
        truthiness-coerced.
    value_col
        Numeric measured column.
    min_months
        Minimum number of shared months.  Fewer than this raises rather than
        reporting a t-statistic off two transitions.

    Returns
    -------
    dict[str, float | None]
        ``mean_diff_pp`` (the paired mean difference in percentage points, i.e.
        ``100 * mean(A - B)``), ``t_stat`` (the paired t-statistic across
        months, ``mean / (sd / sqrt(n))`` with the sample standard deviation,
        ``ddof=1``, or ``None`` when the differences have zero spread),
        ``n_months`` and ``positive_month_rate`` (the share of shared months
        with ``A > B``; a tie is not positive).  A value that is not finite is
        returned as ``None``.

    Raises
    ------
    WalkforwardStatsError
        On a missing column, a non-boolean cohort flag, a non-numeric value
        column, no shared month, fewer than ``min_months`` shared months, or
        fewer than two shared months (a t-statistic needs a spread).

    Notes
    -----
    A set of paired differences with zero spread has a standard error of zero,
    so the t-statistic has no finite value.  It is reported as ``None`` rather
    than clipped: ``0.0`` would read as "no difference found" and ``±inf`` is
    not representable in JSON.  ``mean_diff_pp`` stays the honest arithmetic
    mean, ``0.0`` when every paired difference is zero.
    """

    frame = _require_frame(frame)
    _require_columns(frame, (month_col, cohort_a, cohort_b, value_col))
    _require_numeric(frame, value_col, what="value")
    for name in (cohort_a, cohort_b):
        if frame[name].dtype != pl.Boolean:
            raise WalkforwardStatsError(
                f"cohort flag {name!r} must be a boolean column; got {frame[name].dtype}"
            )
    if min_months < 1:
        raise WalkforwardStatsError(f"min_months must be >= 1; got {min_months!r}")

    work = frame.select(
        [
            pl.col(month_col).alias("__month__"),
            pl.col(value_col).alias("__value__"),
            pl.col(cohort_a).alias("__a__"),
            pl.col(cohort_b).alias("__b__"),
        ]
    )
    work = _clean(work, "__month__")
    if work.height == 0:
        raise WalkforwardStatsError(
            f"no usable row: {month_col!r} and {value_col!r} are empty or null-only"
        )

    per_month = (
        work.group_by("__month__")
        .agg(
            pl.col("__value__").filter(pl.col("__a__")).mean().alias("mean_a"),
            pl.col("__value__").filter(pl.col("__b__")).mean().alias("mean_b"),
        )
        .sort("__month__")
        .drop_nulls(["mean_a", "mean_b"])
    )
    if per_month.height == 0:
        raise WalkforwardStatsError(
            f"no month carries rows for both {cohort_a!r} and {cohort_b!r}; "
            "there is no paired observation"
        )

    n_months = per_month.height
    if n_months < min_months:
        raise WalkforwardStatsError(
            f"only {n_months} shared month(s) between {cohort_a!r} and {cohort_b!r}; "
            f"need at least {min_months} for a paired estimate"
        )
    if n_months < 2:
        raise WalkforwardStatsError(
            f"a paired t-statistic needs at least 2 shared months; got {n_months}"
        )

    differences = (
        per_month["mean_a"].to_numpy().astype(float)
        - per_month["mean_b"].to_numpy().astype(float)
    )
    mean_diff = float(differences.mean())
    deviation = float(differences.std(ddof=1))
    if deviation > 0.0:
        # A ratio that overflows is caught by ``_finite`` below and reported null.
        t_stat: float | None = mean_diff / (deviation / math.sqrt(n_months))
    else:
        # Zero spread: the standard error is zero, so the statistic has no finite
        # value.  Reporting 0 for "no evidence of a difference" would invent a
        # result, and reporting ±inf is not representable in JSON.
        t_stat = None

    return {
        "mean_diff_pp": _finite(100.0 * mean_diff),
        "t_stat": _finite(t_stat),
        "n_months": _finite(float(n_months)),
        "positive_month_rate": _finite(
            float(np.count_nonzero(differences > 0.0) / n_months)
        ),
    }


# ---------------------------------------------------------------------------
# concentration
# ---------------------------------------------------------------------------


def _gini(values: np.ndarray) -> float:
    """Gini coefficient of a non-negative vector (sorted-rank formula)."""

    n = values.size
    total = float(values.sum())
    if n == 0 or total <= 0.0:
        return 0.0
    ascending = np.sort(values)
    positions = np.arange(1, n + 1, dtype=float)
    return float(2.0 * float(positions @ ascending) / (n * total) - (n + 1.0) / n)


def concentration_stats(
    frame: pl.DataFrame,
    wallet_col: str,
    pnl_col: str,
    *,
    top_n: int = 5,
) -> dict[str, float | None]:
    """How much of the forward PnL sits with the largest wallets.

    The PnL is summed per wallet first; every statistic is computed on that
    per-wallet distribution, never on the underlying rows.

    Parameters
    ----------
    frame
        Rows with one wallet label and one PnL value each.  A row with a null
        wallet, or with a null/non-finite PnL, is dropped.
    wallet_col, pnl_col
        Column names.  ``pnl_col`` must be numeric.
    top_n
        Size of the head counted in ``top_n_pnl_share``.

    Returns
    -------
    dict[str, float | None]
        ``top_n_pnl_share``, ``positive_wallet_share``, ``n_wallets`` and
        ``gini_pnl``.

    Raises
    ------
    WalkforwardStatsError
        On a missing column, a non-numeric PnL column, ``top_n < 1``, no usable
        row, or a total wallet PnL of exactly zero (the share has no
        denominator, and 0 or 1 would both be invented).

    Notes
    -----
    ``top_n_pnl_share`` is ``sum(top_n wallets by descending PnL) / sum(all
    wallets)`` on *signed* PnL, which is the "five wallets are 82.4% of forward
    dollar PnL" convention.  It is only interpretable when the total is
    positive; a negative total inverts the sign of the ratio and is reported as
    computed rather than rescaled.

    ``gini_pnl`` is the standard Gini coefficient of the per-wallet PnL, which
    is only defined on a non-negative distribution.  When any wallet lost
    money the distribution is shifted by its negative minimum (its *value at
    risk* is added to every wallet), so the number stays comparable across
    cohorts with different loss profiles; an all-positive cohort is unaffected.
    A degenerate distribution (one wallet, or identical PnL everywhere) has a
    Gini of 0.

    ``positive_wallet_share`` counts wallets with strictly positive summed
    PnL; a break-even wallet is not a winner.
    """

    frame = _require_frame(frame)
    _require_columns(frame, (wallet_col, pnl_col))
    _require_numeric(frame, pnl_col, what="pnl")
    if top_n < 1:
        raise WalkforwardStatsError(f"top_n must be >= 1; got {top_n!r}")

    work = frame.select(
        [
            pl.col(wallet_col).cast(pl.Utf8, strict=False).alias("__wallet__"),
            pl.col(pnl_col).alias("__value__"),
        ]
    )
    work = _clean(work, "__wallet__")
    if work.height == 0:
        raise WalkforwardStatsError(
            f"no usable row: {wallet_col!r} and {pnl_col!r} are empty or null-only"
        )

    per_wallet = (
        work.group_by("__wallet__")
        .agg(pl.col("__value__").sum().alias("__pnl__"))
        .sort("__wallet__")
    )
    n_wallets = per_wallet.height
    pnl = per_wallet["__pnl__"].to_numpy().astype(float)
    total = float(pnl.sum())
    if total == 0.0:
        raise WalkforwardStatsError(
            "total wallet pnl is zero; the top-n share has no denominator"
        )

    head = np.sort(pnl)[::-1][:top_n]
    shifted = pnl - min(float(pnl.min()), 0.0)

    return {
        "top_n_pnl_share": _finite(float(head.sum() / total)),
        "positive_wallet_share": _finite(
            float(np.count_nonzero(pnl > 0.0) / n_wallets)
        ),
        "n_wallets": _finite(float(n_wallets)),
        "gini_pnl": _finite(_gini(shifted)),
    }
