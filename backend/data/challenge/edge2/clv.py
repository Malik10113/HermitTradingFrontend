"""P2: CLV to kickoff (per cell, match-weighted) plus a pooled calibration term g(kickoff)-kickoff fitted on training tokens with cfg['calibrator']."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2.common import cluster_mean, empty_estimates, estimates_frame
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

_NAME = "clv_pooled"


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    factory = cfg["calibrator"]  # required: KeyError when absent
    tok = train.tokens.filter(
        pl.col("kickoff_price").is_not_null()
        & (pl.col("kickoff_price") > 0.01)
        & (pl.col("kickoff_price") < 0.99)
        & pl.col("outcome").is_not_null()
    )
    p = tok["kickoff_price"].to_numpy().astype(float)
    y = tok["outcome"].to_numpy().astype(float)
    groups = tok["match_key"].to_numpy()
    calib = factory(p, y, groups)
    return {
        "calibrator": calib,
        "kind": str(calib.kind),
        "n_tokens": int(tok.height),
        "n_matches": int(tok["match_key"].n_unique()) if tok.height else 0,
    }


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    weight = cfg.get("weight", "match")
    e = test.entries.filter(
        (pl.col("phase") == "pre_match")
        & pl.col("kickoff_price").is_not_null()
        & (pl.col("kickoff_price") > 0.01)
        & (pl.col("kickoff_price") < 0.99)
    )
    if e.height == 0:
        return empty_estimates()
    kp = e["kickoff_price"].to_numpy().astype(float)
    calib, calib_se = state["calibrator"].bias(kp)
    e = e.with_columns(
        (pl.col("kickoff_price") - pl.col("price") - pl.col("fee")).alias("clv"),
        pl.Series("calib", np.asarray(calib, dtype=float)),
        pl.Series("calib_se", np.asarray(calib_se, dtype=float)),
    )
    note = f"calibrator={state['kind']};n_train_tokens={state['n_tokens']}"
    rows: list[dict] = []
    cells = e.partition_by(["price_band", "timing"], as_dict=True, maintain_order=False)
    for key in sorted(cells, key=lambda k: (str(k[0]), str(k[1]))):
        cell = cells[key]
        clv_m, clv_se, n_rows, k = cluster_mean(cell, "clv", weight=weight)
        calib_m, _, _, _ = cluster_mean(cell, "calib", weight=weight)
        calib_se_m, _, _, _ = cluster_mean(cell, "calib_se", weight=weight)
        edge = clv_m + calib_m
        se = math.sqrt(clv_se**2 + calib_se_m**2) if math.isfinite(clv_se) and math.isfinite(calib_se_m) else math.nan
        rows.append({
            "method": _NAME,
            "estimand": "clv_plus_calibration",
            "price_band": key[0],
            "timing": key[1],
            "n_entries": n_rows,
            "n_matches": k,
            "edge": edge,
            "se": se,
            "clv": clv_m,
            "calib": calib_m,
            "note": note,
        })
    return estimates_frame(rows)


METHOD = MethodSpec(name="clv_pooled", phase="pre_match", fit=_fit, estimate=_estimate, needs=())
