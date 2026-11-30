"""Point-in-time panel regression, trader scores and market consensus.

This module is the estimation half of the factor model.  It never reads the
fill tape or the factor panel from disk: both entry points accept already
computed rows so the caller (``store``) owns provenance and a test can drive
them with a checked-in fixture.

What is estimated
-----------------
The panel unit is ``(wallet i, market m, observation time t)``.  Each row
carries the 18 standardized factors of :data:`CORE_18_FACTORS` computed
strictly *before* ``t``, and a realised forward target::

    y[i,m,t] = b0 + sum_k b_k F[i,k,t] + gamma' X[m,t]
               + mu_league + nu_leg + e[i,m,t]

``F`` is oriented so that a higher value always means "better trading", i.e.
``max_drawdown`` is negated because its ``higher_is_better`` flag is false.
A caller may pass raw factor columns, ``<factor>_z`` columns (the raw cohort
z-score ``compute`` stores) or ``<factor>_z_oriented`` columns.  Raw and
standardized columns are oriented here, once, from ``FACTOR_DEFINITIONS``'
``higher_is_better`` flag; an ``_oriented`` column is accepted as already on
that scale so no sign is ever flipped twice.  Raw factor columns are z-scored
over the training window, so the holdout never contributes to the scaling.

Estimation is closed-form ridge or an elastic-net coordinate descent.  The
penalty applies to the 18 factor coefficients only: the intercept, the market
controls and the fixed effects are never shrunk, so a rare league is never
pushed to zero merely because its dummy has a small diagonal.

Split
-----
Training uses ``resolved_ts <= TRAIN_END_UTC``; the out-of-sample window is
``HOLDOUT_START_UTC <= resolved_ts <= HOLDOUT_END_UTC``.  Observations after
the holdout end and observations whose ``token_settlement`` is null are
right-censored: they are excluded from every fit and counted in
``right_censored_excluded_count``.  When no row falls inside the calendar
split (a small synthetic fixture, say), the caller may override the
boundaries or accept the 70/30 chronological fallback, which is recorded as
``split_mode = "chronological_fallback"``.

Numbers
-------
Every metric is computed from the rows handed in.  A metric that cannot be
computed (constant prediction, a single observation) is ``None`` - never a
plausible-looking placeholder.  NaN never leaves this module.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import polars as pl

from . import (
    CORE_18_FACTORS,
    FACTOR_DEFINITIONS,
    HOLDOUT_END_UTC,
    HOLDOUT_START_UTC,
    TRAIN_END_UTC,
)

FACTOR_LABELS: dict[str, str] = {item["id"]: item["label"] for item in FACTOR_DEFINITIONS}
FACTOR_GROUP: dict[str, str] = {item["id"]: item["group"] for item in FACTOR_DEFINITIONS}
FACTOR_ORIENTATION: dict[str, float] = {
    item["id"]: (1.0 if item["higher_is_better"] else -1.0) for item in FACTOR_DEFINITIONS
}

#: Market-level controls from plan section 10C, in the order they enter ``X``.
MARKET_CONTROLS: tuple[str, ...] = (
    "exec_price",
    "time_to_kickoff_s",
    "log_market_volume",
    "is_in_play",
)
#: Controls that already live on a 0/1 scale and must not be re-standardized.
BINARY_CONTROLS: frozenset[str] = frozenset({"is_in_play"})

#: Composite target weights (plan section 5.2 / brief F1-E3).
COMPOSITE_TARGET_WEIGHTS: dict[str, float] = {
    "clv": 0.5,
    "markout_6h": 0.3,
    "net_return": 0.2,
}
TARGET_CHOICES: tuple[str, ...] = ("net_return", "clv", "markout_6h", "composite")

#: League and leg fixed-effect levels of the v1 football universe.  Only the
#: observed subset enters the design; the first level alphabetically is the
#: reference and folds into the intercept.
LEAGUE_LEVELS: tuple[str, ...] = ("bun", "epl", "fl1", "lal")
LEG_LEVELS: tuple[str, ...] = ("away", "draw", "home")

_TIMESTAMP_COLUMNS: tuple[str, ...] = (
    "resolved_ts",
    "observation_ts",
    "as_of_ts",
    "ts_utc",
    "ts",
)
_WALLET_COLUMNS: tuple[str, ...] = ("wallet", "wallet_address", "trader_id", "trader")
_MARKET_COLUMNS: tuple[str, ...] = ("condition_id", "market_id", "market")
_SETTLEMENT_COLUMNS: tuple[str, ...] = ("token_settlement", "settlement")
_SAMPLE_SIZE_COLUMNS: tuple[str, ...] = ("n_resolved_markets", "n_observations", "n_trades")
_LAST_TRADE_COLUMNS: tuple[str, ...] = ("last_trade_ts", "last_fill_ts")
_LEAGUE_COLUMNS: tuple[str, ...] = ("league", "league_code")
_LEG_COLUMNS: tuple[str, ...] = ("leg", "market_leg", "selection")


class FactorRegressionError(ValueError):
    """A panel or fit payload that cannot be estimated from."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _as_frame(data: Any, *, what: str) -> pl.DataFrame:
    if isinstance(data, pl.DataFrame):
        return data
    if data is None:
        raise FactorRegressionError(f"{what} is required, got None")
    if hasattr(data, "to_dicts"):  # a polars DataFrame from another import path
        return data  # type: ignore[return-value]
    try:
        return pl.DataFrame(data)
    except Exception as exc:  # pragma: no cover - defensive
        raise FactorRegressionError(
            f"{what} must be a polars DataFrame or a sequence of mappings: {exc}"
        ) from exc


def _find_column(frame: pl.DataFrame, candidates: Iterable[str]) -> str | None:
    present = set(frame.columns)
    for name in candidates:
        if name in present:
            return name
    return None


def _to_utc(value: Any, *, column: str) -> datetime:
    """Parse a timestamp and reject naive datetimes (AGENTS.md section 2)."""
    if isinstance(value, datetime):
        parsed = value
    elif hasattr(value, "to_pydatetime"):  # pandas.Timestamp
        parsed = value.to_pydatetime()
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise FactorRegressionError(f"{column} has an unparseable timestamp {value!r}") from exc
    elif isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise FactorRegressionError(f"{column} has a non-finite timestamp {value!r}")
        seconds = float(value) / 1e9 if abs(float(value)) > 1e11 else float(value)
        parsed = datetime.fromtimestamp(seconds, tz=UTC)
    else:
        raise FactorRegressionError(f"{column} has an unsupported timestamp {value!r}")

    if parsed.tzinfo is None:
        raise FactorRegressionError(
            f"{column} has a naive datetime {value!r}; every timestamp must be timezone-aware UTC"
        )
    return parsed.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _pearson(x: np.ndarray, y: np.ndarray) -> float | None:
    if x.size < 2 or x.size != y.size:
        return None
    if float(np.std(x)) <= 0.0 or float(np.std(y)) <= 0.0:
        return None
    value = float(np.corrcoef(x, y)[0, 1])
    return value if math.isfinite(value) else None


