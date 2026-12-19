"""I1: in-play CLV to the price h = cfg['horizon_min'] minutes later plus a minute-bucketed calibration term fitted on training snapshots with cfg['calibrator']."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2.calibrate import token_bias
from backend.data.challenge.edge2.contracts import HORIZONS_MIN, INPLAY_MINUTES_EDGES, Inputs, MethodSpec

NAME = "inplay_markout"
MIN_BUCKET_MATCHES = 50  # a minute bucket with fewer training matches uses the pooled calibrator
PRICE_LO, PRICE_HI = 0.01, 0.99
_NB = len(INPLAY_MINUTES_EDGES) - 1  # buckets (0,30], (30,60], (60,inf)


def _bucket(minute: pl.Expr) -> pl.Expr:
    """Index of the minute bucket (lo, hi] holding ``minute``. Caller guarantees minute > 0, finite."""
    out = pl.when(minute <= INPLAY_MINUTES_EDGES[1]).then(pl.lit(0, dtype=pl.Int64))
    for i in range(1, _NB - 1):
        out = out.when(minute <= INPLAY_MINUTES_EDGES[i + 1]).then(pl.lit(i, dtype=pl.Int64))
    return out.otherwise(pl.lit(_NB - 1, dtype=pl.Int64))


def _horizon(cfg: dict[str, Any]) -> int:
    h = cfg.get("horizon_min", 5)
    if h not in HORIZONS_MIN:
        raise ValueError(f"edge2: {NAME} horizon_min must be one of {HORIZONS_MIN}, got {h!r}")
    return int(h)


def _factory(cfg: dict[str, Any]):
    fac = cfg.get("calibrator")
    if fac is None:
        raise ValueError(f"edge2: {NAME} requires cfg['calibrator'] (a CalibratorFactory)")
    return fac


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    _horizon(cfg)  # the calibrator is fitted for the same study config; reject a bad h early
    factory = _factory(cfg)
    snaps = train.snapshots.filter(
        (pl.col("token") == "YES")  # YES rows only: the NO row mirrors the same market
        & (pl.col("price") > PRICE_LO) & (pl.col("price") < PRICE_HI)
        & pl.col("outcome").is_not_null()
        & pl.col("minute").is_finite() & (pl.col("minute") > 0)
    ).with_columns(_bucket(pl.col("minute")).alias("bucket"))

    def fit_on(sub: pl.DataFrame):
        return factory(sub["price"].to_numpy(), sub["outcome"].to_numpy(), sub["match_key"].to_numpy())

    pooled = fit_on(snaps) if snaps.height else None
    buckets: dict[str, Any] = {}
    matches: dict[str, int] = {}
    fallback: list[str] = []
    for b, label in enumerate(C.INPLAY_LABELS):
        sub = snaps.filter(pl.col("bucket") == b)
        n_matches = sub["match_key"].n_unique() if sub.height else 0
        matches[label] = n_matches
        if n_matches < MIN_BUCKET_MATCHES:
            fallback.append(label)
            buckets[label] = None  # resolved to the pooled calibrator in _pick
        else:
            buckets[label] = fit_on(sub)
    kind = next((c.kind for c in [*buckets.values(), pooled] if c is not None), None)
    return {"kind": kind, "buckets": buckets, "pooled": pooled, "fallback": fallback, "matches": matches}


def _pick(state: dict[str, Any], label: str):
    cal = state["buckets"].get(label)
    return cal if cal is not None else state["pooled"]


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    h = _horizon(cfg)
    weight = cfg.get("weight", "match")
    ref_col = f"ref_price_{h}"
    rows = test.entries.filter(
        (pl.col("phase") == "in_play")
        & pl.col(ref_col).is_finite()
        & (pl.col(ref_col) > PRICE_LO) & (pl.col(ref_col) < PRICE_HI)
        & pl.col("price").is_finite() & pl.col("fee").is_not_null()
        & pl.col("minute").is_finite() & ((pl.col("minute") + h) > 0)
    )
    if rows.height == 0:
        return C.empty_estimates()
    rows = C.assign_cells(rows).with_columns(
        (pl.col(ref_col) - pl.col("price") - pl.col("fee")).alias("clv"),
        _bucket(pl.col("minute") + h).alias("bucket"),
    ).filter(pl.col("clv").is_finite())
    if rows.height == 0:
        return C.empty_estimates()

    ref = rows[ref_col].to_numpy()
    bucket = rows["bucket"].to_numpy()
    is_yes = (rows["token"] == "YES").to_numpy()
    calib = np.full(rows.height, np.nan)
    calib_se = np.full(rows.height, np.nan)
    for b, label in enumerate(C.INPLAY_LABELS):
        cal = _pick(state, label)
        mask = bucket == b
        if cal is None or not mask.any():
            continue
        d, s = token_bias(cal, ref[mask], is_yes[mask])
        calib[mask] = d
        calib_se[mask] = s
    rows = rows.with_columns(pl.Series("calib", calib), pl.Series("calib_se", calib_se)).filter(
        pl.col("calib").is_finite()
    )
    if rows.height == 0:
        return C.empty_estimates()

    note = (f"calibrator={state['kind'] or 'none'}; h={h}m; weight={weight}; "
            f"fallback_buckets={', '.join(state['fallback']) or 'none'}; "
            "se = sqrt(se_sampling(v)^2 + se_par^2), v = clv + calib per entry, "
            "se_par = weighted mean of calibrator bias se (conservative: no gradient)")
    rows = rows.with_columns((pl.col("clv") + pl.col("calib")).alias("v"))
    out: list[dict[str, Any]] = []
    cells = rows.select("price_band", "timing").unique().sort("price_band", "timing").iter_rows()
    for band, timing in cells:
        cell = rows.filter((pl.col("price_band") == band) & (pl.col("timing") == timing))
        # Per-entry v = clv + calib; the sampling se of its mean is taken over the whole cluster
        # structure, so the calibration term's sampling variance is inside se_sampling(v).
        edge_m, se_samp, n, k = C.cluster_mean(cell, "v", weight=weight)
        clv_m, _, _, _ = C.cluster_mean(cell, "clv", weight=weight)
        calib_m, _, _, _ = C.cluster_mean(cell, "calib", weight=weight)
        # Calibrator parameter uncertainty: the Calibrator protocol exposes no gradient, so the
        # weighted mean of the per-entry bias se is added in quadrature as a conservative bound.
        se_par, _, _, _ = C.cluster_mean(cell, "calib_se", weight=weight)
        out.append({
            "method": NAME, "estimand": f"markout_{h}m_plus_calibration",
            "price_band": band, "timing": timing,
            "n_entries": n, "n_matches": k,
            "edge": edge_m,
            "se": math.sqrt(se_samp**2 + se_par**2),
            "clv": clv_m, "calib": calib_m, "note": note,
        })
    return C.estimates_frame(out)


METHOD = MethodSpec(name=NAME, phase="in_play", fit=_fit, estimate=_estimate, needs=())
