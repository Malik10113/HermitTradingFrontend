"""Adaptive-``q`` path selection over a walk-forward cohort panel.

The rolling cohort experiment is run at a fixed quantile ``q``.  The adaptive
procedure asks a different question: at each decision month, pick the ``q``
that would have produced the best *mean paired forward difference* over the
history that has already closed, then hold that choice for the next window.

This module is the pure, deterministic core of that procedure.  It knows
nothing about wallets, panels or data versions:

* :func:`choose_q_path` turns per-``q`` monthly differences into a strictly
  chronological list of decision rows, each carrying the chosen ``q``, the
  number of closed history months and the exact history labels used.
* :func:`summarise_adaptive` aggregates the evaluated monthly differences with
  the same Newey-West lag-1 paired t-test, power and MDE helpers the fixed
  cohort verdict uses.

Point-in-time rules are enforced by construction, not by convention:

* a history month enters ``H_t`` only when its forward window has closed before
  ``t`` and every grid ``q`` has a finite difference there;
* null or absent differences are skipped, never zero-filled;
* changing any value at or after ``t`` (or the window end of a month whose
  window has not closed) cannot change the decision at ``t``.

There is no module-level mutable state, no I/O and no wall-clock dependence.
"""

from __future__ import annotations

import math
import numbers
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from backend.data.factors.walkforward_stats import (
    newey_west_paired_t,
    paired_mde_pp,
    paired_power,
)

DEFAULT_Q_GRID: Final[tuple[float, ...]] = (0.05, 0.10, 0.20)

_MONTH_LABEL: Final[re.Pattern[str]] = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _is_finite_number(value: Any) -> bool:
    """True for a real, non-boolean, finite number."""

    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return False
    return math.isfinite(float(value))


def _validate_label(label: Any, *, field: str) -> str:
    if not isinstance(label, str) or _MONTH_LABEL.match(label) is None:
        raise ValueError(
            f"{field} must contain 'YYYY-MM' month labels; got {label!r}"
        )
    return label


def _validated_panel_months(panel_months: Sequence[str]) -> list[str]:
    labels = list(panel_months)
    seen: set[str] = set()
    previous: str | None = None
    for position, label in enumerate(labels):
        _validate_label(label, field=f"panel_months[{position}]")
        if label in seen:
            raise ValueError(f"panel_months must be unique; duplicated {label!r}")
        if previous is not None and label <= previous:
            raise ValueError(
                "panel_months must be strictly ascending chronologically; "
                f"got {previous!r} before {label!r}"
            )
        seen.add(label)
        previous = label
    return labels


def _validated_q_grid(q_grid: Sequence[float]) -> list[float]:
    try:
        raw = list(q_grid)
    except TypeError as error:
        raise ValueError("q_grid must be a sequence of floats") from error
    if not raw:
        raise ValueError("q_grid must not be empty")
    seen: set[float] = set()
    for position, value in enumerate(raw):
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise ValueError(
                f"q_grid[{position}] must be a real number; "
                f"got {type(value).__name__}"
            )
        number = float(value)
        if not math.isfinite(number) or not 0.0 < number <= 1.0:
            raise ValueError(
                f"q_grid[{position}] must be finite and in (0, 1]; got {value!r}"
            )
        if number in seen:
            raise ValueError(f"q_grid must be unique; duplicated {value!r}")
        seen.add(number)
    return raw


def _validated_non_negative_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{field} must be a non-negative integer; got {value!r}")
    number = int(value)
    if number < 0:
        raise ValueError(f"{field} must be non-negative; got {number}")
    return number


def _validate_monthly_by_q(
    monthly_by_q: Mapping[float, Mapping[str, float | None]],
    q_grid: Sequence[float],
) -> None:
    grid = {float(value) for value in q_grid}
    for key in monthly_by_q:
        if (
            isinstance(key, bool)
            or not isinstance(key, numbers.Real)
            or float(key) not in grid
        ):
            raise ValueError(
                "monthly_by_q keys must be members of q_grid; "
                f"got {key!r}"
            )


