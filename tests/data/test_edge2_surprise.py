"""edge2 surprise tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import surprise


def test_surprise_imports():
    assert surprise.__doc__
