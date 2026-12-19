"""Shared helpers for edge2 (frozen with the skeleton). Cell labels match C3 ``edge_map``."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np
import polars as pl
from backend.data.challenge.edge2.contracts import (
    ESTIMATE_SCHEMA,
    INPLAY_MINUTES_EDGES,
    MAX_MONTH,
    MIN_MONTH,
    PRE_MINUTES_EDGES,
    PRICE_EDGES,
)


def _fmt(x: float) -> str:
    x = float(x)
    return str(int(x)) if x.is_integer() else f"{x:g}"


def _labels(edges: Sequence[float], prefix: str) -> list[str]:
    return [f"{prefix}{_fmt(lo)}+" if math.isinf(hi) else f"{prefix}{_fmt(lo)}-{_fmt(hi)}"
            for lo, hi in zip(edges, edges[1:])]


def _band(expr: pl.Expr, edges: Sequence[float], labels: Sequence[str]) -> pl.Expr:
    out = pl.when(expr < edges[1]).then(pl.lit(labels[0]))
    for i in range(1, len(labels) - 1):
        out = out.when(expr < edges[i + 1]).then(pl.lit(labels[i]))
    return out.otherwise(pl.lit(labels[-1]))


PRICE_LABELS = [f"{lo:.2f}-{hi:.2f}" for lo, hi in zip(PRICE_EDGES, PRICE_EDGES[1:])]
PRE_LABELS = _labels(PRE_MINUTES_EDGES, "pre:")
INPLAY_LABELS = _labels(INPLAY_MINUTES_EDGES, "inplay:")


def check_months(months: Iterable[str]) -> list[str]:
    """Sorted months; raises if any lies outside [MIN_MONTH, MAX_MONTH] (owner: no 2026)."""
    out = sorted(set(months))
    bad = [m for m in out if m < MIN_MONTH or m > MAX_MONTH]
    if bad:
        raise ValueError(f"edge2: months outside {MIN_MONTH}..{MAX_MONTH} are not allowed: {bad}")
    return out


def assign_cells(entries: pl.DataFrame) -> pl.DataFrame:
    """Drop prices outside [0.05, 0.95), rows with a null/non-finite minute, phases other than
    pre_match (minute < 0) / in_play (minute >= 0), and add ``price_band`` and ``timing`` (C3 labels).
    ``minute`` < 0 is pre-match (minutes to kickoff = -minute)."""
    lo, hi = PRICE_EDGES[0], PRICE_EDGES[-1]
    kept = entries.filter(
        (pl.col("price") >= lo) & (pl.col("price") < hi)
        & pl.col("minute").is_not_null() & pl.col("minute").is_finite()
        & (((pl.col("phase") == "pre_match") & (pl.col("minute") < 0))
           | ((pl.col("phase") == "in_play") & (pl.col("minute") >= 0)))
    )
    pre = _band(-pl.col("minute"), PRE_MINUTES_EDGES, PRE_LABELS)
    inplay = _band(pl.col("minute"), INPLAY_MINUTES_EDGES, INPLAY_LABELS)
    return kept.with_columns(
        _band(pl.col("price"), PRICE_EDGES, PRICE_LABELS).alias("price_band"),
        pl.when(pl.col("phase") == "pre_match").then(pre).otherwise(inplay).alias("timing"),
    )


def cluster_mean(frame: pl.DataFrame, col: str, *, weight: str = "match",
                 cluster: str = "match_key") -> tuple[float, float, int, int]:
    """(mean, se, n_rows, n_clusters) of ``col``.

    ``weight="match"``: mean of per-cluster means, se = sd / sqrt(k).
    ``weight="fill"``: row mean with a cluster-robust (sandwich) se.
    se is NaN when there are fewer than 2 clusters."""
    if weight not in ("match", "fill"):
        raise ValueError(f"edge2: weight must be 'match' or 'fill', got {weight!r}")
    sub = frame.filter(pl.col(col).is_not_null() & pl.col(col).is_finite())
    n = sub.height
    if n == 0:
        return math.nan, math.nan, 0, 0
    # Sort rows and clusters so float sums never depend on hash-group order (determinism).
    sub = sub.sort([cluster, col])
    g = sub.group_by(cluster, maintain_order=True).agg(
        pl.col(col).sum().alias("s"), pl.col(col).mean().alias("m"), pl.len().alias("n"))
    k = g.height
    if weight == "match":
        m = g["m"].to_numpy()
        mean = float(m.mean())
        se = float(m.std(ddof=1) / math.sqrt(k)) if k >= 2 else math.nan
    else:
        mean = float(sub[col].sum() / n)
        r = g["s"].to_numpy() - mean * g["n"].to_numpy()
        se = float(math.sqrt((r**2).sum() * k / (k - 1)) / n) if k >= 2 else math.nan
    return mean, se, n, k


def one_sided_p(edge: float, se: float) -> float:
    """P(Z >= edge / se) under H0: edge <= 0 (normal approximation); NaN if se is not positive."""
    if not (se > 0) or not math.isfinite(edge):
        return math.nan
    return float(0.5 * math.erfc(edge / se / math.sqrt(2.0)))


def estimates_frame(rows: list[dict]) -> pl.DataFrame:
    """Rows -> ESTIMATE_SCHEMA frame; fills ci (edge +/- 1.96 se) and p_value when absent."""
    out = []
    for r in rows:
        r = dict(r)
        e, s = r.get("edge"), r.get("se")
        ok = e is not None and s is not None and math.isfinite(e) and math.isfinite(s)
        r.setdefault("ci_lo", e - 1.96 * s if ok else None)
        r.setdefault("ci_hi", e + 1.96 * s if ok else None)
        r.setdefault("p_value", one_sided_p(e, s) if ok else None)
        row = {k: r.get(k) for k in ESTIMATE_SCHEMA}
        for k, v in row.items():  # NaN is never stored: a missing value is null
            if isinstance(v, float) and not math.isfinite(v):
                row[k] = None
        out.append(row)
    return pl.DataFrame(out, schema=ESTIMATE_SCHEMA)


def empty_estimates() -> pl.DataFrame:
    return pl.DataFrame(schema=ESTIMATE_SCHEMA)


def edge_expr() -> pl.Expr:
    """Per-share net edge for a buyer: outcome - price - fee."""
    return pl.col("outcome") - pl.col("price") - pl.col("fee")


def bh_flags(p_values: Sequence[float | None], q: float) -> list[bool]:
    """Benjamini-Hochberg at level q; None/NaN p-values are never flagged."""
    idx = [i for i, p in enumerate(p_values) if p is not None and math.isfinite(p)]
    m = len(idx)
    flags = [False] * len(p_values)
    if m == 0:
        return flags
    order = sorted(idx, key=lambda i: p_values[i])
    kmax = 0
    for rank, i in enumerate(order, start=1):
        if p_values[i] <= q * rank / m:
            kmax = rank
    for i in order[:kmax]:
        flags[i] = True
    return flags


def logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def expit(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.asarray(x, dtype=float)))
