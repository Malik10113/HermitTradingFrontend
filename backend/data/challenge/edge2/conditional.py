"""R1 conditional edge tests: model-free splits of the realised per-share edge.

Literature motivating the splits (as cited in the round-1 brief; not re-verified in this module):

- SSRN 7552098: the default / YES outcome on Polymarket is overpriced.
- Deschamps & Gergaud (2007) and Angelini et al. (2022, IJF): draw mispricing in football markets.
- Smith & Johnson-style study, EJOR 2018, doi:10.1016/j.ejor.2018.06.024, and Vizard, SSRN 4542265:
  fading late price trends.
- Whelan et al., Betfair maker/taker study: takers profit on favourites late in play.

Nothing here is fitted: ``_fit`` returns None and every estimate uses only the test months.
Edge per entry is ``common.edge_expr()`` (realised outcome - price - 1x fee, buyer side). Each cell
yields ``<name>_realised``; pre-match cells also yield ``<name>_clv_identity`` = kickoff_price -
price - fee over entries with a kickoff price. ``timing`` is coarse, ``"<pre|inplay>|<feature>=<value>"``,
and ``price_band`` keeps the C3 band. Trend priors are taker buys only, a proxy for the traded price
path, not the order book.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

TREND_WINDOW_US = 60 * 60 * 1_000_000  # prior window [ts - 60 min, ts)
TREND_MIN_PRIOR = 3  # fewer other taker prices in the window -> feature "none"
TREND_BAND = 0.02  # trend < -0.02 -> "down", trend > +0.02 -> "up", else "flat"
LATE_MIN_MINUTE = 60.0
LATE_PRICE_LO, LATE_PRICE_HI = 0.75, 0.95  # [lo, hi)
EVENT_WINDOW_US = 300 * 1_000_000  # hazard event in [ts - 300 s, ts]
HAZARD_KINDS: tuple[str, ...] = ("goal", "red_card", "penalty", "var")
_TREND_ROUND = 12  # decimals; removes float noise before the +/-0.02 comparison


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    """Model-free: nothing is fitted on training months."""
    return None


def _base(entries: pl.DataFrame) -> pl.DataFrame:
    """C3 cell assignment (drops out-of-grid rows), keeping ``_rid``: the row id in the input frame."""
    return C.assign_cells(entries.with_row_index("_rid"))


def _tag(rows: pl.DataFrame, feature: str, value: pl.Expr) -> pl.DataFrame:
    """Set ``timing`` to ``"<pre|inplay>|<feature>=<value>"``; a null value gives a null timing."""
    phase = pl.when(pl.col("phase") == "pre_match").then(pl.lit("pre")).otherwise(pl.lit("inplay"))
    return rows.with_columns(pl.concat_str([phase, pl.lit(f"|{feature}="), value]).alias("timing"))


def _row(name: str, estimand: str, price_band: str, timing: str, n: int, k: int,
         mean: float, se: float, note: str) -> dict[str, Any]:
    return {
        "method": name, "estimand": estimand, "price_band": price_band, "timing": timing,
        "n_entries": int(n), "n_matches": int(k), "edge": mean, "se": se,
        "clv": None, "calib": None, "note": note,
    }


def _emit(rows: pl.DataFrame, name: str, cfg: dict[str, Any]) -> pl.DataFrame:
    """Per (price_band, timing) cell: ``<name>_realised`` for every row; ``<name>_clv_identity`` for
    pre-match rows with a kickoff price. Rows with a null price_band or timing are not assignable."""
    weight = cfg.get("weight", "match")
    e = rows.drop_nulls(["price_band", "timing"]).with_columns(C.edge_expr().alias("_edge"))
    if e.height == 0:
        return C.empty_estimates()
    out: list[dict[str, Any]] = []
    cells = sorted(set(zip(e["price_band"].to_list(), e["timing"].to_list())))
    for pb, tm in cells:
        sub = e.filter((pl.col("price_band") == pb) & (pl.col("timing") == tm))
        mean, se, n, k = C.cluster_mean(sub, "_edge", weight=weight)
        if k >= 1:
            out.append(_row(name, f"{name}_realised", pb, tm, n, k, mean, se,
                            "realised edge: outcome - price - fee"))
        clv = sub.filter((pl.col("phase") == "pre_match") & pl.col("kickoff_price").is_not_null())
        if clv.height:
            clv = clv.with_columns((pl.col("kickoff_price") - pl.col("price") - pl.col("fee")).alias("_clv"))
            m2, s2, n2, k2 = C.cluster_mean(clv, "_clv", weight=weight)
            if k2 >= 1:
                out.append(_row(name, f"{name}_clv_identity", pb, tm, n2, k2, m2, s2,
                                "clv identity: kickoff_price - price - fee"))
    if not out:
        return C.empty_estimates()
    return C.estimates_frame(out)


# --- R1-A side_split -------------------------------------------------------------------------------

def _estimate_side(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Feature: token side (YES / NO). Both phases."""
    return _emit(_tag(_base(test.entries), "side", pl.col("token")), "side_split", cfg)


# --- R1-B leg_split --------------------------------------------------------------------------------

