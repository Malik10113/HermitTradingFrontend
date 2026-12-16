"""Skill identification v2: two-group empirical-Bayes mixture over wallets (roadmap §2, Phase A).

Contract (DESIGN_V2 §2).  Units are wallet x match.  Point-in-time: a month uses only
lots resolved strictly before the month start.

Model (per wallet ``w``, statistic ``x_w`` with standard error ``se_w``), one common ``tau``:

* null group:    ``x_w ~ N(0, se_w^2 + tau^2)``    (fair price; heterogeneous noise-level spread);
* skilled group: ``x_w ~ N(mu, se_w^2 + tau^2)``    with ``mu >= _MU_FLOOR`` (0.01, one tick);
* ``pi`` (skilled share) ``~ Beta(prior)``, posterior on a 1001-point grid given the fit.

``mu`` and ``tau`` are maximum-likelihood estimates from EM over both groups (``tau`` on the grid
``_TAU_GRID``; deterministic; several fixed initialisations, best marginal likelihood kept).  Used
for ``p_skilled`` and the shrinkage.  A skilled wallet is therefore a positive location shift of
the null, not a high-dispersion group centred at zero.

The ``pi`` posterior integrates ``mu`` over a uniform grid ``_MU_GRID`` in [0.01, 0.30] and ``tau``
over ``_TAU_POST_GRID`` (equal weights), so a null population is not sharpened by a ``mu``/``tau``
fitted to noise.  Reported
``pi_lo90`` / ``pi_hi90`` are the bounds of the 90% **highest-posterior-density** set on the
1001-point grid (not equal-tailed quantiles); ``pi_mean`` is the posterior mean.  Everything is
evaluated in log space.  (``_PI_GRID`` is 1001 points, so HPD bounds resolve to 0.001.)

Output ``own_edge_mean`` / ``own_edge_se`` are the **raw** per-share mean of ``y - price - fee``
over all of a wallet's lots and its standard error from the summed unit variances.  The
precision-weighted statistic used by the likelihood is internal.

Deterministic: inputs are sorted before aggregation; no random draws are used.
"""

from __future__ import annotations

import io
import math
import multiprocessing
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from typing import Iterator, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge.skill import _month_start_s

UNITS_SCHEMA: C.Schema = {
    "wallet": pl.Utf8,
    "match_key": pl.Utf8,
    "n_lots": pl.Int64,
    "n_shares": pl.Float64,
    "edge_sum": pl.Float64,
    "var_sum": pl.Float64,
}

_PI_GRID = np.linspace(0.0, 1.0, 1001)
_MU_GRID = np.linspace(0.01, 0.30, 30)   # mu values integrated (uniform) in the pi posterior
_TAU_GRID = np.linspace(0.0, 0.2, 21)
_TAU_POST_GRID = np.array([0.0, 0.025, 0.05, 0.1, 0.2])   # tau values integrated (equal weight) in the pi posterior
_MU_FLOOR = 0.01                       # == _MU_GRID[0]: the skilled offset is a positive location shift
_EM_INITS = (0.05, 0.3, 0.6)          # initial pi values; mu0 = 0.05, tau0 = 0
_EM_MAX_ITER = 1000
_EM_TOL = 1e-7
_CHUNK = 4096                          # wallets per block in the grid posterior (memory bound)
_PI_BINS = 4096                        # opt-in d-bins (bins=_PI_BINS); off by default: on real 2026 data equal-width bins moved pi by up to 0.010 and flipped near_zero in 5/19 months
_BIN_CHUNK = 512                       # bins per block in the binned likelihood (memory bound)
_SIDES = ("BUY", "SELL")
_LOG_2PI = math.log(2.0 * math.pi)


@dataclass(frozen=True)
class TwoGroupFit:
    """Two-group mixture fit: pi = skilled share, mu = skilled edge offset."""

    pi_mean: float
    pi_lo90: float
    pi_hi90: float
    mu: float
    wallets: pl.DataFrame  # wallet, n_lots, n_matches, own_edge_mean, own_edge_se, own_edge_shrunk, p_skilled


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _check_columns(frame: pl.DataFrame, cols: Sequence[str], what: str) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise KeyError(f"{what}: missing columns {missing}")