def _rank(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values, kind="stable")
    ranks = np.empty(values.size, dtype=float)
    ranks[order] = np.arange(values.size, dtype=float)
    return ranks


def _spearman(x: np.ndarray, y: np.ndarray) -> float | None:
    if x.size < 3:
        return None
    return _pearson(_rank(x), _rank(y))


def _p_value(t_stat: float | None) -> float | None:
    """Two-sided normal approximation; the tails are all the UI reads."""
    if t_stat is None or not math.isfinite(t_stat):
        return None
    return math.erfc(abs(t_stat) / math.sqrt(2.0))


def _soft_threshold(value: float, threshold: float) -> float:
    if value > threshold:
        return value - threshold
    if value < -threshold:
        return value + threshold
    return 0.0


# ---------------------------------------------------------------------------
# design matrix
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Spec:
    """Column mapping and fixed-effect encoding resolved from the panel."""

    factor_columns: dict[str, str]
    factor_direct_z: dict[str, bool]
    #: True when the source column is already oriented (``<fid>_z_oriented``),
    #: so the regression must not flip its sign a second time.
    factor_pre_oriented: dict[str, bool]
    control_columns: dict[str, str]
    league_column: str | None
    leg_column: str | None
    league_levels: tuple[str, ...]
    leg_levels: tuple[str, ...]
    league_reference: str | None
    leg_reference: str | None

    @property
    def factor_names(self) -> list[str]:
        return [f"factor:{fid}" for fid in CORE_18_FACTORS]

    @property
    def control_names(self) -> list[str]:
        return [f"control:{name}" for name in self.control_columns]

    @property
    def fixed_effect_names(self) -> list[str]:
        leagues = [
            f"league:{level}"
            for level in self.league_levels
            if level != self.league_reference
        ]
        legs = [
            f"leg:{level}" for level in self.leg_levels if level != self.leg_reference
        ]
        return [*leagues, *legs]

    @property
    def feature_names(self) -> list[str]:
        return [
            "intercept",
            *self.factor_names,
            *self.control_names,
            *self.fixed_effect_names,
        ]

    @property
    def factor_slice(self) -> slice:
        return slice(1, 1 + len(CORE_18_FACTORS))

def _resolve_spec(frame: pl.DataFrame) -> _Spec:
    factor_columns: dict[str, str] = {}
    direct_z: dict[str, bool] = {}
    pre_oriented: dict[str, bool] = {}
    missing: list[str] = []
    for fid in CORE_18_FACTORS:
        z_oriented_name = f"{fid}_z_oriented"
        z_name = f"{fid}_z"
        if z_oriented_name in frame.columns:
            # An explicit oriented column is already on the "higher is better"
            # scale; the factor must not be flipped again.
            factor_columns[fid] = z_oriented_name
            direct_z[fid] = True
            pre_oriented[fid] = True
        elif z_name in frame.columns:
            # ``compute`` stores the raw cohort z-score.  Orientation belongs
            # here, in one place, so the raw and standardized paths agree.
            factor_columns[fid] = z_name
            direct_z[fid] = True
            pre_oriented[fid] = False
        elif fid in frame.columns:
            factor_columns[fid] = fid
            direct_z[fid] = False
            pre_oriented[fid] = False
        else:
            missing.append(fid)
    if missing:
        raise FactorRegressionError(
            "panel is missing factor columns "
            + ", ".join(f"{fid!r} or '{fid}_z'" for fid in missing)
            + "; compute the 18 core factors before fitting"
        )

    league_column = _find_column(frame, _LEAGUE_COLUMNS)
    leg_column = _find_column(frame, _LEG_COLUMNS)
    leagues = (
        tuple(sorted({str(value) for value in frame[league_column].drop_nulls().to_list()}))
        if league_column is not None
        else ()
    )
    legs = (
        tuple(sorted({str(value) for value in frame[leg_column].drop_nulls().to_list()}))
        if leg_column is not None
        else ()
    )

    return _Spec(
        factor_columns=factor_columns,
        factor_direct_z=direct_z,
        factor_pre_oriented=pre_oriented,
        control_columns={name: name for name in MARKET_CONTROLS if name in frame.columns},
        league_column=league_column,
        leg_column=leg_column,
        league_levels=leagues,
        leg_levels=legs,
        league_reference=leagues[0] if leagues else None,
        leg_reference=legs[0] if legs else None,
    )


@dataclass(frozen=True)
class _Standardizer:
    """Training-window mean/std of every oriented factor and numeric control."""

    mean: dict[str, float]
    std: dict[str, float]

    def as_dict(self) -> dict[str, Any]:
        return {
            "factors": {
                fid: {
                    "mean": self.mean[fid],
                    "std": self.std[fid],
                    "higher_is_better": FACTOR_ORIENTATION[fid] > 0,
                }
                for fid in CORE_18_FACTORS
            },
            "controls": {
                name: {"mean": self.mean[name], "std": self.std[name]}
                for name in MARKET_CONTROLS
                if name in self.mean
            },
        }


def _oriented(value: float, fid: str) -> float:
    return value * FACTOR_ORIENTATION[fid]


def _fit_standardizer(rows: Sequence[Mapping[str, Any]], spec: _Spec) -> _Standardizer:
    mean: dict[str, float] = {}
    std: dict[str, float] = {}

    for fid in CORE_18_FACTORS:
        column = spec.factor_columns[fid]
        if spec.factor_direct_z[fid]:
            mean[fid] = 0.0
            std[fid] = 1.0
            continue
        values = np.asarray(
            [v for v in (_finite(row.get(column)) for row in rows) if v is not None],
            dtype=float,
        )
        oriented = np.asarray([_oriented(float(v), fid) for v in values], dtype=float)
        mean[fid] = float(oriented.mean()) if oriented.size else 0.0
        deviation = float(oriented.std(ddof=0)) if oriented.size else 0.0
        std[fid] = deviation if deviation > 1e-12 else 1.0

    for name, column in spec.control_columns.items():
        if name in BINARY_CONTROLS:
            mean[name] = 0.0
            std[name] = 1.0
            continue
        values = np.asarray(
            [v for v in (_finite(row.get(column)) for row in rows) if v is not None],
            dtype=float,
        )
        mean[name] = float(values.mean()) if values.size else 0.0
        deviation = float(values.std(ddof=0)) if values.size else 0.0
        std[name] = deviation if deviation > 1e-12 else 1.0

    return _Standardizer(mean=mean, std=std)


