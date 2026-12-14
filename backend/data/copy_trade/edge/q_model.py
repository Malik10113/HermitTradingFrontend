"""Edge model (atom C2): q = sigmoid(logit(m) + f(x)); decision rule.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.q_model.v1"


def fit_q_model(train: pl.DataFrame, features: Sequence[str], *, price_col: str = 'm', y_col: str = 'y', weight_col: str = 'weight', c: float = 1.0) -> dict[str, Any]:
    """Offset L2 logistic (numpy IRLS, unpenalised intercept), fold medians and standardisation."""

    raise NotImplementedError


def predict_q(model: dict[str, Any], frame: pl.DataFrame, *, price_col: str = 'm') -> pl.Series:
    """q per row."""

    raise NotImplementedError


def decide(frame: pl.DataFrame, *, theta: float = C.THETA, hazard_quantile: float | None = None, hazard_cut: float | None = None, model_id: str) -> pl.DataFrame:
    """DECISION_SCHEMA from [token_key, match_key, ts_s, month, q, a, fee, hazard]: net = q - a - fee;
    with hazard_cut, rows with hazard < cut cannot act; first act per token (contracts.first_act_per_token)."""

    raise NotImplementedError
