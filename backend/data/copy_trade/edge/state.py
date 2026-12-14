"""L1 state features (atom B1).

Every value at grid instant ``t`` is computed from data strictly before ``t``:

* prints: taker rows of the spine (one per fill).  ``last_price`` is the last
  print with ``ts < t``; ``chg_Ns`` compares it with the last print with
  ``ts < t - N``.  Taker volume and print counts use the half-open window
  ``[t - N, t)``.
* book: the ``book_quotes`` frame (BOOK_QUOTE, computed with ``strict=True``)
  joined on ``(token_key, ts_s)``.  A grid row with no book row is a contract
  violation and raises; book-less rows carry their ``book_null_reason``.
* events: the ``events_state`` frame (``events_state_asof``) joined on
  ``(token_key, ts_s)``; its columns are copied.
* kickoff: ``matches.kickoff_s`` (observed lifecycle only).

Implementation: prints are indexed once as a sorted ``int64`` key
``(token_code << 32) + (ts_s + 2**31)``.  Each grid row is answered with two
``searchsorted`` calls per instant, so no row loops run.  The grid is processed
in month chunks to bound the working set.  No wall clock and no randomness.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.state.v1"

_SHORT_S = 60
_LONG_S = 300
_CODE_BITS = 32
_SHIFT = 2**31  # ts_s must lie in [-2**31, 2**31) once shifted into the key

_SPINE_COLS = ["role", "token_key", "ts_s", "tx_fingerprint", "log_index", "side", "price", "usd"]
_BOOK_COLS = ["token_key", "ts_s", "mid", "spread", "bid_depth_usd", "ask_depth_usd", "book_null_reason"]
_EVENT_COLS = [
    "token_key",
    "ts_s",
    "secs_since_goal",
    "secs_since_red",
    "secs_since_var",
    "secs_since_penalty",
    "goal_diff",
    "events_null_reason",
]


def _require_columns(name: str, frame: pl.DataFrame, cols: Sequence[str]) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise KeyError(f"{name}: missing columns {missing}")


def _no_nulls(name: str, frame: pl.DataFrame, cols: Sequence[str]) -> None:
    for c in cols:
        n = frame[c].null_count()
        if n:
            raise ValueError(f"{name}.{c} has {n} null values")


def _unique(name: str, frame: pl.DataFrame, keys: Sequence[str]) -> None:
    if frame.height and frame.select(keys).is_duplicated().any():
        raise ValueError(f"{name} is not unique on {list(keys)}")


def _taker_prints(spine: pl.DataFrame) -> pl.DataFrame:
    """Taker rows of the spine: one print per fill, token price, taker side."""

    taker = spine.filter(pl.col("role") == "taker").select(
        "token_key", "ts_s", "tx_fingerprint", "log_index", "side", "price", "usd"
    )
    _no_nulls("spine(taker)", taker, ["token_key", "ts_s", "side", "price", "usd"])
    bad = taker.filter(~pl.col("side").is_in(list(C.SIDES)))
    if bad.height:
        raise ValueError(f"spine(taker) has {bad.height} rows with side outside {C.SIDES}")
    return taker


def _token_codes(prints: pl.DataFrame, grid: pl.DataFrame) -> pl.DataFrame:
    """Dense integer code per token_key, assigned in sorted token_key order."""

    tokens = pl.concat([prints.select("token_key"), grid.select("token_key")]).unique().sort("token_key")
    return tokens.with_row_index("_code").with_columns(pl.col("_code").cast(pl.Int64))


def _check_ts(ts: np.ndarray) -> None:
    if ts.size and (int(ts.min()) < -_SHIFT or int(ts.max()) >= _SHIFT - _LONG_S):
        raise ValueError("ts_s outside the supported key range")


class _PrintIndex:
    """Sorted print keys plus cumulative taker USD sums for window queries."""

    def __init__(self, prints: pl.DataFrame, codes: pl.DataFrame) -> None:
        p = (
            prints.join(codes, on="token_key", how="inner")
            .with_columns(
                pl.when(pl.col("side") == "BUY").then(pl.col("usd")).otherwise(0.0).alias("_buy"),
                pl.when(pl.col("side") == "SELL").then(pl.col("usd")).otherwise(0.0).alias("_sell"),
            )
            .sort(["_code", "ts_s", "tx_fingerprint", "log_index"])
        )
        ts = p["ts_s"].to_numpy().astype(np.int64)
        _check_ts(ts)
        code = p["_code"].to_numpy().astype(np.int64)
        keys = (code << _CODE_BITS) + ts + _SHIFT
        order = np.argsort(keys, kind="stable")
        self.keys = keys[order]
        self.ts = ts[order]
        self.price = p["price"].to_numpy().astype(np.float64)[order]
        self.buy_cum = np.concatenate([[0.0], np.cumsum(p["_buy"].to_numpy().astype(np.float64)[order])])
        self.sell_cum = np.concatenate([[0.0], np.cumsum(p["_sell"].to_numpy().astype(np.float64)[order])])
        if self.keys.size == 0:
            # Sentinel below every real key so searchsorted indices stay valid.
            self.keys = np.array([-1], dtype=np.int64)
            self.ts = np.array([0], dtype=np.int64)
            self.price = np.array([np.nan], dtype=np.float64)
            self.buy_cum = np.zeros(2)
            self.sell_cum = np.zeros(2)


def _float(values: np.ndarray, valid: np.ndarray) -> pl.Series:
    arr = np.where(valid, values, np.nan).astype(np.float64)
    return pl.Series(arr, dtype=pl.Float64, nan_to_null=True)


def _asof_strict(idx: _PrintIndex, base: np.ndarray, ix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Index of the last print with key < query (``ix`` = searchsorted left) and validity.

    Valid only when that print belongs to the same token (key >= base)."""

    i = ix - 1
    ok = i >= 0
    i = np.where(ok, i, 0)
    ok &= idx.keys[i] >= base
    return i, ok