@dataclass
class _Design:
    X: np.ndarray
    y: np.ndarray
    w: np.ndarray
    wallet: list[str]
    imputed_cells: int


def _design(
    rows: Sequence[Mapping[str, Any]],
    spec: _Spec,
    standardizer: _Standardizer,
    *,
    target_key: str,
    weight_column: str | None,
) -> _Design:
    names = spec.feature_names
    matrix = np.zeros((len(rows), len(names)), dtype=float)
    matrix[:, 0] = 1.0

    imputed = 0
    column_index = 1
    for fid in CORE_18_FACTORS:
        source = spec.factor_columns[fid]
        for row_index, row in enumerate(rows):
            raw = _finite(row.get(source))
            if raw is None:
                imputed += 1
                matrix[row_index, column_index] = 0.0
                continue
            if not spec.factor_pre_oriented[fid]:
                raw = _oriented(raw, fid)
            matrix[row_index, column_index] = (raw - standardizer.mean[fid]) / standardizer.std[fid]
        column_index += 1

    for name in spec.control_columns:
        source = spec.control_columns[name]
        for row_index, row in enumerate(rows):
            raw = _finite(row.get(source))
            if raw is None:
                imputed += 1
                matrix[row_index, column_index] = 0.0
            elif name in BINARY_CONTROLS:
                matrix[row_index, column_index] = 1.0 if raw else 0.0
            else:
                matrix[row_index, column_index] = (
                    raw - standardizer.mean[name]
                ) / standardizer.std[name]
        column_index += 1

    if spec.league_column is not None and spec.league_reference is not None:
        for level in spec.league_levels:
            if level == spec.league_reference:
                continue
            for row_index, row in enumerate(rows):
                value = row.get(spec.league_column)
                matrix[row_index, column_index] = (
                    1.0 if value is not None and str(value) == level else 0.0
                )
            column_index += 1

    if spec.leg_column is not None and spec.leg_reference is not None:
        for level in spec.leg_levels:
            if level == spec.leg_reference:
                continue
            for row_index, row in enumerate(rows):
                value = row.get(spec.leg_column)
                matrix[row_index, column_index] = (
                    1.0 if value is not None and str(value) == level else 0.0
                )
            column_index += 1

    y = np.asarray([float(row[target_key]) for row in rows], dtype=float)
    if weight_column is None:
        weights = np.ones(len(rows), dtype=float)
    else:
        weights_list: list[float] = []
        for row in rows:
            value = row.get(weight_column)
            # An explicit 0.0 must stay 0.0 (and then fail the positivity
            # check); only a missing weight defaults to 1.0.
            weights_list.append(1.0 if value is None else float(value))
        weights = np.asarray(weights_list, dtype=float)
        if np.any(weights <= 0.0) or not np.all(np.isfinite(weights)):
            raise FactorRegressionError(
                f"{weight_column} must be strictly positive and finite on every fitted row"
            )

    return _Design(
        X=matrix,
        y=y,
        w=weights,
        wallet=[str(row.get("__wallet__", "")) for row in rows],
        imputed_cells=imputed,
    )


# ---------------------------------------------------------------------------
# estimation
# ---------------------------------------------------------------------------


@dataclass
class _Fit:
    beta: np.ndarray
    covariance: np.ndarray | None
    feature_names: list[str]
    penalty_hessian: np.ndarray
    design: _Design


def _penalty_diagonal(spec: _Spec, l2_alpha: float) -> np.ndarray:
    penalty = np.zeros(len(spec.feature_names), dtype=float)
    penalty[spec.factor_slice] = max(0.0, float(l2_alpha))
    return penalty


def _coordinate_descent(
    X: np.ndarray,
    y: np.ndarray,
    penalty_hessian: np.ndarray,
    penalty_l1: np.ndarray,
    *,
    max_iter: int = 2000,
    tolerance: float = 1e-9,
) -> np.ndarray:
    beta = np.zeros(X.shape[1], dtype=float)
    residual = y.copy()
    squared = np.einsum("ij,ij->j", X, X)
    for _ in range(max_iter):
        largest = 0.0
        for j in range(X.shape[1]):
            if squared[j] <= 1e-12:
                continue
            column = X[:, j]
            gradient = float(column @ residual) + beta[j] * squared[j]
            if penalty_l1[j] > 0.0:
                updated = _soft_threshold(gradient, penalty_l1[j]) / (
                    squared[j] + penalty_hessian[j]
                )
            else:
                updated = gradient / (squared[j] + penalty_hessian[j])
            delta = updated - beta[j]
            if delta != 0.0:
                residual -= delta * column
                beta[j] = updated
                largest = max(largest, abs(delta))
        if largest < tolerance:
            break
    return beta


