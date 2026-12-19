"""edge2 inputs tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import inputs


def test_inputs_imports():
    assert inputs.__doc__
