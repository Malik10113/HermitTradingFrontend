"""edge2 clv tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import clv


def test_clv_imports():
    assert clv.__doc__
