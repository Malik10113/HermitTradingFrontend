"""Edge v4 skeleton smoke: contracts and stub imports."""

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import skill_gmodel, skill_select


def test_v4_contracts():
    assert C.CONTRACTS_V4_VERSION == "edge.contracts.v4"
    assert C.SKILL_MODELS == ("two_group", "gmodel")
    assert C.SKILL_SELECTIONS == ("floor", "bfdr")
    assert C.SKILL_EDGE_THRESHOLD == 0.01
    assert C.SKILL_BFDR_Q == 0.2
    assert list(C.SKILL_PI_SCHEMA)[-3:] == ["tau", "fit_converged", "fit_iter"]


def test_v4_gmodel_smooth_constants():
    """Owner chose a smooth g (2026-12-17): log-spline basis, penalised BFGS; the NPMLE EM constants are gone."""
    assert C.SKILL_GMODEL_DF == 8
    assert C.SKILL_GMODEL_C0 == 0.0
    assert C.SKILL_GMODEL_MAX_ITER == 500
    assert C.SKILL_GMODEL_TOL == 1e-12
    assert C.SKILL_GMODEL_GRAD_TOL == 1e-7
    assert C.SKILL_GMODEL_MIN_SHARE == 1e-6
    assert not hasattr(C, "SKILL_GMODEL_LL_TOL")


def test_v4_stubs_import():
    assert callable(skill_gmodel.fit_gmodel_exact)
    assert callable(skill_select.bayes_fdr_select)
    assert callable(skill_select.select_skilled)
