"""edge2 halftime tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import halftime


def test_halftime_imports():
    assert halftime.__doc__
