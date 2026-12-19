"""edge2 poisson tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import poisson


def test_poisson_imports():
    assert poisson.__doc__
