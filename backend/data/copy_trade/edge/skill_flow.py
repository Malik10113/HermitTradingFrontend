"""L2 skilled-flow features, skilled buys and skilled-fill triggers (atom B5).

Conventions
-----------
* Windows are ``t - w <= ts < t``.  A fill stamped exactly at the query ``t``
  is never visible to that query.
* Sums and counts are ``0`` when the window is observed and holds no qualifying
  fill.  A value with no basis is ``null``: ``secs_since_sk_buy`` when the token
  has no earlier skilled buy, and ``sk_maker_share_1800s`` when the window holds
  no skilled-wallet spine row or its total USD is zero.  ``SKILL_FLOW_SCHEMA``
  has no reason column, so these nulls carry no reason.
* Window sums are prefix sums over fills sorted by ``(group, ts)`` with one
  ``searchsorted`` pair per query.  ``group`` is the token index for token-level
  features and the match index for match-level ones.  No Python loop runs over
  fills or queries.  Queries are processed one UTC month at a time.
* ``sk_wallets_match_1800s`` is an exact stabbing count.  For each skilled buy
  ``i`` let ``L_i = ts_i`` and ``R_i = min(next_same_wallet_ts_i, ts_i + 1800)``.
  The wallet's latest skilled buy strictly before ``t`` is counted iff
  ``L_i < t <= R_i`` and ``t - 1800 <= L_i``, so the per-match count is
  ``#{L < t} - #{R < t}`` over the match's entries.
* Float64 prefix sums carry rounding of order 1e-9 USD on realistic totals.
  Rival sums are clipped at 0 and set to exactly 0 when the match window and
  the token window hold the same number of fills.

Import discipline: this module imports only ``contracts``.
"""

from __future__ import annotations

from typing import Mapping

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.skill_flow.v1"

WINDOWS_S = (60, 300, 1800)
DISTINCT_WINDOW_S = 1800
MAKER_SHARE_WINDOW_S = 1800
WEIGHTED_WINDOW_S = 300

# Composite key = group * _SPAN + ts + _OFFSET.  Timestamps must satisfy
# |ts| < _TS_LIMIT so that every key stays non-negative and below _SPAN.
_TS_LIMIT = 1 << 32
_OFFSET = 1 << 33
_SPAN = 1 << 34


# ---------------------------------------------------------------------------
# Skilled buys and triggers
# ---------------------------------------------------------------------------


def skilled_buys(spine: pl.DataFrame, skill: pl.DataFrame) -> pl.DataFrame:
    """SKILLED_BUYS_SCHEMA: taker BUYs by wallets with skilled=True in the fill's month."""

    cols = ["wallet", "role", "side", "token_key", "match_key", "ts_s", "price", "usd", "month"]
    spine_s = C.conform(spine.select(cols), {k: C.SPINE_SCHEMA[k] for k in cols})
    skill_s = _skilled_set(skill, with_weight=True)
    taker_buys = spine_s.filter((pl.col("role") == "taker") & (pl.col("side") == "BUY")).drop(["role", "side"])
    joined = taker_buys.join(skill_s, on=["month", "wallet"], how="inner", validate="m:1")
    # A skilled wallet-month without a weight cannot be weighted. Fail loudly; never invent 0.
    if joined.get_column("weight").null_count() > 0:
        raise ValueError("skilled wallet with null weight in skill set; cannot weight its buys")
    out = joined.sort(["ts_s", "token_key", "wallet", "price", "usd"])
    return C.conform(out, C.SKILLED_BUYS_SCHEMA)


def skilled_fill_triggers(skilled_buys: pl.DataFrame) -> pl.DataFrame:
    """TRIGGER rows kind 'skilled_fill' at the fill ts (match level)."""

    sb = C.conform(skilled_buys.select(["match_key", "ts_s"]), {"match_key": pl.Utf8, "ts_s": pl.Int64})
    out = (
        sb.rename({"ts_s": "trigger_ts_s"})
        .unique(subset=["match_key", "trigger_ts_s"], keep="any")
        .sort(["match_key", "trigger_ts_s"])
        .with_columns(pl.lit("skilled_fill", dtype=pl.Utf8).alias("kind"))
    )
    return C.conform(out, C.TRIGGER_SCHEMA)


# ---------------------------------------------------------------------------
# Skilled-flow features
# ---------------------------------------------------------------------------


