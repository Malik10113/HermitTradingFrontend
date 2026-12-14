"""Play labels (atom B4, plan §3.2).

Frozen signatures; see ``contracts.py``.

Design notes
------------
* A grid row ``(token_key, ts_s)`` is labelled 1 when at least one skilled taker
  BUY of the same token has ``ts_s`` in the half-open interval ``(t, t + window_s]``.
  The left bound is strict: a buy executed at the decision instant itself is part
  of the features' past (``< t``) and is never a play.
* Vectorised per token: skilled buy timestamps are sorted once, and both ends of
  the window are located with ``searchsorted(side="right")``.  The count of buys
  in ``(t, t + w]`` is ``right(t + w) - right(t)``.
* Negative sampling is a deterministic hash, independent of features, labels and
  row order: ``u = uint64(sha256(f"{seed}:{token_key}:{ts_s}")[:8]) / 2**64``.  A
  negative row is kept iff ``u < neg_rate``.  Positives are always kept.
* Weights are Horvitz-Thompson style: kept negatives get ``grid_weight / neg_rate``
  so that the expected sum of negative weights equals the unsampled total.
  ``neg_rate = 1`` keeps every row with its grid weight (identity).
* Output order is the grid order, filtered.  No wall clock, no global state.
"""

from __future__ import annotations

import hashlib

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.plays.v1"

_U64 = float(2**64)


def _sample_u(seed: int, token_key: str, ts_s: int) -> float:
    """Deterministic uniform in [0, 1) from ``(seed, token_key, ts_s)``."""

    digest = hashlib.sha256(f"{seed}:{token_key}:{ts_s}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / _U64


def play_labels(grid: pl.DataFrame, skilled: pl.DataFrame, *, window_s: int = C.PLAY_WINDOW_S, neg_rate: float = 1.0, seed: int = C.SEED) -> pl.DataFrame:
    """PLAY_LABEL_SCHEMA: label 1 if a skilled taker BUY of the token has ts in (t, t+window_s].
    Negatives kept with deterministic hash sampling at neg_rate (weight = grid weight / neg_rate);
    positives always kept.  Same sampling whatever the features."""

    if not (0.0 < float(neg_rate) <= 1.0):
        raise ValueError(f"neg_rate must be in (0, 1]: {neg_rate!r}")
    if int(window_s) < 0:
        raise ValueError(f"window_s must be >= 0: {window_s!r}")
    window = int(window_s)
    rate = float(neg_rate)

    if grid.height == 0:
        return C.empty_frame(C.PLAY_LABEL_SCHEMA)
    if grid.select(pl.col("token_key").is_null().any() | pl.col("ts_s").is_null().any()).item():
        raise ValueError("grid rows must have non-null token_key and ts_s")

    n = grid.height
    tokens = grid["token_key"].to_list()
    ts = grid["ts_s"].to_numpy().astype(np.int64, copy=False)
    grid_weight = grid["weight"].to_numpy().astype(np.float64, copy=False)

    # Skilled buy timestamps per token, sorted; null timestamps carry no signal.
    sk = skilled.select(pl.col("token_key"), pl.col("ts_s")).drop_nulls()
    sk_by_token: dict[str, np.ndarray] = {}
    for (tk,), grp in sk.group_by("token_key"):
        sk_by_token[tk] = np.sort(grp["ts_s"].to_numpy().astype(np.int64, copy=False))

    # Row indices per token, then one searchsorted pass per token.
    rows_by_token: dict[str, list[int]] = {}
    for i, tk in enumerate(tokens):
        rows_by_token.setdefault(tk, []).append(i)

    label = np.zeros(n, dtype=np.int8)
    for tk, idx_list in rows_by_token.items():
        buys = sk_by_token.get(tk)
        if buys is None or buys.size == 0:
            continue
        idx = np.fromiter(idx_list, dtype=np.int64, count=len(idx_list))
        t = ts[idx]
        hit = np.searchsorted(buys, t + window, side="right") - np.searchsorted(buys, t, side="right")
        label[idx] = (hit > 0).astype(np.int8)

    # Deterministic negative sampling; positives are always kept.
    keep = label == 1
    weight = np.where(label == 1, grid_weight, grid_weight / rate)
    if rate < 1.0:
        neg_idx = np.flatnonzero(label == 0)
        u = np.fromiter(
            (_sample_u(int(seed), tokens[i], int(ts[i])) for i in neg_idx),
            dtype=np.float64,
            count=neg_idx.size,
        )
        keep[neg_idx] = u < rate
    else:
        keep[:] = True

    mask = pl.Series("keep", keep)
    kept = grid.with_columns(
        pl.Series("label", label),
        pl.Series("weight", weight),
    ).filter(mask)
    out = kept.select(
        pl.col("token_key"),
        pl.col("match_key"),
        pl.col("ts_s"),
        pl.col("label"),
        pl.col("weight"),
        pl.col("month"),
    )
    return C.conform(out, C.PLAY_LABEL_SCHEMA)
