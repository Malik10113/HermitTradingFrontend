"""edge2 weighting tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import weighting


def test_weighting_imports():
    assert weighting.__doc__
