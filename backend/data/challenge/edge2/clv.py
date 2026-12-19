"""P2: CLV to kickoff (per cell, match-weighted) plus a pooled calibration term g(kickoff)-kickoff fitted on training tokens with cfg['calibrator']."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2.calibrate import token_bias
from backend.data.challenge.edge2.common import cluster_mean, empty_estimates, estimates_frame
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

_NAME = "clv_pooled"


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    """Fit the pooled calibrator on training YES tokens only (each binary market appears once, so
    the NO token, a mirror image of the YES row, is never a second observation). With
    ``cfg["test_month"]`` set, any token dated in or after the test month is a leak and raises
    ValueError; otherwise only tokens dated before it are used (the runner never passes such tokens,
    so a raise surfaces a bug)."""
    factory = cfg["calibrator"]  # required: KeyError when absent
    test_month = cfg.get("test_month")
    if test_month is not None:
        leaked = train.tokens.filter(pl.col("month").is_not_null() & (pl.col("month") >= test_month))
        if leaked.height:
            raise ValueError("clv_pooled: training tokens include the test month")
    tok = train.tokens.filter(
        (pl.col("token") == "YES")
        & pl.col("kickoff_price").is_not_null()
        & (pl.col("kickoff_price") > 0.01)
        & (pl.col("kickoff_price") < 0.99)
        & pl.col("outcome").is_not_null()
    )
    if test_month is not None:
        tok = tok.filter(pl.col("month").is_not_null() & (pl.col("month") < test_month))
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
    """Per (price_band, timing) cell. Per entry v = clv + calib; edge = weighted mean of v (equal to
    mean clv + mean calib). se = sqrt(se_samp^2 + se_par^2), where se_samp is the cluster_mean se of
    v (sampling variance of the test sample, including the calibration term) and se_par is the
    weighted mean of the per-entry calibration se (conservative: perfectly correlated bound).
    The calibration term is the YES-fitted map applied per token via ``calibrate.token_bias``."""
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
    is_yes = (e["token"] == "YES").to_numpy()
    calib, calib_se = token_bias(state["calibrator"], kp, is_yes)
    e = e.with_columns(
        (pl.col("kickoff_price") - pl.col("price") - pl.col("fee")).alias("clv"),
        pl.Series("calib", np.asarray(calib, dtype=float)),
        pl.Series("calib_se", np.asarray(calib_se, dtype=float)),
    )
    e = e.with_columns((pl.col("clv") + pl.col("calib")).alias("v"))
    note = f"calibrator={state['kind']};n_train_tokens={state['n_tokens']}"
    rows: list[dict] = []
    cells = e.partition_by(["price_band", "timing"], as_dict=True, maintain_order=False)
    for key in sorted(cells, key=lambda k: (str(k[0]), str(k[1]))):
        cell = cells[key]
        # Sampling part: the cell mean of the per-entry v = clv + calib, with its own variance.
        # Parameter part: mean of the per-entry calibration se (perfectly correlated bound, since
        # the Calibrator protocol exposes no gradient). se = sqrt(sampling^2 + parameter^2).
        edge, samp_se, n_rows, k = cluster_mean(cell, "v", weight=weight)
        clv_m, _, _, _ = cluster_mean(cell, "clv", weight=weight)
        calib_m, _, _, _ = cluster_mean(cell, "calib", weight=weight)
        par_se, _, _, _ = cluster_mean(cell, "calib_se", weight=weight)
        se = math.sqrt(samp_se**2 + par_se**2) if math.isfinite(samp_se) and math.isfinite(par_se) else math.nan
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
