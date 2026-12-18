"""Parity of the optimised skill_bayes kernels with the pre-change code (commit f7f9ac1).

``_ref_*`` below are verbatim copies of ``_em``, ``_pi_ll_exact`` and ``_em_pi_exact`` as they were
at f7f9ac1.  They call the module's unchanged helpers through the aliases below.  Contract:

* ``_em`` and ``_em_pi_exact`` are bit-identical to the reference (tuples compared with ``==``);
* ``_pi_ll_exact`` (linear domain) agrees with the reference to 1e-12 relative.

All inputs are seeded and synthetic: no data files, no network, no sibling repo.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from backend.data.copy_trade.edge import skill_bayes as S

_LOG_2PI = S._LOG_2PI
_TAU_GRID = S._TAU_GRID
_EM_INITS = S._EM_INITS
_EM_MAX_ITER = S._EM_MAX_ITER
_EM_TOL = S._EM_TOL
_MU_FLOOR = S._MU_FLOOR
_CHUNK = S._CHUNK
_components = S._components
_logn = S._logn
_marginal_ll = S._marginal_ll


# ---------------------------------------------------------------------------
# reference implementations (verbatim from f7f9ac1)
# ---------------------------------------------------------------------------


def _ref_em(x: np.ndarray, se2: np.ndarray, a: float, b: float, pi0: float) -> tuple[float, float, float, float]:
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


def _ref_pi_ll_exact(lf0: np.ndarray, lf1: np.ndarray, lpi: np.ndarray, l1m: np.ndarray) -> np.ndarray:
    """Exact marginal log-likelihood of each pi grid point: sum over every wallet (chunked)."""

    ll = np.zeros(lpi.size)
    for start in range(0, lf0.size, _CHUNK):
        sl = slice(start, start + _CHUNK)
        ll += np.logaddexp(l1m[:, None] + lf0[None, sl], lpi[:, None] + lf1[None, sl]).sum(axis=1)
    return ll


def _ref_em_pi_exact(f0: np.ndarray, f1: np.ndarray, a: float, b: float) -> tuple[float, float]:
    """(pi, marginal log-lik) at the best of ``_EM_INITS`` for fixed group log-marginals f0, f1."""

    n = f0.size
    best: tuple[float, float] | None = None
    for pi0 in _EM_INITS:
        pi = pi0
        for _ in range(_EM_MAX_ITER):
            t0 = math.log1p(-pi) + f0
            t1 = math.log(pi) + f1
            r = np.exp(t1 - np.logaddexp(t0, t1))
            pi_new = min(max((float(r.sum()) + a - 1.0) / (n + a + b - 2.0), 1e-9), 1.0 - 1e-9)
            done = abs(pi_new - pi) < _EM_TOL
            pi = pi_new
            if done:
                break
        ll = float(np.sum(np.logaddexp(math.log1p(-pi) + f0, math.log(pi) + f1)))
        if best is None or ll > best[1]:
            best = (pi, ll)
    assert best is not None
    return best


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------


def _em_input(seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Seeded wallet statistics (x, se2) with a skilled share and heterogeneous standard errors."""

    rng = np.random.default_rng(seed)
    n = int(rng.integers(30, 400))
    se2 = rng.uniform(1e-5, 10 ** rng.uniform(-4, -1), n)
    x = rng.normal(0, np.sqrt(se2)) + rng.uniform(0, 0.3) * (rng.random(n) < rng.uniform(0.05, 0.9))
    return x, se2


