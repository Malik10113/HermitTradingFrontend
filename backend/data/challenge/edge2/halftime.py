"""I4: half-time drift test (Croxson & Reade 2014): price change across the interval after goals in the last 5 minutes of the first half."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("halftime_drift: fit")


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("halftime_drift: estimate")


METHOD = MethodSpec(name="halftime_drift", phase="in_play", fit=_fit, estimate=_estimate, needs=('events',))
