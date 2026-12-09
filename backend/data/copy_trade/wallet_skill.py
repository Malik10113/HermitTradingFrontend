"""Wallet-level markout persistence: does trailing skill predict next fills?

Implements ``docs/COPY_TRADE_WALLET_SKILL_PREREGISTRATION_2026-12-09.md``.  A
fill's *trailing score* is the notional-weighted mean of the wallet's clipped
``markout_bp_30s`` over its fills in ``[t - 30 days, t)``; it is strictly causal
(the row's own markout is never included).  Deciles of that score are compared
on the current fill's markout: a persistent wallet effect shows up as a
monotone decile median and a positive top-minus-bottom median whose seeded
stationary block-bootstrap interval excludes zero.

Research only: pure functions, no I/O, no orders, no profit claims.  The score
is an in-sample description of the frozen cohort, not a selection rule that was
available in advance.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
import polars as pl

CLIP_BP: float = 5_000.0
LOOKBACK_S: int = 30 * 86_400
MIN_PRIOR_FILLS: int = 20

BOOTSTRAP_BLOCK: int = 20
BOOTSTRAP_RESAMPLES: int = 2_000
BOOTSTRAP_SEED: int = 20261209
BOOTSTRAP_LEVEL: float = 0.95

WINSOR_LOWER: float = 0.01
WINSOR_UPPER: float = 0.99

_REQUIRED = ("wallet", "timestamp", "cost_usd", "markout_bp_30s")


def _require(frame: pl.DataFrame) -> None:
    missing = [name for name in _REQUIRED if name not in frame.columns]
    if missing:
        raise ValueError(f"trailing_score needs columns {missing}")


def trailing_score(fills: pl.DataFrame) -> pl.DataFrame:
    """Add ``trailing_score`` and ``prior_fills``; strictly causal.

    The frame is sorted by ``(wallet, timestamp)``.  For each row, the window is
    that wallet's rows with ``timestamp`` in ``[ts - LOOKBACK_S, ts)``; rows at
    the same timestamp never see each other.  The score is
    ``sum(cost_usd * clip(markout_bp_30s, ±CLIP_BP)) / sum(cost_usd)`` over the
    window, where only rows with a non-null markout contribute; ``prior_fills``
    counts exactly those contributing rows.  A row is unscoreable (both fields
    ``None``) when it has fewer than ``MIN_PRIOR_FILLS`` prior fills, a null
    markout of its own, or zero prior notional.
    """

    _require(fills)
    frame = fills.sort(["wallet", "timestamp"])
    n = frame.height
    scores = np.full(n, np.nan, dtype=float)
    priors = np.zeros(n, dtype=np.int64)
    if n == 0:
        return frame.with_columns(
            pl.Series("trailing_score", [], dtype=pl.Float64),
            pl.Series("prior_fills", [], dtype=pl.Int64),
        )

    markout = frame["markout_bp_30s"].cast(pl.Float64).fill_null(0.0).to_numpy()
    valid = frame["markout_bp_30s"].is_not_null().to_numpy()
    cost = frame["cost_usd"].cast(pl.Float64).fill_null(0.0).to_numpy()
    clipped = np.clip(markout, -CLIP_BP, CLIP_BP)

    offset = 0
    for wallet in frame["wallet"].unique(maintain_order=True).to_list():
        block = frame.filter(pl.col("wallet") == wallet)
        size = block.height
        ts = block["timestamp"].cast(pl.Int64).to_numpy()
        lo = offset
        hi = offset + size
        block_valid = valid[lo:hi]
        weight = np.where(block_valid, cost[lo:hi], 0.0)
        weighted = weight * clipped[lo:hi]
        cum_w = np.concatenate(([0.0], np.cumsum(weight)))
        cum_wm = np.concatenate(([0.0], np.cumsum(weighted)))
        cum_n = np.concatenate(([0], np.cumsum(block_valid.astype(np.int64))))

        start = np.searchsorted(ts, ts - LOOKBACK_S, side="left")
        stop = np.searchsorted(ts, ts, side="left")
        total_w = cum_w[stop] - cum_w[start]
        total_wm = cum_wm[stop] - cum_wm[start]
        prior = cum_n[stop] - cum_n[start]
        priors[lo:hi] = prior

        ok = (
            block_valid
            & (prior >= MIN_PRIOR_FILLS)
            & (total_w > 0.0)
            & np.isfinite(total_wm)
        )
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = np.where(ok, total_wm / np.where(ok, total_w, 1.0), np.nan)
        scores[lo:hi] = ratio
        offset = hi

    return frame.with_columns(
        pl.Series("trailing_score", scores).fill_nan(None).cast(pl.Float64),
        pl.Series("prior_fills", priors, dtype=pl.Int64),
    )


def _round(value: float, digits: int = 6) -> float:
    return float(round(value, digits))


def _average_ranks(values: Sequence[float]) -> np.ndarray:
    order = np.argsort(np.asarray(values, dtype=float), kind="mergesort")
    ranks = np.empty(len(order), dtype=float)
    sorted_values = np.asarray(values, dtype=float)[order]
    index = 0
    while index < len(order):
        end = index + 1
        while end < len(order) and sorted_values[end] == sorted_values[index]:
            end += 1
        ranks[order[index:end]] = (index + end - 1) / 2.0 + 1.0
        index = end
    return ranks


def _spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 2 or len(xs) != len(ys):
        return None
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    if np.std(rx) == 0.0 or np.std(ry) == 0.0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def _median(values: Sequence[float]) -> float:
    return float(np.median(np.asarray(values, dtype=float)))


def _winsorised_mean(values: Sequence[float]) -> float:
    """Mean after clipping to this decile's own 1%/99% quantiles."""

    array = np.asarray(values, dtype=float)
    if array.size == 0:
        raise ValueError("winsorised mean of an empty decile")
    lower = float(np.quantile(array, WINSOR_LOWER))
    upper = float(np.quantile(array, WINSOR_UPPER))
    return float(np.clip(array, lower, upper).mean())


