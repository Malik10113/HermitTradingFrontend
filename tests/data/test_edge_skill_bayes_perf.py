"""Performance-path tests for skill_bayes: binned pi likelihood and parallel month fits.

Synthetic frames only (``edge_v2_fixtures``); no network, no sibling repo, no var/.  The binned
path must agree with the exact per-wallet sum within the tolerances below; the parallel path must
reproduce ``workers=1`` exactly.
"""

from __future__ import annotations

import time

import numpy as np
import pytest
from polars.testing import assert_frame_equal

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import skill_bayes as S
from tests.data import edge_v2_fixtures as F

GRID_STEP = 1.0 / 1000.0          # _PI_GRID has 1001 points on [0, 1]
PARALLEL_MONTHS = ["2026-01", "2026-02", "2026-03"]


def _wallet_x_se2(lots):
    w = S._wallet_stats(S.lot_units(lots))
    return w["pw_mean"].to_numpy().astype(float), w["pw_se"].to_numpy().astype(float) ** 2


# ---------------------------------------------------------------------------
# (a) binned vs exact posterior on 20,000 wallets
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.parametrize("pi", [0.0, 0.1])
def test_binned_posterior_matches_exact_on_20000_wallets(pi):
    lots = F.synthetic_lots(pi=pi, mu=0.08, n_wallets=20_000, lots_per_wallet=2, seed=7)
    x, se2 = _wallet_x_se2(lots)
    assert x.size == 20_000
    # Same sub-grid for both calls so the comparison is like-for-like and the test fits the default gate.
    mus, taus = S._MU_GRID[::5], S._TAU_POST_GRID[::2]
    exact = S._pi_posterior(x, se2, mus, taus, 1.0, 1.0, bins=None)
    binned = S._pi_posterior(x, se2, mus, taus, 1.0, 1.0, bins=S._PI_BINS)
    assert abs(binned[0] - exact[0]) <= 1e-3
    assert abs(binned[1] - exact[1]) <= 2 * GRID_STEP + 1e-12
    assert abs(binned[2] - exact[2]) <= 2 * GRID_STEP + 1e-12


@pytest.mark.stats_mc
@pytest.mark.slow
@pytest.mark.parametrize("pi", [0.0, 0.1])
def test_binned_posterior_matches_exact_on_20000_wallets_full_grid(pi):
    lots = F.synthetic_lots(pi=pi, mu=0.08, n_wallets=20_000, lots_per_wallet=2, seed=7)
    x, se2 = _wallet_x_se2(lots)
    assert x.size == 20_000
    exact = S._pi_posterior(x, se2, S._MU_GRID, S._TAU_POST_GRID, 1.0, 1.0, bins=None)
    binned = S._pi_posterior(x, se2, S._MU_GRID, S._TAU_POST_GRID, 1.0, 1.0, bins=S._PI_BINS)
    assert abs(binned[0] - exact[0]) <= 1e-3
    assert abs(binned[1] - exact[1]) <= 2 * GRID_STEP + 1e-12
    assert abs(binned[2] - exact[2]) <= 2 * GRID_STEP + 1e-12


# ---------------------------------------------------------------------------
# (b) N <= _PI_BINS is the exact path, bit for bit
# ---------------------------------------------------------------------------


def test_small_n_is_bit_identical_to_exact_path():
    lots = F.synthetic_lots(pi=0.1, mu=0.08, n_wallets=4096, lots_per_wallet=1, seed=11)
    x, se2 = _wallet_x_se2(lots)
    assert x.size == S._PI_BINS == 4096
    # Subset of the (mu, tau) grid keeps this fast; the code path under test is unchanged by it.
    mus, taus = S._MU_GRID[:3], S._TAU_POST_GRID[:2]
    exact = S._pi_posterior(x, se2, mus, taus, 1.0, 1.0, bins=None)
    default = S._pi_posterior(x, se2, mus, taus, 1.0, 1.0)
    assert default == exact
    shorter = S._pi_posterior(x[:1000], se2[:1000], mus, taus, 1.0, 1.0)
    assert shorter == S._pi_posterior(x[:1000], se2[:1000], mus, taus, 1.0, 1.0, bins=None)


# ---------------------------------------------------------------------------
# (c) parallel month fits reproduce workers=1 exactly
# ---------------------------------------------------------------------------


def test_build_skill_v2_parallel_equals_sequential():
    lots = F.synthetic_lots(pi=0.2, mu=0.08, n_wallets=300, lots_per_wallet=6, seed=3)
    seq_skill, seq_pi = S.build_skill_v2(lots, PARALLEL_MONTHS)
    par_skill, par_pi = S.build_skill_v2(lots, PARALLEL_MONTHS, workers=2)
    assert_frame_equal(par_skill, seq_skill)
    assert_frame_equal(par_pi, seq_pi)
    # 2026-01 has no usable lots (every lot resolves inside January) and must still be reported as a null row.
    assert seq_pi["month"].to_list() == PARALLEL_MONTHS
    assert seq_pi["n_wallets"].to_list()[0] == 0
    assert seq_pi["n_wallets"].to_list()[1] == 300
    C.check_schema(par_skill, C.SKILL_V2_SCHEMA)
    C.check_schema(par_pi, C.SKILL_PI_SCHEMA)


def test_build_skill_v2_rejects_bad_workers():
    lots = F.synthetic_lots(pi=0.1, mu=0.08, n_wallets=20, lots_per_wallet=2, seed=1)
    for bad in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="workers"):
            S.build_skill_v2(lots, ["2026-02"], workers=bad)


# ---------------------------------------------------------------------------
# (d) timing smoke: binned posterior on 100,000 wallets
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_binned_posterior_100k_wallets_runs_quickly():
    rng = np.random.default_rng(C.SEED)
    n = 100_000
    x = rng.normal(0.0, 0.05, n)
    se2 = np.full(n, 0.03 * 0.03)
    t0 = time.perf_counter()
    mean, lo, hi = S._pi_posterior(x, se2, S._MU_GRID, S._TAU_POST_GRID, 1.0, 1.0, bins=S._PI_BINS)
    elapsed = time.perf_counter() - t0
    assert elapsed < 30.0, f"binned posterior on 100k wallets took {elapsed:.1f}s"
    # The HPD set is a hull of grid points, so the posterior mean is not bounded by hi when mass sits at 0.
    assert 0.0 <= lo <= hi <= 1.0
    assert 0.0 <= mean <= 1.0