def _chunk_features(ch: pl.DataFrame, idx: _PrintIndex) -> pl.DataFrame:
    """Print-derived features for one chunk of grid rows (keeps ``_row``)."""

    code = ch["_code"].to_numpy().astype(np.int64)
    base = code << _CODE_BITS
    t = ch["ts_s"].to_numpy().astype(np.int64)
    _check_ts(t - _LONG_S)

    q_t = base + t + _SHIFT
    q_60 = base + (t - _SHORT_S) + _SHIFT
    q_300 = base + (t - _LONG_S) + _SHIFT
    ix_t = np.searchsorted(idx.keys, q_t, side="left")
    ix_60 = np.searchsorted(idx.keys, q_60, side="left")
    ix_300 = np.searchsorted(idx.keys, q_300, side="left")

    i_last, ok_last = _asof_strict(idx, base, ix_t)
    i_60, ok_60 = _asof_strict(idx, base, ix_60)
    i_300, ok_300 = _asof_strict(idx, base, ix_300)

    last_price = idx.price[i_last]
    last_ts = idx.ts[i_last]
    price_60 = idx.price[i_60]
    price_300 = idx.price[i_300]

    chg_60 = last_price - price_60
    chg_300 = last_price - price_300
    ok_chg_60 = ok_last & ok_60
    ok_chg_300 = ok_last & ok_300

    # Window [t - N, t): indices [ix_N, ix_t).  Same-token guaranteed by key range.
    buy_60 = idx.buy_cum[ix_t] - idx.buy_cum[ix_60]
    sell_60 = idx.sell_cum[ix_t] - idx.sell_cum[ix_60]
    buy_300 = idx.buy_cum[ix_t] - idx.buy_cum[ix_300]
    sell_300 = idx.sell_cum[ix_t] - idx.sell_cum[ix_300]

    return pl.DataFrame(
        {
            "_row": ch["_row"],
            "token_key": ch["token_key"],
            "match_key": ch["match_key"],
            "ts_s": ch["ts_s"],
            "last_price": _float(last_price, ok_last),
            "chg_60s": _float(chg_60, ok_chg_60),
            "chg_300s": _float(chg_300, ok_chg_300),
            "secs_since_print": _float((t - last_ts).astype(np.float64), ok_last),
            "taker_buy_usd_60s": pl.Series(buy_60, dtype=pl.Float64),
            "taker_sell_usd_60s": pl.Series(sell_60, dtype=pl.Float64),
            "prints_60s": pl.Series((ix_t - ix_60).astype(np.int64), dtype=pl.Int64),
            "taker_buy_usd_300s": pl.Series(buy_300, dtype=pl.Float64),
            "taker_sell_usd_300s": pl.Series(sell_300, dtype=pl.Float64),
            "prints_300s": pl.Series((ix_t - ix_300).astype(np.int64), dtype=pl.Int64),
        }
    )


