"""I3: Poisson in-play fair price from the kickoff 1X2 prices, score and clock (Dixon & Robinson
1998, simplified), used as a control variate with a PPI++ power-tuned outcome correction."""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2.common import assign_cells, empty_estimates, estimates_frame
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

LEGS: tuple[str, ...] = ("home", "draw", "away")
_LEG_INDEX = {"home": 0, "draw": 1, "away": 2}
ESTIMAND = "poisson_power_tuned"
GOALS_MAX = 10  # goals are truncated at 10 per side; outcome triples are renormalised
MODEL_CLIP = (0.01, 0.99)

_K = np.arange(GOALS_MAX + 1)
_LGAMMA = np.array([math.lgamma(k + 1.0) for k in range(GOALS_MAX + 1)])
_DIFF = _K[:, None] - _K[None, :]  # x - y for x, y in 0..10
_LAM = np.round(0.05 + 0.01 * np.arange(396), 2)  # 0.05 .. 4.00 step 0.01 (inclusive)
_GRID: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None


def _pmf(mu: Any) -> np.ndarray:
    """Poisson pmf on 0..GOALS_MAX, one row per mean. mu = 0 gives a point mass at 0."""
    mu = np.asarray(mu, dtype=float).reshape(-1, 1)
    safe = np.where(mu > 0, mu, 1.0)
    p = np.exp(-mu + _K * np.log(safe) - _LGAMMA)
    return np.where(mu > 0, p, (_K == 0).astype(float))


