"""P4: calibration maps (identity, logistic, beta, restricted cubic spline), the Koning & Zijm
(2022) spline-logit test with covariates, and match-grouped cross-validated log loss.

Every fitted map is a logistic-link model on a feature row X(p): ``logit q = X(p) @ beta``.
Standard errors use the delta method on ``beta`` with a match-clustered sandwich covariance,
``V = H^-1 M H^-1`` where ``M = G/(G-1) * sum_g S_g S_g'`` and ``S_g`` is the group score sum.
Only numpy, the stdlib and ``common`` helpers are used; no scipy.
"""

from __future__ import annotations

import math
from typing import Callable

import numpy as np

from backend.data.challenge.edge2.common import expit, logit
from backend.data.challenge.edge2.contracts import SEED, Calibrator, CalibratorFactory

_P_CLIP = 1e-6
_MAX_ITER = 100
_STEP_TOL = 1e-10
_SPLINE_KNOTS = 4


def _clip(p: np.ndarray) -> np.ndarray:
    return np.clip(np.asarray(p, dtype=float), _P_CLIP, 1.0 - _P_CLIP)


def _check_inputs(p, y, groups) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """Validated flat (clipped p, y, group index, number of groups)."""
    p = np.asarray(p, dtype=float).ravel()
    y = np.asarray(y, dtype=float).ravel()
    g = np.asarray(groups).ravel()
    if not (p.shape == y.shape == g.shape):
        raise ValueError("edge2 calibrate: p, y and groups must have the same length")
    if not (np.isfinite(p).all() and np.isfinite(y).all()):
        raise ValueError("edge2 calibrate: non-finite p or y")
    if np.any(p < 0.0) or np.any(p > 1.0):
        raise ValueError("edge2 calibrate: p must lie in [0, 1]")
    uniq, inv = np.unique(g, return_inverse=True)
    if uniq.size < 2:
        raise ValueError("edge2 calibrate: need at least 2 groups")
    return _clip(p), y, inv.ravel(), int(uniq.size)


def rcs_basis(x: np.ndarray, knots: np.ndarray) -> np.ndarray:
    """Harrell restricted cubic spline: the ``len(knots) - 2`` nonlinear columns of x.

    Linear beyond the outer knots. Each column is divided by (t_K - t_1)^2 for conditioning."""
    t = np.asarray(knots, dtype=float).ravel()
    if t.size < 3 or np.any(np.diff(t) <= 0) or not np.isfinite(t).all():
        raise ValueError("edge2 calibrate: spline knots must be >= 3, finite and strictly increasing")
    x = np.asarray(x, dtype=float).ravel()

    def pos3(u: np.ndarray) -> np.ndarray:
        return np.where(u > 0.0, u, 0.0) ** 3

    scale = (t[-1] - t[0]) ** 2
    d = t[-1] - t[-2]
    cols = []
    for j in range(t.size - 2):
        c = (pos3(x - t[j]) - pos3(x - t[-2]) * (t[-1] - t[j]) / d
             + pos3(x - t[-1]) * (t[-2] - t[j]) / d)
        cols.append(c / scale)
    return np.column_stack(cols)


def _spline_knots(x: np.ndarray, n_knots: int) -> np.ndarray:
    return np.quantile(x, np.linspace(0.05, 0.95, n_knots))


