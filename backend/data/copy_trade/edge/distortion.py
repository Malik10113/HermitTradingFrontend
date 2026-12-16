"""Phase C distortion model: probabilistic gap prediction per delay (roadmap §4.4).

Contract (DESIGN_V2 §2): gap_left is predicted from the absorption A = 1 - exp(-x/kappa[moment])
and ripple gamma * size * exp(-x/rho_s).

Model, in log-odds (z = logit of the clipped price, clip to [0.005, 0.995]):

    z_at - z_before - clocknews = delta * A(x; m) + gamma * size * exp(-x/rho_s) + eps,
    eps ~ N(0, sigma^2),   delta ~ N(mu0, s0^2)

* ``clocknews`` = logit(fair_at) - logit(fair_before) when both fair values are present, else 0.
  Rows without fair values are counted in ``calibration_report["clocknews_missing_share"]``.
* ``mu0`` = logit(clip(price_before + own_edge_shrunk)) - z_before; a null own edge gives mu0 = 0.
* ``fit_distortion`` replaces delta by its prior mean beta * mu0 (v3: beta is fitted jointly with gamma
  by closed-form least squares, floored at 0; beta = 1 is v2).  kappa is chosen per moment type on a
  log grid of 1..C.DISTORTION_KAPPA_MAX_S s (v3; v2 was 1..3600); a moment type whose kappa sits at the
  grid maximum is listed in ``kappa_at_edge``.  Moment types with fewer than 30 rows share one pooled
  kappa; types with no rows take the geometric mean of the free kappas.  rho is chosen on a log grid of
  1..900 s.  Each (kappa, rho) candidate is scored by the sum of squared residuals of the (beta, gamma) fit.
* sigma and s0 come from a method-of-moments split of the final residuals r: regress r^2 on
  [1, A^2].  The intercept is sigma^2 (floored at 1e-8) and the slope is s0^2 (floored at 0).
* ``predict_gap`` computes the normal-normal posterior of delta given the observed move and
  integrates the predicted true probability q = sigmoid(z_before + clocknews + delta) over that
  posterior with 41-point Gauss-Hermite quadrature.  The Bernoulli PIT uses a seeded uniform.

Missing inputs stay null.  Nothing is interpolated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C


@dataclass(frozen=True)
class DistortionFit:
    """Fitted distortion parameters.  kappa_s is keyed by moment type."""

    kappa_s: dict[str, float]
    gamma: float
    rho_s: float
    sigma: float
    n_train: int
    prior_sd: float = 0.0  # s0: prior SD of δ in log-odds, estimated from training residual dispersion
    beta: float = 1.0  # v3: fitted scale on the skill prior mean mu0 (1.0 = v2 behaviour)
    kappa_at_edge: tuple[str, ...] = ()  # v3: moment types whose kappa sits at the grid maximum


_MIDX = {m: i for i, m in enumerate(C.MOMENT_TYPES)}
_CLIP_LO = 0.005
_CLIP_HI = 0.995
# Upper bound is C.DISTORTION_KAPPA_MAX_S (6 h; v2 stopped at 3600 s, where most fits sat).  50 points
# over 1..21600 s keep the log spacing at 0.0885 decades, the same as v2's 41 points over 1..3600 s.
_KAPPA_GRID = np.geomspace(1.0, float(C.DISTORTION_KAPPA_MAX_S), 50)
_RHO_GRID = np.geomspace(1.0, 900.0, 31)
_MIN_TYPE_ROWS = 30
_KAPPA_INIT_S = 60.0
_PASSES = 3
_SIGMA2_FLOOR = 1e-8
_GH_NODES, _GH_WEIGHTS_RAW = np.polynomial.hermite_e.hermegauss(41)
_GH_WEIGHTS = _GH_WEIGHTS_RAW / _GH_WEIGHTS_RAW.sum()
_Z90 = 1.6448536269514722
_N_BINS = 10
_Q_LO = 0.05
_Q_HI = 0.95
_REQUIRED = (
    "event_id",
    "moment_type",
    "delay_s",
    "own_edge_shrunk",
    "size_usd",
    "price_before",
    "price_at",
)


def _logit(p: np.ndarray) -> np.ndarray:
    q = np.clip(p, _CLIP_LO, _CLIP_HI)
    return np.log(q / (1.0 - q))


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.tanh(0.5 * z))


def _col(df: pl.DataFrame, name: str) -> np.ndarray:
    """Float column as numpy with nulls as NaN."""

    return df[name].cast(pl.Float64).fill_null(np.nan).to_numpy()


def _jf(v: Any) -> float | None:
    if v is None:
        return None
    f = float(v)
    return f if np.isfinite(f) else None


def _prepare(df: pl.DataFrame) -> dict[str, np.ndarray]:
    missing = [c for c in _REQUIRED if c not in df.columns]
    if missing:
        raise KeyError(f"distortion: missing columns {missing}")
    names = df["moment_type"].to_list()
    unknown = sorted({m for m in names if m not in _MIDX}, key=str)
    if unknown:
        raise ValueError(f"distortion: unknown moment_type {unknown}")
    midx = np.array([_MIDX[m] for m in names], dtype=np.int64)
    pb = _col(df, "price_before")
    pa = _col(df, "price_at")
    own = _col(df, "own_edge_shrunk")
    size = _col(df, "size_usd")
    x = _col(df, "delay_s")
    z_b = _logit(pb)
    z_a = _logit(pa)
    n = df.height
    if "fair_before" in df.columns and "fair_at" in df.columns:
        fb = _col(df, "fair_before")
        fa = _col(df, "fair_at")
        fair_ok = np.isfinite(fb) & np.isfinite(fa)
        clock = np.where(fair_ok, _logit(fa) - _logit(fb), 0.0)
    else:
        # No fair-value columns: clocknews is 0 for every row (flagged in calibration_report).
        fair_ok = np.zeros(n, dtype=bool)
        clock = np.zeros(n)
    mu0 = np.where(np.isfinite(own), _logit(pb + own) - z_b, 0.0)
    obs = z_a - z_b - clock
    return {
        "midx": midx,
        "x": x,
        "size": size,
        "mu0": mu0,
        "obs": obs,
        "clock": clock,
        "fair_ok": fair_ok,
        "z_b": z_b,
        "pa": pa,
    }


def _residual(
    kappa_row: np.ndarray,
    rho: float,
    x: np.ndarray,
    size: np.ndarray,
    mu0: np.ndarray,
    obs: np.ndarray,
) -> tuple[np.ndarray, float, float, np.ndarray, np.ndarray]:
    """Residual of obs ~ beta * mu0 * a + gamma * g, with (beta, gamma) solved jointly.

    Returns ``(residual, beta, gamma, a, g)``.  The 2-variable least squares is closed form.  If the
    unconstrained beta is negative, beta is floored at 0 and gamma is refit alone (g.obs / g.g).  A
    singular or near-singular design (mu0*a and g collinear, including mu0*a all zero) keeps beta = 1.0
    and fits gamma alone, as in v2.  A zero ripple vector gives gamma = 0.
    """

    a = 1.0 - np.exp(-x / kappa_row)
    g = size * np.exp(-x / rho)
    u = mu0 * a
    uu = float(u @ u)
    ug = float(u @ g)
    gg = float(g @ g)
    uo = float(u @ obs)
    go = float(g @ obs)
    det = uu * gg - ug * ug
    if det <= 1e-12 * uu * gg:
        beta = 1.0
        t = obs - u
        gamma = float(g @ t) / gg if gg > 0.0 else 0.0
    else:
        beta = (gg * uo - ug * go) / det
        gamma = (uu * go - ug * uo) / det
        if beta < 0.0:
            beta = 0.0
            gamma = go / gg if gg > 0.0 else 0.0
    resid = obs - beta * u - gamma * g
    return resid, float(beta), float(gamma), a, g


def fit_distortion(train: pl.DataFrame) -> DistortionFit:
    """Fit on PICTURE rows joined to events' own_edge_shrunk, p_skilled and size_usd.

    Required columns: event_id, moment_type, delay_s, own_edge_shrunk, size_usd, price_before,
    price_at.  Optional: fair_before, fair_at (clocknews), phase, y (unused by the fit).
    """

    d = _prepare(train)
    ok = np.isfinite(d["obs"]) & np.isfinite(d["size"]) & np.isfinite(d["x"]) & (d["x"] > 0)
    if not ok.any():
        raise ValueError(
            "fit_distortion: no usable training rows (need price_before, price_at, size_usd, delay_s > 0)"
        )
    midx = d["midx"][ok]
    x = d["x"][ok]
    size = d["size"][ok]
    mu0 = d["mu0"][ok]
    obs = d["obs"][ok]
    n = int(x.size)
    m_count = len(C.MOMENT_TYPES)
    counts = np.bincount(midx, minlength=m_count)

    free_types = [i for i in range(m_count) if counts[i] >= _MIN_TYPE_ROWS]
    pooled_types = [i for i in range(m_count) if 0 < counts[i] < _MIN_TYPE_ROWS]
    group_of_type = np.full(m_count, -1, dtype=np.int64)
    k = 0
    for i in free_types:
        group_of_type[i] = k
        k += 1
    if pooled_types:
        for i in range(m_count):
            if group_of_type[i] < 0:
                group_of_type[i] = k
        k += 1
    n_groups = k
    row_group = group_of_type[midx]

    def sse_for(kg: np.ndarray, rho: float) -> float:
        r, _, _, _, _ = _residual(kg[row_group], rho, x, size, mu0, obs)
        return float(r @ r)

    best: tuple[float, float, np.ndarray] | None = None
    for rho in _RHO_GRID:
        kg = np.full(n_groups, _KAPPA_INIT_S)
        for _ in range(_PASSES):
            for gi in range(n_groups):
                sses = []
                for kv in _KAPPA_GRID:
                    trial = kg.copy()
                    trial[gi] = kv
                    sses.append(sse_for(trial, float(rho)))
                kg[gi] = _KAPPA_GRID[int(np.argmin(sses))]
        sse = sse_for(kg, float(rho))
        if best is None or sse < best[0]:
            best = (sse, float(rho), kg.copy())
    assert best is not None
    _, rho_best, kg_best = best

    r, beta, gamma, a, _ = _residual(kg_best[row_group], rho_best, x, size, mu0, obs)
    a2 = a * a
    y2 = r * r
    if float(np.ptp(a2)) < 1e-12:
        intercept, slope = float(y2.mean()), 0.0
    else:
        design = np.column_stack([np.ones(n), a2])
        coef = np.linalg.lstsq(design, y2, rcond=None)[0]
        intercept, slope = float(coef[0]), float(coef[1])
    sigma2 = max(intercept, _SIGMA2_FLOOR)
    s0_sq = max(slope, 0.0)

    free_kappas = kg_best[: len(free_types)]
    fallback = float(np.exp(np.mean(np.log(free_kappas)))) if free_types else None
    kappa_s: dict[str, float] = {}
    for i, m in enumerate(C.MOMENT_TYPES):
        gi = group_of_type[i]
        if gi >= 0:
            kappa_s[m] = float(kg_best[gi])
        else:
            assert fallback is not None
            kappa_s[m] = fallback
    kmax = float(_KAPPA_GRID[-1])
    kappa_at_edge = tuple(
        sorted(
            m
            for i, m in enumerate(C.MOMENT_TYPES)
            # Only types with training rows are flagged: a zero-row type inherits a pooled value it did not fit.
            if counts[i] > 0 and group_of_type[i] >= 0 and float(kg_best[group_of_type[i]]) >= kmax
        )
    )
    return DistortionFit(
        kappa_s=kappa_s,
        gamma=float(gamma),
        rho_s=float(rho_best),
        sigma=float(np.sqrt(sigma2)),
        n_train=n,
        prior_sd=float(np.sqrt(s0_sq)),
        beta=float(beta),
        kappa_at_edge=kappa_at_edge,
    )


def predict_gap(fit: DistortionFit, rows: pl.DataFrame) -> pl.DataFrame:
    """DISTORTION_SCHEMA rows: predicted gap mean and 90% interval, pit (null if unresolved), absorption.

    Rows need the fit columns plus ``y`` for the PIT.  Rows with a null price_before, price_at,
    size_usd or delay_s (or delay_s <= 0) get null predictions.  A null own_edge_shrunk uses
    mu0 = 0.  A null outcome gives a null PIT.  ``absorption`` is still computed when the price is
    null.  ``delay_label`` is taken from the frame when present, otherwise it is ``str(delay_s)``.
    """

    d = _prepare(rows)
    n = rows.height
    kappa_t = np.array([fit.kappa_s[m] for m in C.MOMENT_TYPES], dtype=float)
    x = d["x"]
    size = d["size"]
    mu0 = d["mu0"]
    obs = d["obs"]
    clock = d["clock"]
    z_b = d["z_b"]
    pa = d["pa"]
    with np.errstate(all="ignore"):
        kappa_row = kappa_t[d["midx"]]
        a = np.where(x > 0, 1.0 - np.exp(-x / kappa_row), np.nan)
        g = size * np.exp(-x / fit.rho_s)
        valid = (
            np.isfinite(obs)
            & np.isfinite(x)
            & (x > 0)
            & np.isfinite(size)
            & np.isfinite(mu0)
            & np.isfinite(pa)
        )
        sig2 = max(fit.sigma**2, _SIGMA2_FLOOR)
        s0_sq = fit.prior_sd**2
        u = obs - fit.gamma * g
        prior_mu = fit.beta * mu0
        if s0_sq > 0.0:
            var = 1.0 / (1.0 / s0_sq + a * a / sig2)
            mean = (prior_mu / s0_sq + a * u / sig2) * var
        else:
            var = np.zeros(n)
            mean = prior_mu.copy()
        base = z_b + clock
        nodes = mean[:, None] + np.sqrt(var)[:, None] * _GH_NODES[None, :]
        q = _sigmoid(base[:, None] + nodes)
        p = q @ _GH_WEIGHTS
        order = np.argsort(q, axis=1, kind="stable")
        qs = np.take_along_axis(q, order, axis=1)
        cw = np.cumsum(_GH_WEIGHTS[order], axis=1)
        idx = np.arange(n)
        lo_q = qs[idx, np.argmax(cw >= _Q_LO, axis=1)]
        hi_q = qs[idx, np.argmax(cw >= _Q_HI, axis=1)]
        pm = np.where(valid, p - pa, np.nan)
        lo = np.where(valid, lo_q - pa, np.nan)
        hi = np.where(valid, hi_q - pa, np.nan)
        y = _col(rows, "y") if "y" in rows.columns else np.full(n, np.nan)
        unif = np.random.default_rng(C.SEED).random(n)
        pit = np.where(
            valid & (y == 1.0),
            (1.0 - p) + unif * p,
            np.where(valid & (y == 0.0), unif * (1.0 - p), np.nan),
        )

    if "delay_label" in rows.columns:
        delay_label = rows["delay_label"].cast(pl.Utf8)
    else:
        delay_label = rows["delay_s"].cast(pl.Utf8)
    out = pl.DataFrame(
        {
            "event_id": rows["event_id"].cast(pl.Utf8).alias("event_id"),
            "delay_label": delay_label.alias("delay_label"),
            "pred_gap_mean": pl.Series("pred_gap_mean", pm, dtype=pl.Float64, nan_to_null=True),
            "pred_gap_lo90": pl.Series("pred_gap_lo90", lo, dtype=pl.Float64, nan_to_null=True),
            "pred_gap_hi90": pl.Series("pred_gap_hi90", hi, dtype=pl.Float64, nan_to_null=True),
            "pit": pl.Series("pit", pit, dtype=pl.Float64, nan_to_null=True),
            "absorption": pl.Series("absorption", a, dtype=pl.Float64, nan_to_null=True),
            "moment_type": rows["moment_type"].cast(pl.Utf8).alias("moment_type"),
        }
    )
    return C.conform(out, C.DISTORTION_SCHEMA)


def _np(df: pl.DataFrame, name: str) -> np.ndarray:
    return df[name].cast(pl.Float64).fill_null(np.nan).to_numpy()


def _summary(df: pl.DataFrame) -> dict[str, Any]:
    pm = _np(df, "pred_gap_mean")
    gap = _np(df, "gap_left_realised")
    lo = _np(df, "pred_gap_lo90")
    hi = _np(df, "pred_gap_hi90")
    pit = _np(df, "pit")

    ok = np.isfinite(pm) & np.isfinite(gap)
    pm_ok = pm[ok]
    gap_ok = gap[ok]
    order = np.argsort(pm_ok, kind="stable")
    pm_s = pm_ok[order]
    gap_s = gap_ok[order]

    bins: list[dict[str, Any]] = []
    covered: list[bool] = []
    for idx in np.array_split(np.arange(pm_s.size), _N_BINS):
        if idx.size == 0:
            continue
        pred_mean = float(pm_s[idx].mean())
        gb = gap_s[idx]
        n_b = int(idx.size)
        mean_gap = float(gb.mean())
        if n_b > 1:
            se = float(gb.std(ddof=1)) / float(np.sqrt(n_b))
            ci_lo = mean_gap - _Z90 * se
            ci_hi = mean_gap + _Z90 * se
            cov = bool(ci_lo <= pred_mean <= ci_hi)
            covered.append(cov)
        else:
            se = None
            ci_lo = None
            ci_hi = None
            cov = None
        bins.append(
            {
                "n": n_b,
                "mean_pred_gap": _jf(pred_mean),
                "mean_gap_left": _jf(mean_gap),
                "se": _jf(se),
                "ci90_lo": _jf(ci_lo),
                "ci90_hi": _jf(ci_hi),
                "pred_in_ci90": cov,
            }
        )

    pit_ok = pit[np.isfinite(pit)]
    counts, _ = np.histogram(pit_ok, bins=_N_BINS, range=(0.0, 1.0))
    total = int(pit_ok.size)
    shares = [_jf(c / total) if total else None for c in counts]

    in90 = np.isfinite(gap) & np.isfinite(lo) & np.isfinite(hi)
    g90 = None
    if in90.any():
        g90 = float(np.mean((gap[in90] >= lo[in90]) & (gap[in90] <= hi[in90])))

    return {
        "n_rows": int(df.height),
        "n_scored": int(pm_s.size),
        "n_pit": total,
        "mean_pred_gap": _jf(pm_ok.mean()) if pm_ok.size else None,
        "mean_gap_left": _jf(gap_ok.mean()) if gap_ok.size else None,
        "bins": bins,
        "bins_pred_in_ci90_share": _jf(np.mean(covered)) if covered else None,
        "pit_hist_counts": [int(c) for c in counts],
        "pit_hist_shares": shares,
        "pit_mean": _jf(pit_ok.mean()) if total else None,
        "gap_in_pred_interval90_share": _jf(g90),
    }


def calibration_report(pred: pl.DataFrame, picture: pl.DataFrame) -> dict[str, Any]:
    """Bins, 90% coverage, PIT histogram, split by moment_type and phase.

    ``pred`` is DISTORTION_SCHEMA; ``picture`` supplies price_at, the realised gap (``gap_left``, or
    ``y - price_at`` when absent), and optionally ``phase`` and the fair-value columns.  Rows are
    joined on (event_id, delay_label); delay_label is ``str(delay_s)`` when the picture lacks it.
    Bins are deciles of pred_gap_mean (by count).  A bin's 90% normal CI is the mean realised gap
    ± 1.645 · sd / sqrt(n); the bin is covered when the mean predicted gap lies in that CI.  The
    interval-coverage share counts realised gaps inside [pred_gap_lo90, pred_gap_hi90]; it is
    epistemic only, because the realised outcome is Bernoulli.
    """

    if "event_id" not in picture.columns or "price_at" not in picture.columns:
        raise KeyError("calibration_report: picture needs event_id and price_at")
    if "gap_left" not in picture.columns and not {"y"} <= set(picture.columns):
        raise KeyError("calibration_report: picture needs gap_left or y")
    pic = picture
    if "delay_label" not in pic.columns:
        pic = pic.with_columns(pl.col("delay_s").cast(pl.Utf8).alias("delay_label"))
    gap_expr = (
        pl.col("gap_left").cast(pl.Float64)
        if "gap_left" in pic.columns
        else pl.col("y").cast(pl.Float64) - pl.col("price_at").cast(pl.Float64)
    )
    has_phase = "phase" in pic.columns
    has_fair = "fair_before" in pic.columns and "fair_at" in pic.columns
    fair_missing = (
        pl.col("fair_before").is_null() | pl.col("fair_at").is_null() if has_fair else pl.lit(True)
    )
    sel = pic.select(
        [
            pl.col("event_id").cast(pl.Utf8),
            pl.col("delay_label").cast(pl.Utf8),
            gap_expr.alias("gap_left_realised"),
            (pl.col("phase").cast(pl.Utf8) if has_phase else pl.lit(None, dtype=pl.Utf8)).alias("phase"),
            fair_missing.alias("clocknews_missing"),
        ]
    )
    if sel.select(["event_id", "delay_label"]).is_duplicated().any():
        raise ValueError("calibration_report: picture has duplicate (event_id, delay_label)")
    clock_missing_share = _jf(sel["clocknews_missing"].mean()) if sel.height else None

    joined = pred.select(
        [
            "event_id",
            "delay_label",
            "pred_gap_mean",
            "pred_gap_lo90",
            "pred_gap_hi90",
            "pit",
            "moment_type",
        ]
    ).join(sel.drop("clocknews_missing"), on=["event_id", "delay_label"], how="left")

    present_moments = set(joined["moment_type"].drop_nulls().to_list())
    by_moment = {
        m: _summary(joined.filter(pl.col("moment_type") == m))
        for m in C.MOMENT_TYPES
        if m in present_moments
    }
    phases = sorted(joined["phase"].drop_nulls().unique().to_list()) if has_phase else []
    by_phase = {
        p: _summary(joined.filter(pl.col("phase") == p)) for p in phases
    }
    return {
        "contracts_version": C.CONTRACTS_V2_VERSION,
        "clocknews_missing_share": clock_missing_share,
        "phase_available": has_phase,
        "overall": _summary(joined),
        "by_moment_type": by_moment,
        "by_phase": by_phase,
    }
