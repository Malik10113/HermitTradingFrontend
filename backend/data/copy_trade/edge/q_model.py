"""Edge model (atom C2): q = sigmoid(logit(m) + f(x)); decision rule.

Frozen signatures; see ``contracts.py``.

Design notes
------------
* The offset is ``logit(clip(m, 1e-4, 1 - 1e-4))`` (``baselines._logit``), so the
  model is the market price plus a learned correction ``f(x)``.  With no features
  the fit is the calibrated price itself.
* Feature transforms (fixed at fit time and stored): training-fold median
  imputation, a missing-indicator column for every feature that has at least one
  null on the kept training rows, then mean / population-sd standardisation of the
  imputed continuous features.  Indicators are raw 0/1.  Design column order is
  ``features`` followed by ``indicators``.
* A feature that is all-null on the kept training rows (e.g. book features in
  folds before 2026, which have no book data) is dropped for that fold: it has no
  median, so it gets no standardisation and no missing indicator, and it is
  recorded in ``dropped_features``.  ``predict_q`` ignores dropped features and
  does not require their columns.  A constant feature has sd 0 and is stored with
  sd 1.0 (its standardised column is then identically 0).
* ``decide`` never computes a quantile from the evaluation frame.  A
  ``hazard_quantile`` is informational; it needs a fixed ``hazard_cut``.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.q_model.v1"

_DECISION_INPUT_COLS = ("token_key", "match_key", "ts_s", "month", "q", "a", "fee", "hazard")


def _raw_float(frame: pl.DataFrame, col: str) -> np.ndarray:
    """Float64 values with nulls and NaNs as NaN."""

    return frame[col].cast(pl.Float64).to_numpy()


def _check_columns(frame: pl.DataFrame, cols: Sequence[str], what: str) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise KeyError(f"{what} missing columns: {missing}")


def _transform(
    raw: dict[str, np.ndarray],
    n: int,
    features: Sequence[str],
    medians: Sequence[float],
    means: Sequence[float],
    sds: Sequence[float],
    indicators: Sequence[str],
) -> np.ndarray:
    """Design matrix (n, len(features) + len(indicators)) from raw feature arrays."""

    cols: list[np.ndarray] = []
    for j, f in enumerate(features):
        x = raw[f]
        imputed = np.where(np.isnan(x), medians[j], x)
        cols.append((imputed - means[j]) / sds[j])
    for f in indicators:
        cols.append(np.isnan(raw[f]).astype(np.float64))
    if not cols:
        return np.empty((n, 0), dtype=np.float64)
    return np.column_stack(cols)


def _fit_with_retry(X: np.ndarray, y: np.ndarray, w: np.ndarray, off: np.ndarray, c: float) -> tuple[np.ndarray, float]:
    """Fit at ``c``; on non-convergence retry once at ``c * 10``; a second failure propagates.

    Returns the coefficients and the penalty actually used.
    """

    try:
        return B._fit_logistic(X, y, w, off, c), c
    except RuntimeError:
        retry_c = c * 10.0
        return B._fit_logistic(X, y, w, off, retry_c), retry_c


def fit_q_model(train: pl.DataFrame, features: Sequence[str], *, price_col: str = 'm', y_col: str = 'y', weight_col: str = 'weight', c: float = 1.0) -> dict[str, Any]:
    """Offset L2 logistic (numpy IRLS, unpenalised intercept), fold medians and standardisation.

    Rows with a null or NaN ``y``, ``price_col`` or ``weight_col`` are dropped and counted in
    ``n_dropped``.  Feature nulls are imputed with the kept-row median; the returned dict is
    JSON-serialisable and holds everything ``predict_q`` needs.  If ``c`` is not enough for
    convergence the fit is retried once at ``c * 10`` and that retry's penalty is stored in ``c``.
    """

    feats = list(features)
    if len(set(feats)) != len(feats):
        raise ValueError(f"duplicate feature names: {feats}")
    if {price_col, y_col, weight_col} & set(feats):
        raise ValueError("feature names must not overlap price, outcome or weight columns")
    _check_columns(train, [price_col, y_col, weight_col, *feats], "training frame")

    n_total = train.height
    arrs = {col: _raw_float(train, col) for col in [price_col, y_col, weight_col, *feats]}
    keep = ~(np.isnan(arrs[price_col]) | np.isnan(arrs[y_col]) | np.isnan(arrs[weight_col]))
    n_train = int(keep.sum())
    n_dropped = n_total - n_train
    if n_train == 0:
        raise ValueError("no usable training rows after dropping nulls")

    raw_all = {f: arrs[f][keep] for f in feats}
    dropped = [f for f in feats if np.isnan(raw_all[f]).all()]
    feats = [f for f in feats if f not in dropped]
    raw = {f: raw_all[f] for f in feats}
    medians: list[float] = []
    means: list[float] = []
    sds: list[float] = []
    indicators: list[str] = []
    for f in feats:
        observed = raw[f][~np.isnan(raw[f])]
        med = float(np.median(observed))
        imputed = np.where(np.isnan(raw[f]), med, raw[f])
        mean = float(imputed.mean())
        sd = float(imputed.std())
        if not (np.isfinite(sd) and sd > 0.0):
            sd = 1.0
        medians.append(med)
        means.append(mean)
        sds.append(sd)
        if np.isnan(raw[f]).any():
            indicators.append(f)

    X = _transform(raw, n_train, feats, medians, means, sds, indicators)
    offset = B._logit(arrs[price_col][keep])
    y = arrs[y_col][keep]
    w = arrs[weight_col][keep]
    beta, c_used = _fit_with_retry(X, y, w, offset, float(c))

    return {
        "features": feats,
        "dropped_features": dropped,
        "indicators": indicators,
        "medians": medians,
        "means": means,
        "sds": sds,
        "coef": [float(v) for v in beta],
        "c": float(c_used),
        "n_train": n_train,
        "n_dropped": n_dropped,
    }


def predict_q(model: dict[str, Any], frame: pl.DataFrame, *, price_col: str = 'm') -> pl.Series:
    """q per row.  Null or NaN price gives null q; null features use the stored training median
    and set their missing indicator (where the model has one)."""

    feats = list(model["features"])
    indicators = list(model["indicators"])
    _check_columns(frame, [price_col, *feats], "prediction frame")
    beta = np.asarray(model["coef"], dtype=np.float64)
    if beta.size != 1 + len(feats) + len(indicators):
        raise ValueError(f"coef length {beta.size} does not match features and indicators")

    n = frame.height
    raw = {f: _raw_float(frame, f) for f in feats}
    X = _transform(raw, n, feats, model["medians"], model["means"], model["sds"], indicators)
    offset = B._logit(_raw_float(frame, price_col))
    eta = offset + beta[0] + X @ beta[1:]
    return pl.Series("q", B._sigmoid(eta), dtype=pl.Float64, nan_to_null=True)


def decide(frame: pl.DataFrame, *, theta: float = C.THETA, hazard_quantile: float | None = None, hazard_cut: float | None = None, model_id: str) -> pl.DataFrame:
    """DECISION_SCHEMA from [token_key, match_key, ts_s, month, q, a, fee, hazard]: net = q - a - fee;
    with hazard_cut, rows with hazard < cut cannot act; first act per token (contracts.first_act_per_token).

    ``hazard_quantile`` is informational and is never used to compute a cut here.  It requires a
    ``hazard_cut`` fixed upstream (on training data).  ``(token_key, ts_s)`` must be unique.
    """

    if not model_id:
        raise ValueError("model_id must be a non-empty string")
    if hazard_quantile is not None:
        if hazard_cut is None:
            raise ValueError("hazard_quantile requires an explicit hazard_cut fixed on training data")
        if not 0.0 <= hazard_quantile <= 1.0:
            raise ValueError(f"hazard_quantile must be in [0, 1]: {hazard_quantile}")
    _check_columns(frame, _DECISION_INPUT_COLS, "decision frame")
    if frame.select(["token_key", "ts_s"]).is_duplicated().any():
        raise ValueError("decision frame has duplicate (token_key, ts_s) rows")

    df = frame.select(list(_DECISION_INPUT_COLS)).with_columns(
        pl.col("q").cast(pl.Float64).fill_nan(None),
        pl.col("a").cast(pl.Float64).fill_nan(None),
        pl.col("fee").cast(pl.Float64).fill_nan(None),
        pl.col("hazard").cast(pl.Float64).fill_nan(None),
    )
    net = pl.col("q") - pl.col("a") - pl.col("fee")
    if hazard_cut is not None:
        can_act = pl.col("hazard").is_not_null() & (pl.col("hazard") >= float(hazard_cut))
        net = pl.when(can_act).then(net).otherwise(None)
    df = df.with_columns(net.fill_nan(None).alias("net_edge_est"))
    df = C.first_act_per_token(df, theta=theta).with_columns(pl.lit(model_id).alias("model_id"))
    out = C.conform(df, C.DECISION_SCHEMA).sort(["token_key", "ts_s"])
    C.check_schema(out, C.DECISION_SCHEMA)
    return out
