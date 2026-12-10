"""Expanding-window ridge sizing model for the copy-trade study.

Pure functions only: feature construction, training-window winsorisation,
ridge fit, monthly out-of-sample predictions and the frozen fraction map. No
I/O, no clock, no randomness, and no evaluation month ever enters its own fit.

The model predicts the realised per-dollar trade return. Sizing uses only the
prediction and the training prediction distribution; the realised outcome is
never read for the month being predicted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

import numpy as np

__all__ = [
    "FEATURES",
    "build_rows",
    "fit_ridge",
    "monthly_fractions",
    "predict_ridge",
    "vol_only_fractions",
]

FEATURES: tuple[str, ...] = (
    "sigma_logit_60m",
    "log1p_token_volume_60m_usd",
    "signal_size_to_volume",
    "time_to_scheduled_end_hours",
    "logit_signal_price",
    "wallet_settlement_roi_shrunk",
    "wallet_brier",
    "prior_buys_same_token",
    "sigma_missing",
    "time_to_end_missing",
)

_LOGIT_CLAMP = 1e-6


def _logit(price: Any) -> float:
    p = min(max(float(price), _LOGIT_CLAMP), 1.0 - _LOGIT_CLAMP)
    return math.log(p / (1.0 - p))


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def target_of(row: Mapping[str, Any]) -> float | None:
    """Per-dollar return, or ``None`` when the row cannot train."""

    cost = _number(row.get("entry_cost_usd"))
    net = _number(row.get("net_pnl_excl_fees_usd"))
    if cost is None or net is None or cost <= 0.0:
        return None
    return net / cost


def _month_start_s(month: str) -> int:
    """UTC epoch seconds of the first instant of a ``YYYY-MM`` month."""

    year, number = (int(part) for part in month.split("-"))
    return int(datetime(year, number, 1, tzinfo=timezone.utc).timestamp())


def _settled_before(row: Mapping[str, Any], start_s: int) -> bool:
    """True only when the trade exited strictly before ``start_s``.

    The target is known only at exit, so a row with no exit time, or one that
    exits on or after the test month starts, is not yet knowable and must not
    train that month's fit.
    """

    exit_ts = row.get("exit_ts")
    return exit_ts is not None and int(exit_ts) < int(start_s)


def build_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    sigma_by_key: Mapping[tuple[str, int, int], float],
    delay_s: int,
) -> list[dict[str, Any]]:
    """Attach point-in-time features and the target to each trade row.

    A row without a target is excluded. Missing features are left as ``None``
    and imputed from the training median later; only sigma and time-to-end
    carry a missing flag. ``exit_ts`` (UTC epoch seconds, or ``None`` when the
    trade has no exit) is carried so the monthly fit can gate on settlement.
    """

    built: list[dict[str, Any]] = []
    for row in rows:
        if int(row["delay_seconds"]) != int(delay_s):
            continue
        if str(row.get("cohort")) != "A":
            continue
        target = target_of(row)
        if target is None:
            continue
        if "exit_ts" not in row:
            raise ValueError(
                "trade row has no exit_ts; the settlement gate cannot be applied"
            )
        exit_value = _number(row.get("exit_ts"))
        exit_ts = None if exit_value is None else int(exit_value)
        key = (
            str(row["wallet"]),
            int(row["token_id"]),
            int(row["signal_ts"]),
        )
        sigma = _number(sigma_by_key.get(key))
        volume = _number(row.get("token_volume_60m_usd"))
        size_to_volume = _number(row.get("signal_size_to_volume"))
        time_to_end = _number(row.get("time_to_scheduled_end_s"))
        price = _number(row.get("signal_price"))
        wallet_roi = _number(row.get("wallet_settlement_roi_shrunk"))
        wallet_brier = _number(row.get("wallet_brier"))
        prior_buys = _number(row.get("prior_buys_same_token"))
        features = {
            "sigma_logit_60m": sigma,
            "log1p_token_volume_60m_usd": (
                None if volume is None else math.log1p(max(volume, 0.0))
            ),
            "signal_size_to_volume": size_to_volume,
            "time_to_scheduled_end_hours": (
                None if time_to_end is None else time_to_end / 3600.0
            ),
            "logit_signal_price": None if price is None else _logit(price),
            "wallet_settlement_roi_shrunk": wallet_roi,
            "wallet_brier": wallet_brier,
            "prior_buys_same_token": prior_buys,
            "sigma_missing": 1.0 if sigma is None else 0.0,
            "time_to_end_missing": 1.0 if time_to_end is None else 0.0,
        }
        built.append(
            {
                "month": str(row["decision_month"]),
                "key": key,
                "target": target,
                "exit_ts": exit_ts,
                "features": features,
            }
        )
    return built


def _winsor_bounds(values: Sequence[float], lower: float, upper: float) -> tuple[float, float]:
    array = np.asarray(values, dtype=float)
    return float(np.quantile(array, lower)), float(np.quantile(array, upper))


def _matrix(
    rows: Sequence[Mapping[str, Any]],
    medians: Mapping[str, float],
) -> np.ndarray:
    matrix = np.empty((len(rows), len(FEATURES)), dtype=float)
    for row_index, row in enumerate(rows):
        features = row["features"]
        for column_index, name in enumerate(FEATURES):
            value = features[name]
            matrix[row_index, column_index] = (
                float(medians[name]) if value is None else float(value)
            )
    return matrix


def _medians(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for name in FEATURES:
        values = [
            float(row["features"][name])
            for row in rows
            if row["features"][name] is not None
        ]
        out[name] = float(np.median(values)) if values else 0.0
    return out


def fit_ridge(
    rows: Sequence[Mapping[str, Any]],
    *,
    alpha: float,
    lower_quantile: float,
    upper_quantile: float,
) -> dict[str, Any]:
    """Fit one ridge model on the training rows.

    Returns the feature medians, standardisation, target winsor bounds, the
    centred weights with an intercept, and the training-prediction moments used
    by the size map.
    """

    medians = _medians(rows)
    matrix = _matrix(rows, medians)
    mean = matrix.mean(axis=0)
    std = matrix.std(axis=0)
    std[std <= 0.0] = 1.0
    standardised = (matrix - mean) / std
    targets = np.asarray([row["target"] for row in rows], dtype=float)
    low, high = _winsor_bounds(targets, lower_quantile, upper_quantile)
    clipped = np.clip(targets, low, high)
    target_mean = float(clipped.mean())
    centred = clipped - target_mean
    gram = standardised.T @ standardised
    penalty = float(alpha) * np.eye(gram.shape[0])
    weights = np.linalg.solve(gram + penalty, standardised.T @ centred)
    predictions = standardised @ weights + target_mean
    return {
        "medians": medians,
        "mean": mean,
        "std": std,
        "weights": weights,
        "intercept": target_mean,
        "winsor_low": low,
        "winsor_high": high,
        "train_prediction_mean": float(predictions.mean()),
        "train_prediction_std": float(predictions.std()),
    }


def predict_ridge(model: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> np.ndarray:
    matrix = _matrix(rows, model["medians"])
    standardised = (matrix - model["mean"]) / model["std"]
    return standardised @ model["weights"] + model["intercept"]


def _fraction(prediction: float, model: Mapping[str, Any], *, base: float, k: float, low: float, high: float) -> float:
    std = float(model["train_prediction_std"])
    if not math.isfinite(std) or std <= 0.0:
        return float(base)
    z = (float(prediction) - float(model["train_prediction_mean"])) / std
    value = float(base) * math.exp(float(k) * z)
    return min(max(value, float(low)), float(high))


def monthly_fractions(
    rows: Sequence[Mapping[str, Any]],
    *,
    alpha: float,
    base_fraction: float,
    k: float,
    min_fraction: float,
    max_fraction: float,
    min_training_months: int,
    min_training_rows: int,
    lower_quantile: float = 0.01,
    upper_quantile: float = 0.99,
) -> dict[str, Any]:
    """Refit each month on trades settled before it and predict that month.

    Training rows are the prior-month rows whose ``exit_ts`` is strictly before
    the test month starts; the target is unknown until exit. Returns the
    fraction per signal key for out-of-sample months, the monthly diagnostics
    and the coefficient path. Months without the minimum training history are
    warm-up and produce no fractions.

    ``oos_r2`` is ``1 - SSE / SST`` pooled over all out-of-sample months, where
    SSE is the squared error of the model prediction and SST is the squared
    deviation of the realised target from the mean of that month's *training*
    target (the same settled rows used for the fit). That is the standard
    out-of-sample baseline: it is known at test start and does not peek at the
    test month's realised mean. ``None`` when no test variance exists.
    """

    months = sorted({str(row["month"]) for row in rows})
    by_month: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_month.setdefault(str(row["month"]), []).append(row)

    fractions: dict[tuple[str, int, int], float] = {}
    diagnostics: list[dict[str, Any]] = []
    coefficients: list[dict[str, Any]] = []
    squared_error = 0.0
    squared_total = 0.0
    absolute_error = 0.0
    n_test = 0
    for month in months:
        prior_months = [name for name in months if name < month]
        if len(prior_months) < int(min_training_months):
            continue
        test_start = _month_start_s(month)
        train = [
            row
            for name in prior_months
            for row in by_month[name]
            if _settled_before(row, test_start)
        ]
        if len(train) < max(int(min_training_rows), 1):
            continue
        test = by_month[month]
        if not test:
            continue
        model = fit_ridge(
            train,
            alpha=alpha,
            lower_quantile=lower_quantile,
            upper_quantile=upper_quantile,
        )
        predictions = predict_ridge(model, test)
        targets = np.asarray([row["target"] for row in test], dtype=float)
        residual = targets - predictions
        squared_error += float((residual**2).sum())
        train_target_mean = float(
            np.mean([row["target"] for row in train], dtype=float)
        )
        squared_total += float(((targets - train_target_mean) ** 2).sum())
        absolute_error += float(np.abs(residual).sum())
        n_test += len(test)
        for row, prediction in zip(test, predictions):
            fractions[row["key"]] = _fraction(
                float(prediction),
                model,
                base=base_fraction,
                k=k,
                low=min_fraction,
                high=max_fraction,
            )
        diagnostics.append(
            {
                "month": month,
                "train_rows": len(train),
                "train_months": len(prior_months),
                "test_rows": len(test),
                "train_prediction_std": model["train_prediction_std"],
            }
        )
        coefficients.append(
            {
                "month": month,
                "intercept": model["intercept"],
                **{
                    name: float(weight)
                    for name, weight in zip(FEATURES, model["weights"])
                },
            }
        )
    r2 = (
        1.0 - squared_error / squared_total
        if squared_total > 0.0
        else None
    )
    return {
        "fractions": fractions,
        "oos_months": sorted({entry["month"] for entry in diagnostics}),
        "diagnostics": diagnostics,
        "coefficients": coefficients,
        "oos_r2": r2,
        "oos_mae": (absolute_error / n_test) if n_test else None,
        "n_test": n_test,
    }


def vol_only_fractions(
    rows: Sequence[Mapping[str, Any]],
    *,
    base_fraction: float,
    min_fraction: float,
    max_fraction: float,
    min_training_months: int,
) -> dict[tuple[str, int, int], float]:
    """Volatility-only control: base times prior-median sigma over current sigma."""

    months = sorted({str(row["month"]) for row in rows})
    by_month: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_month.setdefault(str(row["month"]), []).append(row)
    fractions: dict[tuple[str, int, int], float] = {}
    for month in months:
        prior_months = [name for name in months if name < month]
        if len(prior_months) < int(min_training_months):
            continue
        prior_sigmas = [
            float(row["features"]["sigma_logit_60m"])
            for name in prior_months
            for row in by_month[name]
            if row["features"]["sigma_logit_60m"] is not None
        ]
        if not prior_sigmas:
            continue
        median = float(np.median(prior_sigmas))
        for row in by_month[month]:
            sigma = row["features"]["sigma_logit_60m"]
            if sigma is None or float(sigma) <= 0.0:
                value = base_fraction
            else:
                value = base_fraction * median / float(sigma)
            fractions.setdefault(
                row["key"],
                min(max(value, min_fraction), max_fraction),
            )
    return fractions
