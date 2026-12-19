"""P4: calibration maps (identity, logistic, beta, restricted cubic spline), the Koning & Zijm
(2022) spline-logit test with covariates, and match-grouped cross-validated log loss."""

from __future__ import annotations

import numpy as np

from backend.data.challenge.edge2.contracts import SEED, Calibrator, CalibratorFactory


def fit_identity(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    raise NotImplementedError("calibrate: identity")


def fit_logistic(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    raise NotImplementedError("calibrate: logistic")


def fit_beta(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    raise NotImplementedError("calibrate: beta")


def fit_spline(p: np.ndarray, y: np.ndarray, groups: np.ndarray) -> Calibrator:
    raise NotImplementedError("calibrate: spline")


FACTORIES: dict[str, CalibratorFactory] = {
    "identity": fit_identity, "logistic": fit_logistic, "beta": fit_beta, "spline": fit_spline,
}


def koning_zijm_test(p: np.ndarray, y: np.ndarray, groups: np.ndarray,
                     covariates: np.ndarray | None = None, *, knots: int = 4) -> dict:
    """Wald tests (match-clustered) on logit(Y) = b0 + b1*logit(p) + spline terms + gamma'w.
    Returns {"b0","b1","chi2_calibrated","p_calibrated","chi2_nonlinear","p_nonlinear",
    "chi2_covariates","p_covariates","n","n_groups"}; covariate keys are None without w."""
    raise NotImplementedError("calibrate: koning_zijm_test")


def cv_logloss(kind: str, p: np.ndarray, y: np.ndarray, groups: np.ndarray, *, folds: int = 5,
               seed: int = SEED) -> float:
    """Total out-of-fold log loss with folds assigned by group (match)."""
    raise NotImplementedError("calibrate: cv_logloss")
