"""I3: Poisson in-play fair price from the kickoff 1X2 prices, score and game clock (Dixon & Robinson
1998, simplified). A calibrator fitted on training months maps the model probability to q; the
per-share model edge is ``q - price - fee``. Two estimands per cell: ``poisson_predicted`` (the
mean model edge; informational, not an outcome test) and ``poisson_selected_realised`` (the
realised ``outcome - price - fee`` over entries whose model edge is positive; the outcome test)."""

from __future__ import annotations

import math
from functools import lru_cache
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

LEGS: tuple[str, ...] = ("home", "draw", "away")
_LEG_INDEX = {"home": 0, "draw": 1, "away": 2}
ESTIMAND_PREDICTED = "poisson_predicted"
ESTIMAND_SELECTED = "poisson_selected_realised"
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


BREAK_KINDS: tuple[str, ...] = ("halftime", "second_half")


def _breaks(events: pl.DataFrame | None) -> dict[str, tuple[float, float]]:
    """match_key -> (halftime, second_half) wallclock minutes since kickoff. Only matches with both
    rows, finite, and second_half >= halftime are present; every other match has no break window."""
    if events is None or events.height == 0:
        return {}
    sub = events.filter(
        pl.col("kind").is_in(list(BREAK_KINDS)) & pl.col("minute").is_not_null()
        & pl.col("minute").is_finite()
    )
    seen: dict[str, dict[str, float]] = {}
    for mk, kind, mi in sub.select("match_key", "kind", "minute").iter_rows():
        d = seen.setdefault(mk, {})
        d[kind] = min(float(mi), d.get(kind, math.inf))
    return {
        mk: (d["halftime"], d["second_half"]) for mk, d in seen.items()
        if "halftime" in d and "second_half" in d and d["second_half"] >= d["halftime"]
    }


def game_minute(minute: float, halftime: float, second_half: float) -> float:
    """Wallclock minutes since kickoff -> game minutes. The clock is frozen from the halftime event
    to the second-half event; the break length is never assumed beyond those two rows."""
    if minute <= halftime:
        return minute
    if minute < second_half:
        return halftime
    return minute - (second_half - halftime)


def _model_frame(inputs: Inputs) -> pl.DataFrame:
    """In-play entries inside the price grid, with cell labels, the model price ``m`` (YES
    probability of the leg; NO token = 1 - prob), ``model_ok`` (False = skipped) and ``no_halftime``
    (True when the entry is skipped only because its match lacks a halftime / second_half pair)."""
    ent = assign_cells(inputs.entries.filter(pl.col("phase") == "in_play"))
    lam = _kickoff_intensities(inputs.tokens)
    breaks = _breaks(inputs.events)
    m_vals: list[float | None] = []
    nh_vals: list[bool] = []
    for row in ent.select("match_key", "token", "leg", "minute", "home_score", "away_score",
                          "outcome").iter_rows(named=True):
        m: float | None = None
        no_ht = False
        li = lam.get(row["match_key"])
        if (li is not None and row["token"] in ("YES", "NO") and row["leg"] in _LEG_INDEX
                and _ok_num(row["minute"]) and row["home_score"] is not None
                and row["away_score"] is not None and row["outcome"] is not None):
            br = breaks.get(row["match_key"])
            if br is None:
                no_ht = True
            else:
                gm = game_minute(float(row["minute"]), br[0], br[1])
                prob = fair_prices(li[0], li[1], gm, int(row["home_score"]),
                                   int(row["away_score"]))[_LEG_INDEX[row["leg"]]]
                m = prob if row["token"] == "YES" else 1.0 - prob
        m_vals.append(m)
        nh_vals.append(no_ht)
    ok = [m is not None for m in m_vals]
    return ent.with_columns(
        pl.Series("m", m_vals, dtype=pl.Float64),
        pl.Series("model_ok", ok, dtype=pl.Boolean),
        pl.Series("no_halftime", nh_vals, dtype=pl.Boolean),
    )


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    factory = cfg.get("calibrator")
    if factory is None:
        raise ValueError("poisson_cv: cfg['calibrator'] is required")
    frame = _model_frame(train)
    valid = frame.filter(pl.col("model_ok"))
    skipped = frame.height - valid.height
    no_ht = int(frame["no_halftime"].sum())
    if valid.height == 0:
        return {"calibrator": None, "n_train": 0, "skipped_train": skipped,
                "no_halftime_train": no_ht}
    m = np.clip(valid["m"].to_numpy(), *MODEL_CLIP)
    y = valid["outcome"].to_numpy().astype(float)
    groups = np.array(valid["match_key"].to_list(), dtype=object)
    cal = factory(m, y, groups)
    return {"calibrator": cal, "n_train": valid.height, "skipped_train": skipped,
            "no_halftime_train": no_ht}