def skill_flow_features(queries: pl.DataFrame, *, spine: pl.DataFrame, skill: pl.DataFrame, skilled: pl.DataFrame) -> pl.DataFrame:
    """SKILL_FLOW_SCHEMA for queries [token_key, match_key, ts_s], fills with ts < ts_s only."""

    q = C.conform(queries.select(["token_key", "match_key", "ts_s"]),
                  {"token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64})
    if q.null_count().row(0) != (0, 0, 0):
        raise ValueError("queries must not contain nulls")
    sk = C.conform(
        skilled.select(["wallet", "token_key", "match_key", "ts_s", "usd", "weight"]),
        {"wallet": pl.Utf8, "token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64,
         "usd": pl.Float64, "weight": pl.Float64},
    )
    spine_cols = ["wallet", "month", "role", "token_key", "ts_s", "usd"]
    spine_s = C.conform(spine.select(spine_cols), {k: C.SPINE_SCHEMA[k] for k in spine_cols})
    spine_skilled = spine_s.join(_skilled_set(skill, with_weight=False), on=["month", "wallet"],
                                 how="inner", validate="m:1")

    for frame in (q, sk, spine_skilled):
        _check_ts_range(frame.get_column("ts_s"))

    tokens = _id_map("token_key", [q, sk, spine_skilled], "tid")
    matches = _id_map("match_key", [q, sk], "mid")
    sk = sk.join(tokens, on="token_key", how="left").join(matches, on="match_key", how="left")
    spine_skilled = spine_skilled.join(tokens, on="token_key", how="left")
    q = (
        q.with_row_index("_row")
        .join(tokens, on="token_key", how="left")
        .join(matches, on="match_key", how="left")
    )
    if q.get_column("tid").null_count() or q.get_column("mid").null_count():
        raise AssertionError("internal: query id mapping incomplete")

    tok_buy = _Index(
        sk.get_column("tid").to_numpy(),
        sk.get_column("ts_s").to_numpy(),
        {
            "usd": sk.get_column("usd").to_numpy(),
            "wusd": (sk.get_column("weight") * sk.get_column("usd")).to_numpy(),
        },
    )
    mat_buy = _Index(
        sk.get_column("mid").to_numpy(),
        sk.get_column("ts_s").to_numpy(),
        {"usd": sk.get_column("usd").to_numpy()},
    )
    maker_usd = spine_skilled.get_column("usd").to_numpy()
    is_maker = spine_skilled.get_column("role").to_numpy() == "maker"
    maker = _Index(
        spine_skilled.get_column("tid").to_numpy(),
        spine_skilled.get_column("ts_s").to_numpy(),
        {"usd": maker_usd, "usd_maker": np.where(is_maker, maker_usd, 0.0)},
    )
    distinct = _distinct_index(sk)

    q = q.with_columns(
        pl.from_epoch(pl.col("ts_s"), time_unit="s")
        .dt.replace_time_zone("UTC")
        .dt.strftime("%Y-%m")
        .alias("_month")
    )
    parts = [
        _features_chunk(chunk, tok_buy, mat_buy, maker, distinct)
        for chunk in q.partition_by("_month", maintain_order=True)
    ]
    if not parts:
        return C.empty_frame(C.SKILL_FLOW_SCHEMA)
    out = pl.concat(parts).sort("_row").drop("_row")
    return C.conform(out, C.SKILL_FLOW_SCHEMA)


def _features_chunk(
    chunk: pl.DataFrame,
    tok_buy: "_Index",
    mat_buy: "_Index",
    maker: "_Index",
    distinct: "_Distinct",
) -> pl.DataFrame:
    t = chunk.get_column("ts_s").to_numpy().astype(np.int64)
    tid = chunk.get_column("tid").to_numpy().astype(np.int64)
    mid = chunk.get_column("mid").to_numpy().astype(np.int64)
    feats: dict[str, np.ndarray] = {}

    for w in WINDOWS_S:
        lo, hi = tok_buy.span(tid, t - w, t)
        tok_usd = tok_buy.sum("usd", lo, hi)
        mlo, mhi = mat_buy.span(mid, t - w, t)
        mat_usd = mat_buy.sum("usd", mlo, mhi)
        same_count = (mhi - mlo) == (hi - lo)
        feats[f"sk_buy_usd_{w}s"] = tok_usd
        feats[f"sk_rival_buy_usd_{w}s"] = np.where(same_count, 0.0, np.maximum(mat_usd - tok_usd, 0.0))

    feats["sk_wallets_match_1800s"] = distinct.count(mid, t)
    feats["secs_since_sk_buy"] = tok_buy.secs_since_last(tid, t)

    lo, hi = maker.span(tid, t - MAKER_SHARE_WINDOW_S, t)
    total = maker.sum("usd", lo, hi)
    maker_usd_sum = maker.sum("usd_maker", lo, hi)
    has_basis = ((hi - lo) > 0) & (total > 0)
    share = np.full(len(t), np.nan)
    share[has_basis] = maker_usd_sum[has_basis] / total[has_basis]
    feats["sk_maker_share_1800s"] = share

    lo, hi = tok_buy.span(tid, t - WEIGHTED_WINDOW_S, t)
    feats["sk_weighted_buy_usd_300s"] = tok_buy.sum("wusd", lo, hi)

    series = [
        pl.Series(name, arr, dtype=pl.Int64)
        if name == "sk_wallets_match_1800s"
        else pl.Series(name, np.asarray(arr, dtype=np.float64), dtype=pl.Float64, nan_to_null=True)
        for name, arr in feats.items()
    ]
    return chunk.select(["_row", "token_key", "ts_s"]).with_columns(series)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _skilled_set(skill: pl.DataFrame, *, with_weight: bool) -> pl.DataFrame:
    """(month, wallet[, weight]) for rows with skilled=True; duplicates are an error."""

    cols = ["month", "wallet", "skilled", "weight"] if with_weight else ["month", "wallet", "skilled"]
    s = C.conform(skill.select(cols), {k: C.SKILL_SCHEMA[k] for k in cols})
    s = s.filter(pl.col("skilled")).drop("skilled")
    if s.height and s.select(["month", "wallet"]).is_duplicated().any():
        raise ValueError("skill set has duplicate (month, wallet) rows with skilled=True")
    return s


def _check_ts_range(s: pl.Series) -> None:
    if s.len() == 0:
        return
    if s.min() <= -_TS_LIMIT or s.max() >= _TS_LIMIT:  # type: ignore[operator]
        raise ValueError("ts_s outside the supported composite-key range")


def _id_map(col: str, frames: list[pl.DataFrame], name: str) -> pl.DataFrame:
    """Dense ids over the sorted union of ``col`` values across ``frames``."""

    parts = [f.select(col) for f in frames if f.height]
    if not parts:
        return pl.DataFrame(schema={col: pl.Utf8, name: pl.Int64})
    keys = pl.concat(parts).unique().sort(col)
    return keys.with_row_index(name).with_columns(pl.col(name).cast(pl.Int64))


def _key(group: np.ndarray, ts: np.ndarray) -> np.ndarray:
    return group.astype(np.int64) * _SPAN + ts.astype(np.int64) + _OFFSET


class _Index:
    """Fills sorted by ``(group, ts)`` with prefix sums of named value columns."""

    def __init__(self, group: np.ndarray, ts: np.ndarray, values: Mapping[str, np.ndarray]) -> None:
        group = np.asarray(group, dtype=np.int64)
        ts = np.asarray(ts, dtype=np.int64)
        order = np.lexsort((ts, group))
        self.group = group[order]
        self.ts = ts[order]
        self.key = _key(self.group, self.ts)
        self.cs = {
            k: np.concatenate(([0.0], np.cumsum(np.asarray(v, dtype=np.float64)[order])))
            for k, v in values.items()
        }

    def span(self, group: np.ndarray, lo_ts: np.ndarray, hi_ts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Index range of fills in ``group`` with ``lo_ts <= ts < hi_ts``."""

        lo = np.searchsorted(self.key, _key(group, lo_ts), side="left")
        hi = np.searchsorted(self.key, _key(group, hi_ts), side="left")
        return lo, hi

    def sum(self, name: str, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        cs = self.cs[name]
        return cs[hi] - cs[lo]

    def secs_since_last(self, group: np.ndarray, t: np.ndarray) -> np.ndarray:
        """``t - ts`` of the latest fill in ``group`` strictly before ``t``; NaN if none."""

        out = np.full(len(t), np.nan)
        if self.key.size == 0:
            return out
        idx = np.searchsorted(self.key, _key(group, t), side="left") - 1
        idx_c = np.clip(idx, 0, self.key.size - 1)
        valid = (idx >= 0) & (self.group[idx_c] == group)
        out[valid] = (t - self.ts[idx_c])[valid].astype(np.float64)
        return out


class _Distinct:
    """Exact distinct-wallet counter over a trailing window, keyed by match group."""

    def __init__(self, key_l: np.ndarray, key_r: np.ndarray) -> None:
        self.key_l = np.sort(key_l)
        self.key_r = np.sort(key_r)

    def count(self, group: np.ndarray, t: np.ndarray) -> np.ndarray:
        if self.key_l.size == 0:
            return np.zeros(len(t), dtype=np.int64)
        k = _key(group, t)
        # One L and one R entry per fill, so the entries of earlier groups cancel.
        return (np.searchsorted(self.key_l, k, side="left")
                - np.searchsorted(self.key_r, k, side="left")).astype(np.int64)


def _distinct_index(sk: pl.DataFrame) -> _Distinct:
    """Interval endpoints (L, R] per skilled buy for the stabbing distinct count."""

    if sk.height == 0:
        return _Distinct(np.empty(0, np.int64), np.empty(0, np.int64))
    ordered = (
        sk.select(["mid", "wallet", "ts_s"])
        .sort(["mid", "wallet", "ts_s"])
        .with_columns(pl.col("ts_s").shift(-1).over(["mid", "wallet"]).alias("_next"))
        .with_columns(
            (pl.col("ts_s") + DISTINCT_WINDOW_S).alias("_cap"),
        )
        .with_columns(
            pl.min_horizontal(pl.coalesce(pl.col("_next"), pl.col("_cap")), pl.col("_cap")).alias("_r"),
        )
    )
    g = ordered.get_column("mid").to_numpy().astype(np.int64)
    left = ordered.get_column("ts_s").to_numpy().astype(np.int64)
    right = ordered.get_column("_r").to_numpy().astype(np.int64)
    return _Distinct(_key(g, left), _key(g, right))
