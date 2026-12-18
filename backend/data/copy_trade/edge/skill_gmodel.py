"""Skill v4: smooth log-spline prior g (Efron g-modelling) on the exact per-cell Bernoulli likelihood.

Model: each cell is one Bernoulli, ``y ~ Bern(clip(p_eff + delta))``, with the same clip as v3.  A wallet's
shift ``delta`` lies on ``np.linspace(*C.SKILL_V3_DELTA_GRID)``.  Its prior is ``g = softmax(Q alpha)``, where
``Q`` is a natural cubic spline basis on the grid with ``C.SKILL_GMODEL_DF`` degrees of freedom (Efron 2016,
"Empirical Bayes deconvolution estimates"; R package deconvolveR).  ``alpha`` maximises the penalised marginal
log-likelihood ``sum_w log(sum_k E[w, k] g_k) - C.SKILL_GMODEL_C0 * ||alpha||_2`` by BFGS with Armijo
backtracking, from ``alpha = 0`` (uniform prior).  The fit is smooth by construction: it is not the free NPMLE.

Per wallet, ``p_skilled`` is the posterior mass with ``delta > threshold`` and ``own_edge_shrunk`` the posterior
mean of ``delta``, both under the fitted ``g``.  The fit is deterministic: no randomness, no seeds.  Missing data
stays null; ``share_above`` and ``mean_above`` are computed from ``g`` alone.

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
    """g-model fit: ``g`` = prior mass on ``grid``; ``share_above`` = g mass with delta > threshold.

    ``n_iter`` counts BFGS iterations.  ``converged`` is True ONLY when ``max |dm/dalpha| < C.SKILL_GMODEL_GRAD_TOL
    * N`` holds at the returned ``g`` (a stationary point).  A stop on the relative change of the penalised
    log-likelihood, a line-search failure or the iteration cap gives ``converged = False`` (S4-002).

    ``mean_above`` is None when ``share_above < C.SKILL_GMODEL_MIN_SHARE``: below that g mass the conditional mean
    is not available (S4-006).

    ``diverged`` (2026-12-18): True when the fitted prior has grid mass that is exactly 0.  A log-spline prior
    ``softmax(Q alpha)`` is strictly positive for any finite ``alpha``, so a zero means ``alpha`` has run off to
    infinity: the unpenalised fit (C0 = 0) has no finite maximiser on these data and heads for the spiky NPMLE
    limit, so where BFGS stops is arbitrary (measured: share_above 0.165-0.213 on one fixture depending only on
    the BLAS thread count).  A diverged fit is never ``converged``; month summaries then publish nulls (S5-002).
    """

    grid: np.ndarray
    g: np.ndarray
    threshold: float
    share_above: float
    mean_above: float | None
    n_iter: int
    converged: bool
    wallets: pl.DataFrame  # wallet, n_lots, n_matches, own_edge_mean, own_edge_se, own_edge_shrunk, p_skilled
    diverged: bool = False


def _row_scaled_likelihood(L: np.ndarray) -> np.ndarray:
    """E[w, k] = exp(L[w, k] - max_k L[w, k]); each row has a 1.0 entry, so the fit needs no logs.

    Entries that underflow to 0 are negligible against the row maximum.  Computed in place: the
    returned array is ``L``'s own storage, so ``L`` must not be used afterwards (one full-size array
    at peak, not three; S1-004).
    """

    m = np.max(L, axis=1, keepdims=True)
    np.subtract(L, m, out=L)
    np.exp(L, out=L)
    return L


_ARMIJO_C1 = 1e-4        # sufficient-decrease constant of the backtracking line search
_MAX_BACKTRACKS = 60     # step halvings per BFGS iteration before the fit stops (not converged)


def _spline_basis(grid: np.ndarray, df: int) -> np.ndarray:
    """Natural cubic spline basis on ``grid`` with ``df`` columns, each standardised (mean 0, sd 1).

    Truncated-power form (Hastie, Tibshirani & Friedman, ESL eq. 5.4-5.5) with ``df + 1`` knots equally spaced
    over ``[grid[0], grid[-1]]``; the boundary knots are the ends of the grid.  The constant column is dropped
    (softmax is invariant to it), leaving ``df`` columns.  Deterministic; numpy only.
    """

    if df < 2:
        raise ValueError(f"_spline_basis: df must be at least 2: {df!r}")
    x = np.asarray(grid, dtype=float)
    knots = np.linspace(x[0], x[-1], df + 1)
    last = knots[-1]

    def d(j: int) -> np.ndarray:
        return (np.maximum(x - knots[j], 0.0) ** 3 - np.maximum(x - last, 0.0) ** 3) / (last - knots[j])

    cols = [x] + [d(j) - d(df - 1) for j in range(df - 1)]
    Q = np.column_stack(cols)
    Q = Q - Q.mean(axis=0)
    sd = Q.std(axis=0)
    if not np.all(sd > 0.0):
        raise ValueError("_spline_basis: a basis column is constant on the grid")
    return Q / sd


def _objective(E: np.ndarray, Q: np.ndarray, alpha: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """Penalised marginal log-likelihood m(alpha), its gradient, and g = softmax(Q alpha).

    ``grad = Q^T (sum_w post_w - N g) - C0 alpha / ||alpha||`` with ``post_w = E_w o g / s_w`` and
    ``s_w = E_w . g``; the penalty gradient is 0 at alpha = 0.  Sums run in wallet chunks.  A prior that makes
    some wallet marginal non-positive or non-finite returns ``m = -inf`` so the line search backs off.
    """

    n_w = E.shape[0]
    eta = Q @ alpha
    eta -= eta.max()
    g = np.exp(eta)
    g /= g.sum()
    post_sum = np.zeros(g.size)
    ll = 0.0
    for s0 in range(0, n_w, _CHUNK):
        Ec = E[s0 : s0 + _CHUNK]
        sc = Ec @ g
        if not (np.all(np.isfinite(sc)) and np.all(sc > 0.0)):
            return -math.inf, np.zeros(g.size), g
        ll += float(np.sum(np.log(sc)))
        post_sum += Ec.T @ (1.0 / sc)
    post_sum *= g
    norm_a = float(np.linalg.norm(alpha))
    m = ll - C.SKILL_GMODEL_C0 * norm_a
    grad = Q.T @ (post_sum - n_w * g)
    if norm_a > 0.0:
        grad = grad - C.SKILL_GMODEL_C0 * alpha / norm_a
    return m, grad, g


def _diverged(g: np.ndarray) -> bool:
    """True when some grid mass of the fitted log-spline prior is exactly 0 (alpha has run to infinity)."""

    return bool(np.any(g == 0.0))


def _grad_ok(grad: np.ndarray, n_w: int) -> bool:
    return float(np.max(np.abs(grad))) < C.SKILL_GMODEL_GRAD_TOL * n_w


def _fit_prior(E: np.ndarray, Q: np.ndarray) -> tuple[np.ndarray, int, bool]:
    """BFGS on f = -m(alpha) from alpha = 0 with Armijo backtracking; returns (g, n_iter, converged)."""

    n_w = E.shape[0]
    p = Q.shape[1]
    alpha = np.zeros(p)
    m, gm, g = _objective(E, Q, alpha)
    f, gf = -m, -gm
    H = np.eye(p)
    n_iter = 0
    # the loop stops on a stationary point, on a relative-change stall, on a failed line search or on the cap;
    # only the first of these is convergence (checked again on the returned point below)
    while not _grad_ok(gm, n_w) and n_iter < C.SKILL_GMODEL_MAX_ITER:
        d = -H @ gf
        slope = float(gf @ d)
        if not slope < 0.0:
            H = np.eye(p)
            d = -gf
            slope = float(gf @ d)
        t = 1.0
        if n_iter == 0:
            # the first direction is the raw gradient, which can be large in wallet units; scale it to unit length
            t = min(1.0, 1.0 / max(float(np.linalg.norm(d)), 1e-300))
        accepted = False
        for _ in range(_MAX_BACKTRACKS):
            a_new = alpha + t * d
            m_new, gm_new, g_new = _objective(E, Q, a_new)
            f_new = -m_new
            if math.isfinite(f_new) and f_new <= f + _ARMIJO_C1 * t * slope:
                accepted = True
                break
            t *= 0.5
        if not accepted:
            break
        n_iter += 1
        s_vec = a_new - alpha
        y_vec = -gm_new - gf
        sy = float(s_vec @ y_vec)
        if sy > 0.0:
            rho = 1.0 / sy
            V = np.eye(p) - rho * np.outer(s_vec, y_vec)
            H = V @ H @ V.T + rho * np.outer(s_vec, s_vec)
        rel_change = abs(m_new - m) <= C.SKILL_GMODEL_TOL * max(abs(m_new), 1.0)
        alpha, m, gm, g, f, gf = a_new, m_new, gm_new, g_new, f_new, -gm_new
        if rel_change:
            break   # a stall is not stationarity: the flag stays False (S4-002)
    converged = _grad_ok(gm, n_w)
    return g, n_iter, converged


def fit_gmodel_exact(cells: pl.DataFrame, *, threshold: float = C.SKILL_EDGE_THRESHOLD) -> GModelFit:
    """Smooth log-spline prior g on C.SKILL_V3_DELTA_GRID from SKILL_CELLS_SCHEMA cells.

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

    E = _row_scaled_likelihood(L)
    del L   # consumed by E (in place); the final pass uses E only
    Q = _spline_basis(grid, C.SKILL_GMODEL_DF)
    g, n_iter, stationary = _fit_prior(E, Q)
    if not np.all(np.isfinite(g)):
        raise ValueError("fit_gmodel_exact: g is not finite after the fit")
    diverged = _diverged(g)
    converged = stationary and not diverged

    above = grid > thr + 1e-12
    share_above = float(g[above].sum())
    # mean_above is not available when the g mass above the threshold is negligible (S4-006)
    mean_above = (
        float(g[above] @ grid[above]) / share_above if share_above >= C.SKILL_GMODEL_MIN_SHARE else None
    )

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
        diverged=diverged,
    )