def _joint(px: np.ndarray, py: np.ndarray, d: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(P home, P draw, P away) of final goal margins for home goals ~ px and away goals ~ py.
    ``d`` is the current away-minus-home lead: home wins iff X - Y > d, draw iff X - Y == d.
    Rows index px, columns index py; each triple is renormalised over the truncated support."""
    m_h = (_DIFF > d).astype(float)
    m_d = (_DIFF == d).astype(float)
    m_a = (_DIFF < d).astype(float)
    h = px @ m_h @ py.T
    dr = px @ m_d @ py.T
    a = px @ m_a @ py.T
    tot = h + dr + a
    return h / tot, dr / tot, a / tot


def _grid() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Full-match 1X2 for every (lambda_home, lambda_away) on the grid; computed once."""
    global _GRID
    if _GRID is None:
        p = _pmf(_LAM)
        _GRID = _joint(p, p, 0)
    return _GRID


@lru_cache(maxsize=65536)
def _implied(t0: float, t1: float, t2: float) -> tuple[float, float]:
    ph, pd, pa = _grid()
    err = (ph - t0) ** 2 + (pd - t1) ** 2 + (pa - t2) ** 2
    cand = err <= err.min() + 1e-12
    sums = _LAM[:, None] + _LAM[None, :]
    score = np.where(cand, sums, np.inf)
    i, j = np.unravel_index(int(np.argmin(score)), score.shape)
    return float(_LAM[i]), float(_LAM[j])


def implied_intensities(p_home: float, p_draw: float, p_away: float) -> tuple[float, float]:
    """Full-match goal rates (lambda_home, lambda_away) whose independent-Poisson 1X2 matches the
    normalised inputs as closely as possible."""
    t = np.array([p_home, p_draw, p_away], dtype=float)
    if not np.all(np.isfinite(t)) or np.any(t < 0) or t.sum() <= 0:
        raise ValueError(f"poisson: implied_intensities needs finite non-negative inputs, got {t.tolist()}")
    t = t / t.sum()
    return _implied(float(t[0]), float(t[1]), float(t[2]))


def fair_prices(lam_home: float, lam_away: float, minute: float, home_score: int, away_score: int,
                *, match_minutes: float = 95.0) -> tuple[float, float, float]:
    """(P(home), P(draw), P(away)) at minute given the score, with the remaining rates scaled
    by the remaining share of match_minutes."""
    for name, x in (("lam_home", lam_home), ("lam_away", lam_away), ("minute", minute),
                    ("match_minutes", match_minutes)):
        if not math.isfinite(x):
            raise ValueError(f"poisson: fair_prices {name} must be finite, got {x!r}")
    if lam_home < 0 or lam_away < 0 or match_minutes <= 0:
        raise ValueError("poisson: fair_prices needs non-negative rates and positive match_minutes")
    r = min(max((match_minutes - minute) / match_minutes, 0.0), 1.0)
    px = _pmf([lam_home * r])
    py = _pmf([lam_away * r])
    d = int(away_score) - int(home_score)
    h, dr, a = _joint(px, py, d)
    return float(h[0, 0]), float(dr[0, 0]), float(a[0, 0])


def _ok_num(x: Any) -> bool:
    return x is not None and math.isfinite(float(x))


def _kickoff_intensities(tokens: pl.DataFrame) -> dict[str, tuple[float, float]]:
    """match_key -> (lambda_home, lambda_away) from the kickoff YES prices of all three legs.
    Matches missing a leg, or with a non-positive price, are absent (their entries are skipped)."""
    sub = tokens.filter(
        (pl.col("token") == "YES") & pl.col("leg").is_in(list(LEGS))
        & pl.col("kickoff_price").is_not_null() & pl.col("kickoff_price").is_finite()
    )
    legs: dict[str, dict[str, float]] = {}
    for mk, leg, kp in sub.select("match_key", "leg", "kickoff_price").iter_rows():
        legs.setdefault(mk, {}).setdefault(leg, float(kp))
    out: dict[str, tuple[float, float]] = {}
    for mk, d in legs.items():
        if len(d) != 3:
            continue
        p = (d["home"], d["draw"], d["away"])
        if min(p) <= 0:
            continue
        out[mk] = implied_intensities(*p)
    return out


def _model_frame(inputs: Inputs) -> pl.DataFrame:
    """In-play entries inside the price grid, with cell labels, the model price ``m`` (YES
    probability of the leg; NO token = 1 - prob) and ``model_ok`` (False = skipped)."""
    ent = assign_cells(inputs.entries.filter(pl.col("phase") == "in_play"))
    lam = _kickoff_intensities(inputs.tokens)
    m_vals: list[float | None] = []
    for row in ent.select("match_key", "token", "leg", "minute", "home_score", "away_score",
                          "outcome").iter_rows(named=True):
        m: float | None = None
        li = lam.get(row["match_key"])
        if (li is not None and row["token"] in ("YES", "NO") and row["leg"] in _LEG_INDEX
                and _ok_num(row["minute"]) and row["home_score"] is not None
                and row["away_score"] is not None and row["outcome"] is not None):
            prob = fair_prices(li[0], li[1], float(row["minute"]), int(row["home_score"]),
                               int(row["away_score"]))[_LEG_INDEX[row["leg"]]]
            m = prob if row["token"] == "YES" else 1.0 - prob
        m_vals.append(m)
    ok = [m is not None for m in m_vals]
    return ent.with_columns(
        pl.Series("m", m_vals, dtype=pl.Float64),
        pl.Series("model_ok", ok, dtype=pl.Boolean),
    )


def _combine(a: np.ndarray, b: np.ndarray, n: np.ndarray, d: np.ndarray, se_cal: float,
             weight: str) -> dict[str, Any]:
    """Power-tuned combination of the direct settle edge A and the model-control B, per cell.

    ``a``, ``b``, ``d``, ``n`` are per-match arrays: mean of outcome-price-fee, mean of
    m-price-fee, mean calibration bias (predict(m) - m) and entry count. ``se_cal`` is the
    calibration standard error of the cell mean (NaN if unavailable). ``weight="match"`` averages
    matches equally; ``"fill"`` weights each match by its entry count (row mean). Influence
    functions give Var(A), Var(B_model), Cov; Var(B) adds se_cal^2 (calibration uncertainty)."""
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    d = np.asarray(d, dtype=float)
    n = np.asarray(n, dtype=float)
    k = a.size
    w = n if weight == "fill" else np.ones(k)
    wsum = float(w.sum())
    big_a = float((w * a).sum() / wsum)
    big_b_model = float((w * b).sum() / wsum)
    calib = float((w * d).sum() / wsum)
    out: dict[str, Any] = {"k": k, "A": big_a, "clv": big_b_model, "calib": calib}
    if k < 2:
        return {**out, "edge": big_a, "se": math.nan, "lam": 0.0,
                "extra": "single_match_cell: no variance; edge is the direct settle estimate"}
    wbar = wsum / k
    ua = w * (a - big_a) / wbar
    ub = w * (b - big_b_model) / wbar
    den = k * (k - 1)
    var_a = float((ua * ua).sum() / den)
    var_bm = float((ub * ub).sum() / den)
    cov = float((ua * ub).sum() / den)
    if not math.isfinite(se_cal):
        return {**out, "edge": big_a, "se": math.sqrt(max(var_a, 0.0)), "lam": 0.0,
                "extra": "calib_se_unavailable: lambda=0, edge is the direct settle estimate"}
    var_b = var_bm + se_cal * se_cal
    denom = var_a + var_b - 2.0 * cov
    lam = 0.0
    if denom > 0:
        lam = min(max((var_a - cov) / denom, 0.0), 1.0)
    edge = (1.0 - lam) * big_a + lam * (big_b_model + calib)
    var = (1 - lam) ** 2 * var_a + lam ** 2 * var_b + 2 * lam * (1 - lam) * cov
    return {**out, "edge": edge, "se": math.sqrt(max(var, 0.0)), "lam": lam, "extra": ""}


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    factory = cfg.get("calibrator")
    if factory is None:
        raise ValueError("poisson_cv: cfg['calibrator'] is required")
    frame = _model_frame(train)
    valid = frame.filter(pl.col("model_ok"))
    skipped = frame.height - valid.height
    if valid.height == 0:
        return {"calibrator": None, "n_train": 0, "skipped_train": skipped}
    m = np.clip(valid["m"].to_numpy(), *MODEL_CLIP)
    y = valid["outcome"].to_numpy().astype(float)
    groups = np.array(valid["match_key"].to_list(), dtype=object)
    cal = factory(m, y, groups)
    return {"calibrator": cal, "n_train": valid.height, "skipped_train": skipped}


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    weight = cfg.get("weight", "match")
    if weight not in ("match", "fill"):
        raise ValueError(f"poisson_cv: weight must be 'match' or 'fill', got {weight!r}")
    frame = _model_frame(test)
    if frame.height == 0:
        return empty_estimates()
    cal = (state or {}).get("calibrator")
    ok = np.array(frame["model_ok"].to_list(), dtype=bool)
    n_rows = frame.height
    a = np.full(n_rows, math.nan)
    b = np.full(n_rows, math.nan)
    d = np.full(n_rows, math.nan)
    se = np.full(n_rows, math.nan)
    if cal is not None and ok.any():
        sub = frame.filter(pl.col("model_ok"))
        m_c = np.clip(sub["m"].to_numpy(), *MODEL_CLIP)
        bias, bias_se = cal.bias(m_c)
        price = sub["price"].to_numpy()
        fee = sub["fee"].to_numpy()
        outcome = sub["outcome"].to_numpy().astype(float)
        a[ok] = outcome - price - fee
        b[ok] = m_c - price - fee
        d[ok] = np.asarray(bias, dtype=float)
        se[ok] = np.asarray(bias_se, dtype=float)
    pb = frame["price_band"].to_list()
    tm = frame["timing"].to_list()
    mk = frame["match_key"].to_list()
    cells: dict[tuple[str, str], list[int]] = {}
    for i, key in enumerate(zip(pb, tm)):
        cells.setdefault(key, []).append(i)
    rows: list[dict[str, Any]] = []
    for (p_band, timing) in sorted(cells):
        idx = cells[(p_band, timing)]
        skipped = sum(1 for i in idx if not ok[i])
        base = {"method": METHOD.name, "estimand": ESTIMAND, "price_band": p_band, "timing": timing}
        valid = [i for i in idx if ok[i]]
        if cal is None or not valid:
            why = "no_training_model" if cal is None else "no_valid_entries"
            rows.append({**base, "n_entries": 0, "n_matches": 0,
                         "note": f"{why}; skipped_entries={skipped}; weight={weight}"})
            continue
        clusters: dict[str, list[int]] = {}
        for i in valid:
            clusters.setdefault(mk[i], []).append(i)
        keys = sorted(clusters)
        n = np.array([len(clusters[key]) for key in keys], dtype=float)
        a_bar = np.array([a[clusters[key]].mean() for key in keys])
        b_bar = np.array([b[clusters[key]].mean() for key in keys])
        d_bar = np.array([d[clusters[key]].mean() for key in keys])
        se_vals = se[valid]
        se_cal = float(se_vals.mean()) if np.all(np.isfinite(se_vals)) else math.nan
        res = _combine(a_bar, b_bar, n, d_bar, se_cal, weight)
        note = (f"lambda={res['lam']:.4f}; skipped_entries={skipped}; weight={weight}; "
                f"calib_se={se_cal:.6g}")
        if res["extra"]:
            note += f"; {res['extra']}"
        rows.append({**base, "n_entries": len(valid), "n_matches": res["k"],
                     "edge": res["edge"], "se": res["se"], "clv": res["clv"],
                     "calib": res["calib"], "note": note})
    return estimates_frame(rows)


METHOD = MethodSpec(name="poisson_cv", phase="in_play", fit=_fit, estimate=_estimate, needs=("events",))
