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


# ---- F5-CAL: YES-only mirror rule, token_bias, rank-checked Wald -------------------------------

def test_token_bias_yes_is_g_minus_p_and_no_is_the_mirror_of_yes():
    p, y, g = _logistic_map(seed=41)
    m = calibrate.fit_logistic(p, y, g)
    grid = np.array([0.1, 0.3, 0.5, 0.7, 0.9])
    d_yes, s_yes = calibrate.token_bias(m, grid, np.ones(grid.size, dtype=bool))
    d_ref, s_ref = m.bias(grid)
    np.testing.assert_allclose(d_yes, d_ref, atol=1e-15)
    np.testing.assert_allclose(s_yes, s_ref, atol=1e-15)
    # NO token at price q (= 1 - YES price): fair = 1 - g(1 - q), so bias = -(g(1 - q) - (1 - q)).
    d_no, s_no = calibrate.token_bias(m, grid, np.zeros(grid.size, dtype=bool))
    d_mirror, s_mirror = m.bias(1.0 - grid)
    np.testing.assert_allclose(d_no, -d_mirror, atol=1e-15)
    np.testing.assert_allclose(s_no, s_mirror, atol=1e-15)
    np.testing.assert_allclose(grid + d_no, 1.0 - m.predict(1.0 - grid), atol=1e-12)


def test_token_bias_mixed_rows_identity_and_shape_check():
    p, y, g = _logistic_map(seed=42)
    m = calibrate.fit_beta(p, y, g)
    price = np.array([0.2, 0.6, 0.4])
    flag = np.array([True, False, True])
    d, s = calibrate.token_bias(m, price, flag)
    d_y, s_y = calibrate.token_bias(m, price[flag], np.ones(2, dtype=bool))
    d_n, s_n = calibrate.token_bias(m, price[~flag], np.zeros(1, dtype=bool))
    np.testing.assert_allclose(d[flag], d_y, atol=1e-15)
    np.testing.assert_allclose(d[~flag], d_n, atol=1e-15)
    np.testing.assert_allclose(s[flag], s_y, atol=1e-15)
    np.testing.assert_allclose(s[~flag], s_n, atol=1e-15)
    d0, s0 = calibrate.token_bias(calibrate.fit_identity(p, y, g), price, flag)
    assert np.all(d0 == 0.0) and np.all(s0 == 0.0)
    with pytest.raises(ValueError):
        calibrate.token_bias(m, price, np.ones(2, dtype=bool))


def test_restricted_wald_matches_direct_inverse_and_rejects_rank_deficiency():
    rng = np.random.default_rng(51)
    A = rng.normal(size=(4, 4))
    V = A @ A.T + 0.5 * np.eye(4)
    beta = rng.normal(size=4)
    rhs = np.array([0.1, -0.2])
    chi2, pv, rank = calibrate._restricted_wald(beta, V, [1, 3], rhs)
    M = V[np.ix_([1, 3], [1, 3])]
    diff = beta[[1, 3]] - rhs
    assert rank == 2
    assert chi2 == pytest.approx(float(diff @ np.linalg.solve(M, diff)), rel=1e-9)
    assert pv == pytest.approx(calibrate._chi2_sf(chi2, 2))
    assert chi2 >= 0.0
    u = np.array([1.0, 2.0, 0.0, 0.0])
    assert calibrate._restricted_wald(beta, np.outer(u, u), [0, 1], rhs) == (None, None, 1)


def test_koning_zijm_yes_only_calibrated_process_with_leg_covariates_is_not_over_rejected():
    # 50 seeds x (400 matches x 3 legs), YES rows only, perfectly calibrated; leg covariates draw/away.
    pvals = []
    for seed in range(50):
        rng = np.random.default_rng([seed, 61])
        p = rng.uniform(0.05, 0.95, N_GROUPS * 3)
        y = (rng.uniform(size=p.size) < p).astype(float)
        groups = np.repeat(np.arange(N_GROUPS), 3)
        legs = np.tile(np.arange(3), N_GROUPS)  # home, draw, away
        W = np.column_stack([legs == 1, legs == 2]).astype(float)
        res = calibrate.koning_zijm_test(p, y, groups, covariates=W)
        assert res["reason"] is None and res["rank_deficient_tests"] == []
        assert res["rank_used"] == {"calibrated": 6, "nonlinear": 2, "covariates": 2}
        pvals.append(res["p_calibrated"])
    pv = np.array(pvals, dtype=float)
    assert np.all(np.isfinite(pv)) and np.all((pv > 0.0) & (pv < 1.0))
    share = float(np.mean(pv < 0.05))
    assert 0.0 <= share <= 0.15, share


def test_koning_zijm_rank_deficient_covariance_reports_no_p_value():
    # Three matches: the cluster scores span at most 3 dimensions, so the 6-restriction calibrated
    # Wald covariance has rank < 6. No p-value is fabricated; the reason is recorded.
    rng = np.random.default_rng(71)
    n = 600
    p = rng.uniform(0.05, 0.95, n)
    y = (rng.uniform(size=n) < p).astype(float)
    g = np.repeat(np.arange(3), 200)
    idx = np.arange(n)
    W = np.column_stack([idx % 3 == 1, idx % 3 == 2]).astype(float)
    res = calibrate.koning_zijm_test(p, y, g, covariates=W)
    assert res["reason"] == "rank_deficient"
    assert res["p_calibrated"] is None and res["chi2_calibrated"] is None
    assert "calibrated" in res["rank_deficient_tests"]
    assert res["rank_used"]["calibrated"] < 6
