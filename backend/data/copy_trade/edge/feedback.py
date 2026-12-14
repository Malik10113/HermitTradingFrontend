"""Feedback (atom C3): anticipated-vs-surprise attribution and candidate features (document only).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.feedback.v1"


def anticipated_vs_surprise(rows: pl.DataFrame, *, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """Edge of anticipated vs surprise trades per trade set with match-cluster CIs."""

    raise NotImplementedError


def render_feedback(report: dict[str, Any], candidates: list[dict[str, Any]]) -> str:
    """Markdown candidate list; every number read from the report; 'not available' for missing."""

    raise NotImplementedError