def _estimate(
    rows: Sequence[Mapping[str, Any]],
    spec: _Spec,
    standardizer: _Standardizer,
    *,
    target_key: str,
    weight_column: str | None,
    l2_alpha: float,
    l1_ratio: float,
    covariance: str,
) -> _Fit:
    design = _design(
        rows, spec, standardizer, target_key=target_key, weight_column=weight_column
    )
    n_obs, n_features = design.X.shape
    if n_obs < n_features:
        raise FactorRegressionError(
            f"need at least {n_features} observations to estimate {n_features} "
            f"coefficients, got {n_obs}"
        )

    root_w = np.sqrt(design.w)
    Xs = design.X * root_w[:, None]
    ys = design.y * root_w

    penalty_hessian = _penalty_diagonal(spec, l2_alpha)
    penalty_l1 = np.zeros_like(penalty_hessian)
    if l1_ratio > 0.0:
        penalty_l1[spec.factor_slice] = max(0.0, l2_alpha * l1_ratio)
        penalty_hessian[spec.factor_slice] = max(0.0, l2_alpha * (1.0 - l1_ratio))

    if np.any(penalty_l1 > 0.0):
        beta = _coordinate_descent(Xs, ys, penalty_hessian, penalty_l1)
    else:
        bread = Xs.T @ Xs + np.diag(penalty_hessian)
        rhs = Xs.T @ ys
        try:
            beta = np.linalg.solve(bread, rhs)
        except np.linalg.LinAlgError:
            beta = np.linalg.lstsq(bread, rhs, rcond=None)[0]

    covariance_matrix: np.ndarray | None = None
    dof = max(1, n_obs - n_features)
    if covariance in {"hc1", "cluster"}:
        bread = Xs.T @ Xs + np.diag(penalty_hessian)
        try:
            bread_inverse = np.linalg.inv(bread)
        except np.linalg.LinAlgError:
            bread_inverse = np.linalg.pinv(bread)
        residual = ys - Xs @ beta
        if covariance == "cluster":
            groups: dict[str, list[int]] = {}
            for index, wallet in enumerate(design.wallet):
                groups.setdefault(wallet, []).append(index)
            meat = np.zeros_like(bread)
            for indices in groups.values():
                block = Xs[indices, :].T @ residual[indices]
                meat += np.outer(block, block)
            n_groups = max(1, len(groups))
            scale = n_groups / (n_groups - 1) * (n_obs - 1) / dof if n_groups > 1 else 1.0
        else:
            meat = Xs.T @ (Xs * (residual**2)[:, None])
            scale = n_obs / dof
        covariance_matrix = bread_inverse @ meat @ bread_inverse * scale

    return _Fit(
        beta=beta,
        covariance=covariance_matrix,
        feature_names=spec.feature_names,
        penalty_hessian=penalty_hessian,
        design=design,
    )


def _predict(
    rows: Sequence[Mapping[str, Any]],
    spec: _Spec,
    standardizer: _Standardizer,
    beta: np.ndarray,
    *,
    target_key: str,
    weight_column: str | None,
) -> np.ndarray:
    design = _design(
        rows, spec, standardizer, target_key=target_key, weight_column=weight_column
    )
    return design.X @ beta


def _metrics(
    y: np.ndarray,
    prediction: np.ndarray,
    wallets: Sequence[str],
    markets: Sequence[str],
    *,
    decile: float = 0.1,
) -> dict[str, Any]:
    n_obs = int(y.size)
    if n_obs == 0:
        return {
            "n_obs": 0,
            "n_traders": 0,
            "n_markets": 0,
            "r2": None,
            "ic_spearman": None,
            "top_decile_spread": None,
            "hit_rate": None,
        }

    residual_sum = float(np.sum((y - prediction) ** 2))
    total_sum = float(np.sum((y - float(np.mean(y))) ** 2))
    r2 = 1.0 - residual_sum / total_sum if total_sum > 1e-15 else None

    spread: float | None = None
    if n_obs >= 2:
        count = max(1, int(round(n_obs * decile)))
        order = np.argsort(prediction, kind="stable")
        spread = float(np.mean(y[order[-count:]]) - np.mean(y[order[:count]]))

    # Share of observations whose side of the cross-sectional median agrees
    # between the prediction and the realised outcome.
    hit_rate: float | None = None
    if n_obs >= 2:
        prediction_high = prediction >= float(np.median(prediction))
        realised_high = y >= float(np.median(y))
        hit_rate = float(np.mean(prediction_high == realised_high))

    return {
        "n_obs": n_obs,
        "n_traders": len({wallet for wallet in wallets if wallet}),
        "n_markets": len({market for market in markets if market}),
        "r2": None if r2 is None else float(r2),
        "ic_spearman": _spearman(prediction, y),
        "top_decile_spread": spread,
        "hit_rate": hit_rate,
    }


# ---------------------------------------------------------------------------
# target construction
# ---------------------------------------------------------------------------


def _target_candidates(name: str) -> tuple[str, ...]:
    """Forward-target column names, most explicit first.

    ``markout_6h`` is both a factor id and a target id, so the plain name is
    only used when it is not one of the factor source columns (see
    :func:`_target_value`).  Preferring ``future_*`` / ``target_*`` / ``y_*``
    keeps the direction of time unambiguous.
    """

    return (f"future_{name}", f"target_{name}", f"y_{name}", name)


def _resolved_target(row: Mapping[str, Any], name: str, blocked: frozenset[str]) -> float | None:
    for candidate in _target_candidates(name):
        if candidate in blocked or candidate not in row:
            continue
        value = _finite(row.get(candidate))
        if value is not None:
            return value
    return None


def _target_value(
    row: Mapping[str, Any], target: str, blocked: frozenset[str]
) -> float | None:
    if target != "composite":
        return _resolved_target(row, target, blocked)

    available = [
        (name, weight)
        for name, weight in COMPOSITE_TARGET_WEIGHTS.items()
        if _resolved_target(row, name, blocked) is not None
    ]
    if not available:
        return None
    total = sum(weight for _, weight in available)
    return sum(
        (_resolved_target(row, name, blocked) or 0.0) * weight for name, weight in available
    ) / total


def _composite_components(
    rows: Sequence[Mapping[str, Any]], blocked: frozenset[str]
) -> list[str]:
    used: list[str] = []
    for name in COMPOSITE_TARGET_WEIGHTS:
        if any(_resolved_target(row, name, blocked) is not None for row in rows):
            used.append(name)
    return used


# ---------------------------------------------------------------------------
# public API: fit
# ---------------------------------------------------------------------------