def _pi_input(seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Seeded group log-marginals (f0, f1) with nearly equal groups (slow EM for pi)."""

    rng = np.random.default_rng(seed)
    n = int(rng.integers(50, 400))
    f0 = rng.normal(-1, 0.5, n)
    f1 = f0 + rng.normal(0, 0.005 * (seed % 7 + 1), n)
    return f0, f1


def _grid_logs() -> tuple[np.ndarray, np.ndarray]:
    gc = np.clip(S._PI_GRID, 1e-9, 1.0 - 1e-9)
    return np.log(gc), np.log1p(-gc)


def _wallet_components(seed: int, n: int, se_lo: float, se_hi: float, mu: float, tau: float):
    rng = np.random.default_rng(seed)
    se2 = rng.uniform(se_lo, se_hi, n)
    x = rng.normal(0.0, np.sqrt(se2)) + mu * (rng.random(n) < 0.3)
    return _components(x, se2, mu, tau)


# ---------------------------------------------------------------------------
# EM (A1) and batched exact pi EM (A2): bit-identical
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("seed", "pi0"), [(1, 0.05), (2, 0.3), (7, 0.6), (243, 0.6)])
def test_em_bit_identical_to_reference(seed, pi0):
    # seed 243 at pi0 0.6 runs to the _EM_MAX_ITER cap (checked with an instrumented copy of f7f9ac1).
    x, se2 = _em_input(seed)
    assert S._em(x, se2, 2.0, 3.0, pi0) == _ref_em(x, se2, 2.0, 3.0, pi0)


@pytest.mark.parametrize("seed", [3, 4, 11])
def test_em_pi_exact_bit_identical_to_reference(seed):
    # seed 3 makes all three initialisations run to the _EM_MAX_ITER cap.
    f0, f1 = _pi_input(seed)
    assert S._em_pi_exact(f0, f1, 2.0, 3.0) == _ref_em_pi_exact(f0, f1, 2.0, 3.0)


# ---------------------------------------------------------------------------
# exact pi log-likelihood (A3): linear domain, 1e-12 relative
# ---------------------------------------------------------------------------


def _max_rel(new: np.ndarray, ref: np.ndarray) -> float:
    assert np.all(np.isfinite(ref)) and np.all(ref != 0.0)
    return float(np.max(np.abs(new - ref) / np.abs(ref)))


@pytest.mark.parametrize("seed", [5, 6])
def test_pi_ll_linear_matches_reference_to_1e_12(seed):
    lpi, l1m = _grid_logs()
    lf0, lf1 = _wallet_components(seed, 2 * _CHUNK + 37, 1e-4, 2e-2, 0.1, 0.02)   # spans three chunks
    new = S._pi_ll_exact(lf0, lf1, lpi, l1m)
    ref = _ref_pi_ll_exact(lf0, lf1, lpi, l1m)
    assert new.shape == ref.shape == (S._PI_GRID.size,)
    assert _max_rel(new, ref) <= 1e-12


def test_pi_ll_extreme_magnitudes_stay_finite_and_match_reference():
    # tiny spreads make |log-densities| ~ 1e8: naive exp(lf) underflows to 0 for every wallet.
    lpi, l1m = _grid_logs()
    rng = np.random.default_rng(99)
    n = 700
    se2 = rng.uniform(1e-13, 1e-12, n)
    x = rng.normal(0.0, 1e-3, n)
    lf0, lf1 = _components(x, se2, 0.01, 0.0)
    assert np.max(np.abs(lf1)) > 1e7
    new = S._pi_ll_exact(lf0, lf1, lpi, l1m)
    ref = _ref_pi_ll_exact(lf0, lf1, lpi, l1m)
    assert np.all(np.isfinite(new))
    assert _max_rel(new, ref) <= 1e-12


def test_pi_ll_non_finite_wallet_takes_fallback_and_matches_reference():
    # a wallet with both log-densities -inf makes the linear sum NaN: that grid row is recomputed with
    # np.logaddexp, which gives the reference's -inf exactly.
    lpi, l1m = _grid_logs()
    lf0, lf1 = _wallet_components(8, 300, 1e-4, 1e-2, 0.1, 0.02)
    lf0 = lf0.copy()
    lf1 = lf1.copy()
    lf0[17] = -np.inf
    lf1[17] = -np.inf
    new = S._pi_ll_exact(lf0, lf1, lpi, l1m)
    ref = _ref_pi_ll_exact(lf0, lf1, lpi, l1m)
    assert np.array_equal(new, ref)
    assert np.all(np.isneginf(new))
