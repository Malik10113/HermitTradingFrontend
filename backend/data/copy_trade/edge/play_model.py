"""Play model (atom C1): fixed L2 logistic hazard; diagnostics only.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.play_model.v1"


def fit_play_model(train: pl.DataFrame, features: Sequence[str], *, c: float = 1.0) -> dict[str, Any]:
    """Fold-median imputation, fold standardisation, weighted L2 logistic (numpy IRLS)."""

    raise NotImplementedError


def predict_hazard(model: dict[str, Any], frame: pl.DataFrame) -> pl.Series:
    """P(label=1) per row."""

    raise NotImplementedError


def diagnostics(model: dict[str, Any], test: pl.DataFrame) -> dict[str, Any]:
    """Weighted AUC, log-loss, base rate, calibration bins."""

    raise NotImplementedError
