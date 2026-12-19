"""edge2 events_cache tests (atom-owned; extend, do not delete the import smoke test)."""

from backend.data.challenge.edge2 import events_cache


def test_events_cache_imports():
    assert events_cache.__doc__