def decile_table(scored: pl.DataFrame, *, bins: int = 10) -> list[dict[str, Any]]:
    """Per-decile table of current markouts, ordered by trailing score.

    Null scores are dropped; rows are ordered by ``(trailing_score, wallet,
    timestamp)`` and split into ``bins`` groups of near-equal count
    (``rank * bins // n``), so ties break deterministically on wallet then
    timestamp.  Deciles are numbered ``1`` (lowest score) to ``bins``.

    ``winsorised_mean_markout_bp`` clips the decile's markouts at *its own*
    1%/99% quantiles before averaging, so a single extreme fill cannot carry
    the cell; the median is left unclipped.  ``hit_rate`` is the share of
    markouts strictly above zero.  ``score_lo``/``score_hi`` are the decile's
    minimum and maximum trailing score.
    """

    if bins < 1:
        raise ValueError("bins must be >= 1")
    if "trailing_score" not in scored.columns:
        raise ValueError("decile_table needs a trailing_score column")
    frame = scored.filter(pl.col("trailing_score").is_not_null()).sort(
        ["trailing_score", "wallet", "timestamp"]
    )
    n = frame.height
    if n == 0:
        return []

    if "wallet" in frame.columns:
        frame = frame.with_columns(pl.col("wallet").cast(pl.String))
    scores = frame["trailing_score"].to_numpy()
    marks = frame["markout_bp_30s"].cast(pl.Float64).to_numpy()

    table: list[dict[str, Any]] = []
    for decile in range(1, bins + 1):
        start = (decile - 1) * n // bins
        end = decile * n // bins
        if end <= start:
            continue
        cell_scores = scores[start:end]
        cell_marks = marks[start:end]
        table.append(
            {
                "decile": decile,
                "n": int(cell_scores.size),
                "median_markout_bp": _round(_median(cell_marks)),
                "winsorised_mean_markout_bp": _round(_winsorised_mean(cell_marks)),
                "hit_rate": _round(float(np.mean(cell_marks > 0.0))),
                "score_lo": _round(float(np.min(cell_scores))),
                "score_hi": _round(float(np.max(cell_scores))),
            }
        )
    return table


def _stationary_indices(rng: np.random.Generator, n: int, block: int) -> np.ndarray:
    """One stationary block-bootstrap resample of ``n`` indices (mean block)."""

    probability = 1.0 / float(block)
    blocks = int(math.ceil(n / float(block) * 1.5)) + 8
    starts = rng.integers(0, n, size=blocks)
    lengths = rng.geometric(probability, size=blocks)
    offsets = np.cumsum(lengths) - lengths
    inside = offsets < n
    taken = np.where(inside, np.minimum(lengths, n - offsets), 0)
    chunks: list[np.ndarray] = []
    for start, size in zip(starts, taken):
        if size <= 0:
            break
        chunks.append((start + np.arange(size)) % n)
    flat = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.int64)
    while flat.size < n:
        extra = (rng.integers(0, n, size=n) + np.arange(n)) % n
        flat = np.concatenate((flat, extra))
    return flat[:n]


def top_minus_bottom_interval(
    bottom: Sequence[float],
    top: Sequence[float],
    *,
    block: int = BOOTSTRAP_BLOCK,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    level: float = BOOTSTRAP_LEVEL,
) -> tuple[float, float] | None:
    """Seeded stationary block bootstrap of ``median(top) - median(bottom)``.

    Each side is resampled independently in its own chronological order with
    mean block length ``block`` and the percentile interval at ``level``; this
    mirrors ``capture.bootstrap_ratio_interval``'s block/geometric/seed
    convention.  ``None`` when a side has fewer values than one block.
    """

    lower = np.asarray(bottom, dtype=float)
    upper = np.asarray(top, dtype=float)
    if lower.size < block or upper.size < block:
        return None
    if not (np.all(np.isfinite(lower)) and np.all(np.isfinite(upper))):
        raise ValueError("bootstrap values must be finite")
    rng = np.random.default_rng(seed)
    differences = np.empty(resamples, dtype=float)
    for index in range(resamples):
        lo = lower[_stationary_indices(rng, lower.size, block)]
        hi = upper[_stationary_indices(rng, upper.size, block)]
        differences[index] = np.median(hi) - np.median(lo)
    alpha = (1.0 - level) / 2.0
    return (
        float(np.quantile(differences, alpha)),
        float(np.quantile(differences, 1.0 - alpha)),
    )


def verdict(summary: Mapping[str, Any]) -> str:
    """``persistent`` iff Spearman >= 0.8 and top-minus-bottom CI excludes 0.

    The interval must be strictly positive at its lower bound *and* the point
    median difference must be positive; a missing interval counts as failure.
    """

    spearman = summary.get("spearman")
    difference = summary.get("top_minus_bottom") or {}
    median = difference.get("median_bp")
    interval = difference.get("ci")
    if spearman is None or median is None or interval is None:
        return "not_persistent"
    low = float(interval[0])
    if (
        float(spearman) >= 0.8
        and float(median) > 0.0
        and low > 0.0
    ):
        return "persistent"
    return "not_persistent"
