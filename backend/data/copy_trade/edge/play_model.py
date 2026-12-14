"""Play model (atom C1): fixed L2 logistic hazard; diagnostics only.

Plan §3.2: P(a skilled wallet taker-buys the token in (t, t + Δ] | state at t).
The output is a feature of the edge model (§3.3); its AUC is a diagnostic, never
a verdict.

Conventions
-----------
* Features are read at the decision grid instant; the caller guarantees they use
  data strictly before ``t`` (contracts docstring).  This module never looks at
  anything but the frame it is given.
* Nulls are imputed with the **training-fold** median of the non-null values
  (unweighted).  A feature that is all-null in training imputes 0.0, is standardised
  as constant 0.0 (sd 1.0), and is listed in ``all_null``.
* Standardisation uses the imputed training values: unweighted mean and population
  sd (ddof 0); sd 0 becomes 1.0.  Missing-indicator columns (``<feature>_missing``)
  are added for every feature with any null in training, computed before
  imputation, and are not standardised.
* Weighted L2 logistic via ``baselines._fit_logistic`` (unpenalised intercept,
  offset 0).  If the fit does not converge and ``c > 0``, it is retried once with
  ``10 * c``; the effective penalty is stored in ``model["c"]``.
* Model dicts are plain JSON-serialisable Python objects.  ``coef`` is ordered as
  ``[intercept, *features, *indicator columns]``.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge.baselines import _fit_logistic

BUILDER_VERSION = "edge.play_model.v1"

N_CALIBRATION_BINS = 10
INDICATOR_SUFFIX = "_missing"
_PROB_EPS = 1e-15  # log-loss clip; keeps log() finite for saturated predictions


def indicator_name(feature: str) -> str:
    """Name of the missing-indicator column for ``feature``."""

    return f"{feature}{INDICATOR_SUFFIX}"


def fit_play_model(train: pl.DataFrame, features: Sequence[str], *, c: float = 1.0) -> dict[str, Any]:
    """Fold-median imputation, fold standardisation, weighted L2 logistic (numpy IRLS)."""

    names = _check_features(features)
    _require_columns(train, ["label", "weight", *names])
    if train.height == 0:
        raise ValueError("fit_play_model: no training rows")
    y, w = _labels_weights(train)
    if float(w.sum()) <= 0.0:
        raise ValueError("fit_play_model: training weights sum to zero")

    medians: dict[str, float] = {}
    means: dict[str, float] = {}
    sds: dict[str, float] = {}
    indicators: list[str] = []
    all_null: list[str] = []
    for name in names:
        arr, mask = _values_and_mask(train, name)
        observed = arr[~mask]
        if observed.size == 0:
            median = 0.0
            all_null.append(name)
        else:
            median = float(np.median(observed))
        if bool(mask.any()):
            indicators.append(name)
        filled = np.where(mask, median, arr)
        if bool(np.all(filled == filled[0])):
            mean, sd = float(filled[0]), 1.0
        else:
            mean = float(filled.mean())
            sd = float(filled.std())
            if not sd > 0.0:
                sd = 1.0
        medians[name] = median
        means[name] = mean
        sds[name] = sd

    X = _design(train, names, indicators, medians, means, sds)
    y_arr, w_arr = y, w
    beta, c_eff = _fit_with_retry(X, y_arr, w_arr, float(c))
    base_rate = float(np.sum(w_arr * y_arr) / np.sum(w_arr))

    return {
        "features": names,
        "indicators": indicators,
        "medians": medians,
        "means": means,
        "sds": sds,
        "coef": [float(b) for b in beta],
        "c": float(c_eff),
        "n_train": int(train.height),
        "base_rate": base_rate,
        "all_null": all_null,
    }


def predict_hazard(model: dict[str, Any], frame: pl.DataFrame) -> pl.Series:
    """P(label=1) per row."""

    _validate_model(model)
    names = list(model["features"])
    _require_columns(frame, names)
    X = _design(frame, names, list(model["indicators"]), model["medians"], model["means"], model["sds"])
    beta = np.asarray(model["coef"], dtype=np.float64)
    eta = beta[0] + X @ beta[1:]
    return pl.Series("hazard", _sigmoid(eta), dtype=pl.Float64)


def diagnostics(model: dict[str, Any], test: pl.DataFrame) -> dict[str, Any]:
    """Weighted AUC, log-loss, base rate, calibration bins.

    Requires ``label`` (0/1, no nulls) and ``weight`` (>= 0, no nulls) on ``test``;
    raises ``KeyError`` if a column is absent and ``ValueError`` on nulls or bad
    values.  Metrics with no weight on one class are ``None``, never NaN.
    """

    y, w = _labels_weights(test)
    p = predict_hazard(model, test).to_numpy().astype(np.float64)
    total = float(w.sum())

    base_rate: float | None = None
    mean_pred: float | None = None
    log_loss: float | None = None
    if total > 0.0:
        base_rate = float(np.sum(w * y) / total)
        mean_pred = float(np.sum(w * p) / total)
        pc = np.clip(p, _PROB_EPS, 1.0 - _PROB_EPS)
        ll = -(y * np.log(pc) + (1.0 - y) * np.log(1.0 - pc))
        log_loss = float(np.sum(w * ll) / total)

    return {
        "n_rows": int(test.height),
        "weight_sum": total,
        "auc": _weighted_auc(p, y, w),
        "log_loss": log_loss,
        "base_rate": base_rate,
        "mean_pred": mean_pred,
        "calibration": _calibration(p, y, w),
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _check_features(features: Sequence[str]) -> list[str]:
    if isinstance(features, str):
        raise TypeError("features must be a sequence of column names, not a string")
    names = list(features)
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate feature names: {names}")
    return names


def _require_columns(frame: pl.DataFrame, cols: Sequence[str]) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise KeyError(f"frame missing columns: {missing}")


def _values_and_mask(frame: pl.DataFrame, name: str) -> tuple[np.ndarray, np.ndarray]:
    """Float64 values (null -> NaN placeholder) and the null mask.  Non-null NaN/inf is rejected."""

    s = frame.get_column(name).cast(pl.Float64)
    mask = s.is_null().to_numpy().astype(bool)
    arr = s.to_numpy().astype(np.float64)
    if not np.isfinite(arr[~mask]).all():
        raise ValueError(f"feature {name!r} has NaN or inf values; missing must be null")
    return arr, mask


def _labels_weights(frame: pl.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    _require_columns(frame, ["label", "weight"])
    label = frame.get_column("label")
    if label.null_count():
        raise ValueError("label has null values")
    y = label.cast(pl.Float64).to_numpy().astype(np.float64)
    if not np.isin(y, (0.0, 1.0)).all():
        raise ValueError("label must be 0 or 1")
    weight = frame.get_column("weight")
    if weight.null_count():
        raise ValueError("weight has null values")
    w = weight.cast(pl.Float64).to_numpy().astype(np.float64)
    if not (np.isfinite(w).all() and (w >= 0.0).all()):
        raise ValueError("weight must be finite and >= 0")
    return y, w


def _design(
    frame: pl.DataFrame,
    features: Sequence[str],
    indicators: Sequence[str],
    medians: dict[str, float],
    means: dict[str, float],
    sds: dict[str, float],
) -> np.ndarray:
    """Design matrix: imputed, standardised features, then missing indicators (0/1)."""

    cols: list[np.ndarray] = []
    for name in features:
        arr, mask = _values_and_mask(frame, name)
        filled = np.where(mask, medians[name], arr)
        cols.append((filled - means[name]) / sds[name])
    for name in indicators:
        cols.append(frame.get_column(name).is_null().to_numpy().astype(np.float64))
    if not cols:
        return np.zeros((frame.height, 0), dtype=np.float64)
    return np.column_stack(cols).astype(np.float64)


def _fit_with_retry(X: np.ndarray, y: np.ndarray, w: np.ndarray, c: float) -> tuple[np.ndarray, float]:
    offset = np.zeros(len(y), dtype=np.float64)
    try:
        return _fit_logistic(X, y, w, offset, c), c
    except RuntimeError:
        if c <= 0.0:
            raise
    stronger = c * 10.0
    return _fit_logistic(X, y, w, offset, stronger), stronger


def _validate_model(model: dict[str, Any]) -> None:
    required = ("features", "indicators", "medians", "means", "sds", "coef")
    missing = [k for k in required if k not in model]
    if missing:
        raise KeyError(f"play model missing keys: {missing}")
    expected = 1 + len(model["features"]) + len(model["indicators"])
    if len(model["coef"]) != expected:
        raise ValueError(f"play model coef length {len(model['coef'])} != expected {expected}")


def _sigmoid(eta: np.ndarray) -> np.ndarray:
    eta = np.asarray(eta, dtype=np.float64)
    z = np.exp(-np.abs(eta))
    return np.where(eta >= 0.0, 1.0 / (1.0 + z), z / (1.0 + z))


def _weighted_auc(p: np.ndarray, y: np.ndarray, w: np.ndarray) -> float | None:
    """Weighted Mann-Whitney AUC; tied scores count one half; None if one class has no weight."""

    if p.size == 0:
        return None
    uniq, inv = np.unique(p, return_inverse=True)
    inv = inv.reshape(-1)
    k = len(uniq)
    pos = np.bincount(inv, weights=w * y, minlength=k)
    neg = np.bincount(inv, weights=w * (1.0 - y), minlength=k)
    w_pos = float(pos.sum())
    w_neg = float(neg.sum())
    if w_pos <= 0.0 or w_neg <= 0.0:
        return None
    neg_below = np.cumsum(neg) - neg
    numerator = float(np.sum(pos * (neg_below + 0.5 * neg)))
    return numerator / (w_pos * w_neg)


def _calibration(p: np.ndarray, y: np.ndarray, w: np.ndarray) -> list[dict[str, Any]]:
    """Equal-weight quantile bins over predicted probability.

    A score's tied rows stay together; each score group is placed by the midpoint of
    its cumulative weight, so bin k holds weight close to ``[k/N, (k+1)/N)`` of the
    total.  Empty bins carry ``None`` metrics.
    """

    total = float(w.sum())
    n_bins = N_CALIBRATION_BINS
    row_bin = np.zeros(p.size, dtype=np.int64)
    if p.size and total > 0.0:
        uniq, inv = np.unique(p, return_inverse=True)
        inv = inv.reshape(-1)
        group_w = np.bincount(inv, weights=w, minlength=len(uniq))
        before = np.cumsum(group_w) - group_w
        mid = (before + 0.5 * group_w) / total
        bin_of_group = np.minimum(n_bins - 1, np.floor(mid * n_bins)).astype(np.int64)
        row_bin = bin_of_group[inv]

    bins: list[dict[str, Any]] = []
    for k in range(n_bins):
        sel = row_bin == k
        n_k = int(sel.sum())
        w_k = float(w[sel].sum()) if n_k else 0.0
        has_weight = w_k > 0.0
        bins.append(
            {
                "bin": k,
                "n_rows": n_k,
                "weight": w_k,
                "mean_pred": float(np.sum(w[sel] * p[sel]) / w_k) if has_weight else None,
                "obs_rate": float(np.sum(w[sel] * y[sel]) / w_k) if has_weight else None,
                "p_min": float(p[sel].min()) if n_k else None,
                "p_max": float(p[sel].max()) if n_k else None,
            }
        )
    return bins
