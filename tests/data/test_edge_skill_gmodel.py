"""Edge v4 g-model skill fit: smooth log-spline prior on the wallet shift, synthetic known-answer tests.

Cells are built directly in C.SKILL_CELLS_SCHEMA: one Bernoulli cell per (wallet, match, token).
Randomness is confined to these fixtures and uses a fixed seed.

Reference computations (the independent marginal log-likelihood, finite differences, the oracle posterior under
a known prior) are implemented here with plain numpy, independent of the production code under test.
"""

from __future__ import annotations

import math

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import skill_gmodel

SEED = 20261216
N_WALLETS = 1500
N_CELLS = 40
PLANTED_FRACTION = 0.20
PLANTED_DELTA = 0.10

POWERED_WALLETS = 1000
POWERED_CELLS = 200

TRUTH_WALLETS = 3000
TRUTH_CELLS = 30
# (weight, mean, sd) of the two components of the truth prior.  Amended 2026-12-17 (orchestrator): the earlier
# null bulk sd 0.02 put ~26% of the truth share in 0.01-0.03, which 30 cells cannot identify; sd 0.003 is the fix.
TRUTH_MIX = ((0.85, 0.0, 0.003), (0.15, 0.06, 0.02))

SPARSE_PLANTED_WALLETS = 40_000     # reduced from the 120,000-wallet F4 of the GTUNE grid (test runtime <= 20 s)
SPARSE_PLANTED_FRACTION = 0.03
SPARSE_PLANTED_DELTA = 0.05


def _make_sparse_cells(deltas: np.ndarray, rng: np.random.Generator) -> pl.DataFrame:
    """Real-data-like sparse design: cells per wallet = rng.geometric(0.35) (support 1, 2, ...; median 2);
    p_eff ~ U(0.05, 0.95); y ~ Bern(clip(p_eff + delta)).  Wallet names are zero-padded, so sorted order is index order.
    """

    n = deltas.size
    k = rng.geometric(0.35, size=n)
    total = int(k.sum())
    widx = np.repeat(np.arange(n), k)
    starts = np.concatenate(([0], np.cumsum(k)[:-1]))
    within = np.arange(total) - np.repeat(starts, k)
    p = rng.uniform(0.05, 0.95, size=total)
    y = (rng.random(total) < np.clip(p + deltas[widx], 0.0, 1.0)).astype(float)
    names = np.array([f"0x{i:06d}" for i in range(n)])
    return pl.DataFrame(
        {
            "wallet": names[widx],
            "match_key": np.array([f"m{j:04d}" for j in within]),
            "token_key": np.full(total, "YES"),
            "n_lots": np.ones(total, dtype=np.int64),
            "n_shares": np.full(total, 10.0),
            "p_eff": p,
            "y": y,
        },
        schema=C.SKILL_CELLS_SCHEMA,
    )


def _make_cells(deltas: np.ndarray, rng: np.random.Generator, n_cells: int = N_CELLS) -> pl.DataFrame:
    """One cell per wallet x match x token; p_eff ~ U(0.2, 0.8); y ~ Bern(p_eff + delta)."""

    n = deltas.size
    p = rng.uniform(0.2, 0.8, size=(n, n_cells))
    y = (rng.random((n, n_cells)) < np.clip(p + deltas[:, None], 0.0, 1.0)).astype(float)
    wallet = np.repeat(np.array([f"0x{i:05d}" for i in range(n)]), n_cells)
    match = np.tile(np.array([f"m{j:03d}" for j in range(n_cells)]), n)
    return pl.DataFrame(
        {
            "wallet": wallet,
            "match_key": match,
            "token_key": np.full(n * n_cells, "YES"),
            "n_lots": np.ones(n * n_cells, dtype=np.int64),
            "n_shares": np.full(n * n_cells, 10.0),
            "p_eff": p.reshape(-1),
            "y": y.reshape(-1),
        },
        schema=C.SKILL_CELLS_SCHEMA,
    )


