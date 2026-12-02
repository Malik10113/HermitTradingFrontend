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
* :func:`adjust_p_values` corrects a family of look-level p-values for the
  number of variants examined (Holm step-down or Benjamini-Hochberg step-up),
  so a grid of five trials cannot report its best look as if it were the only
  one.
* :func:`newey_west_paired_t` forms the paired month difference and tests its
  mean with a Bartlett-kernel HAC standard error, which stays honest when
  neighbouring months are correlated.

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
import numbers
from typing import Any, Iterable, Sequence

import numpy as np
import polars as pl

__all__ = [
    "WalkforwardStatsError",
    "adjust_p_values",
    "clustered_bootstrap_ci",
    "concentration_stats",
    "newey_west_paired_t",
    "paired_mde_pp",
    "paired_month_uplift",
    "paired_power",
    "student_t_quantile",
    "student_t_two_sided_p",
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


# ---------------------------------------------------------------------------
# multiplicity adjustment
# ---------------------------------------------------------------------------

_ADJUST_METHODS = ("holm", "bh")
"""Family-wise (``holm``) and false-discovery (``bh``) procedures."""

_MAX_NEWEY_WEST_LAG = 12
"""Longest Bartlett lag accepted; a longer window is not estimateable here."""


def _require_real(value: Any, *, what: str) -> float:
    """A finite real number, rejecting ``bool`` and anything non-numeric."""

    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise WalkforwardStatsError(
            f"{what} must be a real number; got {type(value).__name__}"
        )
    number = float(value)
    if not math.isfinite(number):
        raise WalkforwardStatsError(f"{what} must be finite; got {value!r}")
    return number


def adjust_p_values(
    p_values: Sequence[float | None],
    *,
    method: str = "holm",
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Correct a family of look-level p-values for multiple comparisons.

    A walk-forward verdict is chosen after several looks; the raw p-value of the
    winning look overstates the evidence by exactly the search that produced it.
    This function applies a step procedure across the non-null p-values and
    reports the adjusted value per input.

    Parameters
    ----------
    p_values
        Raw two-sided p-values in ``[0, 1]``, or ``None`` for a look that has no
        p-value.  ``None`` is "not available": it is excluded from the family
        (and from ``family_size``) but keeps an aligned entry in ``tests``.
    method
        ``"holm"`` (step-down, controls the family-wise error rate) or ``"bh"``
        (Benjamini-Hochberg step-up, controls the false discovery rate).
    alpha
        Significance level in the open interval ``(0, 1)``, used for ``reject``.

    Returns
    -------
    dict[str, Any]
        ``method``, ``alpha``, ``family_size`` (number of non-null p-values),
        ``n_tested`` (equal to ``family_size``), ``n_missing`` (number of
        nulls) and ``tests``: one ``{"index", "p_raw", "p_adjusted", "reject"}``
        entry per input, in input order.  ``reject`` is ``p_adjusted <= alpha``,
        or ``None`` where no p-value exists.

    Raises
    ------
    WalkforwardStatsError
        On an unknown ``method``, an ``alpha`` outside ``(0, 1)``, a p-value
        that is not a finite real in ``[0, 1]``, or an input that is not a
        sequence of numbers/``None``.

    Notes
    -----
    Holm sorts the ``m`` non-null p-values ascending (ties broken by input
    index) and reports ``min(1, max_{j <= i} (m - j + 1) * p_(j))``.
    Benjamini-Hochberg reports ``min(1, min_{j >= i} (m / j) * p_(j))``.  Both
    sequences are monotone by construction and never fall below the raw value.
    Every returned float is finite, so the result is valid ``json.dumps(...,
    allow_nan=False)`` output.
    """

    if not isinstance(method, str) or method not in _ADJUST_METHODS:
        raise WalkforwardStatsError(
            f"method must be one of {list(_ADJUST_METHODS)!r}; got {method!r}"
        )
    alpha_value = _require_real(alpha, what="alpha")
    if not 0.0 < alpha_value < 1.0:
        raise WalkforwardStatsError(f"alpha must be in (0, 1); got {alpha!r}")

    try:
        raw = list(p_values)
    except TypeError as error:
        raise WalkforwardStatsError(
            "p_values must be a sequence of floats or None; "
            f"got {type(p_values).__name__}"
        ) from error

    values: list[float | None] = []
    for position, entry in enumerate(raw):
        if entry is None:
            values.append(None)
            continue
        number = _require_real(entry, what=f"p_values[{position}]")
        if not 0.0 <= number <= 1.0:
            raise WalkforwardStatsError(
                f"p_values[{position}] must be a probability in [0, 1]; got {entry!r}"
            )
        values.append(number)

    tested = [(position, value) for position, value in enumerate(values) if value is not None]
    family_size = len(tested)
    # Ascending p-value, ties broken by input index: the rank order both
    # procedures are defined on.
    order = sorted(tested, key=lambda item: (item[1], item[0]))
    adjusted: dict[int, float] = {}

    if family_size:
        m = family_size
        if method == "holm":
            running = 0.0
            for rank, (position, raw_p) in enumerate(order, start=1):
                running = max(running, (m - rank + 1) * raw_p)
                adjusted[position] = min(1.0, running)
        else:
            running = 1.0
            for rank in range(m, 0, -1):
                position, raw_p = order[rank - 1]
                running = min(running, (m / rank) * raw_p)
                adjusted[position] = min(1.0, running)

    tests: list[dict[str, Any]] = []
    for position, value in enumerate(values):
        if value is None:
            tests.append(
                {"index": position, "p_raw": None, "p_adjusted": None, "reject": None}
            )
            continue
        p_adjusted = _finite(adjusted[position])
        tests.append(
            {
                "index": position,
                "p_raw": value,
                "p_adjusted": p_adjusted,
                "reject": None if p_adjusted is None else bool(p_adjusted <= alpha_value),
            }
        )

    return {
        "method": method,
        "alpha": alpha_value,
        "family_size": family_size,
        "n_tested": family_size,
        "n_missing": len(values) - family_size,
        "tests": tests,
    }


# ---------------------------------------------------------------------------
# Newey-West paired t
# ---------------------------------------------------------------------------


def newey_west_paired_t(
    differences: Sequence[float],
    *,
    lag: int = 0,
) -> dict[str, Any]:
    """Test the mean of paired month differences with a HAC standard error.

    The observation is the month: ``differences`` holds one paired difference
    per month.  Adjacent months are not independent observations of the same
    regime, so the standard error of the mean is estimated with a
    Bartlett-kernel (Newey-West) long-run variance instead of ``sd / sqrt(n)``.

    Parameters
    ----------
    differences
        Finite real paired differences, one per month.  Booleans are rejected
        rather than counted as 0/1.
    lag
        Bartlett truncation lag, an integer in ``[0, 12]`` and strictly below
        the sample size when ``n >= 2``.  ``lag = 0`` is the plain variance of
        the mean.

    Returns
    -------
    dict[str, Any]
        ``n``, ``mean``, ``se``, ``t_stat``, ``p_two_sided`` and ``lag``.
        ``mean`` is ``None`` only when there is no observation.  ``se``,
        ``t_stat`` and ``p_two_sided`` are ``None`` when ``n < 2`` or when the
        HAC variance is non-positive or non-finite: a degenerate sample has no
        finite standard error, and neither ``0`` nor ``inf`` is reported.

    Raises
    ------
    WalkforwardStatsError
        On a non-numeric, boolean or non-finite difference, or a ``lag`` that is
        not an integer in range or not smaller than the sample.

    Notes
    -----
    With ``dbar`` the sample mean and ``gamma_l`` the lag-``l`` autocovariance
    ``(1/n) * sum_{t=l+1..n} (d_t - dbar) * (d_{t-l} - dbar)``, the reported
    variance is ``(gamma_0 + 2 * sum_{l=1..L} (1 - l/(L+1)) * gamma_l) / n``
    and the statistic is ``t = mean / se`` with the same two-sided
    ``erfc(|t| / sqrt(2))`` p-value the rest of this module uses.  With no
    lags the bracketed sum is ``gamma_0`` alone, so ``lag = 0`` reproduces the
    plain population variance of the mean exactly.
    """

    try:
        raw = list(differences)
    except TypeError as error:
        raise WalkforwardStatsError(
            "differences must be a sequence of floats; "
            f"got {type(differences).__name__}"
        ) from error

    values: list[float] = []
    for position, entry in enumerate(raw):
        values.append(_require_real(entry, what=f"differences[{position}]"))

    if isinstance(lag, bool) or not isinstance(lag, numbers.Integral):
        raise WalkforwardStatsError(
            f"lag must be an integer in [0, {_MAX_NEWEY_WEST_LAG}]; got {lag!r}"
        )
    lag_value = int(lag)
    if not 0 <= lag_value <= _MAX_NEWEY_WEST_LAG:
        raise WalkforwardStatsError(
            f"lag must be an integer in [0, {_MAX_NEWEY_WEST_LAG}]; got {lag_value}"
        )
    n = len(values)
    if n >= 2 and lag_value >= n:
        raise WalkforwardStatsError(f"lag must be smaller than n={n}; got {lag_value}")

    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "se": None,
            "t_stat": None,
            "p_two_sided": None,
            "lag": lag_value,
        }

    mean = _finite(math.fsum(values) / n)
    if mean is None or n < 2:
        return {
            "n": n,
            "mean": mean,
            "se": None,
            "t_stat": None,
            "p_two_sided": None,
            "lag": lag_value,
        }

    deviations = np.asarray(values, dtype=float) - mean
    # gamma_0 with the 1/n convention; gamma_l pairs t with t - l.
    long_run = float(deviations @ deviations) / n
    for step in range(1, lag_value + 1):
        gamma = float(deviations[step:] @ deviations[:-step]) / n
        long_run += 2.0 * (1.0 - step / (lag_value + 1.0)) * gamma
    variance = long_run / n

    if not math.isfinite(variance) or variance <= 0.0:
        return {
            "n": n,
            "mean": mean,
            "se": None,
            "t_stat": None,
            "p_two_sided": None,
            "lag": lag_value,
        }

    se = math.sqrt(variance)
    t_stat = mean / se
    p_two_sided = math.erfc(abs(t_stat) / math.sqrt(2.0))

    return {
        "n": n,
        "mean": mean,
        "se": _finite(se),
        "t_stat": _finite(t_stat),
        "p_two_sided": _finite(p_two_sided),
        "lag": lag_value,
    }


# ---------------------------------------------------------------------------
# Student-t tail
# ---------------------------------------------------------------------------

_BETA_MAX_ITERATIONS = 200
"""Continued-fraction iterations before the tail is declared unusable."""

_BETA_EPSILON = 3.0e-16
"""Convergence tolerance of the continued fraction (machine epsilon scale)."""

_BETA_TINY = 1.0e-300
"""Floor on a continued-fraction denominator; below it the value is unusable."""


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Numerical Recipes).

    Lentz's modified algorithm on ``x`` in ``[0, 1]``; the caller supplies the
    branch that keeps ``x`` on the convergent side.  Deterministic, no cache.
    """

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < _BETA_TINY:
        d = _BETA_TINY
    d = 1.0 / d
    h = d
    for m in range(1, _BETA_MAX_ITERATIONS + 1):
        m2 = 2 * m
        # Even step.
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < _BETA_TINY:
            d = _BETA_TINY
        c = 1.0 + aa / c
        if abs(c) < _BETA_TINY:
            c = _BETA_TINY
        d = 1.0 / d
        h *= d * c
        # Odd step.
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < _BETA_TINY:
            d = _BETA_TINY
        c = 1.0 + aa / c
        if abs(c) < _BETA_TINY:
            c = _BETA_TINY
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _BETA_EPSILON:
            break
    return h


def _regularized_incomplete_beta(x: float, a: float, b: float) -> float:
    """``I_x(a, b)`` for ``a, b > 0`` and ``x`` in ``[0, 1]``, via ``betacf``.

    The continued fraction converges quickly only for ``x`` below the mean, so
    the upper half is evaluated through the symmetry
    ``I_x(a, b) = 1 - I_{1-x}(b, a)``.  ``math.lgamma`` supplies the leading
    factor; no SciPy, no table, no iteration-dependent result.
    """

    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    front = math.exp(log_front)
    if not math.isfinite(front):
        raise WalkforwardStatsError(
            "the incomplete beta factor is not finite for these parameters"
        )
    if x < (a + 1.0) / (a + b + 2.0):
        value = front * _betacf(a, b, x) / a
    else:
        value = 1.0 - front * _betacf(b, a, 1.0 - x) / b
    return value


def student_t_two_sided_p(t_stat: float, df: int) -> float | None:
    """Two-sided p-value of a t-statistic under Student-t with ``df`` freedom.

    The walk-forward verdict is decided on six to ten monthly observations.  A
    normal tail understates how heavy the small-sample tail is, so the verdict
    uses ``P(|T_df| >= |t|)`` with ``df = n - 1`` instead of
    ``erfc(|t| / sqrt(2))``.

    Parameters
    ----------
    t_stat
        Finite real t-statistic; booleans, NaN and infinities are rejected
        rather than coerced.
    df
        Degrees of freedom, an integer of at least one.

    Returns
    -------
    float | None
        ``I_{df / (df + t^2)}(df / 2, 1 / 2)`` clamped to ``[0, 1]`` — the
        regularized incomplete beta evaluated by the continued fraction in
        :func:`_betacf`, with no SciPy dependency.  ``t_stat == 0`` returns
        ``1.0``.  The value is a finite float, safe for
        ``json.dumps(..., allow_nan=False)``.

    Raises
    ------
    WalkforwardStatsError
        On a boolean, non-real or non-finite ``t_stat``, or an ``df`` that is
        not an integer of at least one (booleans included).

    Notes
    -----
    Nothing here is cached, seeded or clock-dependent: the same pair always
    yields the same float, and the chart and the backtest report the same tail.
    """

    t_value = _require_real(t_stat, what="t_stat")
    if isinstance(df, bool) or not isinstance(df, numbers.Integral):
        raise WalkforwardStatsError(
            f"df must be an integer >= 1; got {type(df).__name__}"
        )
    df_value = int(df)
    if df_value < 1:
        raise WalkforwardStatsError(f"df must be an integer >= 1; got {df_value}")

    if t_value == 0.0:
        return 1.0
    x = df_value / (df_value + t_value * t_value)
    tail = _regularized_incomplete_beta(x, df_value / 2.0, 0.5)
    return min(1.0, max(0.0, float(tail)))


# ---------------------------------------------------------------------------
# power and minimum detectable effect
# ---------------------------------------------------------------------------


def _require_probability(p: Any, *, what: str = "p") -> float:
    """A finite real in the open interval ``(0, 1)``."""

    if isinstance(p, bool) or not isinstance(p, numbers.Real):
        raise WalkforwardStatsError(
            f"{what} must be a real number in (0, 1); got {type(p).__name__}"
        )
    number = float(p)
    if not math.isfinite(number) or not 0.0 < number < 1.0:
        raise WalkforwardStatsError(f"{what} must lie in (0, 1); got {p!r}")
    return number


def _require_df(df: Any, *, what: str = "df") -> int:
    """An integer of at least one; a boolean is never a count."""

    if isinstance(df, bool) or not isinstance(df, numbers.Integral):
        raise WalkforwardStatsError(
            f"{what} must be an integer >= 1; got {type(df).__name__}"
        )
    value = int(df)
    if value < 1:
        raise WalkforwardStatsError(f"{what} must be an integer >= 1; got {value}")
    return value


def student_t_quantile(p: float, df: int) -> float:
    """The Student-t quantile ``t`` with ``P(T_df <= t) = p``.

    The paired walk-forward sample has one observation per shared month, so a
    power or minimum-detectable-effect statement has to use the small-sample
    tail rather than the normal one.  The quantile is inverted from the same
    :func:`student_t_two_sided_p` the verdict reads its p-values from, by
    bisection, so the two can never disagree about the reference distribution
    and no SciPy (or any other) dependency is added.

    Parameters
    ----------
    p
        Cumulative probability, a finite real in the open interval ``(0, 1)``.
    df
        Degrees of freedom, an integer of at least one.

    Returns
    -------
    float
        ``0.0`` at ``p = 0.5``; negative below it, positive above it.  The
        value is found by bisection on ``P(|T_df| >= |t|) = 2 * (1 - p)``
        (evaluated by :func:`student_t_two_sided_p`), so it is deterministic
        and carries no table or cache.

    Raises
    ------
    WalkforwardStatsError
        On ``p`` outside ``(0, 1)`` (or not a real number), or an ``df`` that is
        not an integer of at least one (booleans included).

    Notes
    -----
    A two-sided tail of ``2 * (1 - p)`` is a decreasing function of ``|t|``;
    the search brackets a positive root by doubling an upper bound, then halves
    the interval 200 times, which resolves to machine precision.  ``p`` close
    to one can name a very large quantile, and a very small one names its
    negation by symmetry: ``t_p = -t_{1-p}``.
    """

    probability = _require_probability(p)
    df_value = _require_df(df)
    if probability == 0.5:
        return 0.0
    if probability < 0.5:
        return -student_t_quantile(1.0 - probability, df_value)

    target = 2.0 * (1.0 - probability)
    lower = 0.0
    upper = 1.0
    for _ in range(200):
        tail = student_t_two_sided_p(upper, df_value)
        if tail is not None and tail <= target:
            break
        upper *= 2.0
    for _ in range(200):
        middle = 0.5 * (lower + upper)
        tail = student_t_two_sided_p(middle, df_value)
        if tail is None or tail > target:
            lower = middle
        else:
            upper = middle
    return float(0.5 * (lower + upper))


def _paired_power_terms(
    mean: Any, sd: Any, n: Any, alpha: Any, *, se: Any = None
) -> tuple[float, float, float] | None:
    """``(mean, se, t_crit)`` for a paired power/MDE statement, or ``None``.

    ``None`` is the honest answer when the sample cannot support the statement:
    fewer than two observations, a non-positive spread, or a value that is not
    finite.  ``n`` and ``alpha`` are validated rather than silently defaulted,
    because they are part of the registered decision rule.
    """

    alpha_value = _require_probability(alpha, what="alpha")
    if isinstance(n, bool) or not isinstance(n, numbers.Integral):
        raise WalkforwardStatsError(
            f"n must be an integer >= 2; got {type(n).__name__}"
        )
    n_value = int(n)

    def finite_number(value: Any, what: str) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise WalkforwardStatsError(
                f"{what} must be a real number; got {type(value).__name__}"
            )
        number = float(value)
        return number if math.isfinite(number) else None

    mean_value = finite_number(mean, "mean")
    if mean_value is None or n_value < 2:
        return None
    if se is not None:
        se_value = finite_number(se, "se")
        if se_value is None or se_value <= 0.0:
            return None
    else:
        sd_value = finite_number(sd, "sd")
        if sd_value is None or sd_value <= 0.0:
            return None
        se_value = sd_value / math.sqrt(n_value)
    if not math.isfinite(se_value) or se_value <= 0.0:
        return None
    t_crit = student_t_quantile(1.0 - alpha_value / 2.0, n_value - 1)
    return mean_value, se_value, t_crit


def _normal_cdf(value: float) -> float:
    """Standard normal CDF from ``math.erf`` (no dependency, deterministic)."""

    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def paired_power(
    mean: float,
    sd: float,
    n: int,
    *,
    alpha: float,
    se: float | None = None,
) -> float | None:
    """Power of the two-sided paired t-test at the registered per-test alpha.

    The walk-forward verdict tests one paired month difference per shared month
    and corrects a family of looks, so the honest power statement is made at
    the *per-test* threshold (``family alpha / family size`` for the first Holm
    test), not at ``0.05``.  ``mean`` and ``sd`` are the paired differences in
    the measured unit (an ROI fraction); the result is a probability in
    ``[0, 1]``, never a claim that the cohort is profitable.

    Parameters
    ----------
    mean
        Observed mean paired difference (cohort minus baseline), in whatever
        unit the differences are measured in.
    sd
        Sample standard deviation of those differences (``ddof = 1``).
    n
        Number of paired observations (shared months).
    alpha
        Per-test two-sided significance threshold in ``(0, 1)``.

    Returns
    -------
    float | None
        ``Φ(λ - t_crit) + Φ(-λ - t_crit)`` with ``λ = |mean| / (sd / sqrt(n))``
        and ``t_crit = t_{1 - alpha/2, n-1}``; ``None`` when ``n < 2``, when
        ``sd <= 0`` (a degenerate sample has no standard error), or when a
        value is not finite.

    Raises
    ------
    WalkforwardStatsError
        On a non-real ``mean``/``sd``, an ``n`` that is not an integer, or an
        ``alpha`` outside ``(0, 1)``.
    """

    terms = _paired_power_terms(mean, sd, n, alpha, se=se)
    if terms is None:
        return None
    mean_value, se_value, t_crit = terms
    lam = abs(mean_value) / se_value
    power = _normal_cdf(lam - t_crit) + _normal_cdf(-lam - t_crit)
    return _finite(power)


def paired_mde_pp(
    mean: float,
    sd: float,
    n: int,
    *,
    alpha: float,
    se: float | None = None,
) -> float | None:
    """Smallest paired difference (percentage points) power 0.80 could detect.

    ``mde = 100 * (t_{1 - alpha/2, n-1} + t_{0.80, n-1}) * sd / sqrt(n)``: the
    effect size the registered sample would have found with 80% probability at
    the per-test threshold.  It is reported beside the observed difference so a
    null result is read as "this sample could not see a difference smaller than
    the MDE", not as "there is no difference".  Nothing here predicts a return.

    Parameters
    ----------
    mean, sd, n, alpha
        As in :func:`paired_power`.  ``mean`` is accepted (the port is
        symmetric) but does not enter the MDE formula.

    Returns
    -------
    float | None
        The MDE in percentage points, or ``None`` under the same degenerate
        rules as :func:`paired_power`.
    """

    terms = _paired_power_terms(mean, sd, n, alpha, se=se)
    if terms is None:
        return None
    _, se_value, t_crit = terms
    t_power = student_t_quantile(0.80, int(n) - 1)
    return _finite(100.0 * (t_crit + t_power) * se_value)
