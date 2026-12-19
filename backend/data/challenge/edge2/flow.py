"""R3 order-flow imbalance and all-trade price trend: model-free pre-match splits.

Literature motivating the splits (as cited in the round-3 brief; not re-verified in this module):

- SSRN 7520438: order-flow imbalance and price discovery on Kalshi prediction markets.
- Smith & Johnson-style overreaction to price trends, EJOR 2018, doi:10.1016/j.ejor.2018.06.024.
- Vizard, "Betting Against Momentum", SSRN 4542265.

Counter-evidence, stated so the splits are not read as a settled signal: arXiv 2612.15568 found
order-book-imbalance taker signals negative out of sample after costs. The features here are
taker-print flows from the trader tape, not an order book, and every estimate is a simulated
per-share outcome net of the 1x fee. A bucket with a positive estimate is not a profit claim.

Features are computed in ``inputs._add_flow`` (both sides of the condition's taker prints):

- ``ofi_30``: signed USD flow over (ts - 1800 s, ts), positive = into the entry's token, divided by
  the total USD over that window; null with no USD in the window.
- ``trend_60``: entry-token price at the last print before ts, minus at the last print at or before
  ts - 3600 s; null if either is missing. Taker prints only, with no staleness cap (as specified).

Nothing is fitted: ``_fit`` returns None and estimates use only the test months. Only pre-match
entries with minute <= -1 are used. Edge per entry is ``common.edge_expr()``; each cell yields
``<method>_realised`` and, over entries with a kickoff price, ``<method>_clv_identity``
(kickoff_price - price - fee). ``timing`` is ``"pre|<feature>=<bucket>"`` and ``price_band`` keeps the
C3 band.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

OFI_BAND = 0.3  # ofi_30 < -0.3 -> "neg", > +0.3 -> "pos", else "mid"; null -> "none"
TREND_BAND = 0.02  # trend_60 < -0.02 -> "down", > +0.02 -> "up", else "flat"; null -> "none"
PRE_MAX_MINUTE = -1.0  # pre-match entries at least one minute before kickoff
_ROUND = 12  # decimals; removes float noise before the strict band comparisons


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    """Model-free: nothing is fitted on training months."""
    return None


def _bucket_ofi(x: pl.Expr) -> pl.Expr:
    r = x.round(_ROUND)
    return (pl.when(x.is_null()).then(pl.lit("none"))
            .when(r < -OFI_BAND).then(pl.lit("neg"))
            .when(r > OFI_BAND).then(pl.lit("pos"))
            .otherwise(pl.lit("mid")))


def _bucket_trend(x: pl.Expr) -> pl.Expr:
    r = x.round(_ROUND)
    return (pl.when(x.is_null()).then(pl.lit("none"))
            .when(r < -TREND_BAND).then(pl.lit("down"))
            .when(r > TREND_BAND).then(pl.lit("up"))
            .otherwise(pl.lit("flat")))


def _pre_rows(test: Inputs) -> pl.DataFrame:
    """Pre-match entries with minute <= -1 that fall in a C3 price band."""
    rows = C.assign_cells(test.entries)
    return rows.filter((pl.col("phase") == "pre_match") & (pl.col("minute") <= PRE_MAX_MINUTE))


def _emit(rows: pl.DataFrame, name: str, cfg: dict[str, Any]) -> pl.DataFrame:
    """Per (price_band, timing) cell: ``<name>_realised`` for every row, and
    ``<name>_clv_identity`` over rows with a kickoff price."""
    weight = cfg.get("weight", "match")
    e = rows.drop_nulls(["price_band", "timing"]).with_columns(C.edge_expr().alias("_edge"))
    if e.height == 0:
        return C.empty_estimates()
    out: list[dict[str, Any]] = []
    for pb, tm in sorted(set(zip(e["price_band"].to_list(), e["timing"].to_list()))):
        sub = e.filter((pl.col("price_band") == pb) & (pl.col("timing") == tm))
        mean, se, n, k = C.cluster_mean(sub, "_edge", weight=weight)
        if k >= 1:
            out.append(_row(name, f"{name}_realised", pb, tm, n, k, mean, se,
                            "realised edge: outcome - price - fee"))
        clv = sub.filter(pl.col("kickoff_price").is_not_null()).with_columns(
            (pl.col("kickoff_price") - pl.col("price") - pl.col("fee")).alias("_clv"))
        if clv.height:
            m2, s2, n2, k2 = C.cluster_mean(clv, "_clv", weight=weight)
            if k2 >= 1:
                out.append(_row(name, f"{name}_clv_identity", pb, tm, n2, k2, m2, s2,
                                "clv identity: kickoff_price - price - fee"))
    if not out:
        return C.empty_estimates()
    return C.estimates_frame(out)


def _row(name: str, estimand: str, price_band: str, timing: str, n: int, k: int,
         mean: float, se: float, note: str) -> dict[str, Any]:
    return {
        "method": name, "estimand": estimand, "price_band": price_band, "timing": timing,
        "n_entries": int(n), "n_matches": int(k), "edge": mean, "se": se,
        "clv": None, "calib": None, "note": note,
    }


def _tag(rows: pl.DataFrame, feature: str, bucket: pl.Expr) -> pl.DataFrame:
    """``timing`` = ``"pre|<feature>=<bucket>"``; all rows here are pre-match."""
    return rows.with_columns(pl.concat_str([pl.lit("pre|"), pl.lit(f"{feature}="), bucket])
                             .alias("timing"))


# --- R3-A ofi_split (pre-match) --------------------------------------------------------------------

def _estimate_ofi(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Buckets of ``ofi_30``: neg / mid / pos / none (null)."""
    rows = _tag(_pre_rows(test), "ofi", _bucket_ofi(pl.col("ofi_30")))
    return _emit(rows, "ofi_split", cfg)


# --- R3-B trend_split (pre-match) ------------------------------------------------------------------

def _estimate_trend(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Buckets of ``trend_60``: down / flat / up / none (null)."""
    rows = _tag(_pre_rows(test), "trend", _bucket_trend(pl.col("trend_60")))
    return _emit(rows, "trend_split", cfg)


METHODS: list[MethodSpec] = [
    MethodSpec(name="ofi_split", phase="pre_match", fit=_fit, estimate=_estimate_ofi),
    MethodSpec(name="trend_split", phase="pre_match", fit=_fit, estimate=_estimate_trend),
]
