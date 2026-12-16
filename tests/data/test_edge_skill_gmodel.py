"""Edge v4 g-model skill fit: NPMLE prior on the wallet shift, synthetic known-answer tests.

Cells are built directly in C.SKILL_CELLS_SCHEMA: one Bernoulli cell per (wallet, match, token).
Randomness is confined to these fixtures and uses a fixed seed.
"""

from __future__ import annotations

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


def _make_cells(deltas: np.ndarray, rng: np.random.Generator) -> pl.DataFrame:
    """One cell per wallet x match x token; p_eff ~ U(0.2, 0.8); y ~ Bern(p_eff + delta)."""

    n = deltas.size
    p = rng.uniform(0.2, 0.8, size=(n, N_CELLS))
    y = (rng.random((n, N_CELLS)) < np.clip(p + deltas[:, None], 0.0, 1.0)).astype(float)
    wallet = np.repeat(np.array([f"0x{i:05d}" for i in range(n)]), N_CELLS)
    match = np.tile(np.array([f"m{j:03d}" for j in range(N_CELLS)]), n)
    return pl.DataFrame(
        {
            "wallet": wallet,
            "match_key": match,
            "token_key": np.full(n * N_CELLS, "YES"),
            "n_lots": np.ones(n * N_CELLS, dtype=np.int64),
            "n_shares": np.full(n * N_CELLS, 10.0),
            "p_eff": p.reshape(-1),
            "y": y.reshape(-1),
        },
        schema=C.SKILL_CELLS_SCHEMA,
    )


def _planted_deltas(rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """(deltas, planted_mask): 20% of wallets at delta = 0.10, the rest at 0."""

    planted = np.zeros(N_WALLETS, dtype=bool)
    planted[rng.permutation(N_WALLETS)[: int(N_WALLETS * PLANTED_FRACTION)]] = True
    return np.where(planted, PLANTED_DELTA, 0.0), planted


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


@pytest.mark.slow
def test_planted_shift_is_detected_in_direction(planted_fit, planted_setup):
    _, planted = planted_setup
    w = planted_fit.wallets
    p = w["p_skilled"].to_numpy()
    shrunk = w["own_edge_shrunk"].to_numpy()
    assert p[planted].mean() > p[~planted].mean()
    assert shrunk[planted].mean() > shrunk[~planted].mean()


@pytest.mark.slow
@pytest.mark.xfail(
    strict=True,
    reason=(
        "spec targets not reachable on this fixture: the oracle posterior under the TRUE prior "
        "(0.8 at 0, 0.2 at 0.10) gives planted mean p_skilled 0.42 and planted mean shrunk edge 0.042; "
        "the NPMLE gives share_above 0.315 at 5000 EM iterations (0.304 at 200k), not in [0.10, 0.30]"
    ),
)
def test_known_answer_planted_shift_spec_targets(planted_fit, planted_setup):
    _, planted = planted_setup
    w = planted_fit.wallets
    assert 0.10 <= planted_fit.share_above <= 0.30
    p = w["p_skilled"].to_numpy()
    assert p[planted].mean() > 0.5
    assert p[~planted].mean() < 0.2
    shrunk = w["own_edge_shrunk"].to_numpy()
    assert abs(shrunk[planted].mean() - PLANTED_DELTA) <= 0.04


def test_null_no_shift(null_fit):
    assert null_fit.share_above <= 0.08
    assert null_fit.wallets["p_skilled"].mean() <= 0.15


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


def test_determinism(planted_setup):
    cells, _ = planted_setup
    a = skill_gmodel.fit_gmodel_exact(cells)
    b = skill_gmodel.fit_gmodel_exact(cells)
    np.testing.assert_array_equal(a.g, b.g)
    assert a.wallets.equals(b.wallets)
    assert a.n_iter == b.n_iter and a.converged == b.converged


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