def fit_factor_regression(
    panel: Any,
    *,
    target: str = "composite",
    l2_alpha: float = 1.0,
    l1_ratio: float = 0.0,
    covariance: str = "hc1",
    train_end_ts: Any = None,
    holdout_start_ts: Any = None,
    holdout_end_ts: Any = None,
    n_folds: int = 3,
    min_train_obs: int = 12,
    weight_column: str | None = None,
    settlement_column: str | None = None,
) -> dict[str, Any]:
    """Fit the point-in-time panel and return factor weights plus metrics.

    Parameters
    ----------
    panel
        Rows of the form ``{wallet, condition_id, resolved_ts, <18 factors>,
        <target columns>, <controls>, league, leg}``.  ``<factor>_z`` columns
        win over raw factors.  A polars DataFrame or a sequence of mappings is
        accepted; nothing is read from disk.
    target
        ``net_return``, ``clv``, ``markout_6h`` or ``composite``.  The first
        three fall back to ``future_<target>`` / ``target_<target>`` if the
        plain column is absent.  ``composite`` renormalizes its 0.5/0.3/0.2
        weights over whichever components a row actually carries.
    l2_alpha, l1_ratio
        Ridge strength on the factor block and the elastic-net L1 share.
        ``l1_ratio == 0`` uses the closed-form ridge solve; otherwise the
        factor coefficients are soft-thresholded by coordinate descent.
    covariance
        ``hc1`` (default), ``cluster`` (clustered by wallet) or ``none``.
    train_end_ts, holdout_start_ts, holdout_end_ts
        Override the frozen calendar split (useful for fixtures whose
        timestamps sit outside 2026).
    n_folds
        Expanding walk-forward folds inside the training window.
    min_train_obs
        Refuse a fold or a final fit with fewer observations than this.
    weight_column
        Optional strictly positive observation weight (e.g. notional).
    settlement_column
        Column holding the realized token settlement; when present, a null
        value marks the observation right-censored.
    """

    if target not in TARGET_CHOICES:
        raise FactorRegressionError(
            f"target must be one of {', '.join(TARGET_CHOICES)}; got {target!r}"
        )
    if not 0.0 <= l1_ratio <= 1.0:
        raise FactorRegressionError(f"l1_ratio must lie in [0, 1]; got {l1_ratio!r}")
    if l2_alpha < 0.0:
        raise FactorRegressionError(f"l2_alpha must be >= 0; got {l2_alpha!r}")
    if covariance not in {"hc1", "cluster", "none"}:
        raise FactorRegressionError(
            f"covariance must be 'hc1', 'cluster' or 'none'; got {covariance!r}"
        )
    if n_folds < 0:
        raise FactorRegressionError(f"n_folds must be >= 0; got {n_folds!r}")

    frame = _as_frame(panel, what="panel")
    if frame.height == 0:
        raise FactorRegressionError("panel is empty; there is nothing to estimate")

    timestamp_column = _find_column(frame, _TIMESTAMP_COLUMNS)
    if timestamp_column is None:
        raise FactorRegressionError(
            "panel is missing a timestamp column; expected one of "
            + ", ".join(_TIMESTAMP_COLUMNS)
        )
    wallet_column = _find_column(frame, _WALLET_COLUMNS)
    if wallet_column is None:
        raise FactorRegressionError(
            "panel is missing a wallet column; expected one of " + ", ".join(_WALLET_COLUMNS)
        )
    market_column = _find_column(frame, _MARKET_COLUMNS)
    settlement = settlement_column or _find_column(frame, _SETTLEMENT_COLUMNS)

    spec = _resolve_spec(frame)

    train_end = (
        _to_utc(train_end_ts, column="train_end_ts")
        if train_end_ts is not None
        else _to_utc(TRAIN_END_UTC, column="TRAIN_END_UTC")
    )
    holdout_start = (
        _to_utc(holdout_start_ts, column="holdout_start_ts")
        if holdout_start_ts is not None
        else _to_utc(HOLDOUT_START_UTC, column="HOLDOUT_START_UTC")
    )
    holdout_end = (
        _to_utc(holdout_end_ts, column="holdout_end_ts")
        if holdout_end_ts is not None
        else _to_utc(HOLDOUT_END_UTC, column="HOLDOUT_END_UTC")
    )
    if holdout_end < train_end:
        raise FactorRegressionError(
            f"holdout_end_ts {_iso(holdout_end)} is before train_end_ts {_iso(train_end)}"
        )

    rows: list[dict[str, Any]] = []
    right_censored = 0
    missing_target = 0
    blocked = frozenset(spec.factor_columns.values())
    for raw in frame.iter_rows(named=True):
        ts = _to_utc(raw.get(timestamp_column), column=timestamp_column)
        if ts > holdout_end:
            right_censored += 1
            continue
        if settlement is not None and _finite(raw.get(settlement)) is None:
            right_censored += 1
            continue
        value = _target_value(raw, target, blocked)
        if value is None:
            missing_target += 1
            continue
        row = dict(raw)
        row["__wallet__"] = str(raw.get(wallet_column) or "")
        row["__market__"] = str(raw.get(market_column) or "") if market_column else ""
        row["__ts__"] = ts
        row["__target__"] = value
        rows.append(row)

    if not rows:
        raise FactorRegressionError(
            "no row survived censoring and target construction; check resolved_ts, "
            "token_settlement and the target columns"
        )

    rows.sort(key=lambda item: item["__ts__"])
    train_rows = [row for row in rows if row["__ts__"] <= train_end]
    holdout_rows = [
        row
        for row in rows
        if holdout_start <= row["__ts__"] <= holdout_end and row["__ts__"] > train_end
    ]
    split_mode = "calendar_walk_forward"
    split_note = (
        "train: resolved_ts <= train_end; holdout: holdout_start <= resolved_ts <= holdout_end"
    )
    if len(train_rows) < min_train_obs or len(holdout_rows) < 2:
        split_mode = "chronological_fallback"
        cut = (
            min(max(1, int(round(len(rows) * 0.7))), len(rows) - 1)
            if len(rows) > 1
            else len(rows)
        )
        train_rows = rows[:cut]
        holdout_rows = rows[cut:]
        train_end = train_rows[-1]["__ts__"]
        holdout_start = holdout_rows[0]["__ts__"] if holdout_rows else train_end
        holdout_end = holdout_rows[-1]["__ts__"] if holdout_rows else train_end
        split_note = (
            "no usable calendar split; rows ordered by resolved_ts and cut 70/30 chronologically"
        )

    if len(train_rows) < min_train_obs:
        raise FactorRegressionError(
            f"only {len(train_rows)} training observations survive; need at least "
            f"{min_train_obs} to estimate the panel"
        )

    standardizer = _fit_standardizer(train_rows, spec)
    fit = _estimate(
        train_rows,
        spec,
        standardizer,
        target_key="__target__",
        weight_column=weight_column,
        l2_alpha=l2_alpha,
        l1_ratio=l1_ratio,
        covariance=covariance,
    )

    train_prediction = fit.design.X @ fit.beta
    train_metrics = _metrics(
        fit.design.y,
        train_prediction,
        [row["__wallet__"] for row in train_rows],
        [row["__market__"] for row in train_rows],
    )

    if holdout_rows:
        holdout_prediction = _predict(
            holdout_rows,
            spec,
            standardizer,
            fit.beta,
            target_key="__target__",
            weight_column=weight_column,
        )
        holdout_metrics = _metrics(
            np.asarray([row["__target__"] for row in holdout_rows], dtype=float),
            holdout_prediction,
            [row["__wallet__"] for row in holdout_rows],
            [row["__market__"] for row in holdout_rows],
        )
    else:
        holdout_metrics = _metrics(
            np.asarray([], dtype=float), np.asarray([], dtype=float), [], []
        )

    folds: list[dict[str, Any]] = []
    if n_folds > 0 and len(train_rows) >= min_train_obs + n_folds:
        boundaries = np.linspace(0, len(train_rows), n_folds + 2, dtype=int)
        for fold_index in range(1, n_folds + 1):
            fold_train = train_rows[: boundaries[fold_index]]
            fold_test = train_rows[boundaries[fold_index] : boundaries[fold_index + 1]]
            if len(fold_train) < min_train_obs or not fold_test:
                continue
            fold_standardizer = _fit_standardizer(fold_train, spec)
            try:
                fold_fit = _estimate(
                    fold_train,
                    spec,
                    fold_standardizer,
                    target_key="__target__",
                    weight_column=weight_column,
                    l2_alpha=l2_alpha,
                    l1_ratio=l1_ratio,
                    covariance="none",
                )
            except FactorRegressionError:
                continue
            prediction = _predict(
                fold_test,
                spec,
                fold_standardizer,
                fold_fit.beta,
                target_key="__target__",
                weight_column=weight_column,
            )
            fold_metric = _metrics(
                np.asarray([row["__target__"] for row in fold_test], dtype=float),
                prediction,
                [row["__wallet__"] for row in fold_test],
                [row["__market__"] for row in fold_test],
            )
            folds.append(
                {
                    "fold": fold_index,
                    "train_n": len(fold_train),
                    "test_n": len(fold_test),
                    "train_start_ts": _iso(fold_train[0]["__ts__"]),
                    "test_start_ts": _iso(fold_test[0]["__ts__"]),
                    "test_end_ts": _iso(fold_test[-1]["__ts__"]),
                    **fold_metric,
                }
            )

    standard_errors = (
        np.sqrt(np.clip(np.diag(fit.covariance), 0.0, None))
        if fit.covariance is not None
        else np.full(fit.beta.size, np.nan)
    )

    factor_output: list[dict[str, Any]] = []
    absolute_beta = np.abs(fit.beta[spec.factor_slice])
    total_absolute = float(np.sum(absolute_beta))
    for offset, fid in enumerate(CORE_18_FACTORS):
        index = spec.factor_slice.start + offset
        beta = float(fit.beta[index])
        raw_se = float(standard_errors[index])
        se = raw_se if math.isfinite(raw_se) else None
        t_stat = beta / se if se not in (None, 0.0) else None
        factor_output.append(
            {
                "factor_id": fid,
                "label": FACTOR_LABELS[fid],
                "group": FACTOR_GROUP[fid],
                "beta": beta,
                "se": se,
                "t_stat": t_stat,
                "p_value_approx": _p_value(t_stat),
                "normalized_weight_pct": (
                    float(absolute_beta[offset] / total_absolute * 100.0)
                    if total_absolute > 0.0
                    else 0.0
                ),
                "source_column": spec.factor_columns[fid],
            }
        )

    control_output: list[dict[str, Any]] = []
    for name in spec.control_columns:
        index = fit.feature_names.index(f"control:{name}")
        beta = float(fit.beta[index])
        raw_se = float(standard_errors[index])
        se = raw_se if math.isfinite(raw_se) else None
        t_stat = beta / se if se not in (None, 0.0) else None
        control_output.append(
            {
                "name": name,
                "coefficient": beta,
                "se": se,
                "t_stat": t_stat,
                "p_value_approx": _p_value(t_stat),
            }
        )

    fixed_effects: dict[str, Any] = {
        "league": {
            "reference": spec.league_reference,
            "coefficients": {
                level: float(fit.beta[fit.feature_names.index(f"league:{level}")])
                for level in spec.league_levels
                if level != spec.league_reference
            },
        },
        "leg": {
            "reference": spec.leg_reference,
            "coefficients": {
                level: float(fit.beta[fit.feature_names.index(f"leg:{level}")])
                for level in spec.leg_levels
                if level != spec.leg_reference
            },
        },
    }

    warnings: list[str] = []
    if split_mode == "chronological_fallback":
        warnings.append(
            "calendar split produced fewer than "
            f"{min_train_obs} training rows or two holdout rows; fell back to a 70/30 "
            "chronological cut"
        )
    if len(folds) < n_folds:
        warnings.append(
            f"only {len(folds)} of {n_folds} walk-forward folds had enough observations"
        )
    if right_censored:
        warnings.append(
            f"{right_censored} right-censored observation(s) (after holdout end or without "
            "a settlement) were excluded from the fit"
        )
    if fit.design.imputed_cells:
        warnings.append(
            f"{fit.design.imputed_cells} missing factor/control cell(s) were set to the "
            "training mean (0 after standardization)"
        )
    if spec.league_column is None:
        warnings.append("panel has no league column; league fixed effects were omitted")
    if spec.leg_column is None:
        warnings.append("panel has no leg column; leg fixed effects were omitted")

    fixed_effects_flat: dict[str, float] = {
        f"league:{level}": value
        for level, value in fixed_effects["league"]["coefficients"].items()
    }
    fixed_effects_flat.update(
        {
            f"leg:{level}": value
            for level, value in fixed_effects["leg"]["coefficients"].items()
        }
    )

    estimator_name = "elastic_net" if l1_ratio > 0.0 else "ridge"

    return {
        "model": "panel_elasticnet" if l1_ratio > 0.0 else "panel_ridge",
        # ``estimator`` is the display name the frontend reads; the full
        # configuration lives beside it under ``estimator_config``.
        "estimator": estimator_name,
        "estimator_config": {
            "l2_alpha": float(l2_alpha),
            "l1_ratio": float(l1_ratio),
            "covariance": covariance,
            "penalty": {
                "factors": float(l2_alpha),
                "controls": 0.0,
                "fixed_effects": 0.0,
                "intercept": 0.0,
            },
        },
        "l2_alpha": float(l2_alpha),
        "l1_ratio": float(l1_ratio),
        "target": target,
        "target_components": (
            _composite_components(rows, blocked) if target == "composite" else [target]
        ),
        "split_mode": split_mode,
        "split_note": split_note,
        "train_start_ts": _iso(train_rows[0]["__ts__"]),
        "train_end_ts": _iso(train_end),
        "holdout_start_ts": _iso(holdout_start),
        "holdout_end_ts": _iso(holdout_end),
        "train_window": {
            "start_utc": _iso(train_rows[0]["__ts__"]),
            "end_utc": _iso(train_end),
        },
        "holdout_window": {
            "start_utc": _iso(holdout_start),
            "end_utc": _iso(holdout_end),
        },
        "n_obs": len(rows),
        "n_train_obs": len(train_rows),
        "n_holdout_obs": len(holdout_rows),
        "right_censored_excluded_count": right_censored,
        "missing_target_excluded_count": missing_target,
        "factor_imputed_cells": fit.design.imputed_cells,
        "intercept": float(fit.beta[0]),
        "factors": factor_output,
        "coefficients": factor_output,
        "controls": control_output,
        "fixed_effects": fixed_effects,
        "fixed_effects_detail": fixed_effects,
        "fixed_effects_flat": fixed_effects_flat,
        "train_metrics": train_metrics,
        "holdout_metrics": holdout_metrics,
        "walk_forward": {"n_folds": n_folds, "folds": folds},
        "standardization": standardizer.as_dict(),
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# public API: scores and consensus
# ---------------------------------------------------------------------------


def _fill_direction(row: Mapping[str, Any]) -> float | None:
    """+1 long YES / short NO, -1 long NO / short YES."""
    direction = str(row.get("direction") or row.get("side") or "").strip().upper()
    token = str(row.get("token_symbol") or row.get("token") or "YES").strip().upper()
    if direction not in {"BUY", "SELL"} or token not in {"YES", "NO"}:
        return None
    long_yes = (direction == "BUY" and token == "YES") or (
        direction == "SELL" and token == "NO"
    )
    return 1.0 if long_yes else -1.0


def score_traders_and_consensus(
    panel: Any,
    fit: Mapping[str, Any],
    *,
    fills: Any = None,
    as_of_ts: Any = None,
    recent_window_hours: float = 168.0,
    sample_size_saturation: float = 30.0,
    recency_halflife_days: float = 45.0,
    consensus_baseline: float = 0.5,
) -> dict[str, Any]:
    """Turn a fitted panel into trader skill scores and market consensus.

    Model 1 (per wallet) uses that wallet's most recent observation at or
    before ``as_of_ts``::

        alpha_hat = sum_k beta_k F[i,k]
        C         = n/(n+30) * exp(-days_since_last_trade/45) * completeness
        weight    = max(0, alpha_hat) * C / sum_j max(0, alpha_hat_j) * C_j

    ``alpha_hat`` is the excess skill score: the intercept is deliberately not
    added (the brief allows either; the excess form is what ranks wallets
    against each other).  A negative estimate never flips a wallet into a
    counter-indicator: its weight is exactly ``0.0``.

    Model 2 (per market/token) blends the weights with each trader's net
    directional position in the recent fills::

        skill_weighted_prob = baseline + (1 - baseline) * sum_i w_i * s_i
        consensus_edge      = skill_weighted_prob - market_price_yes
        disagreement_index  = sqrt(sum_i w_i (s_i - sum_j w_j s_j)^2)

    where ``s_i`` is ``+1`` for a net long-YES / short-NO position and ``-1``
    for the reverse, and ``w_i`` is renormalized over the wallets active in
    that market.  ``raw_crowd_prob`` is the unweighted notional-weighted mean
    YES price over the same window.
    """

    frame = _as_frame(panel, what="panel")
    if frame.height == 0:
        raise FactorRegressionError("panel is empty; there is no trader to score")

    timestamp_column = _find_column(frame, _TIMESTAMP_COLUMNS)
    wallet_column = _find_column(frame, _WALLET_COLUMNS)
    if timestamp_column is None or wallet_column is None:
        raise FactorRegressionError(
            "panel must carry a wallet column and a timestamp column to score traders"
        )

    if as_of_ts is None:
        as_of = max(
            _to_utc(value, column=timestamp_column)
            for value in frame[timestamp_column].to_list()
            if value is not None
        )
    else:
        as_of = _to_utc(as_of_ts, column="as_of_ts")

    beta_by_factor = {
        str(item.get("factor_id")): float(item.get("beta") or 0.0)
        for item in fit.get("factors", [])
    }
    if not beta_by_factor:
        raise FactorRegressionError(
            "fit must carry a 'factors' list with factor_id/beta entries"
        )
    missing_betas = [fid for fid in CORE_18_FACTORS if fid not in beta_by_factor]
    if missing_betas:
        raise FactorRegressionError(
            "fit is missing coefficients for " + ", ".join(missing_betas)
        )

    factor_stats = (fit.get("standardization") or {}).get("factors") or {}
    spec = _resolve_spec(frame)

    sample_size_column = _find_column(frame, _SAMPLE_SIZE_COLUMNS)
    last_trade_column = _find_column(frame, _LAST_TRADE_COLUMNS)

    latest: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for raw in frame.iter_rows(named=True):
        ts = _to_utc(raw.get(timestamp_column), column=timestamp_column)
        if ts > as_of:
            continue
        wallet = str(raw.get(wallet_column) or "")
        if not wallet:
            continue
        counts[wallet] = counts.get(wallet, 0) + 1
        current = latest.get(wallet)
        if current is None or ts > current["__ts__"]:
            latest[wallet] = {**raw, "__ts__": ts}

    if not latest:
        raise FactorRegressionError(f"no observation at or before as_of_ts {_iso(as_of)}")

    traders: list[dict[str, Any]] = []
    for wallet in sorted(latest):
        row = latest[wallet]
        contributions: list[tuple[str, float]] = []
        complete = 0
        for fid in CORE_18_FACTORS:
            present = _finite(row.get(spec.factor_columns[fid]))
            if present is not None:
                complete += 1
            stats = factor_stats.get(fid) or {}
            mean = float(stats.get("mean") or 0.0)
            std = float(stats.get("std") or 1.0)
            if std <= 0.0:
                std = 1.0
            if present is None:
                standardized = 0.0
            else:
                if not spec.factor_pre_oriented[fid]:
                    present = _oriented(present, fid)
                standardized = (present - mean) / std
            contributions.append((fid, beta_by_factor[fid] * standardized))

        predicted_alpha = float(sum(value for _, value in contributions))
        completeness = complete / len(CORE_18_FACTORS)

        sample_size = counts.get(wallet, 0)
        if sample_size_column is not None:
            stored = _finite(row.get(sample_size_column))
            if stored is not None and stored > 0:
                sample_size = int(stored)

        last_trade = row.get(last_trade_column) if last_trade_column else None
        last_trade_ts = (
            _to_utc(last_trade, column=str(last_trade_column))
            if last_trade is not None
            else row["__ts__"]
        )
        days_since = max(0.0, (as_of - last_trade_ts).total_seconds() / 86400.0)
        recency = (
            math.exp(-days_since / recency_halflife_days)
            if recency_halflife_days > 0.0
            else 1.0
        )
        sample_term = (
            sample_size / (sample_size + sample_size_saturation)
            if sample_size + sample_size_saturation > 0.0
            else 0.0
        )
        confidence = max(0.0, min(1.0, sample_term * recency * completeness))
        composite = max(0.0, predicted_alpha) * confidence

        top_factors = [
            {"factor_id": fid, "contribution": value}
            for fid, value in sorted(contributions, key=lambda item: abs(item[1]), reverse=True)
            if value != 0.0
        ][:3]

        traders.append(
            {
                "wallet": wallet,
                "as_of_ts": _iso(row["__ts__"]),
                "predicted_alpha": predicted_alpha,
                "confidence_score": confidence,
                "confidence_components": {
                    "sample_size": sample_size,
                    "sample_size_term": sample_term,
                    "recency_term": recency,
                    "days_since_last_trade": days_since,
                    "factor_completeness": completeness,
                },
                "composite_skill_score": composite,
                "normalized_weight": 0.0,
                "top_factors": top_factors,
            }
        )

    total_weight = sum(item["composite_skill_score"] for item in traders)
    for item in traders:
        item["normalized_weight"] = (
            float(item["composite_skill_score"] / total_weight) if total_weight > 0.0 else 0.0
        )
    weight_by_wallet = {item["wallet"]: item["normalized_weight"] for item in traders}

    if fills is None:
        if "price_yes" in frame.columns and (
            "notional_usd" in frame.columns or "usd_amount" in frame.columns
        ):
            fill_frame = frame
        else:
            raise FactorRegressionError(
                "market consensus needs fills (wallet, condition_id, direction, "
                "token_symbol, price_yes, notional_usd, ts) or panel rows carrying "
                "price_yes and notional_usd"
            )
    else:
        fill_frame = _as_frame(fills, what="fills")

    fill_rows = list(fill_frame.iter_rows(named=True)) if fill_frame.height else []
    fill_ts_column = _find_column(fill_frame, _TIMESTAMP_COLUMNS)
    fill_wallet_column = _find_column(fill_frame, _WALLET_COLUMNS)
    fill_market_column = _find_column(fill_frame, _MARKET_COLUMNS)
    if fill_rows and (
        fill_ts_column is None or fill_wallet_column is None or fill_market_column is None
    ):
        raise FactorRegressionError(
            "fills must carry a timestamp, a wallet and a condition_id/market column; "
            "expected timestamp columns " + ", ".join(_TIMESTAMP_COLUMNS)
        )

    window_start = as_of - timedelta(hours=float(recent_window_hours))
    market_rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for raw in fill_rows:
        ts = _to_utc(raw.get(fill_ts_column), column=str(fill_ts_column))
        if ts > as_of or ts < window_start:
            continue
        market = str(raw.get(fill_market_column) or "")
        if not market:
            continue
        token = str(raw.get("token_symbol") or raw.get("token") or "YES").strip().upper()
        notional = _finite(raw.get("notional_usd"))
        if notional is None:
            notional = _finite(raw.get("usd_amount"))
        market_rows.setdefault((market, token), []).append(
            {
                "wallet": str(raw.get(fill_wallet_column) or ""),
                "ts": ts,
                "direction": _fill_direction(raw),
                "price_yes": _finite(raw.get("price_yes")),
                "notional": notional,
                "market_price_yes": _finite(raw.get("market_price_yes")),
            }
        )

    consensus: list[dict[str, Any]] = []
    for (market, token), entries in sorted(market_rows.items()):
        price_entries = [entry for entry in entries if entry["price_yes"] is not None]
        if not price_entries:
            continue

        notional_total = sum(entry["notional"] or 0.0 for entry in entries)
        if notional_total > 0.0:
            raw_crowd_prob = float(
                sum(
                    (entry["price_yes"] or 0.0) * (entry["notional"] or 0.0)
                    for entry in price_entries
                )
                / notional_total
            )
        else:
            raw_crowd_prob = float(
                sum(entry["price_yes"] or 0.0 for entry in price_entries) / len(price_entries)
            )

        latest_entry = max(price_entries, key=lambda entry: entry["ts"])
        market_price_yes = (
            latest_entry["market_price_yes"]
            if latest_entry["market_price_yes"] is not None
            else latest_entry["price_yes"]
        )

        positions: dict[str, float] = {}
        for entry in entries:
            if entry["direction"] is None:
                continue
            positions[entry["wallet"]] = positions.get(entry["wallet"], 0.0) + (
                (entry["notional"] or 0.0) * entry["direction"]
            )

        participants = {
            wallet: weight_by_wallet[wallet]
            for wallet in positions
            if weight_by_wallet.get(wallet, 0.0) > 0.0 and positions[wallet] != 0.0
        }
        participant_total = sum(participants.values())

        if participant_total > 0.0:
            participant_weights = {
                wallet: weight / participant_total for wallet, weight in participants.items()
            }
            weighted_position = sum(
                participant_weights[wallet] * math.copysign(1.0, positions[wallet])
                for wallet in participant_weights
            )
            skill_weighted_prob: float | None = (
                consensus_baseline + (1.0 - consensus_baseline) * weighted_position
            )
            disagreement: float | None = math.sqrt(
                sum(
                    participant_weights[wallet]
                    * (math.copysign(1.0, positions[wallet]) - weighted_position) ** 2
                    for wallet in participant_weights
                )
            )
            participant_count = len(participant_weights)
        else:
            skill_weighted_prob = None
            disagreement = None
            participant_count = 0

        consensus.append(
            {
                "condition_id": market,
                "token_symbol": token,
                "raw_crowd_prob": raw_crowd_prob,
                "skill_weighted_prob": skill_weighted_prob,
                "market_price_yes": market_price_yes,
                "consensus_edge": (
                    None
                    if skill_weighted_prob is None or market_price_yes is None
                    else skill_weighted_prob - market_price_yes
                ),
                "disagreement_index": disagreement,
                "participating_top_traders": participant_count,
                "n_fills": len(entries),
                "notional_usd": float(notional_total),
            }
        )

    return {
        "as_of_ts": _iso(as_of),
        "recent_window_hours": float(recent_window_hours),
        "includes_intercept": False,
        "trader_scores": traders,
        "market_consensus": consensus,
        "summary": {
            "n_traders": len(traders),
            "n_weighted_traders": sum(1 for item in traders if item["normalized_weight"] > 0.0),
            "total_weight": float(sum(item["normalized_weight"] for item in traders)),
            "n_markets": len(consensus),
        },
    }
