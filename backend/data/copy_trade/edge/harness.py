"""Evaluation harness (atom A4): purged walk-forward, cluster bootstrap, BH-FDR, MDE, permutation.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.harness.v1"


def make_folds(matches: pl.DataFrame, test_months: Sequence[str] = C.TEST_MONTHS, *, train_end: str = C.TRAIN_MONTHS_END, excluded: Sequence[str] = C.EXCLUDED_MONTHS) -> list[C.Fold]:
    """Walk-forward by month: each test month trains on every earlier month (including earlier
    test months, added after they are scored)."""

    raise NotImplementedError


def split_matches(matches: pl.DataFrame, fold: C.Fold, *, embargo_s: int = C.EMBARGO_S) -> dict[str, Any]:
    """{train: set, test: set, purged: set, embargoed: set} of match_keys.  A training match is purged
    if its span (kickoff_s..end_s, else month bounds) overlaps the test month; embargoed if it ends
    within embargo_s before the test month start."""

    raise NotImplementedError


def cluster_bootstrap(frame: pl.DataFrame, value_col: str, *, cluster_col: str = 'match_key', weight_col: str | None = None, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED, alpha: float = 0.05) -> C.CI:
    """Percentile CI of the (weighted) mean, resampling whole clusters; seeded and deterministic."""

    raise NotImplementedError


def bh_fdr(p_values: Sequence[float | None], *, alpha: float = C.FDR_LEVEL) -> dict[str, Any]:
    """Benjamini-Hochberg: {q_values: list, rejected: list[bool]}; None stays None / False."""

    raise NotImplementedError


def mde(n_clusters: int, *, sd: float = C.PER_SHARE_SD_BOUND, alpha: float = 0.05, power: float = 0.80) -> float | None:
    """Minimum detectable mean per share: (z_{1-a/2} + z_power) * sd / sqrt(n).  n<2 -> None."""

    raise NotImplementedError


def power_verdict(n_test_matches: int, *, effect: float = C.EFFECT_SIZE_PER_SHARE) -> dict[str, Any]:
    """{mde, effect, n, underpowered: mde is None or mde > effect}."""

    raise NotImplementedError


def sign_flip_pvalue(values: Sequence[float], clusters: Sequence[str], *, n_perm: int = 2000, seed: int = C.SEED) -> float | None:
    """One-sided p-value of mean(values) > 0 under a side-flip null that flips the sign of whole
    clusters (match-level dependence).  (count_ge + 1) / (n_perm + 1)."""

    raise NotImplementedError


def t0_test(frame: pl.DataFrame, value_col: str, *, cluster_col: str = 'match_key', n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """{ci: CI, passed: mean > 0 and lo > 0} for the plan's T0/T1/T2a rule."""

    raise NotImplementedError
