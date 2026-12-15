"""Logistic regression core shared by the copy-trade anticipate and direction
models: the numerically stable sigmoid, the rank-based AUC and the damped
Newton (IRLS) L2 logistic fit.

Moved verbatim from ``anticipate.py``; ``anticipate`` re-exports these names so
existing importers (``direction.py``, tests) are unchanged.
"""

from __future__ import annotations

import numpy as np


def _sigmoid(z: np.ndarray) -> np.ndarray:
    out = np.empty_like(z, dtype=float)
    positive = z >= 0
    out[positive] = 1.0 / (1.0 + np.exp(-z[positive]))
    exp_z = np.exp(z[~positive])
    out[~positive] = exp_z / (1.0 + exp_z)
    return out


def _auc(y: np.ndarray, score: np.ndarray) -> float | None:
    """Rank-based AUC (Mann-Whitney) with average ranks for ties."""

    y = np.asarray(y).astype(bool)
    score = np.asarray(score, dtype=float)
    n = score.size
    positives = int(y.sum())
    negatives = n - positives
    if positives == 0 or negatives == 0:
        return None

    order = np.argsort(score, kind="mergesort")
    sorted_score = score[order]
    sorted_y = y[order]
    _, inverse, counts = np.unique(
        sorted_score, return_inverse=True, return_counts=True
    )
    ends = np.cumsum(counts)
    starts = ends - counts
    average_rank = (starts + 1 + ends) / 2.0
    ranks = average_rank[inverse]
    rank_sum = float(ranks[sorted_y].sum())
    return (rank_sum - positives * (positives + 1) / 2.0) / (
        positives * negatives
    )


def fit_logistic(
    x: np.ndarray,
    y: np.ndarray,
    *,
    c: float = 1.0,
    iterations: int = 200,
) -> np.ndarray:
    """L2-regularised logistic regression by damped Newton (IRLS).

    ``x`` is the raw design matrix; standardising inside this function is
    explicitly not done, so the caller owns fold-local standardisation.  The
    returned vector is ``[intercept, beta_1, ...]``; the intercept is not
    penalised.  The start is deterministic (zeros) and the step is
    backtracked, so repeated calls on the same input return identical bytes.
    """

    design = np.asarray(x, dtype=float)
    target = np.asarray(y, dtype=float).reshape(-1)
    if design.ndim != 2:
        raise ValueError("x must be a two-dimensional array")
    if design.shape[0] != target.size:
        raise ValueError("x and y disagree on the number of rows")
    if design.shape[0] == 0:
        raise ValueError("cannot fit a model on zero rows")
    if not np.isfinite(design).all() or not np.isfinite(target).all():
        raise ValueError("x and y must be finite")
    if c <= 0:
        raise ValueError("c must be positive")

    augmented = np.column_stack([np.ones(design.shape[0]), design])
    weights = np.zeros(augmented.shape[1], dtype=float)
    penalty = 1.0 / float(c)

    def loss(vector: np.ndarray) -> float:
        score = augmented @ vector
        log_loss = np.mean(np.logaddexp(0.0, score) - target * score)
        return float(log_loss + 0.5 * penalty * np.dot(vector[1:], vector[1:]))

    current = loss(weights)
    eye = np.eye(augmented.shape[1])
    for _ in range(int(iterations)):
        score = augmented @ weights
        probability = _sigmoid(score)
        curvature = np.clip(probability * (1.0 - probability), 1e-12, None)
        gradient = augmented.T @ (probability - target)
        gradient[1:] += penalty * weights[1:]
        hessian = (augmented * curvature[:, None]).T @ augmented
        hessian[1:, 1:] += penalty * np.eye(augmented.shape[1] - 1)
        hessian += 1e-10 * eye
        try:
            step = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError:  # pragma: no cover - defensive
            step = np.linalg.lstsq(hessian, gradient, rcond=None)[0]

        scale = 1.0
        candidate = weights
        for _ in range(40):
            candidate = weights - scale * step
            if loss(candidate) <= current:
                break
            scale *= 0.5
        updated = loss(candidate)
        weights = candidate
        if abs(current - updated) < 1e-12:
            break
        current = updated
    return weights