def _canonical(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.sort(list(frame.columns), nulls_last=True)


def _logn(x: np.ndarray, mean: float, var: np.ndarray | float) -> np.ndarray:
    return -0.5 * (_LOG_2PI + np.log(var) + (x - mean) ** 2 / var)


def _components(x: np.ndarray, se2: np.ndarray, mu: float, tau: float) -> tuple[np.ndarray, np.ndarray]:
    """Per-wallet log densities under the null (f0) and the skilled group (f1).

    Both groups share the same spread ``se2 + tau^2``; they differ only in mean (0 vs ``mu``).
    """

    s = se2 + tau * tau
    lf0 = _logn(x, 0.0, s)
    lf1 = _logn(x, mu, s)
    return lf0, lf1


def _sigmoid(z: np.ndarray) -> np.ndarray:
    z = np.clip(z, -700.0, 700.0)
    return 1.0 / (1.0 + np.exp(-z))


def _marginal_ll(lf0: np.ndarray, lf1: np.ndarray, pi: float) -> float:
    return float(np.sum(np.logaddexp(math.log1p(-pi) + lf0, math.log(pi) + lf1)))


def _em(x: np.ndarray, se2: np.ndarray, a: float, b: float, pi0: float) -> tuple[float, float, float, float]:
    """EM for (pi, mu, tau) with mu >= _MU_FLOOR; returns (pi, mu, tau, marginal log-lik)."""

    n = x.size
    pi, mu, tau = pi0, 0.05, 0.0
    for _ in range(_EM_MAX_ITER):
        lf0, lf1 = _components(x, se2, mu, tau)
        t0 = math.log1p(-pi) + lf0
        t1 = math.log(pi) + lf1
        r = np.exp(t1 - np.logaddexp(t0, t1))
        pi_new = min(max((float(r.sum()) + a - 1.0) / (n + a + b - 2.0), 1e-9), 1.0 - 1e-9)
        s1 = se2 + tau * tau
        wsum = float(np.sum(r / s1))
        mu_ls = float(np.sum(r * x / s1)) / wsum if wsum > 0.0 else mu
        mu_new = max(mu_ls, _MU_FLOOR)
        # tau is common to both groups: score it over the null and the skilled responsibilities.
        ll_tau = np.array(
            [
                float(np.sum(r * _logn(x, mu_new, se2 + t * t) + (1.0 - r) * _logn(x, 0.0, se2 + t * t)))
                for t in _TAU_GRID
            ]
        )
        tau_new = float(_TAU_GRID[int(np.argmax(ll_tau))])
        delta = max(abs(pi_new - pi), abs(mu_new - mu), abs(tau_new - tau))
        pi, mu, tau = pi_new, mu_new, tau_new
        if delta < _EM_TOL:
            break
    lf0, lf1 = _components(x, se2, mu, tau)
    return pi, mu, tau, _marginal_ll(lf0, lf1, pi)


def _pi_ll_exact(lf0: np.ndarray, lf1: np.ndarray, lpi: np.ndarray, l1m: np.ndarray) -> np.ndarray:
    """Exact marginal log-likelihood of each pi grid point: sum over every wallet (chunked)."""

    ll = np.zeros(lpi.size)
    for start in range(0, lf0.size, _CHUNK):
        sl = slice(start, start + _CHUNK)
        ll += np.logaddexp(l1m[:, None] + lf0[None, sl], lpi[:, None] + lf1[None, sl]).sum(axis=1)
    return ll


def _pi_ll_binned(
    lf0: np.ndarray, lf1: np.ndarray, lpi: np.ndarray, l1m: np.ndarray, bins: int
) -> np.ndarray:
    """Binned marginal log-likelihood of each pi grid point.

    With ``d_w = lf1_w - lf0_w``, ``logaddexp(l1m + lf0, lpi + lf1) = lf0 + logaddexp(l1m, lpi + d)``,
    so the wallet sum is ``sum(lf0) + sum_w logaddexp(l1m, lpi + d_w)``.  The second sum depends on the
    wallets only through ``d``; ``d`` is binned into ``bins`` equal-width bins over [min d, max d], each
    non-empty bin is represented by the mean ``d`` of its members and weighted by its count.
    """

    d = lf1 - lf0
    base = float(np.sum(lf0))
    dmin = float(d.min())
    dmax = float(d.max())
    if dmax > dmin:
        width = (dmax - dmin) / bins
        idx = np.minimum(((d - dmin) / width).astype(np.int64), bins - 1)
    else:
        idx = np.zeros(d.size, dtype=np.int64)
    cnt = np.bincount(idx, minlength=bins).astype(np.float64)
    dsum = np.bincount(idx, weights=d, minlength=bins)
    keep = cnt > 0.0
    cnt = cnt[keep]
    dbar = dsum[keep] / cnt
    ll = np.full(lpi.size, base)
    for start in range(0, dbar.size, _BIN_CHUNK):
        sl = slice(start, start + _BIN_CHUNK)
        ll += (cnt[sl, None] * np.logaddexp(l1m[None, :], lpi[None, :] + dbar[sl, None])).sum(axis=0)
    return ll


def _pi_posterior(
    x: np.ndarray,
    se2: np.ndarray,
    mus: np.ndarray,
    taus: np.ndarray,
    a: float,
    b: float,
    *,
    bins: int | None = None,  # exact by default: equal-width bins failed a real-data check (2026-12-15)
) -> tuple[float, float, float]:
    """Posterior (mean, lo, hi) of pi on the grid, with mu and tau integrated out.

    The skilled offset mu over ``mus`` and the common spread tau over ``taus`` are integrated with
    equal weights, so a null population does not get a sharp pi from (mu, tau) fitted to noise.
    Per (mu, tau) pair the wallet log densities are computed once; the pi axis is vectorised over
    the 1001-point grid.  With more than ``bins`` wallets the wallet sum is binned (``_pi_ll_binned``);
    otherwise, or when ``bins`` is None, every wallet is summed exactly (``_pi_ll_exact``).
    """

    g = _PI_GRID
    gc = np.clip(g, 1e-9, 1.0 - 1e-9)
    lpi = np.log(gc)
    l1m = np.log1p(-gc)
    log_prior = (a - 1.0) * lpi + (b - 1.0) * l1m
    n_comb = mus.size * taus.size
    per_comb = np.empty((n_comb, g.size))
    use_bins = bins is not None and x.size > bins
    k = 0
    for tau in taus:
        for mu in mus:
            lf0, lf1 = _components(x, se2, float(mu), float(tau))
            if use_bins:
                per_comb[k] = _pi_ll_binned(lf0, lf1, lpi, l1m, int(bins))
            else:
                per_comb[k] = _pi_ll_exact(lf0, lf1, lpi, l1m)
            k += 1
    top = per_comb.max(axis=0)
    ll_pi = top + np.log(np.exp(per_comb - top).sum(axis=0)) - math.log(n_comb)
    post = log_prior + ll_pi
    post -= post.max()
    p = np.exp(post)
    p /= p.sum()
    mean = float(np.sum(p * g))
    lo, hi = _hpd90(p, g)
    return mean, lo, hi


def _hpd90(p: np.ndarray, g: np.ndarray) -> tuple[float, float]:
    """Bounds of the 90% highest-posterior-density set on the grid.

    Grid points are taken in decreasing posterior mass until they hold at least 90%; the interval
    returned is [min, max] of the selected grid points.  For a unimodal posterior this is the HPD
    interval; for a multimodal one it is the hull of the HPD set.
    """

    order = np.argsort(-p, kind="stable")
    csum = np.cumsum(p[order])
    k = min(int(np.searchsorted(csum, 0.9, side="left")), order.size - 1)
    sel = g[order[: k + 1]]
    return float(sel.min()), float(sel.max())


def _wallet_stats(units: pl.DataFrame) -> pl.DataFrame:
    """Precision-weighted wallet statistic over its units.

    Unit mean edge per share ``e_u = edge_sum / n_shares``, variance ``v_u = var_sum / n_shares^2``.
    Wallet mean = sum(w_u e_u) / sum(w_u) with ``w_u = 1 / v_u``; its variance is ``1 / sum(w_u)``.
    """

    _check_columns(units, tuple(UNITS_SCHEMA), "fit_two_group")
    if units.height == 0:
        raise ValueError("fit_two_group: no units")
    if sum(units.null_count().row(0)):
        raise ValueError("fit_two_group: null values in units")
    if units.select(((pl.col("n_shares") <= 0) | (pl.col("var_sum") <= 0)).any()).item():
        raise ValueError("fit_two_group: units need n_shares > 0 and var_sum > 0")
    u = units.with_columns(
        (pl.col("n_shares") ** 2 / pl.col("var_sum")).alias("_w"),
        (pl.col("n_shares") * pl.col("edge_sum") / pl.col("var_sum")).alias("_we"),
    )
    return (
        u.group_by("wallet")
        .agg(
            pl.col("n_lots").sum().cast(pl.Int64).alias("n_lots"),
            pl.len().cast(pl.Int64).alias("n_matches"),
            pl.col("_w").sum().alias("_sw"),
            pl.col("_we").sum().alias("_swe"),
            pl.col("n_shares").sum().alias("_sn"),
            pl.col("edge_sum").sum().alias("_se_sum"),
            pl.col("var_sum").sum().alias("_sv"),
        )
        .sort("wallet")
        .with_columns(
            (pl.col("_swe") / pl.col("_sw")).alias("pw_mean"),
            (1.0 / pl.col("_sw")).sqrt().alias("pw_se"),
            # Raw (unweighted) per-share mean over all of the wallet's lots, and its se from the
            # summed unit variances.  This is what the output reports as own_edge_mean/own_edge_se.
            (pl.col("_se_sum") / pl.col("_sn")).alias("own_edge_mean"),
            (pl.col("_sv").sqrt() / pl.col("_sn")).alias("own_edge_se"),
        )
        .select(
            "wallet", "n_lots", "n_matches", "pw_mean", "pw_se", "own_edge_mean", "own_edge_se"
        )
    )


def _lot_shares(lots: pl.DataFrame) -> pl.DataFrame:
    """Per-wallet USD shares of maker fills and wash fills (null when the column is absent)."""

    usd = pl.col("usd")
    aggs: list[pl.Expr] = []
    if "role" in lots.columns:
        known = pl.col("role").is_not_null()
        aggs += [
            pl.when(known & (pl.col("role") == "maker")).then(usd).otherwise(0.0).sum().alias("_mk_num"),
            pl.when(known).then(usd).otherwise(0.0).sum().alias("_mk_den"),
        ]
    if "wash" in lots.columns:
        known = pl.col("wash").is_not_null()
        aggs += [
            pl.when(known & pl.col("wash")).then(usd).otherwise(0.0).sum().alias("_w_num"),
            pl.when(known).then(usd).otherwise(0.0).sum().alias("_w_den"),
        ]
    out = lots.group_by("wallet").agg(aggs) if aggs else lots.select("wallet").unique()
    maker = (
        pl.when(pl.col("_mk_den") > 0).then(pl.col("_mk_num") / pl.col("_mk_den")).otherwise(None)
        if "role" in lots.columns
        else pl.lit(None, dtype=pl.Float64)
    )
    wash = (
        pl.when(pl.col("_w_den") > 0).then(pl.col("_w_num") / pl.col("_w_den")).otherwise(None)
        if "wash" in lots.columns
        else pl.lit(None, dtype=pl.Float64)
    )
    out = out.with_columns(maker.cast(pl.Float64).alias("maker_share"), wash.cast(pl.Float64).alias("wash_share"))
    return out.select("wallet", "maker_share", "wash_share")


# ---------------------------------------------------------------------------
# lots
# ---------------------------------------------------------------------------


def lot_units(lots: pl.DataFrame) -> pl.DataFrame:
    """Collapse lots (LOTS_SCHEMA + ``fee``) to wallet x match units.

    Output columns: wallet, match_key, n_lots, n_shares, edge_sum (sum of shares*(y-price-fee)),
    var_sum (sum of shares^2 * p*(1-p)).  Shares = usd / price.  Null inputs and prices outside
    (0, 1) are rejected rather than imputed.
    """

    _check_columns(lots, ("wallet", "match_key", "price", "usd", "y", "fee"), "lot_units")
    if lots.height == 0:
        return pl.DataFrame(schema=UNITS_SCHEMA)
    for c in ("wallet", "match_key", "price", "usd", "y", "fee"):
        nulls = lots[c].null_count()
        if nulls:
            raise ValueError(f"lot_units: {nulls} null {c} values")
    if lots.select(((pl.col("price") <= 0) | (pl.col("price") >= 1)).any()).item():
        raise ValueError("lot_units: price must lie strictly in (0, 1)")
    if lots.select((pl.col("usd") <= 0).any()).item():
        raise ValueError("lot_units: usd must be positive")
    lot = lots.select(
        "wallet",
        "match_key",
        (pl.col("usd") / pl.col("price")).alias("_shares"),
        (pl.col("y") - pl.col("price") - pl.col("fee")).alias("_edge"),
        (pl.col("price") * (1.0 - pl.col("price"))).alias("_pq"),
    )
    units = lot.group_by(["wallet", "match_key"]).agg(
        pl.len().cast(pl.Int64).alias("n_lots"),
        pl.col("_shares").sum().alias("n_shares"),
        (pl.col("_shares") * pl.col("_edge")).sum().alias("edge_sum"),
        (pl.col("_shares") ** 2 * pl.col("_pq")).sum().alias("var_sum"),
    )
    return units.sort(["wallet", "match_key"]).select(list(UNITS_SCHEMA))


def fit_two_group(units: pl.DataFrame, *, prior: tuple[float, float] = C.SKILL_V2_PI_PRIOR) -> TwoGroupFit:
    """Fit the two-group mixture on wallet x match units with a Beta(prior) prior on pi."""

    wallets = _wallet_stats(units)
    a, b = float(prior[0]), float(prior[1])
    if a <= 0 or b <= 0:
        raise ValueError(f"fit_two_group: Beta prior parameters must be positive: {prior!r}")
    # The model works on the precision-weighted statistic (internal); the output reports the raw mean.
    x = wallets["pw_mean"].to_numpy().astype(float)
    se2 = wallets["pw_se"].to_numpy().astype(float) ** 2

    best: tuple[float, float, float, float] | None = None
    for pi0 in _EM_INITS:
        cand = _em(x, se2, a, b, pi0)
        if best is None or cand[3] > best[3]:
            best = cand
    assert best is not None
    _, mu, tau, _ = best

    pi_mean, pi_lo, pi_hi = _pi_posterior(x, se2, _MU_GRID, _TAU_POST_GRID, a, b)
    lf0, lf1 = _components(x, se2, mu, tau)
    pm = min(max(pi_mean, 1e-9), 1.0 - 1e-9)
    p_sk = _sigmoid(math.log(pm) + lf1 - math.log1p(-pm) - lf0)
    m1 = (mu * se2 + x * tau * tau) / (se2 + tau * tau)   # posterior mean under the skilled group
    shrunk = p_sk * m1                                    # (1 - p_sk) * 0 for the null group

    out = wallets.with_columns(
        pl.Series("own_edge_shrunk", shrunk, dtype=pl.Float64),
        pl.Series("p_skilled", p_sk, dtype=pl.Float64),
    ).select(
        "wallet", "n_lots", "n_matches", "own_edge_mean", "own_edge_se", "own_edge_shrunk", "p_skilled"
    )
    return TwoGroupFit(
        pi_mean=float(pi_mean),
        pi_lo90=float(pi_lo),
        pi_hi90=float(pi_hi),
        mu=float(mu),
        wallets=out,
    )


# ---------------------------------------------------------------------------
# bidirectionality / wash / price sensitivity
# ---------------------------------------------------------------------------


def wash_mask(fills: pl.DataFrame, *, window_s: int = C.WASH_WINDOW_S) -> pl.Series:
    """Boolean per fill: True when the wallet also trades the opposite token within ``window_s``.

    A fill is flagged when (a) the same wallet has an offsetting fill on the same token, on the
    opposite side, at the same price (|dprice| <= 1e-9) within ``window_s`` seconds, or (b) the same
    wallet appears on both sides of the same fill (equal ``tx_fingerprint`` and ``log_index``).
    Both rows of a flagged pair are flagged.  Output is aligned with the input row order.
    """

    _check_columns(
        fills,
        ("wallet", "token_key", "side", "price", "ts_s", "tx_fingerprint", "log_index"),
        "wash_mask",
    )
    if window_s < 0:
        raise ValueError("wash_mask: window_s must be >= 0")
    if fills.height == 0:
        return pl.Series("wash", [], dtype=pl.Boolean)
    if fills.select(~pl.col("side").is_in(list(_SIDES))).to_series().any():
        raise ValueError("wash_mask: side must be BUY or SELL")
    n = fills.height
    # Linear in rows: no self-join.  A row with a null key never matches (as in an inner join).
    f = fills.with_row_index("_i").select(
        "_i",
        "wallet",
        "token_key",
        "side",
        pl.col("price").round(9).alias("_p"),
        "ts_s",
        "tx_fingerprint",
        "log_index",
    )
    flagged: list[pl.DataFrame] = []

    # (a) offsetting fill: per row, the nearest opposite-side fill of the same wallet, token and
    # price (rounded to 1e-9) before and after it.  Existence within the window is equivalent to
    # "nearest backward or nearest forward is within the window", so one asof pair suffices.
    offset_rows = f.drop_nulls(["wallet", "token_key", "side", "_p", "ts_s"])
    by = ["wallet", "token_key", "_p"]
    for side in _SIDES:
        left = (
            offset_rows.filter(pl.col("side") == side)
            .select("_i", "wallet", "token_key", "_p", "ts_s")
            .sort("ts_s")
        )
        right = (
            offset_rows.filter(pl.col("side") != side)
            .select(pl.col("ts_s").alias("_tr"), "wallet", "token_key", "_p")
            .sort("_tr")
        )
        if left.height == 0 or right.height == 0:
            continue
        back = left.join_asof(right, left_on="ts_s", right_on="_tr", by=by, strategy="backward")
        fwd = left.join_asof(right, left_on="ts_s", right_on="_tr", by=by, strategy="forward")
        flagged.append(back.filter((pl.col("ts_s") - pl.col("_tr")) <= window_s).select("_i"))
        flagged.append(fwd.filter((pl.col("_tr") - pl.col("ts_s")) <= window_s).select("_i"))

    # (b) the same wallet on both sides of one fill (same tx_fingerprint and log_index).
    self_trade = (
        f.drop_nulls(["wallet", "tx_fingerprint", "log_index", "side"])
        .with_columns(
            pl.col("side").n_unique().over(["wallet", "tx_fingerprint", "log_index"]).alias("_ns")
        )
        .filter(pl.col("_ns") > 1)
        .select("_i")
    )
    flagged.append(self_trade)

    idx = pl.concat(flagged).unique().to_series().cast(pl.Int64).to_numpy()
    mask = np.isin(np.arange(n, dtype=np.int64), idx)
    return pl.Series("wash", mask, dtype=pl.Boolean)


def price_sensitivity(fills: pl.DataFrame) -> pl.DataFrame:
    """Kyle-style variant (registered, not primary): per wallet beta, beta_se, n.

    For each wallet, every fill that has an earlier fill of the same wallet in the same token gives
    one observation: ``x = price - price at the wallet's previous fill in that token`` and
    ``y = signed USD demand`` (+usd for BUY, -usd for SELL).  Per wallet, OLS of y on x with an
    intercept.  ``n`` counts observations; ``beta``/``beta_se`` are null when ``n < 3`` or x has no
    variation.  Output is sorted by wallet.
    """

    _check_columns(fills, ("wallet", "token_key", "ts_s", "side", "price", "usd"), "price_sensitivity")
    out_schema = {"wallet": pl.Utf8, "beta": pl.Float64, "beta_se": pl.Float64, "n": pl.Int64}
    if fills.height == 0:
        return pl.DataFrame(schema=out_schema)
    if fills.select(~pl.col("side").is_in(list(_SIDES))).to_series().any():
        raise ValueError("price_sensitivity: side must be BUY or SELL")
    f = (
        fills.select("wallet", "token_key", "ts_s", "side", "price", "usd")
        .sort(["wallet", "token_key", "ts_s", "side", "price", "usd"], nulls_last=True)
        .with_columns(
            (pl.col("price") - pl.col("price").shift(1).over(["wallet", "token_key"])).alias("_x"),
            pl.when(pl.col("side") == "BUY")
            .then(pl.col("usd"))
            .otherwise(-pl.col("usd"))
            .alias("_y"),
        )
        .filter(pl.col("_x").is_not_null() & pl.col("_y").is_not_null())
    )
    if f.height == 0:
        return pl.DataFrame(schema=out_schema)
    g = f.group_by("wallet").agg(
        pl.len().cast(pl.Float64).alias("_n"),
        pl.col("_x").sum().alias("_sx"),
        pl.col("_y").sum().alias("_sy"),
        (pl.col("_x") ** 2).sum().alias("_sxx"),
        (pl.col("_x") * pl.col("_y")).sum().alias("_sxy"),
        (pl.col("_y") ** 2).sum().alias("_syy"),
    )
    g = g.with_columns(
        (pl.col("_sxx") - pl.col("_sx") ** 2 / pl.col("_n")).alias("_cxx"),
        (pl.col("_sxy") - pl.col("_sx") * pl.col("_sy") / pl.col("_n")).alias("_cxy"),
        (pl.col("_syy") - pl.col("_sy") ** 2 / pl.col("_n")).alias("_cyy"),
    )
    ok = (pl.col("_n") >= 3) & (pl.col("_cxx") > 1e-12)
    g = g.with_columns(
        pl.when(ok).then(pl.col("_cxy") / pl.col("_cxx")).otherwise(None).alias("_beta")
    )
    rss = (pl.col("_cyy") - pl.col("_beta") * pl.col("_cxy")).clip(lower_bound=0.0)
    g = g.with_columns(
        pl.when(ok)
        .then((rss / (pl.col("_n") - 2.0) / pl.col("_cxx")).sqrt())
        .otherwise(None)
        .alias("_se")
    )
    return (
        g.select(
            "wallet",
            pl.col("_beta").cast(pl.Float64).alias("beta"),
            pl.col("_se").cast(pl.Float64).alias("beta_se"),
            pl.col("_n").cast(pl.Int64).alias("n"),
        )
        .sort("wallet")
    )


# ---------------------------------------------------------------------------
# monthly build
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _MonthJob:
    """One month's fit input: units and lot shares (both None when the month has no usable units)."""

    month: str
    units: pl.DataFrame | None
    shares: pl.DataFrame | None


def _month_jobs(lots: pl.DataFrame, months: Sequence[str]) -> Iterator[_MonthJob]:
    """Yield per-month fit inputs in ``months`` order (point-in-time filter, then units and shares)."""

    for m in months:
        start = _month_start_s(m)
        usable = lots.filter(
            pl.col("y").is_not_null()
            & pl.col("resolved_ts_s").is_not_null()
            & (pl.col("resolved_ts_s") < start)
        )
        units = lot_units(usable)
        if units.height == 0:
            yield _MonthJob(m, None, None)
        else:
            yield _MonthJob(m, units, _lot_shares(usable))


def _fit_month(m: str, units: pl.DataFrame, shares: pl.DataFrame) -> dict:
    """Fit one month: per-wallet frame (with month) and the pi summary; keys as in build_skill_v2."""

    fit = fit_two_group(units, prior=C.SKILL_V2_PI_PRIOR)
    wallets = fit.wallets.join(shares, on="wallet", how="left")
    return {
        "n_wallets": fit.wallets.height,
        "n_units": units.height,
        "pi_mean": fit.pi_mean,
        "pi_lo90": fit.pi_lo90,
        "pi_hi90": fit.pi_hi90,
        "mu": fit.mu,
        "skill": wallets.with_columns(pl.lit(m).alias("month")),
    }


def _ipc(frame: pl.DataFrame) -> bytes:
    buf = io.BytesIO()
    frame.write_ipc(buf)
    return buf.getvalue()


def _fit_month_worker(m: str, units_ipc: bytes, shares_ipc: bytes) -> dict:
    """Process-pool task: decode one month's inputs, fit it, return the skill frame as IPC bytes."""

    res = _fit_month(m, pl.read_ipc(io.BytesIO(units_ipc)), pl.read_ipc(io.BytesIO(shares_ipc)))
    res["skill"] = _ipc(res["skill"])
    return res


def _fit_months_parallel(lots: pl.DataFrame, months: Sequence[str], workers: int) -> list[tuple[str, dict | None]]:
    """Fit months in ``workers`` spawned processes; results come back in ``months`` order.

    Only one month's units and shares are sent to a worker, and at most ``2 * workers`` months are in
    flight at a time.  The spawn context is used so no thread state is inherited.
    """

    out: list[tuple[str, dict | None]] = []
    inflight: deque[tuple[int, Future]] = deque()
    window = 2 * workers
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
        for job in _month_jobs(lots, months):
            if job.units is None or job.shares is None:
                out.append((job.month, None))
                continue
            out.append((job.month, None))
            fut = pool.submit(_fit_month_worker, job.month, _ipc(job.units), _ipc(job.shares))
            inflight.append((len(out) - 1, fut))
            while len(inflight) > window:
                i, done = inflight.popleft()
                out[i] = _decoded(out[i][0], done.result())
        while inflight:
            i, done = inflight.popleft()
            out[i] = _decoded(out[i][0], done.result())
    return out


def _decoded(m: str, res: dict) -> tuple[str, dict]:
    res = dict(res)
    res["skill"] = pl.read_ipc(io.BytesIO(res["skill"]))
    return m, res


def lot_cells(lots: pl.DataFrame) -> pl.DataFrame:
    """Collapse lots (LOTS_SCHEMA + ``fee``) to C.SKILL_CELLS_SCHEMA wallet x match x token cells.

    (v3 skeleton: body lands in F1-E1.)"""

    raise NotImplementedError("lot_cells lands in F1-E1")


def floor_wallets(cells: pl.DataFrame, *, min_lots: int, min_matches: int) -> pl.DataFrame:
    """Wallets meeting the floor: columns wallet, n_lots, n_matches, kept (Boolean).

    (v3 skeleton: body lands in F1-E1.)"""

    raise NotImplementedError("floor_wallets lands in F1-E1")


def fit_two_group_exact(
    cells: pl.DataFrame, *, prior: tuple[float, float] = C.SKILL_V2_PI_PRIOR
) -> TwoGroupFit:
    """Two-group mixture with the exact per-cell Bernoulli likelihood (C.SKILL_LIKELIHOODS 'exact').

    Same TwoGroupFit fields as fit_two_group; own_edge_mean/own_edge_se keep v2 definitions.
    (v3 skeleton: body lands in F1-E1.)"""

    raise NotImplementedError("fit_two_group_exact lands in F1-E1")


def build_skill_v2(
    lots: pl.DataFrame,
    months: Sequence[str],
    *,
    workers: int = 1,
    likelihood: str = "gaussian",
    min_lots: int | None = None,
    min_matches: int | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Return (SKILL_V2_SCHEMA rows, SKILL_PI_SCHEMA rows); month m uses lots with resolved_ts_s < month start.

    Lots need LOTS_SCHEMA columns plus ``fee``.  A lot with null ``y`` or null ``resolved_ts_s`` is never
    usable.  A month with no usable units gets one SKILL_PI row with null values and ``n_wallets = 0``.

    ``workers`` (keyword-only) fits months in that many spawned processes.  The output is identical for
    every value of ``workers``: results are reassembled in ``months`` order.
    """

    if likelihood != "gaussian" or min_lots is not None or min_matches is not None:
        raise NotImplementedError("build_skill_v2: exact likelihood and floor land in F1-E1")
    _check_columns(
        lots,
        ("wallet", "match_key", "price", "usd", "y", "resolved_ts_s", "fee"),
        "build_skill_v2",
    )
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError(f"build_skill_v2: workers must be a positive int: {workers!r}")
    if workers == 1:
        fits: list[tuple[str, dict | None]] = []
        for job in _month_jobs(lots, months):
            res = None if job.units is None or job.shares is None else _fit_month(job.month, job.units, job.shares)
            fits.append((job.month, res))
    else:
        fits = _fit_months_parallel(lots, months, workers)

    skill_parts: list[pl.DataFrame] = []
    pi_rows: list[dict] = []
    for m, res in fits:
        if res is None:
            pi_rows.append(
                {
                    "month": m,
                    "n_wallets": 0,
                    "n_units": 0,
                    "pi_mean": None,
                    "pi_lo90": None,
                    "pi_hi90": None,
                    "mu": None,
                    "near_zero": None,
                }
            )
            continue
        skill_parts.append(res["skill"])
        pi_rows.append(
            {
                "month": m,
                "n_wallets": res["n_wallets"],
                "n_units": res["n_units"],
                "pi_mean": res["pi_mean"],
                "pi_lo90": res["pi_lo90"],
                "pi_hi90": res["pi_hi90"],
                "mu": res["mu"],
                "near_zero": res["pi_hi90"] < C.PI_NEAR_ZERO_UPPER,
            }
        )

    if skill_parts:
        skill = C.conform(pl.concat(skill_parts), C.SKILL_V2_SCHEMA).sort(["month", "wallet"])
    else:
        skill = C.empty_frame(C.SKILL_V2_SCHEMA)
    if pi_rows:
        pi = C.conform(pl.DataFrame(pi_rows, schema=C.SKILL_PI_SCHEMA), C.SKILL_PI_SCHEMA).sort("month")
    else:
        pi = C.empty_frame(C.SKILL_PI_SCHEMA)
    return skill, pi
