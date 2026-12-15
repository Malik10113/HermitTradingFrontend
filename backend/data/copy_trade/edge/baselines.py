"""Baselines (atom A7): matched random entries, price-level, momentum, copy-all.

Frozen signatures; see ``contracts.py``.

Design notes
------------
* ``price_band`` is ``floor(price / width)`` with a 1e-9 nudge so that exact band
  edges survive float division (``0.15 / 0.05 == 2.9999999999999996`` otherwise).
* ``matched_random_entries`` groups candidates by ``(token_key, phase, band)``
  once (sorted, contiguous groups), then draws one candidate per acted row with
  a single vectorised ``numpy`` call.  The candidate that shares the acted row's
  timestamp is excluded from the draw whenever another candidate exists in the
  group; the excluded run is contiguous because the group is sorted by ``ts_s``.
* ``_fit_logistic`` is a private damped-Newton (IRLS) fit of a weighted logistic
  regression with an offset and an unpenalised intercept.  The slope columns carry
  an L2 penalty ``0.5 * c * ||b||^2`` on the un-normalised objective.  It raises
  ``RuntimeError`` if it does not converge; it never returns a partial fit.
  ``q_model`` reuses it by import.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.baselines.v1"

LOGIT_CLIP = 1e-4
RIDGE_C = 1.0
MOMENTUM_FEATURES = ("chg_60s", "chg_300s")

_IRLS_MAX_ITER = 200
_IRLS_TOL = 1e-9          # relative to max(1, sum of weights)
_BAND_EPS = 1e-9
_MATCHED_COLS = ("token_key", "match_key", "ts_s", "phase", "price")
_MATCHED_SCHEMA: dict[str, pl.DataType] = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "phase": pl.Utf8,
    "price": pl.Float64,
    "source_ts_s": pl.Int64,
}


def price_band(price: pl.Expr, width: float = 0.05) -> pl.Expr:
    """Band index floor(price / width), clipped to the top band."""

    if not 0 < width <= 1:
        raise ValueError(f"band width must be in (0, 1]: {width}")
    n_bands = round(1.0 / width)
    return (price / width + _BAND_EPS).floor().cast(pl.Int32).clip(0, n_bands - 1)


def matched_random_entries(acted: pl.DataFrame, candidates: pl.DataFrame, *, band_width: float = 0.05, seed: int = C.SEED) -> pl.DataFrame:
    """For each acted row [token_key, match_key, ts_s, phase, price], draw one candidate row on the
    same token with the same realised phase and price band (seeded); output [token_key, match_key,
    ts_s, phase, price, source_ts_s] where source_ts_s is the acted ts.  Zero phase mismatches.
    Acted rows with no candidate are dropped; the caller counts them as len(acted) - len(output)."""

    a = (
        acted.select(list(_MATCHED_COLS))
        .drop_nulls()
        .with_columns(price_band(pl.col("price"), band_width).alias("_band"))
        .sort(["token_key", "ts_s", "match_key", "phase", "price"])
        .with_row_index("_arow")
    )
    c = (
        candidates.select(list(_MATCHED_COLS))
        .drop_nulls()
        .with_columns(price_band(pl.col("price"), band_width).alias("_band"))
        .sort(["token_key", "phase", "_band", "ts_s"])
    )
    if a.height == 0 or c.height == 0:
        return pl.DataFrame(schema=_MATCHED_SCHEMA)

    # Contiguous groups over the sorted candidates: a new group starts where any key changes.
    changed = (
        (pl.col("token_key") != pl.col("token_key").shift(1))
        | (pl.col("phase") != pl.col("phase").shift(1))
        | (pl.col("_band") != pl.col("_band").shift(1))
    ).fill_null(True)
    c = c.with_columns(changed.alias("_new")).with_columns(
        (pl.col("_new").cast(pl.Int64).cum_sum() - 1).alias("_gid")
    )
    groups = c.filter(pl.col("_new")).select("token_key", "phase", "_band", "_gid")
    a_g = (
        a.join(groups, on=["token_key", "phase", "_band"], how="left")
        .sort("_arow")
        .with_columns(pl.col("_gid").fill_null(-1))
    )

    new_idx = np.flatnonzero(c["_new"].to_numpy())
    gsize = np.diff(np.append(new_idx, c.height)).astype(np.int64)
    cgid = c["_gid"].to_numpy().astype(np.int64)
    cts = c["ts_s"].to_numpy().astype(np.int64)
    base = min(int(a["ts_s"].min()), int(c["ts_s"].min()))
    top = max(int(a["ts_s"].max()), int(c["ts_s"].max()))
    if top - base >= 1 << 32:
        raise ValueError("timestamp span exceeds 2**32 seconds; composite key would overflow")
    # Composite key (gid, ts): sorted ascending because candidates are sorted by group then ts.
    ckey = (cgid << 32) | (cts - base)

    has = a_g["_gid"].to_numpy() >= 0
    a_has = a_g.filter(pl.col("_gid") >= 0)
    g = a_has["_gid"].to_numpy().astype(np.int64)
    t = a_has["ts_s"].to_numpy().astype(np.int64)
    key_a = (g << 32) | (t - base)
    lo = np.searchsorted(ckey, key_a, side="left")
    hi = np.searchsorted(ckey, key_a, side="right")
    start = new_idx[g]
    size = gsize[g]
    m_eq = hi - lo
    # Exclude the same-timestamp candidates only when another candidate remains.
    m_excl = np.where(size - m_eq > 0, m_eq, 0)

    n_elig = np.ones(a_g.height, dtype=np.int64)
    n_elig[has] = size - m_excl
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n_elig)  # one draw per acted row, in (token_key, ts_s) order
    off = start + draws[has]
    # Map the eligible index back to an absolute position that skips [lo, hi) when excluding.
    pos = np.where(off >= lo, off + m_excl, off)

    picked = c[pos]
    if not (picked["phase"] == a_has["phase"]).all():
        raise AssertionError("matched_random_entries: phase mismatch")
    if not (picked["token_key"] == a_has["token_key"]).all():
        raise AssertionError("matched_random_entries: token mismatch")
    if not (picked["_band"] == a_has["_band"]).all():
        raise AssertionError("matched_random_entries: band mismatch")

    return picked.select(
        pl.col("token_key").cast(pl.Utf8),
        pl.col("match_key").cast(pl.Utf8),
        pl.col("ts_s").cast(pl.Int64),
        pl.col("phase").cast(pl.Utf8),
        pl.col("price").cast(pl.Float64),
    ).with_columns(a_has["ts_s"].cast(pl.Int64).alias("source_ts_s"))


def _sigmoid(eta: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.tanh(0.5 * eta))


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=np.float64), LOGIT_CLIP, 1.0 - LOGIT_CLIP)
    return np.log(p) - np.log1p(-p)


def _fit_logistic(X, y, w, offset, c=1.0) -> np.ndarray:
    """Weighted L2 logistic regression with offset, by damped Newton (IRLS).

    Model: ``P(y=1) = sigmoid(offset + b0 + X @ b[1:])``.  The intercept ``b0`` is
    unpenalised; each slope carries ``0.5 * c * b_j**2`` on the un-normalised
    objective ``sum_i w_i * [softplus(eta_i) - y_i * eta_i] + penalty``.
    ``X`` holds the non-intercept columns only.  Returns ``[b0, b1, ..., bp]``.

    Deterministic: zero start, Armijo backtracking, convergence when the max
    absolute gradient is below ``_IRLS_TOL * max(1, sum(w))``.  Raises
    ``RuntimeError`` if that is not reached in ``_IRLS_MAX_ITER`` steps.  Shared by
    ``q_model``.
    """

    X = np.asarray(X, dtype=np.float64)
    if X.ndim == 1:
        X = X.reshape(-1, 1)
    y = np.asarray(y, dtype=np.float64).ravel()
    w = np.asarray(w, dtype=np.float64).ravel()
    off = np.asarray(offset, dtype=np.float64).ravel()
    n, p = X.shape
    if n == 0:
        raise ValueError("_fit_logistic: no training rows")
    if not (len(y) == n and len(w) == n and len(off) == n):
        raise ValueError("_fit_logistic: X, y, w and offset must have the same length")
    if not (np.isfinite(X).all() and np.isfinite(y).all() and np.isfinite(w).all() and np.isfinite(off).all()):
        raise ValueError("_fit_logistic: non-finite input")
    if (w < 0).any():
        raise ValueError("_fit_logistic: negative weights")
    if c < 0:
        raise ValueError("_fit_logistic: penalty c must be >= 0")
    live = y[w > 0]
    if live.size and np.all(live == live[0]):
        # Without both classes the intercept has no finite maximiser.
        raise ValueError("_fit_logistic: single outcome class in weighted rows; no finite fit")

    Z = np.column_stack([np.ones(n), X])
    pen = np.concatenate([[0.0], np.full(p, float(c))])
    scale = max(1.0, float(w.sum()))
    beta = np.zeros(p + 1)

    def objective(b: np.ndarray) -> float:
        eta = off + Z @ b
        return float(np.sum(w * (np.logaddexp(0.0, eta) - y * eta)) + 0.5 * np.sum(pen * b * b))

    for _ in range(_IRLS_MAX_ITER):
        mu = _sigmoid(off + Z @ beta)
        grad = -(Z.T @ (w * (y - mu))) + pen * beta
        if float(np.max(np.abs(grad))) <= _IRLS_TOL * scale:
            return beta
        hess = (Z * (w * mu * (1.0 - mu))[:, None]).T @ Z + np.diag(pen)
        step = np.linalg.solve(hess, -grad)
        f0 = objective(beta)
        slope = float(grad @ step)
        # Newton decrement: -grad.step is the predicted objective decrease.  On millions of
        # rows the absolute gradient can sit on float noise above the tolerance while the
        # objective change is below float precision (~1e-15 relative); stop there instead of failing.
        if -slope <= 1e-15 * max(1.0, abs(f0)):
            return beta
        t = 1.0
        cand = beta + t * step
        while objective(cand) > f0 + 1e-4 * t * slope and t >= 1e-12:
            t *= 0.5
            cand = beta + t * step
        if t < 1e-12:
            # Line search cannot improve: the objective is flat to float precision.
            return beta
        beta = cand
    raise RuntimeError(f"_fit_logistic: no convergence in {_IRLS_MAX_ITER} iterations")


def _train_frame(train: pl.DataFrame, required: list[str], weight_col: str | None, optional: tuple[str, ...] = ()) -> pl.DataFrame:
    """Rows with every ``required`` column and the weight non-null.  ``optional`` columns
    must exist but may be null (they are imputed by the caller).  Missing columns raise."""

    need = list(required) + ([weight_col] if weight_col is not None else [])
    missing = [c for c in need + list(optional) if c not in train.columns]
    if missing:
        raise KeyError(f"training frame missing columns: {missing}")
    df = train.select(need + list(optional)).drop_nulls(need)
    if df.height == 0:
        raise ValueError("no usable training rows after dropping nulls")
    return df


def _weights(df: pl.DataFrame, weight_col: str | None) -> np.ndarray:
    if weight_col is None:
        return np.ones(df.height, dtype=np.float64)
    return df[weight_col].cast(pl.Float64).to_numpy()


def fit_price_level(train: pl.DataFrame, *, price_col: str = 'm', y_col: str = 'y', weight_col: str | None = 'weight') -> dict[str, Any]:
    """Logistic of y on logit(price) (numpy IRLS); returns coefficients."""

    df = _train_frame(train, [price_col, y_col], weight_col)
    x = _logit(df[price_col].cast(pl.Float64).to_numpy())
    y = df[y_col].cast(pl.Float64).to_numpy()
    beta = _fit_logistic(x, y, _weights(df, weight_col), np.zeros(df.height), RIDGE_C)
    return {"coef": [float(beta[0]), float(beta[1])], "kind": "price_level"}


def predict_price_level(model: dict[str, Any], frame: pl.DataFrame, *, price_col: str = 'm') -> pl.Series:
    """q per row."""

    if model.get("kind") != "price_level":
        raise ValueError(f"not a price_level model: {model.get('kind')!r}")
    b0, b1 = (float(v) for v in model["coef"])
    m = frame[price_col].cast(pl.Float64).to_numpy()  # null -> NaN -> null output
    return pl.Series("q", _sigmoid(b0 + b1 * _logit(m)), dtype=pl.Float64, nan_to_null=True)


def fit_momentum(train: pl.DataFrame, *, price_col: str = 'm', y_col: str = 'y', weight_col: str | None = 'weight') -> dict[str, Any]:
    """Offset logistic: logit(q) = logit(m) + b0 + b1*chg_60s + b2*chg_300s (nulls -> train median).

    Feature nulls are imputed with the training median; an all-null feature takes median 0.0
    and is flagged in ``median_fallback``.  Imputed features are standardised with the
    training mean and population sd (a zero sd falls back to 1.0 and is flagged in
    ``scale_fallback``).  All of these are stored so ``predict_momentum`` reuses them.
    """

    feats = list(MOMENTUM_FEATURES)
    df = _train_frame(train, [price_col, y_col], weight_col, optional=feats)
    raw_cols = {f: df[f].cast(pl.Float64).to_numpy() for f in feats}
    medians: list[float] = []
    means: list[float] = []
    scales: list[float] = []
    med_fb: list[bool] = []
    sc_fb: list[bool] = []
    zs: list[np.ndarray] = []
    for f in feats:
        raw = raw_cols[f]
        observed = raw[~np.isnan(raw)]
        if observed.size == 0:
            med, fb = 0.0, True
        else:
            med, fb = float(np.median(observed)), False
        med_fb.append(fb)
        imputed = np.where(np.isnan(raw), med, raw)
        mean = float(imputed.mean())
        sd = float(imputed.std())
        scale_fb = not (np.isfinite(sd) and sd > 0.0)
        if scale_fb:
            sd = 1.0
        sc_fb.append(scale_fb)
        medians.append(med)
        means.append(mean)
        scales.append(sd)
        zs.append((imputed - mean) / sd)
    X = np.column_stack(zs)
    offset = _logit(df[price_col].cast(pl.Float64).to_numpy())
    y = df[y_col].cast(pl.Float64).to_numpy()
    beta = _fit_logistic(X, y, _weights(df, weight_col), offset, RIDGE_C)
    return {
        "kind": "momentum",
        "coef": [float(v) for v in beta],
        "features": feats,
        "medians": medians,
        "means": means,
        "scales": scales,
        "median_fallback": med_fb,
        "scale_fallback": sc_fb,
    }


def predict_momentum(model: dict[str, Any], frame: pl.DataFrame, *, price_col: str = 'm') -> pl.Series:
    """q per row."""

    if model.get("kind") != "momentum":
        raise ValueError(f"not a momentum model: {model.get('kind')!r}")
    beta = np.asarray(model["coef"], dtype=np.float64)
    eta = _logit(frame[price_col].cast(pl.Float64).to_numpy()) + beta[0]
    for j, f in enumerate(model["features"]):
        raw = frame[f].cast(pl.Float64).to_numpy()
        x = np.where(np.isnan(raw), model["medians"][j], raw)
        eta = eta + beta[j + 1] * ((x - model["means"][j]) / model["scales"][j])
    return pl.Series("q", _sigmoid(eta), dtype=pl.Float64, nan_to_null=True)


def copy_all_decisions(skilled_buys: pl.DataFrame) -> pl.DataFrame:
    """First skilled taker BUY per token -> decisions [token_key, match_key, ts_s] (one per token)."""

    return (
        skilled_buys.select("token_key", "match_key", "ts_s")
        .drop_nulls()
        .sort(["token_key", "ts_s", "match_key"])
        .unique(subset=["token_key"], keep="first", maintain_order=True)
        .select(
            pl.col("token_key").cast(pl.Utf8),
            pl.col("match_key").cast(pl.Utf8),
            pl.col("ts_s").cast(pl.Int64),
        )
        .sort("token_key")
    )
