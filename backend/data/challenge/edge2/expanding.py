"""Expanding-window runner: for each test month m (after MIN_TRAIN_MONTHS training months), fit
every method on months < m and estimate on m; pool and flag (BH, MIN_MATCHES, stability)."""

from __future__ import annotations

from typing import Any, Sequence

import polars as pl

from backend.data.challenge.edge2.contracts import MIN_TRAIN_MONTHS, Inputs, MethodSpec


def run_expanding(inputs: Inputs, methods: Sequence[tuple[MethodSpec, dict[str, Any]]], *,
                  min_train: int = MIN_TRAIN_MONTHS) -> dict[str, pl.DataFrame]:
    """Returns {"monthly": per-month estimates with a ``month`` column, "pooled": per method/cell
    pooled OOS estimates with ``bh_flag`` and ``stable`` columns, "calibration": per-month OOS log
    loss per calibrator}."""
    raise NotImplementedError("expanding: run_expanding")
