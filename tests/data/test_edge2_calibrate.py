"""edge2 calibrate tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import calibrate


def test_calibrate_imports():
    assert calibrate.__doc__
