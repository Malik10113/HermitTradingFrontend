"""P1: direct settlement edge per cell, weighted by match (primary) and by fill (C3 baseline)."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.common import (
    cluster_mean,
    edge_expr,
    empty_estimates,
    estimates_frame,
)
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    """No fitted state: the settlement edge is a direct per-cell mean of test entries."""
    return None


def _cell_edges(test: Inputs, method: str, estimand: str, weight: str) -> pl.DataFrame:
    """One ESTIMATE row per (price_band, timing) cell with >= 1 match.

    Edge per entry is ``outcome - price - fee`` (1x fee, buyer side). Rows with a null price_band
    or timing are not assignable to a cell and are dropped. Rows are sorted by (price_band, timing).
    """
    entries = test.entries
    if entries.height == 0:
        return empty_estimates()
    e = entries.drop_nulls(["price_band", "timing"]).with_columns(edge_expr().alias("_edge"))
    if e.height == 0:
        return empty_estimates()
    cells = sorted(set(zip(e["price_band"].to_list(), e["timing"].to_list())))
    rows: list[dict] = []
    for pb, tm in cells:
        sub = e.filter((pl.col("price_band") == pb) & (pl.col("timing") == tm))
        mean, se, n, k = cluster_mean(sub, "_edge", weight=weight)
        if k < 1:
            continue
        rows.append({
            "method": method, "estimand": estimand, "price_band": pb, "timing": tm,
            "n_entries": int(n), "n_matches": int(k),
            "edge": mean, "se": se, "clv": None, "calib": None, "note": "",
        })
    if not rows:
        return empty_estimates()
    return estimates_frame(rows)


def _estimate_match(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Match-weighted: mean of per-match means within each cell (primary)."""
    return _cell_edges(test, "settle_match", "settle_edge_match_weighted", "match")


def _estimate_fill(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Fill-weighted: row mean within each cell with a cluster-robust se (C3 baseline)."""
    return _cell_edges(test, "settle_fill", "settle_edge_fill_weighted", "fill")


METHODS = [
    MethodSpec(name="settle_match", phase="both", fit=_fit, estimate=_estimate_match),
    MethodSpec(name="settle_fill", phase="both", fit=_fit, estimate=_estimate_fill),
]
