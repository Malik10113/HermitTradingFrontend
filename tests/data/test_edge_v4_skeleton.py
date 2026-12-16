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


def test_v4_stubs_import():
    assert callable(skill_gmodel.fit_gmodel_exact)
    assert callable(skill_select.bayes_fdr_select)
    assert callable(skill_select.select_skilled)
