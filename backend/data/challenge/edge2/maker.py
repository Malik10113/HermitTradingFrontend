"""Round-2 maker-side edge: passive buys (the maker bought the token with a resting order).

Polymarket charges takers only, so a maker BUY has fee 0 and its per-share edge is
``outcome - price`` (``common.edge_expr`` with fee 0). The runner passes taker ``Inputs``; these
methods read the maker entries from ``cfg["maker_entries"]``, an ENTRY_SCHEMA frame for every
month built with ``inputs.build_inputs(..., role="maker").entries``, and filter it to the test
months themselves. ``fit`` has no state. Nothing here is a profit claim: these are simulated
fills, and a passive fill is not guaranteed to happen.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2.common import (
    cluster_mean,
    edge_expr,
    empty_estimates,
    estimates_frame,
)
from backend.data.challenge.edge2.contracts import ENTRY_SCHEMA, Inputs, MethodSpec

MAKER_SETTLE = "maker_settle"
MAKER_CLV = "maker_clv"
ESTIMAND_SETTLE = "maker_realised"
ESTIMAND_CLV = "maker_clv_identity"
# Stated on every maker row (RES-004 / DATA-004): the estimate is conditional on a fill, and the
# maker CLV is not free of bid-ask bounce.
MAKER_NOTE = ("passive fills only (conditional on being filled; queue position and unfilled orders "
              "unobserved); maker CLV includes bid-ask bounce")


def _maker_frame(cfg: dict[str, Any]) -> pl.DataFrame:
    """``cfg["maker_entries"]``; KeyError when absent (the runner must supply it)."""
    frame = cfg.get("maker_entries")
    if frame is None:
        raise KeyError("edge2 maker: cfg['maker_entries'] is required "
                       "(build_inputs(..., role='maker').entries for every study month)")
    missing = [c for c in ENTRY_SCHEMA if c not in frame.columns]
    if missing:
        raise ValueError(f"edge2 maker: maker_entries is missing columns {missing}")
    return frame


def _test_maker(test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Maker entries whose kickoff month is one of the test months (``test.months()``)."""
    frame = _maker_frame(cfg)
    months = test.months()
    if not months:
        return frame.head(0)
    return frame.filter(pl.col("month").is_in(months))


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    """No fitted state; validates that the maker entries are supplied."""
    _maker_frame(cfg)
    return None


def _estimate_settle(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Realised maker edge per (price_band, timing) cell: outcome - price, fee 0. Weighted by
    match (default) or by fill through ``cfg["weight"]``."""
    weight = cfg.get("weight", "match")
    e = _test_maker(test, cfg).drop_nulls(["price_band", "timing"]).with_columns(
        edge_expr().alias("_edge"))
    if e.height == 0:
        return empty_estimates()
    rows: list[dict] = []
    for pb, tm in sorted(set(zip(e["price_band"].to_list(), e["timing"].to_list()))):
        sub = e.filter((pl.col("price_band") == pb) & (pl.col("timing") == tm))
        mean, se, n, k = cluster_mean(sub, "_edge", weight=weight)
        if k < 1:
            continue
        rows.append({
            "method": MAKER_SETTLE, "estimand": ESTIMAND_SETTLE, "price_band": pb, "timing": tm,
            "n_entries": int(n), "n_matches": int(k), "edge": mean, "se": se,
            "note": f"maker;fee=0;weight={weight}; {MAKER_NOTE}",
        })
    if not rows:
        return empty_estimates()
    return estimates_frame(rows)


def _estimate_clv(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Pre-match identity CLV of maker buys: kickoff_price - price - fee (fee 0). Per cell."""
    weight = cfg.get("weight", "match")
    e = _test_maker(test, cfg).filter(
        (pl.col("phase") == "pre_match") & pl.col("kickoff_price").is_not_null()
    ).drop_nulls(["price_band", "timing"]).with_columns(
        (pl.col("kickoff_price") - pl.col("price") - pl.col("fee")).alias("_edge"))
    if e.height == 0:
        return empty_estimates()
    rows: list[dict] = []
    for pb, tm in sorted(set(zip(e["price_band"].to_list(), e["timing"].to_list()))):
        sub = e.filter((pl.col("price_band") == pb) & (pl.col("timing") == tm))
        mean, se, n, k = cluster_mean(sub, "_edge", weight=weight)
        if k < 1:
            continue
        rows.append({
            "method": MAKER_CLV, "estimand": ESTIMAND_CLV, "price_band": pb, "timing": tm,
            "n_entries": int(n), "n_matches": int(k), "edge": mean, "se": se,
            "note": f"maker;fee=0;weight={weight}; {MAKER_NOTE}",
        })
    if not rows:
        return empty_estimates()
    return estimates_frame(rows)


METHODS = [
    MethodSpec(name=MAKER_SETTLE, phase="both", fit=_fit, estimate=_estimate_settle),
    MethodSpec(name=MAKER_CLV, phase="pre_match", fit=_fit, estimate=_estimate_clv),
]