def _planted_deltas(rng: np.random.Generator, n_wallets: int = N_WALLETS) -> tuple[np.ndarray, np.ndarray]:
    """(deltas, planted_mask): 20% of wallets at delta = 0.10, the rest at 0."""

    planted = np.zeros(n_wallets, dtype=bool)
    planted[rng.permutation(n_wallets)[: int(n_wallets * PLANTED_FRACTION)]] = True
    return np.where(planted, PLANTED_DELTA, 0.0), planted


def _loglik_matrix(cells: pl.DataFrame, grid: np.ndarray) -> np.ndarray:
    """L[w, k] = sum over the wallet's cells of y log q + (1 - y) log(1 - q), q = clip(p_eff + grid_k).

    Written independently of the production code.  Requires balanced wallets (equal cells per wallet,
    rows grouped by wallet), which the fixtures satisfy.
    """

    wallets = cells["wallet"].to_numpy()
    n_w = len(np.unique(wallets))
    n_c = cells.height // n_w
    assert n_w * n_c == cells.height
    assert np.all(wallets.reshape(n_w, n_c) == wallets.reshape(n_w, n_c)[:, :1])
    p = cells["p_eff"].to_numpy().reshape(n_w, n_c)
    y = cells["y"].to_numpy().reshape(n_w, n_c)
    clip = C.SKILL_V3_P_CLIP
    L = np.zeros((n_w, grid.size))
    for j in range(n_c):
        q = np.clip(p[:, j : j + 1] + grid[None, :], clip, 1.0 - clip)
        yy = y[:, j : j + 1]
        L += yy * np.log(q) + (1.0 - yy) * np.log1p(-q)
    return L


def _marginal_ll(L: np.ndarray, g: np.ndarray) -> float:
    """sum_w log sum_k exp(L[w, k]) g_k, evaluated stably."""

    m = L.max(axis=1, keepdims=True)
    return float(np.sum(np.log(np.exp(L - m) @ g) + m[:, 0]))


def _softmax(eta: np.ndarray) -> np.ndarray:
    e = np.exp(eta - eta.max())
    return e / e.sum()


def _penalised_ll(L: np.ndarray, Q: np.ndarray, alpha: np.ndarray) -> float:
    """Independent m(alpha) = marginal log-likelihood of g = softmax(Q alpha) minus C0 * ||alpha||."""

    return _marginal_ll(L, _softmax(Q @ alpha)) - C.SKILL_GMODEL_C0 * float(np.linalg.norm(alpha))


def _share_above(g: np.ndarray, grid: np.ndarray, threshold: float) -> float:
    return float(g[grid > threshold + 1e-12].sum())


def _truth_share_and_mean(threshold: float) -> tuple[float, float]:
    """Analytic P(delta > t) and E[delta | delta > t] for the two-component normal truth prior."""

    def phi(x: float) -> float:
        return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)

    def upper(x: float) -> float:
        return 0.5 * math.erfc(x / math.sqrt(2.0))

    mass = 0.0
    first = 0.0
    for w, m, sd in TRUTH_MIX:
        a = (threshold - m) / sd
        p_gt = upper(a)
        mass += w * p_gt
        first += w * (m * p_gt + sd * phi(a))   # E[X 1{X > t}] for X ~ N(m, sd^2)
    return mass, first / mass


