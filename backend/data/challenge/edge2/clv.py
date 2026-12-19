"""P2: CLV to kickoff (per cell, match-weighted) plus a pooled calibration term g(kickoff)-kickoff fitted on training tokens with cfg['calibrator']."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("clv_pooled: fit")


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("clv_pooled: estimate")


METHOD = MethodSpec(name="clv_pooled", phase="pre_match", fit=_fit, estimate=_estimate, needs=())
