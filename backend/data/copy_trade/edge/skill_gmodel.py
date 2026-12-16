"""Skill v4: continuous skill distribution (g-model) on the exact per-cell Bernoulli likelihood.

Contract: ``C.SKILL_MODELS`` 'gmodel' (contracts.py, Edge v4).  Skeleton 2026-12-16; bodies land in F1-E1.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C


@dataclass(frozen=True)
class GModelFit:
    """g-model fit: ``g`` = prior mass on ``grid``; ``share_above`` = g mass with delta > threshold."""

    grid: np.ndarray
    g: np.ndarray
    threshold: float
    share_above: float
    mean_above: float | None
    n_iter: int
    converged: bool
    wallets: pl.DataFrame  # wallet, n_lots, n_matches, own_edge_mean, own_edge_se, own_edge_shrunk, p_skilled


def fit_gmodel_exact(cells: pl.DataFrame, *, threshold: float = C.SKILL_EDGE_THRESHOLD) -> GModelFit:
    """NPMLE of the wallet-shift prior g on C.SKILL_V3_DELTA_GRID from SKILL_CELLS_SCHEMA cells."""

    raise NotImplementedError