def _estimate_leg(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Feature: outcome leg (home / draw / away). Both phases."""
    return _emit(_tag(_base(test.entries), "leg", pl.col("leg")), "leg_split", cfg)


# --- R1-C trend_fade (pre-match) -------------------------------------------------------------------

def _trend_buckets(raw: pl.DataFrame) -> pl.DataFrame:
    """``_rid`` -> ``_trend`` for pre-match rows of ``raw`` (which carries ``_rid``).

    Prior = median price of the OTHER entries on the same condition_id and token with ts in
    [ts - 60 min, ts). The window is half-open, so the entry itself and same-instant entries are
    excluded. Fewer than 3 priors -> "none". trend = price - prior, bucketed down / flat / up."""
    pre = (
        raw.filter((pl.col("phase") == "pre_match") & pl.col("price").is_not_null() & pl.col("ts").is_not_null())
        .select("_rid", "condition_id", "token", "price", pl.col("ts").dt.epoch("us").alias("_us"))
    )
    rids: list[int] = []
    buckets: list[str] = []
    for _, g in pre.group_by(["condition_id", "token"]):
        g = g.sort("_us")
        us = g["_us"].to_numpy()
        px = g["price"].to_numpy()
        ids = g["_rid"].to_list()
        for i in range(len(us)):
            lo = int(np.searchsorted(us, us[i] - TREND_WINDOW_US, side="left"))
            hi = int(np.searchsorted(us, us[i], side="left"))
            if hi - lo < TREND_MIN_PRIOR:
                bucket = "none"
            else:
                trend = round(float(px[i]) - float(np.median(px[lo:hi])), _TREND_ROUND)
                bucket = "down" if trend < -TREND_BAND else ("up" if trend > TREND_BAND else "flat")
            rids.append(ids[i])
            buckets.append(bucket)
    return pl.DataFrame({"_rid": rids, "_trend": buckets},
                        schema={"_rid": pl.UInt32, "_trend": pl.Utf8})


def _estimate_trend(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Feature: trend of the entry price against the prior taker median (pre-match only)."""
    raw = test.entries.with_row_index("_rid")
    trend = _trend_buckets(raw)
    rows = (
        C.assign_cells(raw).filter(pl.col("phase") == "pre_match")
        .join(trend, on="_rid", how="inner")
    )
    return _emit(_tag(rows, "trend", pl.col("_trend")), "trend_fade", cfg)


# --- R1-E late_favourite (in-play, latency-robust) -------------------------------------------------

def _estimate_late(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """In-play entries at minute >= 60 with price in [0.75, 0.95). Feature ``event_window``:

    - "uncovered": the match has no event rows at all (or no events frame was supplied);
    - "clean": the match has a kickoff row and no goal / red_card / penalty / var in [ts - 300 s, ts];
    - "near_event": otherwise (a hazard event in the window, or events without a kickoff row)."""
    rows = _base(test.entries).filter(
        (pl.col("phase") == "in_play") & (pl.col("minute") >= LATE_MIN_MINUTE)
        & (pl.col("price") >= LATE_PRICE_LO) & (pl.col("price") < LATE_PRICE_HI)
    )
    ev = test.events
    if ev is None or ev.height == 0:
        keys: list[str] = []
        covered: list[str] = []
        near: list[int] = []
    else:
        keys = sorted(set(ev["match_key"].to_list()))
        covered = sorted(set(ev.filter(pl.col("kind") == "kickoff")["match_key"].to_list()))
        hazard = ev.filter(pl.col("kind").is_in(list(HAZARD_KINDS))).select(
            "match_key", (pl.col("event_ts_s") * 1_000_000).cast(pl.Int64).alias("_ev_us"))
        near_df = (
            rows.select("_rid", "match_key", pl.col("ts").dt.epoch("us").alias("_us"))
            .join(hazard, on="match_key", how="inner")
            .filter((pl.col("_ev_us") <= pl.col("_us")) & (pl.col("_ev_us") >= pl.col("_us") - EVENT_WINDOW_US))
        )
        near = sorted(set(near_df["_rid"].to_list()))
    keys_s = pl.Series("k", keys, dtype=pl.Utf8)
    covered_s = pl.Series("c", covered, dtype=pl.Utf8)
    near_s = pl.Series("n", near, dtype=pl.UInt32)
    feat = (
        pl.when(~pl.col("match_key").is_in(keys_s.implode())).then(pl.lit("uncovered"))
        .when(pl.col("match_key").is_in(covered_s.implode()) & ~pl.col("_rid").is_in(near_s.implode()))
        .then(pl.lit("clean"))
        .otherwise(pl.lit("near_event"))
    )
    rows = rows.with_columns(feat.alias("_event"))
    return _emit(_tag(rows, "event_window", pl.col("_event")), "late_favourite", cfg)


METHODS: list[MethodSpec] = [
    MethodSpec(name="side_split", phase="both", fit=_fit, estimate=_estimate_side),
    MethodSpec(name="leg_split", phase="both", fit=_fit, estimate=_estimate_leg),
    MethodSpec(name="trend_fade", phase="pre_match", fit=_fit, estimate=_estimate_trend),
    MethodSpec(name="late_favourite", phase="in_play", fit=_fit, estimate=_estimate_late,
               needs=("events",)),
]
