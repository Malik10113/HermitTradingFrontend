"""edge2 calibrate tests (atom-owned; extend, do not delete the import smoke test).

Synthetic frames only: seeded numpy draws, never the network, the sibling repo or var/."""

import math

import numpy as np
import pytest

from backend.data.challenge.edge2 import calibrate
from backend.data.challenge.edge2.common import expit, logit

A_TRUE, B_TRUE = 0.2, 1.3
N_GROUPS, ROWS_PER_GROUP = 400, 10


def test_calibrate_imports():
    assert calibrate.__doc__


def _groups() -> np.ndarray:
    return np.repeat(np.arange(N_GROUPS), ROWS_PER_GROUP)


def _prices(seed: int, n: int = N_GROUPS * ROWS_PER_GROUP) -> np.ndarray:
    return np.random.default_rng(seed).uniform(0.05, 0.95, n)


def _outcome_rng(seed: int) -> np.random.Generator:
    """Independent stream for outcome draws; sharing the price seed would make y a function of p."""
    return np.random.default_rng([seed, 1])


def _logistic_map(seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """4,000 rows in 400 groups: y ~ Bernoulli(expit(a + b * logit p)) with a=0.2, b=1.3."""
    rng = _outcome_rng(seed)
    p = _prices(seed)
    y = (rng.uniform(size=p.size) < expit(A_TRUE + B_TRUE * logit(p))).astype(float)
    return p, y, _groups()


def test_chi2_sf_matches_reference_values():
    assert calibrate._chi2_sf(3.841459, 1) == pytest.approx(0.05, abs=1e-4)
    assert calibrate._chi2_sf(5.991465, 2) == pytest.approx(0.05, abs=1e-4)
    assert calibrate._chi2_sf(7.814728, 3) == pytest.approx(0.05, abs=1e-4)
    for k in (1, 2, 5):
        assert calibrate._chi2_sf(0.0, k) == 1.0
    # Q(1, x) = exp(-x) for df = 2; exercises the continued-fraction branch too.
    assert calibrate._chi2_sf(20.0, 2) == pytest.approx(math.exp(-10.0), rel=1e-9)


def test_logistic_recovers_known_map_within_three_se():
    p, y, g = _logistic_map(seed=11)
    m = calibrate.fit_logistic(p, y, g)
    assert m.kind == "logistic"
    se = np.sqrt(np.diag(m.cov))
    assert abs(m.beta[0] - A_TRUE) < 3 * se[0]
    assert abs(m.beta[1] - B_TRUE) < 3 * se[1]


def test_identity_bias_is_exactly_zero():
    p, y, g = _logistic_map(seed=12)
    m = calibrate.fit_identity(p, y, g)
    assert m.kind == "identity"
    np.testing.assert_array_equal(m.predict(p), np.clip(p, 1e-6, 1 - 1e-6))
    d, se = m.bias(p)
    assert np.all(d == 0.0) and np.all(se == 0.0)


def test_beta_and_spline_predict_within_0_03_of_truth_on_grid():
    p, y, g = _logistic_map(seed=13)
    grid = np.linspace(0.05, 0.95, 19)
    truth = expit(A_TRUE + B_TRUE * logit(grid))
    for kind in ("beta", "spline"):
        m = calibrate.FACTORIES[kind](p, y, g)
        assert m.kind == kind
        assert np.max(np.abs(m.predict(grid) - truth)) < 0.03, kind


def test_spline_basis_has_knots_minus_two_nonlinear_columns():
    p, y, g = _logistic_map(seed=14)
    m = calibrate.fit_spline(p, y, g)
    assert m.knots.size == 4
    x = logit(p)
    assert calibrate.rcs_basis(x, m.knots).shape == (p.size, m.knots.size - 2)
    # Harrell's spline is linear beyond the outer knots: second difference there is zero.
    far = np.array([m.knots[-1] + 1.0, m.knots[-1] + 2.0, m.knots[-1] + 3.0])
    cols = calibrate.rcs_basis(far, m.knots)
    np.testing.assert_allclose(np.diff(cols, n=2, axis=0), 0.0, atol=1e-9)


def test_bias_standard_error_is_positive_and_finite_for_fitted_maps():
    p, y, g = _logistic_map(seed=15)
    grid = np.linspace(0.1, 0.9, 9)
    for kind in ("logistic", "beta", "spline"):
        d, se = calibrate.FACTORIES[kind](p, y, g).bias(grid)
        assert np.all(np.isfinite(d)) and np.all(np.isfinite(se))
        assert np.all(se > 0.0), kind


def test_koning_zijm_calibrated_data_is_not_rejected():
    rng = _outcome_rng(21)
    p = _prices(21)
    y = (rng.uniform(size=p.size) < p).astype(float)  # perfectly calibrated
    res = calibrate.koning_zijm_test(p, y, _groups())
    assert res["p_calibrated"] > 0.01
    assert res["n"] == p.size and res["n_groups"] == N_GROUPS
    assert res["chi2_covariates"] is None and res["p_covariates"] is None


def test_koning_zijm_miscalibrated_data_is_rejected():
    p, y, g = _logistic_map(seed=22)
    res = calibrate.koning_zijm_test(p, y, g)
    assert res["p_calibrated"] < 0.01
    assert res["b1"] == pytest.approx(B_TRUE, abs=0.3)


def test_koning_zijm_covariate_effect_is_detected():
    rng = _outcome_rng(23)
    p = _prices(23)
    w = rng.normal(size=(p.size, 1))
    y_null = (rng.uniform(size=p.size) < p).astype(float)
    y_effect = (rng.uniform(size=p.size) < expit(logit(p) + 0.8 * w[:, 0])).astype(float)
    g = _groups()
    null = calibrate.koning_zijm_test(p, y_null, g, covariates=w)
    effect = calibrate.koning_zijm_test(p, y_effect, g, covariates=w)
    assert null["p_covariates"] > 0.01
    assert effect["p_covariates"] < 0.01
    assert effect["chi2_covariates"] > null["chi2_covariates"]


def test_koning_zijm_rejects_bad_covariate_shape():
    p = _prices(24)
    y = (p > 0.5).astype(float)
    with pytest.raises(ValueError):
        calibrate.koning_zijm_test(p, y, _groups(), covariates=np.ones(p.size))


def test_cv_logloss_is_deterministic_for_fixed_seed():
    p, y, g = _logistic_map(seed=31)
    a = calibrate.cv_logloss("logistic", p, y, g, seed=5)
    b = calibrate.cv_logloss("logistic", p, y, g, seed=5)
    assert a == b
    assert math.isfinite(a) and a > 0.0


def test_cv_logloss_identity_equals_plain_log_loss():
    p, y, g = _logistic_map(seed=32)
    pc = np.clip(p, 1e-6, 1 - 1e-6)
    plain = float(-np.sum(y * np.log(pc) + (1 - y) * np.log(1 - pc)))
    assert calibrate.cv_logloss("identity", p, y, g) == pytest.approx(plain, rel=1e-12)


def test_fit_rejects_non_finite_input_and_single_group():
    p, y, g = _logistic_map(seed=33)
    bad = p.copy()
    bad[0] = np.nan
    with pytest.raises(ValueError):
        calibrate.fit_logistic(bad, y, g)
    with pytest.raises(ValueError):
        calibrate.fit_beta(p, y, np.zeros(p.size, dtype=int))
    with pytest.raises(ValueError):
        calibrate.cv_logloss("nope", p, y, g)
