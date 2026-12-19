"""I2: goal-surprise calibration (Choi & Hui 2014): logit(Y) = logit(p) + alpha_t + beta_t * surprise, by minutes since the goal, fitted on training snapshots after goals."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("goal_surprise: fit")


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("goal_surprise: estimate")


METHOD = MethodSpec(name="goal_surprise", phase="in_play", fit=_fit, estimate=_estimate, needs=('events',))