def choose_q_path(
    monthly_by_q: Mapping[float, Mapping[str, float | None]],
    panel_months: Sequence[str],
    q_grid: Sequence[float],
    *,
    warmup_months: int,
    min_closed_months: int,
    window_end_by_month: Mapping[str, str],
) -> list[dict]:
    """Select a ``q`` at every decision month that has enough closed history.

    Parameters
    ----------
    monthly_by_q
        ``{q: {month: paired_difference_or_none}}``.  The difference is the
        top-``q`` cohort's mean forward ROI minus the baseline's for that
        month; a missing or non-finite value means "not measurable".
    panel_months
        Strictly ascending, unique ``'YYYY-MM'`` decision-month labels.
    q_grid
        Non-empty, unique candidate quantiles, each finite in ``(0, 1]``.
    warmup_months
        Zero-based panel position before which no selection is made.  The
        first ``warmup_months`` months are history only.
    min_closed_months
        Minimum number of closed history months required to select.
    window_end_by_month
        ``{month: 'YYYY-MM'}`` giving the month in which that month's forward
        window closes.  A month enters history only once its window end is
        strictly before the decision month.

    Returns
    -------
    list[dict]
        Chronological entries ``{"month", "q", "n_closed", "history"}``.
        ``history`` is the chronologically ordered list of month labels whose
        paired differences entered the mean.

    Raises
    ------
    ValueError
        Named on the failing field for an invalid grid, panel, gate, or a
        ``monthly_by_q`` key outside ``q_grid``.
    """

    months = _validated_panel_months(panel_months)
    grid = _validated_q_grid(q_grid)
    warmup = _validated_non_negative_int(warmup_months, field="warmup_months")
    min_closed = _validated_non_negative_int(
        min_closed_months, field="min_closed_months"
    )
    _validate_monthly_by_q(monthly_by_q, grid)

    differences: dict[float, Mapping[str, float | None]] = {
        float(key): value for key, value in monthly_by_q.items()
    }

    entries: list[dict] = []
    for position, month in enumerate(months):
        if position < warmup:
            continue

        history: list[str] = []
        for candidate in months[:position]:
            window_end = window_end_by_month.get(candidate)
            if window_end is None:
                continue
            if not isinstance(window_end, str) or window_end >= month:
                continue
            complete = True
            for q in grid:
                if not _is_finite_number(
                    differences.get(float(q), {}).get(candidate)
                ):
                    complete = False
                    break
            if complete:
                history.append(candidate)

        if len(history) < min_closed:
            continue
        if not history:
            # No closed, measurable month yet: argmax is undefined, so no
            # selection is made (the gate is necessary, not sufficient).
            continue

        best_q = float(grid[0])
        best_mean = -math.inf
        for q in grid:
            values = [
                float(differences[float(q)][m])  # type: ignore[index]
                for m in history
            ]
            mean = math.fsum(values) / len(values)
            q_value = float(q)
            if mean > best_mean or (mean == best_mean and q_value < best_q):
                best_mean = mean
                best_q = q_value

        entries.append(
            {
                "month": month,
                "q": best_q,
                "n_closed": len(history),
                "history": history,
            }
        )

    return entries


def summarise_adaptive(
    diffs: Sequence[float],
    *,
    alpha: float = 0.05,
) -> dict:
    """Aggregate evaluated adaptive monthly differences for the verdict.

    Parameters
    ----------
    diffs
        Paired monthly differences (cohort minus baseline) in ROI fraction
        units.  Non-finite entries are not observations and are skipped.
    alpha
        Two-sided significance threshold in ``(0, 1)``.

    Returns
    -------
    dict
        Exactly ``n_months``, ``mean_diff_pp``, ``sd_diff_pp``, ``t_stat``,
        ``power`` and ``mde_pp``.  Mean and sample sd (``ddof = 1``) are only
        reported for ``n >= 2``; ``t_stat`` is the Newey-West lag-1 paired t
        from :func:`newey_west_paired_t`; power and MDE come from
        :func:`paired_power` / :func:`paired_mde_pp` at ``alpha``.  Every
        undefined statistic is ``None`` -- never NaN and never zero as a
        stand-in.
    """

    if isinstance(alpha, bool) or not isinstance(alpha, numbers.Real):
        raise ValueError(f"alpha must be a real number in (0, 1); got {alpha!r}")
    alpha_value = float(alpha)
    if not math.isfinite(alpha_value) or not 0.0 < alpha_value < 1.0:
        raise ValueError(f"alpha must be in (0, 1); got {alpha!r}")

    try:
        raw = list(diffs)
    except TypeError as error:
        raise ValueError("diffs must be a sequence of floats") from error

    values = [float(value) for value in raw if _is_finite_number(value)]
    n_months = len(values)

    result: dict[str, Any] = {
        "n_months": n_months,
        "mean_diff_pp": None,
        "sd_diff_pp": None,
        "t_stat": None,
        "power": None,
        "mde_pp": None,
    }
    if n_months < 2:
        return result

    mean = math.fsum(values) / n_months
    variance = math.fsum((value - mean) ** 2 for value in values) / (n_months - 1)
    sd = math.sqrt(variance)

    t_stat = newey_west_paired_t(values, lag=1)["t_stat"]
    power = paired_power(mean, sd, n_months, alpha=alpha_value)
    mde = paired_mde_pp(mean, sd, n_months, alpha=alpha_value)

    result["mean_diff_pp"] = 100.0 * mean if math.isfinite(mean) else None
    result["sd_diff_pp"] = 100.0 * sd if math.isfinite(sd) else None
    result["t_stat"] = t_stat
    result["power"] = power
    result["mde_pp"] = mde
    return result