def build_state(grid: pl.DataFrame, *, spine: pl.DataFrame, tokens: pl.DataFrame, matches: pl.DataFrame, book_quotes: pl.DataFrame, events_state: pl.DataFrame) -> pl.DataFrame:
    """STATE_SCHEMA per grid row, all from data < ts_s.  book_quotes is BOOK_QUOTE computed with
    strict=True at the grid instants; events_state is match_events.events_state_asof output.
    Book-less rows keep null book fields with book_null_reason (never borrowed).

    ``tokens`` is accepted for the frozen signature; token metadata is not needed here because
    every feature is keyed by ``token_key``.  Output rows follow the grid row order.
    """

    _require_columns("grid", grid, ["token_key", "match_key", "ts_s", "month"])
    _require_columns("spine", spine, _SPINE_COLS)
    _require_columns("matches", matches, ["match_key", "kickoff_s"])
    _require_columns("book_quotes", book_quotes, _BOOK_COLS)
    _require_columns("events_state", events_state, _EVENT_COLS)
    _no_nulls("grid", grid, ["token_key", "match_key", "ts_s", "month"])
    _unique("book_quotes", book_quotes, ["token_key", "ts_s"])
    _unique("events_state", events_state, ["token_key", "ts_s"])
    _unique("matches", matches, ["match_key"])

    prints = _taker_prints(spine)
    codes = _token_codes(prints, grid)
    idx = _PrintIndex(prints, codes)

    g = (
        grid.select(["token_key", "match_key", "ts_s", "month"])
        .with_row_index("_row")
        .join(codes, on="token_key", how="left")
    )
    if g["_code"].null_count():
        raise ValueError("grid token_key missing from token index")

    m_sel = matches.select(["match_key", "kickoff_s"]).with_columns(pl.lit(True).alias("_has_match"))
    book_sel = book_quotes.select(_BOOK_COLS).with_columns(pl.lit(True).alias("_has_book"))
    ev_sel = events_state.select(_EVENT_COLS).with_columns(pl.lit(True).alias("_has_ev"))

    parts: list[pl.DataFrame] = []
    for ch in g.partition_by("month", maintain_order=True):
        lo = int(ch["ts_s"].min())
        hi = int(ch["ts_s"].max())
        feat = _chunk_features(ch, idx)
        feat = feat.join(m_sel, on="match_key", how="left")
        feat = feat.join(
            book_sel.filter(pl.col("ts_s").is_between(lo, hi)), on=["token_key", "ts_s"], how="left"
        )
        if feat["_has_book"].null_count():
            raise ValueError(
                f"book_quotes has no row for {feat['_has_book'].null_count()} grid rows in chunk "
                f"[{lo}, {hi}]; BOOK_QUOTE must cover every grid instant"
            )
        feat = feat.join(
            ev_sel.filter(pl.col("ts_s").is_between(lo, hi)), on=["token_key", "ts_s"], how="left"
        )
        if feat["_has_ev"].null_count():
            raise ValueError(
                f"events_state has no row for {feat['_has_ev'].null_count()} grid rows in chunk "
                f"[{lo}, {hi}]; events_state_asof must cover every grid instant"
            )
        feat = feat.with_columns(
            (pl.col("ts_s") - pl.col("kickoff_s")).cast(pl.Float64).alias("secs_since_kickoff"),
            (pl.col("ts_s") < pl.col("kickoff_s")).alias("pre_match"),
            pl.when((pl.col("bid_depth_usd") + pl.col("ask_depth_usd")) > 0)
            .then((pl.col("bid_depth_usd") - pl.col("ask_depth_usd")) / (pl.col("bid_depth_usd") + pl.col("ask_depth_usd")))
            .otherwise(None)
            .alias("depth_imbalance"),
        )
        feat = feat.select(
            ["_row"]
            + [pl.col(c).cast(C.STATE_SCHEMA[c]) for c in C.STATE_SCHEMA]
        )
        parts.append(feat)

    out = pl.concat(parts, how="vertical") if parts else pl.DataFrame(schema={"_row": pl.UInt32, **C.STATE_SCHEMA})
    if out.height != grid.height:
        raise AssertionError(f"state rows {out.height} != grid rows {grid.height}")
    out = out.sort("_row")
    result = C.conform(out, C.STATE_SCHEMA)
    C.check_schema(result, C.STATE_SCHEMA)
    return result
