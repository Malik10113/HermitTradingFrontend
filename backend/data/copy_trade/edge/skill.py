"""Skill model (atom B2, plan §3.1): point-in-time skilled set per month.

Signatures are frozen; see ``contracts.py``.  Everything is deterministic:

* inputs are canonically sorted before any aggregation, so row order never changes a result;
* the sign-flip permutation for wallet ``w`` is seeded with ``seed + offset(w)`` where
  ``offset(w)`` is taken from ``sha256(w)``, so a wallet's p-value does not depend on which
  other wallets are present or on their order.

Point-in-time rule: a lot is usable for month ``M`` only when ``resolved_ts_s < start(M)``
(strict).  The history used to choose the bidirectional cut for month ``M`` is the
out-of-sample edge of earlier months ``m < M`` measured with lots of month ``m`` that were
resolved before ``start(M)``; those lots are the only ones known at ``M``.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness as H

BUILDER_VERSION = "edge.skill.v1"

_PERMUTATIONS = 2000          # side-flip draws per wallet (same default as harness.sign_flip_pvalue)
_MODE_WINDOW = 3              # AGENTS §11 / plan §3.1: mode of the last three monthly picks
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_OFFSET_MASK = (1 << 62) - 1


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _month_start_s(month: str) -> int:
    """UTC epoch second of the first instant of ``month`` ("YYYY-MM")."""

    if not isinstance(month, str) or _MONTH_RE.match(month) is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _next_month(month: str) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    year, mon = (year + 1, 1) if mon == 12 else (year, mon + 1)
    return f"{year:04d}-{mon:02d}"


def _wallet_offset(wallet: str) -> int:
    """Stable 62-bit per-wallet offset from sha256 (independent of wallet order)."""

    return int.from_bytes(hashlib.sha256(wallet.encode("utf-8")).digest()[:8], "big") & _OFFSET_MASK


def _canonical(frame: pl.DataFrame) -> pl.DataFrame:
    """Sort on every column so that aggregation order is a function of content only."""

    return frame.sort(list(frame.columns), nulls_last=True)


def _empty_bidir() -> pl.DataFrame:
    return pl.DataFrame(schema={"wallet": pl.Utf8, "bidir_share": pl.Float64})


# ---------------------------------------------------------------------------
# lots
# ---------------------------------------------------------------------------


def wallet_lots(spine: pl.DataFrame, tokens: pl.DataFrame) -> pl.DataFrame:
    """LOTS_SCHEMA rows (taker BUYs) with follower_edge null (filled by ``attach_follower_edge``).

    ``y`` and ``resolved_ts_s`` come from ``tokens``; unresolved tokens keep null and are never
    used downstream.  ``edge = y - price``.
    """

    if tokens["token_key"].is_duplicated().any():
        raise ValueError("tokens: token_key must be unique")
    buys = spine.filter((pl.col("role") == "taker") & (pl.col("side") == "BUY")).select(
        "wallet", "token_key", "match_key", "ts_s", "price", "usd"
    )
    settle = tokens.select("token_key", "y", "resolved_ts_s")
    lots = buys.join(settle, on="token_key", how="left", validate="m:1")
    if lots.height != buys.height:
        raise AssertionError("wallet_lots: token join changed the row count")
    lots = lots.with_columns(
        (pl.col("y") - pl.col("price")).alias("edge"),
        pl.lit(None, dtype=pl.Float64).alias("follower_edge"),
    )
    return _canonical(C.conform(lots, C.LOTS_SCHEMA))


def attach_follower_edge(lots: pl.DataFrame, edge_rows: pl.DataFrame) -> pl.DataFrame:
    """Join EDGE rows (decisions = lot fills, keyed token_key, ts_s) -> follower_edge = edge_settle.

    Only the registered primary delay (``C.DELAY_PRIMARY_S``) is used when ``edge_rows`` carries
    several delays (sensitivity rows).  After that filter ``(token_key, ts_s)`` must be unique.
    Lots with no matching edge row keep a null ``follower_edge``.
    """

    edges = edge_rows
    if "delay_s" in edges.columns:
        edges = edges.filter(pl.col("delay_s") == C.DELAY_PRIMARY_S)
    edges = edges.select(
        "token_key", "ts_s", pl.col("edge_settle").alias("follower_edge")
    )
    dup = edges.group_by(["token_key", "ts_s"]).agg(pl.len().alias("_n")).filter(pl.col("_n") > 1)
    if dup.height:
        raise ValueError(
            f"edge_rows not unique on (token_key, ts_s): {dup.height} keys, e.g. {dup.head(3).rows()}"
        )
    joined = lots.drop("follower_edge").join(
        edges, on=["token_key", "ts_s"], how="left", validate="m:1"
    )
    if joined.height != lots.height:
        raise AssertionError("attach_follower_edge: join changed the row count")
    return _canonical(C.conform(joined, C.LOTS_SCHEMA))


# ---------------------------------------------------------------------------
# bidirectionality
# ---------------------------------------------------------------------------


def bidir_shares(spine: pl.DataFrame, *, before_ts_s: int) -> pl.DataFrame:
    """[wallet, bidir_share]: USD share of the wallet's fills before before_ts_s that fall in
    conditions where the wallet traded both directions (BUY and SELL of a token, or BUYs of both
    YES and NO).

    Both maker and taker rows count: the spine is wallet-perspective, so a wallet that quotes
    both sides is bidirectional.  ``bidir_share`` is null when the wallet's pre-cut USD total is
    zero.  Wallets without any pre-cut fill are absent.
    """

    fills = spine.filter(pl.col("ts_s") < before_ts_s).select(
        "wallet", "condition_id", "token_symbol", "side", "usd"
    )
    if fills.is_empty():
        return _empty_bidir()
    token_flags = (
        fills.group_by(["wallet", "condition_id", "token_symbol"])
        .agg(pl.col("side").n_unique().alias("n_sides"))
        .with_columns((pl.col("n_sides") == 2).alias("tok_bidir"))
        .group_by(["wallet", "condition_id"])
        .agg(pl.col("tok_bidir").any().alias("any_tok_bidir"))
    )
    buy_tokens = (
        fills.filter(pl.col("side") == "BUY")
        .group_by(["wallet", "condition_id"])
        .agg(pl.col("token_symbol").n_unique().alias("n_buy_tokens"))
    )
    cond = (
        token_flags.join(buy_tokens, on=["wallet", "condition_id"], how="left")
        .with_columns(
            (pl.col("any_tok_bidir") | (pl.col("n_buy_tokens").fill_null(0) == 2)).alias("cond_bidir")
        )
        .select("wallet", "condition_id", "cond_bidir")
    )
    out = (
        fills.join(cond, on=["wallet", "condition_id"], how="left")
        .group_by("wallet")
        .agg(
            pl.col("usd").filter(pl.col("cond_bidir").fill_null(False)).sum().alias("usd_bidir"),
            pl.col("usd").sum().alias("usd_total"),
        )
        .with_columns(
            pl.when(pl.col("usd_total") > 0)
            .then(pl.col("usd_bidir") / pl.col("usd_total"))
            .otherwise(None)
            .cast(pl.Float64)
            .alias("bidir_share")
        )
        .select("wallet", "bidir_share")
        .sort("wallet")
    )
    return out


# ---------------------------------------------------------------------------
# monthly skill set
# ---------------------------------------------------------------------------


def _usable(lots: pl.DataFrame, start_s: int) -> pl.DataFrame:
    """Lots known at ``start_s``: settled, executable, resolved strictly before ``start_s``."""

    usable = lots.filter(
        pl.col("y").is_not_null()
        & pl.col("follower_edge").is_not_null()
        & (pl.col("resolved_ts_s") < start_s)
    )
    return _canonical(usable)


def _wallet_stats(month: str, lots: pl.DataFrame, *, n_perm: int, seed: int) -> pl.DataFrame | None:
    """Per-wallet statistics for ``month`` that do not depend on the cut.

    Returns None when no lot is usable.  ``p_value`` is the match-cluster side-flip p-value for
    every wallet with at least two usable lots, else null.
    """

    usable = _usable(lots, _month_start_s(month))
    if usable.is_empty():
        return None
    agg = usable.group_by("wallet").agg(
        pl.len().cast(pl.Int64).alias("n_lots"),
        pl.col("edge").mean().alias("mean_edge"),
        pl.col("follower_edge").mean().alias("follower_edge"),
        pl.col("follower_edge").var(ddof=1).alias("fe_var"),
        pl.col("follower_edge").alias("_fe"),
        pl.col("match_key").alias("_mk"),
    )
    p_values: list[float | None] = []
    for wallet, n, fe, mk in agg.select("wallet", "n_lots", "_fe", "_mk").iter_rows():
        if n < 2:
            p_values.append(None)
            continue
        p_values.append(
            H.sign_flip_pvalue(fe, mk, n_perm=n_perm, seed=seed + _wallet_offset(wallet))
        )
    return (
        agg.drop("_fe", "_mk")
        .with_columns(pl.Series("p_value", p_values, dtype=pl.Float64))
        .sort("wallet")
    )


def _finish(
    stats: pl.DataFrame | None,
    bidir: pl.DataFrame,
    *,
    month: str,
    cut: float,
    fdr: float,
) -> pl.DataFrame:
    """Apply the cut, BH across eligible wallets and shrinkage; returns SKILL_SCHEMA."""

    if stats is None or stats.is_empty():
        return C.empty_frame(C.SKILL_SCHEMA)
    df = stats.join(bidir.select("wallet", "bidir_share"), on="wallet", how="left", validate="1:1")
    shares = df["bidir_share"].fill_null(0.0).to_list()          # missing share -> 0 for exclusion only
    excluded = [s > cut for s in shares]
    n_lots = df["n_lots"].to_list()
    eligible = [(not ex) and n >= 2 for ex, n in zip(excluded, n_lots)]

    p_all = df["p_value"].to_list()
    p_elig = [p if e else None for p, e in zip(p_all, eligible)]
    q_values = H.bh_fdr(p_elig, alpha=fdr)["q_values"]

    fe = df["follower_edge"].to_list()
    fe_var = df["fe_var"].to_list()
    s2 = [
        (v / n) if e else None
        for v, n, e in zip(fe_var, n_lots, eligible)
    ]
    # Method-of-moments between-wallet variance over eligible wallets (n_i >= 2 always here).
    gaps = [f * f - s for f, s, e in zip(fe, s2, eligible) if e]
    tau2 = max(0.0, sum(gaps) / len(gaps)) if gaps else 0.0
    if tau2 == 0.0:
        shrunk = [0.0 if e else None for e in eligible]
    else:
        shrunk = [
            (f * tau2 / (tau2 + s)) if e else None
            for f, s, e in zip(fe, s2, eligible)
        ]
    skilled = [
        bool(e and q is not None and q <= fdr and sh is not None and sh > 0.0)
        for e, q, sh in zip(eligible, q_values, shrunk)
    ]
    weight = [sh if k else 0.0 for sh, k in zip(shrunk, skilled)]

    out = pl.DataFrame(
        {
            "month": [month] * df.height,
            "wallet": df["wallet"].to_list(),
            "n_lots": n_lots,
            "mean_edge": df["mean_edge"].to_list(),
            "follower_edge": fe,
            "follower_edge_shrunk": shrunk,
            "p_value": [p if e else None for p, e in zip(p_all, eligible)],
            "q_value": q_values,
            "bidir_share": df["bidir_share"].to_list(),
            "bidir_cut": [float(cut)] * df.height,
            "excluded_bidir": excluded,
            "skilled": skilled,
            "weight": weight,
        },
        schema_overrides={"month": pl.Utf8},
    )
    return C.conform(out.sort("wallet"), C.SKILL_SCHEMA)


def skill_month(month: str, lots: pl.DataFrame, bidir: pl.DataFrame, *, cut: float, fdr: float = C.FDR_LEVEL, n_perm: int = _PERMUTATIONS, seed: int = C.SEED) -> pl.DataFrame:
    """SKILL_SCHEMA rows for ``month`` using only lots with resolved_ts_s < month start: side-flip
    p-value (match-cluster sign flip) of mean follower_edge, BH across eligible wallets,
    empirical-Bayes shrinkage of follower_edge toward 0, exclusion above ``cut``."""

    stats = _wallet_stats(month, lots, n_perm=n_perm, seed=seed)
    return _finish(stats, bidir, month=month, cut=cut, fdr=fdr)


# ---------------------------------------------------------------------------
# cut choice and the full monthly build
# ---------------------------------------------------------------------------


def choose_cut(month: str, history: pl.DataFrame, *, grid: Sequence[float] = C.BIDIR_CUT_GRID, default: float = C.BIDIR_CUT_DEFAULT, burnin_months: int = C.SKILL_BURNIN_MONTHS) -> float:
    """Expanding-window choice of the bidirectional cut from past months only (default until
    burn-in); history = [month, cut, oos_follower_edge] of already-scored months; smoothed by
    the mode of the last three choices.

    Per past month the pick is the cut with the largest non-null ``oos_follower_edge``; if the
    default is among the tied maxima it wins, otherwise the smallest tied cut.  A month with no
    non-null value contributes no pick.  Fewer picks than ``burnin_months`` -> default.  The mode
    of the last three picks breaks ties in favour of the most recent pick.
    """

    _month_start_s(month)
    past = history.filter(
        (pl.col("month") < month) & pl.col("oos_follower_edge").is_not_null()
    )
    picks: list[float] = []
    for past_month in sorted(past["month"].unique().to_list()):
        rows = past.filter(pl.col("month") == past_month)
        best = rows["oos_follower_edge"].max()
        tied = sorted({float(c) for c in rows.filter(pl.col("oos_follower_edge") == best)["cut"].to_list()})
        picks.append(float(default) if float(default) in tied else tied[0])
    if len(picks) < burnin_months or not picks:
        return float(default)
    last = picks[-_MODE_WINDOW:]
    counts = Counter(last)
    top = max(counts.values())
    candidates = {p for p, c in counts.items() if c == top}
    for p in reversed(last):
        if p in candidates:
            return float(p)
    raise AssertionError("unreachable: mode candidates must appear in the window")


def _oos_by_cut(
    lots: pl.DataFrame,
    past_month: str,
    skilled: dict[float, list[str]],
    *,
    grid: Sequence[float],
    start_s: int,
) -> dict[float, float | None]:
    """Mean follower_edge of ``past_month`` lots by wallets skilled under each cut.

    Only lots resolved strictly before ``start_s`` (the start of the month being chosen) count,
    so the value is what was knowable at that start.  Empty -> None (never 0).
    """

    lo, hi = _month_start_s(past_month), _month_start_s(_next_month(past_month))
    window = lots.filter(
        pl.col("y").is_not_null()
        & pl.col("follower_edge").is_not_null()
        & (pl.col("ts_s") >= lo)
        & (pl.col("ts_s") < hi)
        & (pl.col("resolved_ts_s") < start_s)
    )
    out: dict[float, float | None] = {}
    for g in grid:
        wallets = skilled.get(float(g), [])
        if not wallets or window.is_empty():
            out[float(g)] = None
            continue
        sub = window.filter(pl.col("wallet").is_in(wallets))
        out[float(g)] = float(sub["follower_edge"].mean()) if sub.height else None
    return out


def build_skill(lots: pl.DataFrame, spine: pl.DataFrame, months: Sequence[str], *, seed: int = C.SEED) -> pl.DataFrame:
    """SKILL_SCHEMA over months (each month uses only information before its start).

    Months are processed in ascending order.  For month ``M``:

    1. history = for every earlier month ``m`` and every grid cut ``g``, the out-of-sample
       follower_edge of ``m``'s lots by the wallets skilled under ``g`` at ``m``'s start, counting
       only lots resolved before ``start(M)``;
    2. ``cut = choose_cut(M, history)``;
    3. ``bidir = bidir_shares(spine, before_ts_s=start(M))`` and the skilled set for ``M`` under
       ``cut`` (and under every grid cut, for later history).
    """

    ordered = sorted(set(months))
    for m in ordered:
        _month_start_s(m)
    grid = tuple(float(g) for g in C.BIDIR_CUT_GRID)
    lots = _canonical(lots)
    skilled_by_month: dict[str, dict[float, list[str]]] = {}
    frames: list[pl.DataFrame] = []
    for month in ordered:
        start = _month_start_s(month)
        rows: list[dict] = []
        for past_month in ordered:
            if past_month >= month:
                break
            oos = _oos_by_cut(lots, past_month, skilled_by_month[past_month], grid=grid, start_s=start)
            rows.extend(
                {"month": past_month, "cut": g, "oos_follower_edge": oos[g]} for g in grid
            )
        history = pl.DataFrame(
            rows,
            schema={"month": pl.Utf8, "cut": pl.Float64, "oos_follower_edge": pl.Float64},
        )
        cut = choose_cut(month, history, grid=grid, default=C.BIDIR_CUT_DEFAULT, burnin_months=C.SKILL_BURNIN_MONTHS)
        bidir = bidir_shares(spine, before_ts_s=start)
        stats = _wallet_stats(month, lots, n_perm=_PERMUTATIONS, seed=seed)
        skilled_by_month[month] = {
            g: _finish(stats, bidir, month=month, cut=g, fdr=C.FDR_LEVEL)
            .filter(pl.col("skilled"))["wallet"].to_list()
            for g in grid
        }
        frames.append(_finish(stats, bidir, month=month, cut=cut, fdr=C.FDR_LEVEL))
    if not frames:
        return C.empty_frame(C.SKILL_SCHEMA)
    return C.conform(pl.concat(frames), C.SKILL_SCHEMA)
