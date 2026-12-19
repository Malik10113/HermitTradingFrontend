"""P3: CLV against an outside sharp close (Pinnacle / Betfair Exchange) plus that close's
calibration term fitted on outside history dated before the test month (Kaunitz et al. 2017)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2.common import (
    assign_cells,
    cluster_mean,
    empty_estimates,
    estimates_frame,
)
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

_DEVIG_METHODS = ("multiplicative", "shin", "power")
_MIN_MATCHES = 200
_LEGS = ("home", "draw", "away")
_TOL = 1e-12
_MAX_ITER = 1000


def _multiplicative(b: np.ndarray) -> np.ndarray:
    return b / b.sum(axis=1, keepdims=True)


def _shin(b: np.ndarray) -> np.ndarray:
    """Shin (1993) via the fixed point of Strumbelj (2014). ``b`` is (m, 3) implied probabilities
    with overround B > 1 in every row. Returns (m, 3)."""
    n = b.shape[1]
    total = b.sum(axis=1, keepdims=True)
    z = np.zeros((b.shape[0], 1))
    b2 = b**2 / total
    for _ in range(_MAX_ITER):
        root = np.sqrt(z**2 + 4.0 * (1.0 - z) * b2)
        z_new = (root.sum(axis=1, keepdims=True) - 2.0) / (n - 2)
        done = np.max(np.abs(z_new - z)) < _TOL
        z = z_new
        if done:
            break
    z = np.clip(z, 0.0, 1.0 - 1e-9)
    root = np.sqrt(z**2 + 4.0 * (1.0 - z) * b2)
    return (root - z) / (2.0 * (1.0 - z))


def _power(b: np.ndarray) -> np.ndarray:
    """Find k in [0.5, 2] with sum(b_i ** k) = 1 by bisection, p_i = b_i ** k. Rows whose root is
    not bracketed by [0.5, 2] are returned as NaN (no silent fallback)."""
    m = b.shape[0]

    def f(k: np.ndarray) -> np.ndarray:
        return (b ** k[:, None]).sum(axis=1) - 1.0

    lo = np.full(m, 0.5)
    hi = np.full(m, 2.0)
    bracketed = (f(lo) > 0) & (f(hi) <= 0)
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        above = f(mid) > 0
        lo = np.where(above, mid, lo)
        hi = np.where(above, hi, mid)
    k = 0.5 * (lo + hi)
    p = b ** k[:, None]
    p = p / p.sum(axis=1, keepdims=True)
    p[~bracketed] = np.nan
    return p


def devig(odds_home: np.ndarray, odds_draw: np.ndarray, odds_away: np.ndarray,
          method: str = "shin") -> np.ndarray:
    """Fair probabilities, shape (n, 3) in home/draw/away order; method in
    {"multiplicative", "shin", "power"}. Rows with a missing or non-positive odd are NaN.

    Rows with no overround (sum of 1/odds <= 1, e.g. exchange prices) are returned
    multiplicatively normalised under every method. Power rows whose root lies outside
    k in [0.5, 2] are NaN."""
    if method not in _DEVIG_METHODS:
        raise ValueError(f"edge2 outside: devig method must be one of {_DEVIG_METHODS}, got {method!r}")
    odds = np.column_stack([np.asarray(x, dtype=float) for x in (odds_home, odds_draw, odds_away)])
    out = np.full((odds.shape[0], 3), np.nan)
    valid = np.all(np.isfinite(odds) & (odds > 0), axis=1)
    if not valid.any():
        return out
    b = 1.0 / odds[valid]
    total = b.sum(axis=1)
    overround = total > 1.0
    probs = _multiplicative(b)
    if method == "shin" and overround.any():
        probs[overround] = _shin(b[overround])
    elif method == "power" and overround.any():
        probs[overround] = _power(b[overround])
    out[valid] = probs
    return out


def _source(cfg: dict[str, Any]) -> str:
    source = cfg.get("outside_source")
    if source not in ("pinnacle", "betfair_exchange"):
        raise ValueError(f"edge2 outside_close: cfg['outside_source'] must be 'pinnacle' or "
                         f"'betfair_exchange', got {source!r}")
    return source


def _calibrator(cfg: dict[str, Any]):
    cal = cfg.get("calibrator")
    if cal is None:
        raise ValueError("edge2 outside_close: cfg['calibrator'] is required")
    if isinstance(cal, str):
        from backend.data.challenge.edge2.calibrate import FACTORIES

        if cal not in FACTORIES:
            raise ValueError(f"edge2 outside_close: unknown calibrator {cal!r}")
        return FACTORIES[cal]
    return cal


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    source = _source(cfg)
    method = cfg.get("devig", "shin")
    factory = _calibrator(cfg)
    test_month = cfg["test_month"]
    state: dict[str, Any] = {"usable": False, "source": source, "devig": method,
                             "n_history_matches": 0, "calibrator": None}
    hist = train.history_before(test_month)
    if hist is None:
        return state
    hist = hist.filter((pl.col("source") == source) & (pl.col("stale") == False))  # noqa: E712
    if hist.height == 0:
        return state
    probs = devig(hist["odds_home"].to_numpy(), hist["odds_draw"].to_numpy(),
                  hist["odds_away"].to_numpy(), method)
    result = hist["result"].to_numpy()
    ok = np.all(np.isfinite(probs), axis=1) & np.isin(result, ["H", "D", "A"])
    n = int(ok.sum())
    state["n_history_matches"] = n
    if n < _MIN_MATCHES:
        return state
    idx = np.nonzero(ok)[0]
    p = np.concatenate([probs[ok, 0], probs[ok, 1], probs[ok, 2]])
    y = np.concatenate([result[ok] == "H", result[ok] == "D", result[ok] == "A"]).astype(float)
    groups = np.concatenate([idx, idx, idx])
    cal = factory(p, y, groups)
    state.update(usable=True, calibrator=cal)
    return state


def _leg_probability(frame: pl.DataFrame) -> pl.Expr:
    return (pl.when(pl.col("leg") == "home").then(pl.col("p_home"))
            .when(pl.col("leg") == "draw").then(pl.col("p_draw"))
            .when(pl.col("leg") == "away").then(pl.col("p_away"))
            .otherwise(None))


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Per (price_band, timing) cell. Quotes with non-finite devig probabilities are dropped before
    one quote per match is chosen (sort by kickoff_date, odds_home, odds_draw, odds_away); duplicates
    and entries without a usable close are counted in the note. Per entry v = clv + calib; edge =
    weighted mean of v. se = sqrt(se_samp^2 + se_par^2), where se_samp is the cluster_mean se of v
    (sampling variance including the calibration term) and se_par is the weighted mean of the
    per-entry calibration se (conservative: perfectly correlated bound)."""
    if not state.get("usable"):
        return empty_estimates()
    source = state["source"]
    method = state["devig"]
    weight = cfg.get("weight", "match")
    cal = state["calibrator"]
    pre = test.entries.filter(pl.col("phase") == "pre_match")
    if test.outside is None or pre.height == 0:
        return empty_estimates()

    out = test.outside.filter((pl.col("source") == source) & (pl.col("stale") == False))  # noqa: E712
    if out.height == 0:
        return empty_estimates()
    probs = devig(out["odds_home"].to_numpy(), out["odds_draw"].to_numpy(),
                  out["odds_away"].to_numpy(), method)
    quotes = out.with_columns(
        pl.Series("p_home", probs[:, 0]), pl.Series("p_draw", probs[:, 1]),
        pl.Series("p_away", probs[:, 2]),
    )
    # Drop quotes whose devig probabilities are not all finite BEFORE choosing one per match, so a
    # NaN quote never shadows a valid one. Among the valid quotes pick deterministically.
    quotes = quotes.filter(pl.col("p_home").is_finite() & pl.col("p_draw").is_finite()
                           & pl.col("p_away").is_finite())
    quotes = quotes.sort(["kickoff_date", "odds_home", "odds_draw", "odds_away"], nulls_last=True)
    n_duplicate_quotes = quotes.height - quotes["match_key"].n_unique()
    ref = quotes.unique(subset=["match_key"], keep="first", maintain_order=True).select(
        ["match_key", "p_home", "p_draw", "p_away"])
    joined = pre.join(ref, on="match_key", how="inner")
    dropped = pre.height - joined.height
    if joined.height == 0:
        return empty_estimates()

    q_leg = joined.with_columns(_leg_probability(joined).alias("q_leg")).filter(
        pl.col("q_leg").is_not_null() & pl.col("token").str.to_uppercase().is_in(["YES", "NO"]))
    if q_leg.height == 0:
        return empty_estimates()
    dropped += joined.height - q_leg.height
    is_yes = (pl.col("token").str.to_uppercase() == "YES")
    frame = q_leg.with_columns(
        pl.when(is_yes).then(pl.col("q_leg")).otherwise(1.0 - pl.col("q_leg")).alias("q"),
        pl.when(is_yes).then(1.0).otherwise(-1.0).alias("sign"),
    )
    frame = frame.with_columns((pl.col("q") - pl.col("price") - pl.col("fee")).alias("clv"))
    q_arr = frame["q_leg"].to_numpy()
    bias, bias_se = cal.bias(q_arr)
    frame = frame.with_columns(
        pl.Series("calib", frame["sign"].to_numpy() * np.asarray(bias, dtype=float)),
        pl.Series("se_calib", np.abs(np.asarray(bias_se, dtype=float))),
    )
    frame = frame.with_columns((pl.col("clv") + pl.col("calib")).alias("v"))
    frame = assign_cells(frame)

    note_common = (f"devig={method}; source={source}; calibrator={getattr(cal, 'kind', '?')}; "
                   f"n_history_matches={state['n_history_matches']}; "
                   f"dropped_no_outside_close={dropped}; "
                   f"duplicate_outside_quotes={n_duplicate_quotes}; weight={weight}; "
                   "calib sign=+1 YES, -1 NO (leg probability inverted)")
    rows: list[dict] = []
    cells = frame.partition_by(["price_band", "timing"], as_dict=True, maintain_order=False)
    for band, timing in sorted(cells.keys()):
        sub = cells[(band, timing)]
        # Sampling part: cell mean of per-entry v = clv + calib with its own variance. Parameter
        # part: weighted mean of the per-entry calibration se (perfectly correlated bound: the
        # Calibrator protocol exposes no gradient). se = sqrt(sampling^2 + parameter^2).
        edge, samp_se, n_rows, k = cluster_mean(sub, "v", weight=weight)
        clv, _, _, _ = cluster_mean(sub, "clv", weight=weight)
        calib, _, _, _ = cluster_mean(sub, "calib", weight=weight)
        par_se, _, _, _ = cluster_mean(sub, "se_calib", weight=weight)
        se = math.sqrt(samp_se**2 + par_se**2) if math.isfinite(samp_se) and math.isfinite(par_se) \
            else math.nan
        rows.append({
            "method": "outside_close",
            "estimand": f"outside_{source}_clv_plus_calibration",
            "price_band": band, "timing": timing,
            "n_entries": n_rows, "n_matches": k,
            "edge": edge if math.isfinite(edge) else None,
            "se": se if math.isfinite(se) else None,
            "clv": clv if math.isfinite(clv) else None,
            "calib": calib if math.isfinite(calib) else None,
            "note": note_common,
        })
    return estimates_frame(rows) if rows else empty_estimates()


METHOD = MethodSpec(name="outside_close", phase="pre_match", fit=_fit, estimate=_estimate,
                    needs=("outside", "outside_history"))
