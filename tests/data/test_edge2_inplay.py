"""edge2 inplay tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import inplay


def test_inplay_imports():
    assert inplay.__doc__