def _fit_logit(X: np.ndarray, y: np.ndarray, inv: np.ndarray, n_groups: int,
               start: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Logistic IRLS (Newton) and the match-clustered sandwich covariance of the coefficients."""
    if not np.isfinite(X).all():
        raise ValueError("edge2 calibrate: non-finite design matrix")
    k = X.shape[1]
    beta = np.asarray(start, dtype=float).copy()
    converged = False
    try:
        for _ in range(_MAX_ITER):
            mu = expit(X @ beta)
            score = X.T @ (y - mu)
            H = (X * (mu * (1.0 - mu))[:, None]).T @ X
            step = np.linalg.solve(H, score)
            beta = beta + step
            if float(np.max(np.abs(step))) < _STEP_TOL:
                converged = True
                break
        if not converged:
            raise ValueError(f"edge2 calibrate: IRLS did not converge in {_MAX_ITER} iterations")
        mu = expit(X @ beta)
        H = (X * (mu * (1.0 - mu))[:, None]).T @ X
        scores = X * (y - mu)[:, None]
        S = np.zeros((n_groups, k))
        np.add.at(S, inv, scores)
        meat = (S.T @ S) * (n_groups / (n_groups - 1.0))
        H_inv = np.linalg.solve(H, np.eye(k))
    except np.linalg.LinAlgError as exc:
        raise ValueError("edge2 calibrate: singular design matrix (separation or collinearity)") from exc
    return beta, H_inv @ meat @ H_inv


class _Identity:
    kind = "identity"

    def predict(self, p: np.ndarray) -> np.ndarray:
        return _clip(p)

    def bias(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        pc = _clip(p)
        return np.zeros_like(pc), np.zeros_like(pc)


class _Logit:
    """A logistic-link map: ``logit q = X(p) @ beta`` with clustered covariance ``cov``."""

    def __init__(self, kind: str, beta: np.ndarray, cov: np.ndarray,
                 features: Callable[[np.ndarray], np.ndarray], knots: np.ndarray | None = None):
        self.kind = kind
        self.beta = beta
        self.cov = cov
        self.knots = knots
        self._features = features

    def predict(self, p: np.ndarray) -> np.ndarray:
        pc = _clip(p)
        return expit(self._features(pc.ravel()) @ self.beta).reshape(pc.shape)

    def bias(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        pc = _clip(p)
        flat = pc.ravel()
        X = self._features(flat)
        q = expit(X @ self.beta)
        grad = (q * (1.0 - q))[:, None] * X  # d logit-link prediction / d beta, times d q / d eta
        var = np.einsum("ij,jk,ik->i", grad, self.cov, grad)
        se = np.sqrt(np.maximum(var, 0.0))
        return (q - flat).reshape(pc.shape), se.reshape(pc.shape)


def fit_identity(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    _check_inputs(p, y, groups)
    return _Identity()


def fit_logistic(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    pc, yy, inv, G = _check_inputs(p, y, groups)

    def feats(q: np.ndarray) -> np.ndarray:
        return np.column_stack([np.ones_like(q), logit(q)])

    beta, cov = _fit_logit(feats(pc), yy, inv, G, start=np.array([0.0, 1.0]))
    return _Logit("logistic", beta, cov, feats)


def fit_beta(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    """Beta calibration (Kull et al. 2017): logit q = c + a ln p - b ln(1-p). The map is
    unconstrained (no a, b >= 0 monotonicity restriction); a fit that flips sign is reported as is."""
    pc, yy, inv, G = _check_inputs(p, y, groups)

    def feats(q: np.ndarray) -> np.ndarray:
        return np.column_stack([np.ones_like(q), np.log(q), -np.log1p(-q)])

    beta, cov = _fit_logit(feats(pc), yy, inv, G, start=np.array([0.0, 1.0, 1.0]))
    return _Logit("beta", beta, cov, feats)


def fit_spline(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    """Logistic model on x = logit p with a restricted cubic spline; knots at the 5/35/65/95%
    quantiles of x in the fit data (4 knots, so 2 nonlinear columns)."""
    pc, yy, inv, G = _check_inputs(p, y, groups)
    knots = _spline_knots(logit(pc), _SPLINE_KNOTS)

    def feats(q: np.ndarray) -> np.ndarray:
        x = logit(q)
        return np.column_stack([np.ones_like(x), x, rcs_basis(x, knots)])

    beta, cov = _fit_logit(feats(pc), yy, inv, G, start=np.array([0.0, 1.0, 0.0, 0.0]))
    return _Logit("spline", beta, cov, feats, knots=knots)


FACTORIES: dict[str, CalibratorFactory] = {
    "identity": fit_identity, "logistic": fit_logistic, "beta": fit_beta, "spline": fit_spline,
}


def token_bias(calibrator: Calibrator, p: np.ndarray, is_yes: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Bias and bias se of a calibrator fitted on YES rows only, applied to token prices ``p``.

    YES token at price p: fair = g(p), so bias = g(p) - p with the calibrator's se at p.
    NO token at price p = 1 - p_yes: fair = 1 - g(1 - p), so bias = -(g(1 - p) - (1 - p)) with the
    same se evaluated at 1 - p. Returns arrays shaped like ``p``."""
    pa = np.asarray(p, dtype=float)
    yes = np.asarray(is_yes, dtype=bool)
    if yes.shape != pa.shape:
        raise ValueError("edge2 calibrate: p and is_yes must have the same shape")
    flat = pa.ravel()
    flag = yes.ravel()
    d = np.zeros(flat.shape)
    s = np.zeros(flat.shape)
    if flag.any():
        dy, sy = calibrator.bias(flat[flag])
        d[flag] = np.asarray(dy, dtype=float).ravel()
        s[flag] = np.asarray(sy, dtype=float).ravel()
    if (~flag).any():
        dn, sn = calibrator.bias(1.0 - flat[~flag])
        d[~flag] = -np.asarray(dn, dtype=float).ravel()
        s[~flag] = np.asarray(sn, dtype=float).ravel()
    return d.reshape(pa.shape), s.reshape(pa.shape)


def _gammaincc(a: float, x: float) -> float:
    """Regularized upper incomplete gamma Q(a, x): series for x < a+1, Lentz continued fraction
    otherwise (Numerical Recipes gser/gcf)."""
    log_pref = -x + a * math.log(x) - math.lgamma(a)
    if x < a + 1.0:
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(100_000):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-16:
                break
        return max(0.0, 1.0 - total * math.exp(log_pref))
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b
    h = d
    for i in range(1, 100_000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-16:
            break
    return math.exp(log_pref) * h


def _chi2_sf(x: float, df: int) -> float:
    """Chi-square survival function P(X > x) for integer df >= 1; 1.0 for x <= 0."""
    if df < 1:
        raise ValueError("edge2 calibrate: chi-square df must be >= 1")
    if x <= 0.0:
        return 1.0
    return _gammaincc(df / 2.0, x / 2.0)


def _restricted_wald(beta: np.ndarray, V: np.ndarray, idx: list[int],
                     rhs: np.ndarray) -> tuple[float | None, float | None, int]:
    """Wald statistic for H0: beta[idx] = rhs with covariance ``V``; returns (chi2, p, rank).

    The restricted covariance M = R V R' is rescaled to unit diagonal, eigen-decomposed, and only
    eigen-directions above numpy's matrix_rank tolerance are kept (a pseudo-inverse). ``rank`` is the
    number kept. If rank < number of restrictions the statistic is undefined and (None, None, rank)
    is returned; a p-value is never fabricated. chi2 >= 0 by construction."""
    k = V.shape[0]
    q = len(idx)
    R = np.zeros((q, k))
    R[np.arange(q), idx] = 1.0
    diff = R @ beta - rhs
    M = R @ V @ R.T
    M = 0.5 * (M + M.T)
    dg = np.diag(M)
    if not (np.all(np.isfinite(dg)) and np.all(np.isfinite(M))):
        return None, None, 0
    pos = dg > 0.0
    if not pos.all():
        return None, None, int(pos.sum())
    z = 1.0 / np.sqrt(dg)
    Mn = M * np.outer(z, z)
    lam, U = np.linalg.eigh(Mn)
    tol = max(q, 1) * np.finfo(float).eps * max(float(lam.max()), 0.0)
    keep = lam > tol
    rank = int(keep.sum())
    if rank < q:
        return None, None, rank
    w = U.T @ (diff * z)
    chi2 = float(np.sum(w[keep] ** 2 / lam[keep]))
    return chi2, _chi2_sf(chi2, q), rank


def koning_zijm_test(p: np.ndarray, y: np.ndarray, groups: np.ndarray,
                     covariates: np.ndarray | None = None, *, knots: int = 4) -> dict:
    """Wald tests (match-clustered) on logit(Y) = b0 + b1*logit(p) + spline terms + gamma'w.
    Returns {"b0","b1","chi2_calibrated","p_calibrated","chi2_nonlinear","p_nonlinear",
    "chi2_covariates","p_covariates","n","n_groups","rank_used","reason","rank_deficient_tests"};
    covariate keys are None without w. ``rank_used`` maps each test to the rank of its restricted
    covariance. A test whose rank is below its number of restrictions gets a None chi2 and p-value,
    and ``reason`` is "rank_deficient" (otherwise None). Fit on YES rows only (the caller's duty)."""
    pc, yy, inv, G = _check_inputs(p, y, groups)
    n = pc.size
    if knots < 3:
        raise ValueError("edge2 calibrate: knots must be >= 3")
    x = logit(pc)
    basis = rcs_basis(x, _spline_knots(x, knots))
    blocks = [np.ones((n, 1)), x[:, None], basis]
    n_base = 2 + basis.shape[1]
    n_w = 0
    if covariates is not None:
        W = np.asarray(covariates, dtype=float)
        if W.ndim != 2 or W.shape[0] != n:
            raise ValueError("edge2 calibrate: covariates must be a 2-D array with one row per entry")
        if not np.isfinite(W).all():
            raise ValueError("edge2 calibrate: non-finite covariates")
        blocks.append(W)
        n_w = W.shape[1]
    X = np.hstack(blocks)
    # Column scaling is exact (the fit and the Wald statistic are invariant to it) and keeps the
    # Newton system and the sandwich covariance well conditioned; beta and V are mapped back below.
    scale = np.sqrt(np.mean(X**2, axis=0))
    scale[~(scale > 0.0)] = 1.0
    start = np.zeros(X.shape[1])
    start[1] = 1.0
    beta_s, V_s = _fit_logit(X / scale, yy, inv, G, start=start * scale)
    beta = beta_s / scale
    V = V_s / np.outer(scale, scale)

    nonlinear_idx = list(range(2, n_base))
    gamma_idx = list(range(n_base, n_base + n_w))

    def wald(idx: list[int], rhs: np.ndarray) -> tuple[float | None, float | None, int]:
        return _restricted_wald(beta, V, idx, rhs)

    cal_idx = [0, 1] + nonlinear_idx + gamma_idx
    cal_rhs = np.zeros(len(cal_idx))
    cal_rhs[1] = 1.0  # b1 = 1 under calibration
    chi2_cal, p_cal, rank_cal = wald(cal_idx, cal_rhs)
    chi2_nl, p_nl, rank_nl = wald(nonlinear_idx, np.zeros(len(nonlinear_idx)))
    rank_used = {"calibrated": rank_cal, "nonlinear": rank_nl}
    deficient = [name for name, idx, rk in (("calibrated", cal_idx, rank_cal),
                                            ("nonlinear", nonlinear_idx, rank_nl)) if rk < len(idx)]
    if gamma_idx:
        chi2_w, p_w, rank_w = wald(gamma_idx, np.zeros(len(gamma_idx)))
        rank_used["covariates"] = rank_w
        if rank_w < len(gamma_idx):
            deficient.append("covariates")
    else:
        chi2_w, p_w = None, None
    return {
        "b0": float(beta[0]), "b1": float(beta[1]),
        "chi2_calibrated": chi2_cal, "p_calibrated": p_cal,
        "chi2_nonlinear": chi2_nl, "p_nonlinear": p_nl,
        "chi2_covariates": chi2_w, "p_covariates": p_w,
        "n": int(n), "n_groups": int(G),
        "rank_used": rank_used,
        "reason": "rank_deficient" if deficient else None,
        "rank_deficient_tests": deficient,
    }


def cv_logloss(kind: str, p: np.ndarray, y: np.ndarray, groups: np.ndarray, *, folds: int = 5,
               seed: int = SEED) -> float:
    """Total out-of-fold log loss with folds assigned by group (match).

    Each sorted unique group gets a fold from ``default_rng(seed).integers(0, folds, n_groups)``;
    the calibrator named ``kind`` is fitted on the other folds and scored on the held-out fold."""
    if kind not in FACTORIES:
        raise ValueError(f"edge2 calibrate: unknown calibrator kind {kind!r}")
    if folds < 2:
        raise ValueError("edge2 calibrate: folds must be >= 2")
    pc, yy, inv, G = _check_inputs(p, y, groups)
    g_flat = np.asarray(groups).ravel()
    fold_of_group = np.random.default_rng(seed).integers(0, folds, G)
    row_fold = fold_of_group[inv]
    fit = FACTORIES[kind]
    total = 0.0
    for f in range(folds):
        test = row_fold == f
        if not test.any():
            continue
        train = ~test
        model = fit(pc[train], yy[train], g_flat[train])
        q = model.predict(pc[test])
        total += float(-np.sum(yy[test] * np.log(q) + (1.0 - yy[test]) * np.log(1.0 - q)))
    return total
