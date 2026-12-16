"""Skill v4: continuous skill distribution (g-model) on the exact per-cell Bernoulli likelihood.

Model: each cell is one Bernoulli, ``y ~ Bern(clip(p_eff + delta))``, with the same clip as v3.  A wallet's
shift ``delta`` lies on ``np.linspace(*C.SKILL_V3_DELTA_GRID)``.  Its prior ``g`` is a free probability
vector on that grid, not a two-group mixture, so a large edge scores above a small one.  ``g`` is the
NPMLE (Koenker-Mizera / Efron g-modelling), found by SQUAREM-accelerated EM (Varadhan & Roland 2008) from a
uniform start and stopped at ``C.SKILL_GMODEL_TOL`` or ``C.SKILL_GMODEL_MAX_ITER`` SQUAREM cycles.  Per wallet, ``p_skilled`` is the posterior mass
with ``delta > threshold`` and ``own_edge_shrunk`` the full posterior mean of ``delta``.  The fit is
deterministic: no randomness, no seeds.  Missing data stays null; ``share_above`` and ``mean_above`` are
computed from ``g`` alone.

Contract: ``C.SKILL_MODELS`` 'gmodel' (contracts.py, Edge v4).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge.skill_bayes import (
    _CHUNK,
    _cell_grid_loglik,
    _delta_grid,
    _validate_cells,
)


@dataclass(frozen=True)
class GModelFit:
    """g-model fit: ``g`` = prior mass on ``grid``; ``share_above`` = g mass with delta > threshold."""

    grid: np.ndarray
    g: np.ndarray
    threshold: float
    share_above: float
    mean_above: float | None
    n_iter: int
    converged: bool
    wallets: pl.DataFrame  # wallet, n_lots, n_matches, own_edge_mean, own_edge_se, own_edge_shrunk, p_skilled


def _row_scaled_likelihood(L: np.ndarray) -> np.ndarray:
    """E[w, k] = exp(L[w, k] - max_k L[w, k]); each row has a 1.0 entry, so the EM needs no logs.

    Entries that underflow to 0 are negligible against the row maximum.  Computed in place: the
    returned array is ``L``'s own storage, so ``L`` must not be used afterwards (one full-size array
    at peak, not three; S1-004).
    """

    m = np.max(L, axis=1, keepdims=True)
    np.subtract(L, m, out=L)
    np.exp(L, out=L)
    return L


_SQUAREM_BACKOFFS = 8   # candidate tries per cycle; alpha halves its distance to -1 after each rejection


def _em_map(E: np.ndarray, g: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """One EM step T(g) on the row-scaled likelihood E; returns (T(g), s) with s = E @ g.

    T(g)_k = g_k / W * sum_w E[w, k] / s_w.  T preserves total mass 1 and the marginal log-likelihood
    ``sum_w log s_w(g)`` is non-decreasing under T (up to a constant that does not depend on g).
    """

    s = E @ g
    return g * (E.T @ (1.0 / s)) / E.shape[0], s


def _project_simplex(x: np.ndarray) -> np.ndarray:
    """Clip at zero and renormalise to total mass 1 (deterministic)."""

    x = np.maximum(x, 0.0)
    return x / x.sum()


def _squarem_cycle(E: np.ndarray, g: np.ndarray) -> np.ndarray:
    """One SQUAREM (Varadhan & Roland 2008, scheme S3) cycle around the EM map T.

    r = T(g) - g; v = T(T(g)) - 2 T(g) + g; alpha = min(-||r|| / ||v||, -1);
    g' = project(g - 2 alpha r + alpha^2 v); candidate g'' = T(g').  g'' is kept when its marginal
    log-likelihood is at least that of T(T(g)).  If it is not, alpha is backed off toward -1
    (alpha <- (alpha - 1) / 2) and the candidate re-tried, up to _SQUAREM_BACKOFFS times; if every
    try fails, T(T(g)) is kept (the alpha = -1 limit).  Every kept iterate therefore has marginal
    log-likelihood >= that of T(T(g)) >= that of g.  If ||v|| == 0 the extrapolation is undefined and
    the plain EM step T(g) is returned.
    """

    g1, _ = _em_map(E, g)
    g2, _ = _em_map(E, g1)
    r = g1 - g
    v = g2 - 2.0 * g1 + g
    nv = float(np.linalg.norm(v))
    if nv == 0.0:
        return g1
    ll2 = float(np.sum(np.log(E @ g2)))
    alpha = min(-float(np.linalg.norm(r)) / nv, -1.0)
    for _ in range(_SQUAREM_BACKOFFS):
        gp = _project_simplex(g - 2.0 * alpha * r + alpha * alpha * v)
        g3, s3 = _em_map(E, gp)
        if np.all(np.isfinite(g3)) and float(np.sum(np.log(s3))) >= ll2:
            return g3
        alpha = (alpha - 1.0) / 2.0
    return g2


def fit_gmodel_exact(cells: pl.DataFrame, *, threshold: float = C.SKILL_EDGE_THRESHOLD) -> GModelFit:
    """NPMLE of the wallet-shift prior g on C.SKILL_V3_DELTA_GRID from SKILL_CELLS_SCHEMA cells.

    ``threshold`` must be finite and strictly inside the grid.  ``share_above`` is the g mass with
    ``delta > threshold`` (strict, with a 1e-12 float guard).  Per-wallet ``p_skilled`` and
    ``own_edge_shrunk`` use the final g.
    """

    _validate_cells(cells, "fit_gmodel_exact")
    grid = _delta_grid()
    thr = float(threshold)
    if not (math.isfinite(thr) and grid[0] < thr < grid[-1]):
        raise ValueError(
            f"fit_gmodel_exact: threshold must be finite and inside ({grid[0]}, {grid[-1]}), got {threshold!r}"
        )
    stats, L = _cell_grid_loglik(cells, grid)
    n_wallets, n_grid = L.shape

    # NPMLE by SQUAREM-accelerated EM on the row-scaled likelihood E (see _row_scaled_likelihood and _em_map):
    #   posterior P[w, k] = E[w, k] g_k / s_w with s_w = sum_k E[w, k] g_k
    #   g_new_k = (1 / W) sum_w P[w, k] = g_k / W * sum_w E[w, k] / s_w
    # One loop iteration is one SQUAREM cycle (about four EM maps); n_iter counts cycles.
    E = _row_scaled_likelihood(L)
    del L   # consumed by E (in place); the final pass uses E only
    g = np.full(n_grid, 1.0 / n_grid)
    n_iter = 0
    converged = False
    ll = float(np.sum(np.log(E @ g)))   # row-scaled: differs from the true log-lik by a constant
    for it in range(C.SKILL_GMODEL_MAX_ITER):
        g_new = _squarem_cycle(E, g)
        s_new = E @ g_new
        if not (np.all(np.isfinite(g_new)) and np.all(np.isfinite(s_new)) and np.all(s_new > 0.0)):
            raise ValueError(
                f"fit_gmodel_exact: g is not finite or a wallet marginal is not positive at iteration {it + 1}"
            )
        step = float(np.max(np.abs(g_new - g)))
        ll_new = float(np.sum(np.log(s_new)))
        gain = (ll_new - ll) / n_wallets
        g, ll = g_new, ll_new
        n_iter = it + 1
        if step < C.SKILL_GMODEL_TOL or gain < C.SKILL_GMODEL_LL_TOL:
            converged = True
            break

    above = grid > thr + 1e-12
    share_above = float(g[above].sum())
    mean_above = float(g[above] @ grid[above]) / share_above if share_above > 0.0 else None

    p_skilled = np.empty(n_wallets)
    own_edge_shrunk = np.empty(n_wallets)
    for s0 in range(0, n_wallets, _CHUNK):
        Ec = E[s0 : s0 + _CHUNK]
        post = Ec * g[None, :]
        post /= post.sum(axis=1, keepdims=True)
        p_skilled[s0 : s0 + _CHUNK] = post[:, above].sum(axis=1)
        own_edge_shrunk[s0 : s0 + _CHUNK] = post @ grid
    if not (np.all(np.isfinite(p_skilled)) and np.all(np.isfinite(own_edge_shrunk))):
        raise ValueError("fit_gmodel_exact: p_skilled or own_edge_shrunk is not finite in the posterior")

    wallets = stats.with_columns(
        pl.Series("own_edge_shrunk", own_edge_shrunk, dtype=pl.Float64),
        pl.Series("p_skilled", np.clip(p_skilled, 0.0, 1.0), dtype=pl.Float64),
    ).select(
        "wallet", "n_lots", "n_matches", "own_edge_mean", "own_edge_se", "own_edge_shrunk", "p_skilled"
    )
    return GModelFit(
        grid=grid,
        g=g,
        threshold=thr,
        share_above=share_above,
        mean_above=mean_above,
        n_iter=n_iter,
        converged=converged,
        wallets=wallets,
    )
