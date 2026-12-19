"""P3: CLV against an outside sharp close (Pinnacle / Betfair Exchange) plus that close's
calibration term fitted on outside history dated before the test month (Kaunitz et al. 2017)."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

import numpy as np


def devig(odds_home: np.ndarray, odds_draw: np.ndarray, odds_away: np.ndarray,
          method: str = "shin") -> np.ndarray:
    """Fair probabilities, shape (n, 3) in home/draw/away order; method in
    {"multiplicative", "shin", "power"}. Rows with a missing or non-positive odd are NaN."""
    raise NotImplementedError("outside: devig")


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    raise NotImplementedError("outside_close: fit")


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    raise NotImplementedError("outside_close: estimate")


METHOD = MethodSpec(name="outside_close", phase="pre_match", fit=_fit, estimate=_estimate,
                    needs=("outside", "outside_history"))
