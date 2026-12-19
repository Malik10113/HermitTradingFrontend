"""edge2 expanding tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import expanding


def test_expanding_imports():
    assert expanding.__doc__
