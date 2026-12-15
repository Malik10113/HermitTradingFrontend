"""Phase C distortion model: probabilistic gap prediction per delay (roadmap §4.4).

Contract (DESIGN_V2 §2): gap_left is predicted from the absorption A = 1 - exp(-x/kappa[moment])
and ripple gamma * size * exp(-x/rho_s).  Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import polars as pl


@dataclass(frozen=True)
class DistortionFit:
    """Fitted distortion parameters.  kappa_s is keyed by moment type."""

    kappa_s: dict[str, float]
    gamma: float
    rho_s: float
    sigma: float
    n_train: int
    prior_sd: float = 0.0  # s0: prior SD of δ in log-odds, estimated from training residual dispersion


def fit_distortion(train: pl.DataFrame) -> DistortionFit:
    """Fit on PICTURE rows joined to events' own_edge_shrunk, p_skilled and size_usd."""

    raise NotImplementedError("F1-S skeleton")


def predict_gap(fit: DistortionFit, rows: pl.DataFrame) -> pl.DataFrame:
    """DISTORTION_SCHEMA rows: predicted gap mean and 90% interval, pit (null if unresolved), absorption."""

    raise NotImplementedError("F1-S skeleton")


def calibration_report(pred: pl.DataFrame, picture: pl.DataFrame) -> dict[str, Any]:
    """Bins, 90% coverage, PIT histogram, split by moment_type and phase."""

    raise NotImplementedError("F1-S skeleton")