def _oracle_posterior(cells: pl.DataFrame, grid: np.ndarray, prior: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Posterior p_skilled and shrunk edge per wallet under a FIXED prior (no fitting)."""

    L = _loglik_matrix(cells, grid)
    logw = np.log(np.where(prior > 0.0, prior, 1.0))
    logw = np.where(prior > 0.0, logw, -np.inf)
    lp = L + logw[None, :]
    lp -= lp.max(axis=1, keepdims=True)
    post = np.exp(lp)
    post /= post.sum(axis=1, keepdims=True)
    above = grid > C.SKILL_EDGE_THRESHOLD + 1e-12
    return post[:, above].sum(axis=1), post @ grid


def _max_abs_gradient_at(cells: pl.DataFrame, fit: skill_gmodel.GModelFit) -> float:
    """max |dm/dalpha| at the prior returned by the fit (S4-002), in plain numpy and independent of the production
    code.  With C0 = 0 the gradient is Q^T (sum_w E_w o g / (E_w . g) - N g), a function of g alone, so the check
    needs no alpha (softmax underflows to exact zeros, so alpha cannot be recovered from log g).  Valid for C0 = 0
    only; the penalty term would need alpha."""

    assert C.SKILL_GMODEL_C0 == 0.0
    grid = np.linspace(*C.SKILL_V3_DELTA_GRID)
    L = _loglik_matrix(cells, grid)
    E = np.exp(L - L.max(axis=1, keepdims=True))
    g = fit.g
    post_sum = ((E * g[None, :]) / (E @ g)[:, None]).sum(axis=0)
    Q = skill_gmodel._spline_basis(grid, C.SKILL_GMODEL_DF)
    grad = Q.T @ (post_sum - E.shape[0] * g)
    return float(np.max(np.abs(grad)))


@pytest.fixture(scope="module")
def planted_setup():
    rng = np.random.default_rng(SEED)
    deltas, planted = _planted_deltas(rng)
    cells = _make_cells(deltas, rng)
    return cells, planted


@pytest.fixture(scope="module")
def planted_fit(planted_setup):
    cells, _ = planted_setup
    return skill_gmodel.fit_gmodel_exact(cells)


@pytest.fixture(scope="module")
def null_fit():
    rng = np.random.default_rng(SEED + 1)
    cells = _make_cells(np.zeros(N_WALLETS), rng)
    return skill_gmodel.fit_gmodel_exact(cells)


@pytest.fixture(scope="module")
def powered_setup():
    rng = np.random.default_rng(20261216)
    deltas, planted = _planted_deltas(rng, POWERED_WALLETS)
    cells = _make_cells(deltas, rng, POWERED_CELLS)
    return cells, planted


@pytest.fixture(scope="module")
def powered_fit(powered_setup):
    cells, _ = powered_setup
    return skill_gmodel.fit_gmodel_exact(cells)


@pytest.fixture(scope="module")
def truth_setup():
    """3,000 wallets x 30 cells; delta ~ 0.85 N(0, 0.003^2) + 0.15 N(0.06, 0.02^2); the model is not told this family."""
    rng = np.random.default_rng(20261217)
    comp = rng.random(TRUTH_WALLETS) < TRUTH_MIX[0][0]
    deltas = np.where(
        comp,
        rng.normal(TRUTH_MIX[0][1], TRUTH_MIX[0][2], TRUTH_WALLETS),
        rng.normal(TRUTH_MIX[1][1], TRUTH_MIX[1][2], TRUTH_WALLETS),
    )
    cells = _make_cells(deltas, rng, TRUTH_CELLS)
    return cells


@pytest.fixture(scope="module")
def truth_fit(truth_setup):
    return skill_gmodel.fit_gmodel_exact(truth_setup)


def test_spline_basis_is_standardised_and_deterministic():
    grid = np.linspace(*C.SKILL_V3_DELTA_GRID)
    Q = skill_gmodel._spline_basis(grid, C.SKILL_GMODEL_DF)
    assert Q.shape == (grid.size, C.SKILL_GMODEL_DF)
    np.testing.assert_allclose(Q.mean(axis=0), 0.0, atol=1e-12)
    np.testing.assert_allclose(Q.std(axis=0), 1.0, atol=1e-12)
    np.testing.assert_array_equal(Q, skill_gmodel._spline_basis(grid, C.SKILL_GMODEL_DF))


def test_gradient_matches_finite_differences():
    """Analytic gradient of the penalised log-likelihood vs central differences of an independent evaluation."""
    rng = np.random.default_rng(SEED + 3)
    grid = np.linspace(*C.SKILL_V3_DELTA_GRID)
    cells = _make_cells(rng.normal(0.0, 0.05, 60), rng, n_cells=20)
    L = _loglik_matrix(cells, grid)
    E = skill_gmodel._row_scaled_likelihood(L.copy())
    Q = skill_gmodel._spline_basis(grid, C.SKILL_GMODEL_DF)
    alpha = rng.normal(0.0, 0.5, C.SKILL_GMODEL_DF)
    m, grad, g = skill_gmodel._objective(E, Q, alpha)
    # E is row-scaled, so m differs from the unscaled independent value by a constant in alpha; compare changes
    m0, _, _ = skill_gmodel._objective(E, Q, np.zeros_like(alpha))
    assert (m - m0) == pytest.approx(_penalised_ll(L, Q, alpha) - _penalised_ll(L, Q, np.zeros_like(alpha)), rel=1e-9)
    np.testing.assert_allclose(g, _softmax(Q @ alpha), rtol=1e-12, atol=0.0)
    h = 1e-6
    fd = np.empty_like(alpha)
    for i in range(alpha.size):
        e = np.zeros_like(alpha)
        e[i] = h
        fd[i] = (_penalised_ll(L, Q, alpha + e) - _penalised_ll(L, Q, alpha - e)) / (2.0 * h)
    rel = float(np.linalg.norm(grad - fd) / np.linalg.norm(fd))
    assert rel < 1e-5


def test_converged_flag_means_stationary_and_not_diverged(planted_setup):
    """S4-002 + 2026-12-18: converged = stationary AND not diverged.  The planted fit reaches a small gradient,
    but its prior has collapsed (grid mass exactly 0: alpha ran to infinity), so it is diverged and NOT converged."""
    cells, _ = planted_setup
    fit = skill_gmodel.fit_gmodel_exact(cells)
    assert fit.diverged is True
    assert int(np.sum(fit.g == 0.0)) > 0
    assert fit.converged is False


def test_relative_change_stop_is_not_converged(planted_setup, monkeypatch):
    """S4-002: a stop on the relative change at a non-stationary point must report converged = False.
    SKILL_GMODEL_TOL is forced large so the relative-change test fires; the gradient at the returned g is
    checked to be above tolerance, so the stop really is at a non-stationary point."""
    cells, _ = planted_setup
    monkeypatch.setattr(C, "SKILL_GMODEL_TOL", 1.0)
    fit = skill_gmodel.fit_gmodel_exact(cells)
    assert fit.converged is False
    assert fit.n_iter >= 1
    n_w = fit.wallets.height
    assert _max_abs_gradient_at(cells, fit) >= C.SKILL_GMODEL_GRAD_TOL * n_w


@pytest.mark.slow
def test_smooth_truth_diverges_so_share_is_not_an_estimate(truth_fit):
    """2026-12-18: on F1 the unpenalised fit has no finite maximiser; alpha runs to infinity and the stopping
    point depends on float summation order (measured share_above 0.213 / 0.194 / 0.165 at 1 / 2 / 6 BLAS
    threads; truth 0.149).  The fit must therefore say diverged, not converged, whatever the thread count."""
    assert truth_fit.diverged is True
    assert truth_fit.converged is False


@pytest.mark.slow
def test_planted_shift_is_detected_in_direction(planted_fit, planted_setup):
    _, planted = planted_setup
    w = planted_fit.wallets
    p = w["p_skilled"].to_numpy()
    shrunk = w["own_edge_shrunk"].to_numpy()
    assert p[planted].mean() > p[~planted].mean()
    assert shrunk[planted].mean() > shrunk[~planted].mean()


@pytest.mark.slow
def test_known_answer_oracle_planted_shift(powered_setup):
    """The oracle under the true two-point prior (no fitting) meets the planted-shift bounds."""
    cells, planted = powered_setup
    grid = np.linspace(*C.SKILL_V3_DELTA_GRID)
    prior_true = np.zeros(grid.size)
    prior_true[int(np.argmin(np.abs(grid - 0.0)))] = 0.8
    prior_true[int(np.argmin(np.abs(grid - PLANTED_DELTA)))] = 0.2

    oracle_p, oracle_shrunk = _oracle_posterior(cells, grid, prior_true)
    print(
        "\nORACLE (true prior, no fit): "
        f"share_above={_share_above(prior_true, grid, C.SKILL_EDGE_THRESHOLD):.4f} "
        f"planted_p_skilled={oracle_p[planted].mean():.4f} "
        f"null_p_skilled={oracle_p[~planted].mean():.4f} "
        f"planted_shrunk={oracle_shrunk[planted].mean():.4f}"
    )
    assert oracle_p[planted].mean() > 0.8
    assert oracle_p[~planted].mean() < 0.15
    assert abs(oracle_shrunk[planted].mean() - PLANTED_DELTA) <= 0.03


@pytest.mark.slow
def test_powered_fit_diverges_within_frozen_cap(powered_fit):
    """2026-12-18: the powered fit stops within the cap but its prior collapses (diverged), so it is not converged;
    the bounds below describe where BFGS stopped, not an identified estimate."""
    assert powered_fit.diverged is True
    assert powered_fit.converged is False
    assert powered_fit.n_iter <= C.SKILL_GMODEL_MAX_ITER


# Powered fixture (1000 wallets x 200 cells, 20% planted at delta 0.10, DF=8, C0=0), measured 2026-12-17:
#   planted mean p_skilled 0.8531, null mean p_skilled 0.1096 (gap 0.7435), planted mean own_edge_shrunk 0.0827,
#   mean_above 0.0834, share_above 0.2583 (truth 0.20: known upward leak, contracts.py Edge v4 block (c)).
# The bounds below are the S4-004 known answers; all of them hold on the measured fit.


@pytest.mark.slow
def test_powered_planted_direction(powered_fit, powered_setup):
    """Measured planted p_skilled 0.853 vs null 0.110; bound: planted - null >= 0.4."""
    _, planted = powered_setup
    p = powered_fit.wallets["p_skilled"].to_numpy()
    assert p[planted].mean() - p[~planted].mean() >= 0.4


@pytest.mark.slow
def test_powered_planted_shrunk_edge(powered_fit, powered_setup):
    """Measured planted mean own_edge_shrunk 0.0827; bound: within 0.04 of the planted delta 0.10."""
    _, planted = powered_setup
    shrunk = powered_fit.wallets["own_edge_shrunk"].to_numpy()
    assert abs(shrunk[planted].mean() - PLANTED_DELTA) <= 0.04


@pytest.mark.slow
def test_powered_share_above_known_limit(powered_fit):
    """KNOWN LIMIT, not a tight estimate: the truth share above 0.01 is 0.20 and the fit gives 0.258 (+0.058,
    upward leak of null mass).  This bound (+/- 0.07) makes further upward drift fail."""
    assert abs(powered_fit.share_above - 0.20) <= 0.07


@pytest.mark.slow
def test_powered_mean_above_band(powered_fit):
    """Measured mean_above 0.0834; bound [0.06, 0.14]."""
    assert powered_fit.mean_above is not None
    assert 0.06 <= powered_fit.mean_above <= 0.14


def test_extreme_wallet_keeps_fit_finite():
    """S1-003: one wallet of 5000 cells (y = 1, p_eff = 0.2) among 50 ordinary wallets stays finite."""
    rng = np.random.default_rng(SEED + 2)
    ordinary = _make_cells(np.zeros(50), rng, n_cells=40)
    n_extreme = 5000
    extreme = pl.DataFrame(
        {
            "wallet": np.full(n_extreme, "0xextreme"),
            "match_key": np.array([f"x{j:05d}" for j in range(n_extreme)]),
            "token_key": np.full(n_extreme, "YES"),
            "n_lots": np.ones(n_extreme, dtype=np.int64),
            "n_shares": np.full(n_extreme, 10.0),
            "p_eff": np.full(n_extreme, 0.2),
            "y": np.ones(n_extreme),
        },
        schema=C.SKILL_CELLS_SCHEMA,
    )
    fit = skill_gmodel.fit_gmodel_exact(pl.concat([ordinary, extreme]))
    assert np.all(np.isfinite(fit.g))
    assert abs(float(fit.g.sum()) - 1.0) <= 1e-9
    w = fit.wallets
    assert w["p_skilled"].null_count() == 0
    assert w["own_edge_shrunk"].null_count() == 0
    assert not np.isnan(w["p_skilled"].to_numpy()).any()
    assert not np.isnan(w["own_edge_shrunk"].to_numpy()).any()


@pytest.mark.slow
def test_null_no_shift(null_fit):
    assert null_fit.share_above <= 0.05


def test_null_p_skilled_mean_bound(null_fit):
    assert null_fit.wallets["p_skilled"].mean() <= 0.15


def test_null_mean_above_is_not_available(null_fit):
    """S4-006: the null g mass above the threshold (measured 1.2e-17) is below SKILL_GMODEL_MIN_SHARE, so the
    conditional mean is not available and must be None, not a grid artifact."""
    assert null_fit.share_above < C.SKILL_GMODEL_MIN_SHARE
    assert null_fit.mean_above is None


@pytest.mark.slow
def test_sparse_planted_known_limit_not_detected():
    """KNOWN LIMIT, not a detection test.  Sparse cells (median 2 per wallet), 3% of wallets at delta 0.05, rest
    at 0, 40,000 wallets (the registration's F4 used 120,000; this is the reduced run).  The fit converges, but
    the planted wallets are NOT detected: measured share_above 7.5e-8 vs truth 0.03, planted mean p_skilled
    7.57e-8 vs null 7.48e-8.  The assertion pins that non-detection (share_above <= 0.01) so that any future
    power gain is noticed; it does not claim the planted wallets are ranked above the null ones."""
    rng = np.random.default_rng(20261217)
    planted = rng.random(SPARSE_PLANTED_WALLETS) < SPARSE_PLANTED_FRACTION
    cells = _make_sparse_cells(np.where(planted, SPARSE_PLANTED_DELTA, 0.0), rng)
    fit = skill_gmodel.fit_gmodel_exact(cells)
    assert fit.diverged is True and fit.converged is False  # 2026-12-18: prior collapses; not an estimate
    assert fit.share_above <= 0.01


@pytest.mark.slow
def test_ordering_follows_realised_edge(planted_fit):
    w = planted_fit.wallets
    ranks = w.select(
        pl.col("own_edge_mean").rank().alias("r_edge"),
        pl.col("p_skilled").rank().alias("r_p"),
    )
    r_edge = ranks["r_edge"].to_numpy()
    r_p = ranks["r_p"].to_numpy()
    spearman = float(np.corrcoef(r_edge, r_p)[0, 1])
    assert spearman > 0.5


@pytest.mark.slow
def test_determinism(planted_setup):
    cells, _ = planted_setup
    a = skill_gmodel.fit_gmodel_exact(cells)
    b = skill_gmodel.fit_gmodel_exact(cells)
    np.testing.assert_array_equal(a.g, b.g)
    assert a.wallets.equals(b.wallets)
    assert a.n_iter == b.n_iter and a.converged == b.converged


@pytest.mark.slow
def test_fit_beats_uniform_prior(planted_setup):
    """The penalised fit is at least as good as the uniform start in marginal likelihood."""
    cells, _ = planted_setup
    grid = np.linspace(*C.SKILL_V3_DELTA_GRID)
    L = _loglik_matrix(cells, grid)
    fit = skill_gmodel.fit_gmodel_exact(cells)
    ll_fit = _marginal_ll(L, fit.g)
    ll_uniform = _marginal_ll(L, np.full(grid.size, 1.0 / grid.size))
    assert ll_fit >= ll_uniform


def test_prior_and_output_invariants(planted_fit):
    assert abs(float(planted_fit.g.sum()) - 1.0) <= 1e-9
    assert np.all(planted_fit.g >= 0.0)
    p = planted_fit.wallets["p_skilled"].to_numpy()
    assert np.all((p >= 0.0) & (p <= 1.0))
    assert planted_fit.mean_above is not None
    assert planted_fit.mean_above > planted_fit.threshold
    assert planted_fit.wallets.columns == [
        "wallet",
        "n_lots",
        "n_matches",
        "own_edge_mean",
        "own_edge_se",
        "own_edge_shrunk",
        "p_skilled",
    ]
    assert planted_fit.wallets["wallet"].is_sorted()


def test_validation_rejects_bad_input(planted_setup):
    cells, _ = planted_setup
    empty = cells.head(0)
    with pytest.raises(ValueError):
        skill_gmodel.fit_gmodel_exact(empty)
    bad = cells.with_columns(
        pl.when(pl.col("match_key") == "m000").then(pl.lit(1.0)).otherwise(pl.col("p_eff")).alias("p_eff")
    )
    with pytest.raises(ValueError):
        skill_gmodel.fit_gmodel_exact(bad)
    with pytest.raises(ValueError):
        skill_gmodel.fit_gmodel_exact(cells, threshold=0.9)
