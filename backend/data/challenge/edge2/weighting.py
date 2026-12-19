"""P1: direct settlement edge per cell, weighted by match (primary) and by fill (C3 baseline)."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("weighting: fit")


def _estimate_match(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("settle_match: estimate")


def _estimate_fill(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("settle_fill: estimate")


METHODS = [
    MethodSpec(name="settle_match", phase="both", fit=_fit, estimate=_estimate_match),
    MethodSpec(name="settle_fill", phase="both", fit=_fit, estimate=_estimate_fill),
]
