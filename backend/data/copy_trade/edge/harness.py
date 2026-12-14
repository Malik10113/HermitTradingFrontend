"""Evaluation harness (atom A4): purged walk-forward, cluster bootstrap, BH-FDR, MDE, permutation.

Signatures are frozen; see ``contracts.py``.  Everything here is deterministic: the only
randomness is ``numpy.random.default_rng(seed)`` with a seed passed in by the caller.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from statistics import NormalDist
from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.harness.v1"

_Z = NormalDist()


def _parse_month(month: str) -> tuple[int, int]:
    if not (isinstance(month, str) and len(month) == 7 and month[4] == "-"):
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    year, mon = int(month[:4]), int(month[5:])
    if not 1 <= mon <= 12:
        raise ValueError(f"month out of range: {month!r}")
    return year, mon


def _month_bounds(month: str) -> tuple[int, int]:
    """UTC epoch seconds of the first second of ``month`` and of the next month."""

    year, mon = _parse_month(month)
    start = datetime(year, mon, 1, tzinfo=timezone.utc)
    nxt = datetime(year + 1, 1, 1, tzinfo=timezone.utc) if mon == 12 else datetime(year, mon + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp()), int(nxt.timestamp())


def make_folds(matches: pl.DataFrame, test_months: Sequence[str] = C.TEST_MONTHS, *, train_end: str = C.TRAIN_MONTHS_END, excluded: Sequence[str] = C.EXCLUDED_MONTHS) -> list[C.Fold]:
    """Walk-forward by month: each test month trains on every earlier month (including earlier
    test months, added after they are scored).

    Only months present in ``matches.month`` are used.  A test month absent from the data, or
    listed in ``excluded`` (unsettled), yields no fold.  A fold's training months are the present
    months ``m`` with ``m < test_month``, ``m`` not excluded, and either ``m <= train_end`` or ``m``
    an earlier scored test month.  Purge/embargo counts are left at 0 here (they need the
    embargo, which ``split_matches`` applies).
    """

    present = set(matches.get_column("month").drop_nulls().unique().to_list())
    excluded_set = set(excluded)
    folds: list[C.Fold] = []
    scored: list[str] = []
    for test in test_months:
        if test not in present or test in excluded_set:
            continue
        train = sorted(
            m
            for m in present
            if m < test and m not in excluded_set and (m <= train_end or m in scored)
        )
        folds.append(C.Fold(test_month=test, train_months=tuple(train)))
        scored.append(test)
    return folds


def _span_end_s(row: dict[str, Any]) -> int:
    if row["end_s"] is not None:
        return int(row["end_s"])
    if row["kickoff_s"] is not None:
        return int(row["kickoff_s"])
    return _month_bounds(row["month"])[1] - 1


def split_matches(matches: pl.DataFrame, fold: C.Fold, *, embargo_s: int = C.EMBARGO_S) -> dict[str, Any]:
    """{train: set, test: set, purged: set, embargoed: set} of match_keys.  A training match is purged
    if its span (kickoff_s..end_s, else month bounds) overlaps the test month; embargoed if it ends
    within embargo_s before the test month start."""

    if embargo_s < 0:
        raise ValueError("embargo_s must be >= 0")
    test_start, _ = _month_bounds(fold.test_month)
    train_months = set(fold.train_months)
    train: set[str] = set()
    test: set[str] = set()
    purged: set[str] = set()
    embargoed: set[str] = set()
    rows = matches.select("match_key", "month", "kickoff_s", "end_s").iter_rows(named=True)
    for row in rows:
        key = row["match_key"]
        if row["month"] == fold.test_month:
            test.add(key)
            continue
        if row["month"] not in train_months:
            continue
        span_end = _span_end_s(row)
        if span_end >= test_start:
            purged.add(key)
        elif span_end >= test_start - embargo_s:
            embargoed.add(key)
        else:
            train.add(key)
    return {"train": train, "test": test, "purged": purged, "embargoed": embargoed}


def cluster_bootstrap(frame: pl.DataFrame, value_col: str, *, cluster_col: str = 'match_key', weight_col: str | None = None, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED, alpha: float = 0.05) -> C.CI:
    """Percentile CI of the (weighted) mean, resampling whole clusters; seeded and deterministic.

    Rows with a null value, weight or cluster are dropped first.  The point estimate is
    ``sum(w*v)/sum(w)`` over all kept rows.  Each bootstrap draw picks ``K`` clusters with
    replacement (``K`` = number of clusters) and recomputes the ratio from per-cluster sums, so
    the draws are vectorised as a ``(n_boot, K)`` count matrix.  Fewer than two clusters gives
    ``lo = hi = None``.
    """

    if n_boot < 1:
        raise ValueError("n_boot must be >= 1")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    weight_expr = pl.col(weight_col).cast(pl.Float64) if weight_col is not None else pl.lit(1.0, dtype=pl.Float64)
    sub = (
        frame.select(
            pl.col(cluster_col).alias("_c"),
            pl.col(value_col).cast(pl.Float64).alias("_v"),
            weight_expr.alias("_w"),
        )
        .drop_nulls()
        .filter(pl.col("_v").is_finite() & pl.col("_w").is_finite())
    )
    n_rows = sub.height
    if n_rows == 0:
        return C.CI(None, None, None, 0, 0)
    total_w = float(sub.get_column("_w").sum())
    total_wv = float((sub.get_column("_v") * sub.get_column("_w")).sum())
    mean = total_wv / total_w if total_w != 0.0 else None
    agg = (
        sub.group_by("_c")
        .agg(
            (pl.col("_v") * pl.col("_w")).sum().alias("S"),
            pl.col("_w").sum().alias("W"),
        )
        .sort("_c")
    )
    k = agg.height
    if k < 2 or mean is None:
        return C.CI(mean, None, None, k, n_rows)

    s_vec = agg.get_column("S").to_numpy().astype(np.float64)
    w_vec = agg.get_column("W").to_numpy().astype(np.float64)
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, k, size=(n_boot, k), dtype=np.int64)
    flat = (draws + (np.arange(n_boot, dtype=np.int64) * k)[:, None]).ravel()
    counts = np.bincount(flat, minlength=n_boot * k).reshape(n_boot, k).astype(np.float64)
    num = counts @ s_vec
    den = counts @ w_vec
    with np.errstate(divide="ignore", invalid="ignore"):
        boot = num / den
    boot = boot[np.isfinite(boot)]
    if boot.size == 0:
        return C.CI(float(mean), None, None, k, n_rows)
    lo, hi = np.quantile(boot, [alpha / 2.0, 1.0 - alpha / 2.0], method="linear")
    return C.CI(float(mean), float(lo), float(hi), k, n_rows)


def bh_fdr(p_values: Sequence[float | None], *, alpha: float = C.FDR_LEVEL) -> dict[str, Any]:
    """Benjamini-Hochberg: {q_values: list, rejected: list[bool]}; None stays None / False.

    ``m`` is the number of non-null p-values.  ``q_(r) = min_{j >= r} p_(j) * m / j`` capped at 1
    (step-up, monotone).  ``rejected = q <= alpha``.
    """

    n = len(p_values)
    idx = [i for i, p in enumerate(p_values) if p is not None]
    for i in idx:
        p = float(p_values[i])  # type: ignore[arg-type]
        if not 0.0 <= p <= 1.0:
            raise ValueError(f"p-value outside [0, 1]: {p}")
    q: list[float | None] = [None] * n
    rejected: list[bool] = [False] * n
    m = len(idx)
    if m == 0:
        return {"q_values": q, "rejected": rejected}
    order = sorted(idx, key=lambda i: float(p_values[i]))  # type: ignore[arg-type]
    running = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        running = min(running, float(p_values[i]) * m / rank)  # type: ignore[arg-type]
        q[i] = running
    for i in idx:
        rejected[i] = bool(q[i] <= alpha)  # type: ignore[operator]
    return {"q_values": q, "rejected": rejected}


def mde(n_clusters: int, *, sd: float = C.PER_SHARE_SD_BOUND, alpha: float = 0.05, power: float = 0.80) -> float | None:
    """Minimum detectable mean per share: (z_{1-a/2} + z_power) * sd / sqrt(n).  n<2 -> None."""

    if n_clusters < 2:
        return None
    z = _Z.inv_cdf(1.0 - alpha / 2.0) + _Z.inv_cdf(power)
    return z * sd / math.sqrt(n_clusters)


def power_verdict(n_test_matches: int, *, effect: float = C.EFFECT_SIZE_PER_SHARE) -> dict[str, Any]:
    """{mde, effect, n, underpowered: mde is None or mde > effect}."""

    value = mde(n_test_matches)
    return {
        "mde": value,
        "effect": effect,
        "n": n_test_matches,
        "underpowered": value is None or value > effect,
    }


def sign_flip_pvalue(values: Sequence[float], clusters: Sequence[str], *, n_perm: int = 2000, seed: int = C.SEED) -> float | None:
    """One-sided p-value of mean(values) > 0 under a side-flip null that flips the sign of whole
    clusters (match-level dependence).  (count_ge + 1) / (n_perm + 1).

    Non-finite values are dropped (with their cluster).  Observed statistic is
    ``sum(S_c)/N`` where ``S_c`` is the cluster sum and ``N`` the kept row count; each null draw
    multiplies every ``S_c`` by an independent fair sign.  Empty input -> None.
    """

    if len(values) != len(clusters):
        raise ValueError("values and clusters must have the same length")
    if n_perm < 1:
        raise ValueError("n_perm must be >= 1")
    v_all = np.asarray(values, dtype=np.float64)
    keep = np.isfinite(v_all)
    v = v_all[keep]
    names = np.asarray([str(c) for c, k in zip(clusters, keep) if k])
    n = int(v.size)
    if n == 0:
        return None
    _, inv = np.unique(names, return_inverse=True)
    k = int(inv.max()) + 1
    s_vec = np.bincount(inv, weights=v, minlength=k)
    observed = float(s_vec.sum()) / n
    rng = np.random.default_rng(seed)
    flips = rng.integers(0, 2, size=(n_perm, k), dtype=np.int64).astype(np.float64) * 2.0 - 1.0
    null = (flips @ s_vec) / n
    tol = 1e-12 * max(1.0, abs(observed))
    count_ge = int(np.count_nonzero(null >= observed - tol))
    return (count_ge + 1) / (n_perm + 1)


def t0_test(frame: pl.DataFrame, value_col: str, *, cluster_col: str = 'match_key', n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """{ci: CI, passed: mean > 0 and lo > 0} for the plan's T0/T1/T2a rule."""

    ci = cluster_bootstrap(frame, value_col, cluster_col=cluster_col, n_boot=n_boot, seed=seed)
    passed = ci.mean is not None and ci.mean > 0 and ci.lo is not None and ci.lo > 0
    return {"ci": ci, "passed": bool(passed), "n_clusters": ci.n_clusters, "n_rows": ci.n_rows}
