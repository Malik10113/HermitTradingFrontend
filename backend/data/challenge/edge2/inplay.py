"""I1: in-play CLV to the price h = cfg['horizon_min'] minutes later plus a minute-bucketed calibration term fitted on training snapshots with cfg['calibrator']."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("inplay_markout: fit")


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("inplay_markout: estimate")


METHOD = MethodSpec(name="inplay_markout", phase="in_play", fit=_fit, estimate=_estimate, needs=())
