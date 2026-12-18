"""Fit diagnostics (tau recorded per month) and build_skill_v2 model="gmodel" routing (edge v4, F3-E1).

Deterministic seeded fixtures only; no network, no sibling repo, no var/.  Tests that run a full exact fit
or spawn worker processes are marked ``slow``.
"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import skill_bayes as S
from backend.data.copy_trade.edge import skill_gmodel as G
from tests.data import edge_v2_fixtures as F


def _utc(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


def _exact_lots(pi: float, mu: float, n_wallets: int, lots_per_wallet: int, seed: int) -> pl.DataFrame:
    """Seeded lots where every token has one outcome (exact per-cell model); fee 0.

    Same construction as tests/data/test_edge_skill_bayes_exact.py::_exact_lots.
    """

    rng = np.random.default_rng(seed)
    skilled_by_wallet = rng.random(n_wallets) < pi
    cols: dict[str, list] = {name: [] for name in [*C.LOTS_SCHEMA, "fee"]}
    for w in range(n_wallets):
        wallet = f"0xw{w:05d}"
        remaining = lots_per_wallet
        m = 0
        while remaining > 0:
            k = min(int(rng.integers(1, 4)), remaining)
            remaining -= k
            match_key = f"match-{w:05d}-{m:03d}"
            token_key = f"cond-{match_key}:YES"
            m += 1
            price = float(rng.uniform(0.1, 0.9))
            p_true = min(max(price + mu, 0.01), 0.99) if skilled_by_wallet[w] else price
            y = float(rng.random() < p_true)
            for j in range(k):
                ts = _utc(2026, 1, 2) + int(rng.integers(0, 20 * 86400)) + j
                cols["wallet"].append(wallet)
                cols["token_key"].append(token_key)
                cols["match_key"].append(match_key)
                cols["ts_s"].append(ts)
                cols["price"].append(price)
                cols["usd"].append(10.0)
                cols["y"].append(y)
                cols["resolved_ts_s"].append(_utc(2026, 1, 25))
                cols["edge"].append(y - price)
                cols["follower_edge"].append(y - price)
                cols["fee"].append(0.0)
    return pl.DataFrame(cols, schema={**C.LOTS_SCHEMA, "fee": pl.Float64})


def _in_grid(value: float, grid: np.ndarray) -> bool:
    return bool(np.any(np.isclose(grid, value, rtol=0.0, atol=1e-12)))


# ---------------------------------------------------------------------------
# tau is recorded on the two-group fits
# ---------------------------------------------------------------------------


def test_gaussian_two_group_records_tau_on_the_grid():
    lots = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=60, lots_per_wallet=20, seed=3)
    skill, pi = S.build_skill_v2(lots, ["2026-02", "2026-03"])
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    C.check_schema(skill, C.SKILL_V2_SCHEMA)
    fitted = pi.filter(pl.col("pi_mean").is_not_null())
    assert fitted.height == 2
    for tau in fitted["tau"].to_list():
        assert tau is not None
        assert _in_grid(tau, S._TAU_GRID), tau


@pytest.mark.slow
def test_exact_two_group_records_tau_on_the_post_grid():
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=21)
    skill, pi = S.build_skill_v2(lots, ["2026-02"], likelihood="exact")
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    fitted = pi.filter(pl.col("pi_mean").is_not_null())
    assert fitted.height == 1
    tau = fitted["tau"][0]
    assert tau is not None
    assert _in_grid(tau, S._TAU_POST_GRID), tau


def test_fit_two_group_returns_selected_tau_as_float():
    lots = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=5)
    units = S.lot_units(lots)
    fit = S.fit_two_group(units)
    assert isinstance(fit.tau, float)
    assert _in_grid(fit.tau, S._TAU_GRID)


# ---------------------------------------------------------------------------
# model="gmodel"
# ---------------------------------------------------------------------------


@pytest.fixture
def no_divergence_check(monkeypatch):
    """Wiring tests only: these fixtures' fits diverge (prior mass collapses to 0, 2026-12-18), which nulls the
    month.  To test that a converged fit's values reach the month row, switch the divergence check off; the
    divergence rule itself is pinned in test_gmodel_diverged_fit_is_not_converged_and_month_is_null."""
    monkeypatch.setattr(G, "_diverged", lambda g: False)


def test_gmodel_month_rows_null_the_two_group_only_fields(no_divergence_check):
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=31)
    skill, pi = S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="gmodel")
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    C.check_schema(skill, C.SKILL_V2_SCHEMA)
    row = pi.row(0, named=True)
    assert row["month"] == "2026-02"
    assert row["n_wallets"] == 40
    assert row["pi_lo90"] is None
    assert row["pi_hi90"] is None
    assert row["tau"] is None
    assert row["near_zero"] is None
    assert 0.0 <= row["pi_mean"] <= 1.0


def test_gmodel_month_values_come_from_the_g_fit_and_probabilities_are_in_range(no_divergence_check):
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=32)
    skill, pi = S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="gmodel")
    direct = G.fit_gmodel_exact(S.lot_cells(lots))  # all lots resolve before 2026-02
    row = pi.row(0, named=True)
    assert row["pi_mean"] == pytest.approx(direct.share_above)
    assert row["mu"] == pytest.approx(direct.mean_above)
    p = skill["p_skilled"].to_numpy()
    assert np.all((p >= 0.0) & (p <= 1.0))
    assert skill.height == 40
    assert skill["own_edge_shrunk"].null_count() == 0
    assert list(skill.columns) == list(C.SKILL_V2_SCHEMA)


def test_gmodel_diverged_fit_is_not_converged_and_month_is_null():
    """2026-12-18: a fit whose prior has grid mass exactly 0 has run to infinity; it is diverged, never converged,
    and its month publishes nulls (S5-002)."""
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=35)
    direct = G.fit_gmodel_exact(S.lot_cells(lots))
    assert direct.diverged is True
    assert bool(np.any(direct.g == 0.0))
    assert direct.converged is False
    skill, pi = S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="gmodel")
    row = pi.row(0, named=True)
    assert row["fit_converged"] is False
    assert row["pi_mean"] is None and row["mu"] is None
    assert skill["p_skilled"].null_count() == skill.height
    assert skill["own_edge_shrunk"].null_count() == skill.height


def test_gmodel_convergence_flag_and_iterations_reach_pi_rows(monkeypatch):
    """S1-002: with a one-cycle cap the g-model cannot converge; the pi row must say so."""
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=35)
    monkeypatch.setattr(C, "SKILL_GMODEL_MAX_ITER", 1)
    _, pi = S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="gmodel")
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    row = pi.row(0, named=True)
    assert row["fit_converged"] is False
    assert row["fit_iter"] == 1


def test_gmodel_unconverged_month_publishes_nulls_for_fit_values(monkeypatch, no_divergence_check):
    """S5-002: an unconverged (capped) g-model month reports not-available fit values; the converged path does not."""
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=40, lots_per_wallet=20, seed=35)
    skill_ok, pi_ok = S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="gmodel")
    row_ok = pi_ok.row(0, named=True)
    assert row_ok["fit_converged"] is True
    assert row_ok["pi_mean"] is not None and row_ok["mu"] is not None
    assert skill_ok["p_skilled"].null_count() == 0

    monkeypatch.setattr(C, "SKILL_GMODEL_MAX_ITER", 1)
    skill, pi = S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="gmodel")
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    C.check_schema(skill, C.SKILL_V2_SCHEMA)
    row = pi.row(0, named=True)
    assert row["fit_converged"] is False
    assert row["fit_iter"] == 1
    assert row["pi_mean"] is None
    assert row["mu"] is None
    assert skill.height == skill_ok.height == 40
    assert skill["p_skilled"].null_count() == skill.height
    assert skill["own_edge_shrunk"].null_count() == skill.height
    for col in ("wallet", "n_lots", "n_matches", "own_edge_mean", "own_edge_se", "month"):
        assert skill[col].to_list() == skill_ok[col].to_list(), col


def test_two_group_and_empty_months_leave_fit_flags_null():
    lots = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=60, lots_per_wallet=20, seed=3)
    _, pi = S.build_skill_v2(lots, ["2026-02", "2026-03", "2025-01"])
    assert pi["fit_converged"].null_count() == pi.height
    assert pi["fit_iter"].null_count() == pi.height


def test_gmodel_rejects_non_exact_likelihood():
    lots = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=10, lots_per_wallet=10, seed=33)
    with pytest.raises(ValueError, match="exact"):
        S.build_skill_v2(lots, ["2026-02"], likelihood="gaussian", model="gmodel")


def test_unknown_model_is_rejected():
    lots = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=10, lots_per_wallet=10, seed=34)
    with pytest.raises(ValueError, match="model"):
        S.build_skill_v2(lots, ["2026-02"], model="bogus")
    with pytest.raises(ValueError, match="model"):
        S.build_skill_v2(lots, ["2026-02"], likelihood="exact", model="bogus")


@pytest.mark.slow
def test_gmodel_parallel_equals_sequential():
    lots = _exact_lots(pi=0.2, mu=0.1, n_wallets=60, lots_per_wallet=20, seed=41)
    months = ["2026-02", "2026-03"]
    kw = dict(likelihood="exact", model="gmodel", min_lots=C.SKILL_V3_MIN_LOTS, min_matches=C.SKILL_V3_MIN_MATCHES)
    seq = S.build_skill_v2(lots, months, workers=1, **kw)
    par = S.build_skill_v2(lots, months, workers=2, **kw)
    assert_frame_equal(seq[0], par[0])
    assert_frame_equal(seq[1], par[1])
