"""edge2 football_data tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import football_data


def test_football_data_imports():
    assert football_data.__doc__
