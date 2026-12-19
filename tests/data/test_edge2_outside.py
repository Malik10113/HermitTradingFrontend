"""edge2 outside tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import outside


def test_outside_imports():
    assert outside.__doc__