def _predicted_row(base: dict[str, Any], cell: pl.DataFrame, weight: str, se_cal: float,
                   common: str) -> dict[str, Any]:
    """Informational: mean model edge q - price - fee over all valid entries of the cell. The
    sampling se (clustered) is combined with the calibrator's parameter se. No p-value: this row
    is not an outcome test and must not enter the BH family."""
    mean, se_s, _, k = cluster_mean(cell, "e_hat", weight=weight)
    extra = ""
    if k < 2:
        extra = "single_match_cell: no variance; "
        se = math.nan
    elif not math.isfinite(se_cal):
        se = se_s
        extra = "calib_se_unavailable: se is sampling only; "
    else:
        se = math.sqrt(se_s * se_s + se_cal * se_cal)
    note = (f"predicted; not an outcome test (q - price - fee from the train-fitted model); "
            f"{extra}calib_se={se_cal:.6g}; {common}")
    return {**base, "estimand": ESTIMAND_PREDICTED, "n_entries": cell.height, "n_matches": k,
            "edge": mean, "se": se, "p_value": None, "clv": None, "calib": mean, "note": note}


def _selected_row(base: dict[str, Any], cell: pl.DataFrame, weight: str, common: str
                  ) -> dict[str, Any]:
    """The outcome test: realised outcome - price - fee over entries whose predicted edge is > 0."""
    sel = cell.filter(pl.col("e_hat") > 0)
    if sel.height == 0:
        return {**base, "estimand": ESTIMAND_SELECTED, "n_entries": 0, "n_matches": 0,
                "note": f"no_positive_predicted_edge; {common}"}
    mean, se, _, k = cluster_mean(sel, "realised", weight=weight)
    calib, _, _, _ = cluster_mean(sel, "e_hat", weight=weight)
    extra = "single_match_cell: no variance; " if k < 2 else ""
    note = (f"selected_realised: entries with predicted edge > 0; realised outcome - price - fee; "
            f"{extra}calib=mean predicted edge over the same entries; {common}")
    return {**base, "estimand": ESTIMAND_SELECTED, "n_entries": sel.height, "n_matches": k,
            "edge": mean, "se": se, "clv": None, "calib": calib, "note": note}


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    weight = cfg.get("weight", "match")
    if weight not in ("match", "fill"):
        raise ValueError(f"poisson_cv: weight must be 'match' or 'fill', got {weight!r}")
    frame = _model_frame(test)
    if frame.height == 0:
        return empty_estimates()
    cal = (state or {}).get("calibrator")
    ok = np.array(frame["model_ok"].to_list(), dtype=bool)
    nh = np.array(frame["no_halftime"].to_list(), dtype=bool)
    n_rows = frame.height
    e_hat = np.full(n_rows, math.nan)  # q - price - fee (model edge, per share)
    realised = np.full(n_rows, math.nan)  # outcome - price - fee (per share)
    se_row = np.full(n_rows, math.nan)  # calibrator parameter se at each entry's model price
    if cal is not None and ok.any():
        sub = frame.filter(pl.col("model_ok"))
        m_c = np.clip(sub["m"].to_numpy(), *MODEL_CLIP)
        q = np.asarray(cal.predict(m_c), dtype=float)
        _, bias_se = cal.bias(m_c)
        price = sub["price"].to_numpy()
        fee = sub["fee"].to_numpy()
        outcome = sub["outcome"].to_numpy().astype(float)
        e_hat[ok] = q - price - fee
        realised[ok] = outcome - price - fee
        se_row[ok] = np.asarray(bias_se, dtype=float)
    pb = frame["price_band"].to_list()
    tm = frame["timing"].to_list()
    mk = frame["match_key"].to_list()
    cells: dict[tuple[str, str], list[int]] = {}
    for i, key in enumerate(zip(pb, tm)):
        cells.setdefault(key, []).append(i)
    rows: list[dict[str, Any]] = []
    for (p_band, timing) in sorted(cells):
        idx = cells[(p_band, timing)]
        valid = [i for i in idx if ok[i]]
        skipped = len(idx) - len(valid)
        no_ht = int(nh[idx].sum())
        common = f"skipped_entries={skipped}; no_halftime_events={no_ht}; weight={weight}"
        base = {"method": METHOD.name, "price_band": p_band, "timing": timing}
        if cal is None or not valid:
            why = "no_training_model" if cal is None else "no_valid_entries"
            for est in (ESTIMAND_PREDICTED, ESTIMAND_SELECTED):
                rows.append({**base, "estimand": est, "n_entries": 0, "n_matches": 0,
                             "note": f"{why}; {common}"})
            continue
        se_vals = se_row[valid]
        se_cal = float(se_vals.mean()) if np.all(np.isfinite(se_vals)) else math.nan
        cell = pl.DataFrame({
            "match_key": [mk[i] for i in valid],
            "e_hat": e_hat[valid],
            "realised": realised[valid],
        })
        rows.append(_predicted_row(base, cell, weight, se_cal, common))
        rows.append(_selected_row(base, cell, weight, common))
    return estimates_frame(rows)


METHOD = MethodSpec(name="poisson_cv", phase="in_play", fit=_fit, estimate=_estimate, needs=("events",))
