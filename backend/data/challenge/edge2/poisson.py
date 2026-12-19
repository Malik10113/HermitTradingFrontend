"""I3: Poisson in-play fair price from the kickoff 1X2 prices, score and clock (Dixon & Robinson
1998, simplified), used as a control variate with a PPI++ power-tuned outcome correction."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

import numpy as np


def implied_intensities(p_home: float, p_draw: float, p_away: float) -> tuple[float, float]:
    """Full-match goal rates (lambda_home, lambda_away) whose independent-Poisson 1X2 matches the
    normalised inputs as closely as possible."""
    raise NotImplementedError("poisson: implied_intensities")


def fair_prices(lam_home: float, lam_away: float, minute: float, home_score: int, away_score: int,
                *, match_minutes: float = 95.0) -> tuple[float, float, float]:
    """(P(home), P(draw), P(away)) at minute given the score, with the remaining rates scaled
    by the remaining share of match_minutes."""
    raise NotImplementedError("poisson: fair_prices")


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("poisson_cv: fit")


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("poisson_cv: estimate")


METHOD = MethodSpec(name="poisson_cv", phase="in_play", fit=_fit, estimate=_estimate, needs=("events",))
