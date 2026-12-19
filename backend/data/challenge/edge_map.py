"""C3 edge map core: buyer-entry edge by bucket, cluster bootstrap, BH and stability.

Pure polars + numpy. No I/O, no nautilus. The caller chooses the months, the
ledger and the registration; this module only computes on the frame it is given.
Units: edge in probability points per share; fees in USD per share.
Frozen contract: docs-side ``F3-SPEC.md`` ("Module contract").
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Callable, Literal, Sequence

import numpy as np
import polars as pl

EDGE_MAP_VERSION = "challenge.edge_map.v1"
INPUT_COLUMNS = (
    "ts",
    "match_id",
    "token_id",
    "is_yes",
    "price_yes",
    "shares",
    "usd",
    "taker_buy",
    "phase",
    "seconds_to_kickoff",
    "league",
    "yes_outcome",
    "trailing_usd_1h",
)
PHASES: tuple[str, ...] = ("pre_match", "in_play", "post", "unknown")
DIMS: tuple[str, ...] = ("price_band", "timing", "league", "liquidity_band")
EXCLUSION_KEYS: tuple[str, ...] = (
    "not_taker_buy",
    "phase_unknown",
    "phase_post",
    "null_outcome",
    "price_out_of_grid",
)
ENTRY_COLUMNS: tuple[str, ...] = (
    "ts",
    "month",
    "match_id",
    "token_id",
    "side",
    "price",
    "outcome",
    "fee_per_share",
    "edge_per_share",
    "weight",
    "price_band",
    "timing",
    "league",
    "liquidity_band",
)
_BOOT_BLOCK_CELLS = 2_000_000  # bootstrap draws per block (rows x matches), bounds memory
_BUCKET_SCHEMA_TAIL: dict[str, pl.DataType] = {
    "n_entries": pl.Int64,
    "n_matches": pl.Int64,
    "n_months": pl.Int64,
    "mean_price": pl.Float64,
    "win_rate": pl.Float64,
    "edge_mean": pl.Float64,
    "ci_lo": pl.Float64,
    "ci_hi": pl.Float64,
    "p_value": pl.Float64,
    "eligible": pl.Boolean,
}


@dataclass(frozen=True)
class BucketGrid:
    price_edges: tuple[float, ...] = (0.05, 0.15, 0.25, 0.35, 0.50, 0.65, 0.75, 0.85, 0.95)
    pre_minutes_edges: tuple[float, ...] = (0.0, 15.0, 60.0, 360.0, 1440.0, math.inf)
    inplay_minutes_edges: tuple[float, ...] = (0.0, 30.0, 60.0, math.inf)
    liquidity_edges_usd: tuple[float, ...] = (0.0, 1000.0, 10000.0, math.inf)


@dataclass(frozen=True)
class EdgeMapParams:
    grid: BucketGrid = BucketGrid()
    fee_rate: float = 0.05  # per-share fee = fee_rate * fee_multiplier * p * (1-p)
    fee_multiplier: float = 1.0
    half_spread: float = 0.0
    weight: Literal["fill", "shares"] = "fill"
    min_entries: int = 500
    min_matches: int = 30
    fdr_q: float = 0.10
    n_boot: int = 2000
    seed: int = 20261219
    stable_share: float = 2 / 3
    stable_min_entries: int = 50
    stable_min_months: int = 3  # qualifying months needed before a cell can be stable (docs-003)


# --------------------------------------------------------------------------- helpers


def _require(df: pl.DataFrame, cols: Sequence[str], name: str) -> None:
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise ValueError(f"edge_map: {name} missing column(s): {', '.join(missing)}")


def _check_dims(dims: Sequence[str]) -> tuple[str, ...]:
    out = tuple(dims)
    if not out:
        raise ValueError("edge_map: at least one dimension is required")
    bad = [d for d in out if d not in DIMS]
    if bad:
        raise ValueError(f"edge_map: unknown dimension(s) {bad}; allowed {list(DIMS)}")
    if len(set(out)) != len(out):
        raise ValueError(f"edge_map: duplicate dimension in {list(out)}")
    return out


def _check_edges(name: str, edges: Sequence[float]) -> None:
    if len(edges) < 2:
        raise ValueError(f"edge_map: {name} needs at least two edges")
    if any(b <= a for a, b in zip(edges, edges[1:])):
        raise ValueError(f"edge_map: {name} must be strictly increasing")


def _fmt(x: float) -> str:
    x = float(x)
    return str(int(x)) if x.is_integer() else f"{x:g}"


def _usd(x: float) -> str:
    x = float(x)
    if x >= 1000 and x.is_integer() and x % 1000 == 0:
        return f"{int(x // 1000)}k"
    return _fmt(x)


def _labels(edges: Sequence[float], prefix: str) -> list[str]:
    out: list[str] = []
    for lo, hi in zip(edges, edges[1:]):
        if math.isinf(hi):
            out.append(f"{prefix}{_fmt(lo)}+")
        else:
            out.append(f"{prefix}{_fmt(lo)}-{_fmt(hi)}")
    return out


def _liquidity_labels(edges: Sequence[float]) -> list[str]:
    out: list[str] = []
    for lo, hi in zip(edges, edges[1:]):
        if math.isinf(hi):
            out.append(f"liq:{_usd(lo)}+")
        elif lo == 0:
            out.append(f"liq:<{_usd(hi)}")
        else:
            out.append(f"liq:{_usd(lo)}-{_usd(hi)}")
    return out


def _price_labels(edges: Sequence[float]) -> list[str]:
    return [f"{lo:.2f}-{hi:.2f}" for lo, hi in zip(edges, edges[1:])]


def _check_open_ended(name: str, edges: Sequence[float]) -> None:
    """Time and liquidity bands must cover [0, inf): every kept value then has a band.

    A polars expression cannot raise on data, so coverage is enforced here on the grid and
    not per value. Prices are different: values outside the price grid are excluded and
    counted as ``price_out_of_grid`` before any band is assigned.
    """
    _check_edges(name, edges)
    if edges[0] != 0 or not math.isinf(edges[-1]):
        raise ValueError(f"edge_map: {name} must start at 0 and end at inf, got {list(edges)}")


def _band(expr: pl.Expr, edges: Sequence[float], labels: Sequence[str]) -> pl.Expr:
    """Label ``expr`` by the half-open bin ``[lo, hi)``.

    The caller guarantees ``expr >= edges[0]`` (validated grid or excluded rows), so only
    upper bounds are tested.
    """
    out = pl.when(expr < edges[1]).then(pl.lit(labels[0]))
    for i in range(1, len(labels) - 1):
        out = out.when(expr < edges[i + 1]).then(pl.lit(labels[i]))
    return out.otherwise(pl.lit(labels[-1]))


def _validate_fills(fills: pl.DataFrame) -> pl.DataFrame:
    if not isinstance(fills, pl.DataFrame):
        raise TypeError("edge_map: fills must be a polars DataFrame")
    missing = [c for c in INPUT_COLUMNS if c not in fills.columns]
    if missing:
        raise ValueError(f"edge_map: fills missing column(s): {', '.join(missing)}")
    dtype = fills.schema["ts"]
    if not isinstance(dtype, pl.Datetime) or dtype.time_zone is None:
        raise ValueError("edge_map: ts must be a timezone-aware UTC datetime; naive datetimes are not allowed")
    df = fills.with_columns(
        pl.col("ts").dt.convert_time_zone("UTC"),
        pl.col("price_yes").cast(pl.Float64),
        pl.col("shares").cast(pl.Float64),
        pl.col("trailing_usd_1h").cast(pl.Float64),
        pl.col("seconds_to_kickoff").cast(pl.Float64),
    )
    if df["is_yes"].null_count():
        raise ValueError("edge_map: is_yes must not be null")
    bad_phase = sorted(set(df["phase"].drop_nulls().to_list()) - set(PHASES))
    if bad_phase:
        raise ValueError(f"edge_map: unknown phase value(s) {bad_phase}; allowed {list(PHASES)}")
    s = pl.col("seconds_to_kickoff")
    if df.filter((pl.col("phase") == "pre_match") & (s < 0)).height:
        raise ValueError("edge_map: pre_match row with negative seconds_to_kickoff")
    if df.filter((pl.col("phase") == "in_play") & (s > 0)).height:
        raise ValueError("edge_map: in_play row with positive seconds_to_kickoff")
    if df.filter(pl.col("trailing_usd_1h") < 0).height:
        raise ValueError("edge_map: negative trailing_usd_1h")
    return df


def _cell_rng(seed: int, dims: Sequence[str], key: Sequence[object]) -> np.random.Generator:
    label = "|".join(f"{d}={v}" for d, v in sorted(zip(dims, key), key=lambda t: t[0]))
    digest = hashlib.sha256(label.encode("utf-8")).hexdigest()
    return np.random.default_rng([seed, int(digest[:16], 16)])


def _bootstrap_means(se: np.ndarray, sw: np.ndarray, n_boot: int, rng: np.random.Generator) -> np.ndarray:
    """Cluster bootstrap: resample match rows with replacement; weighted mean per draw."""
    m = se.shape[0]
    out = np.empty(n_boot, dtype=float)
    block = max(1, _BOOT_BLOCK_CELLS // m)
    for start in range(0, n_boot, block):
        stop = min(n_boot, start + block)
        idx = rng.integers(0, m, size=(stop - start, m))
        out[start:stop] = se[idx].sum(axis=1) / sw[idx].sum(axis=1)
    return out


# --------------------------------------------------------------------- entries


def buyer_entries(
    fills: pl.DataFrame,
    params: EdgeMapParams,
    fee_rate_fn: Callable[[datetime], float] | None = None,
) -> tuple[pl.DataFrame, dict[str, int]]:
    """Taker BUY fills -> one entry per fill on the bought token, with exclusion counts.

    ``fee_rate_fn`` given: dated rate per fill timestamp replaces ``params.fee_rate``;
    ``fee_multiplier`` still applies.
    """
    if params.weight not in ("fill", "shares"):
        raise ValueError(f"edge_map: weight must be 'fill' or 'shares', got {params.weight!r}")
    g = params.grid
    _check_edges("price_edges", g.price_edges)
    _check_open_ended("pre_minutes_edges", g.pre_minutes_edges)
    _check_open_ended("inplay_minutes_edges", g.inplay_minutes_edges)
    _check_open_ended("liquidity_edges_usd", g.liquidity_edges_usd)

    df = _validate_fills(fills)
    lo, hi = g.price_edges[0], g.price_edges[-1]
    phase = pl.col("phase")
    seconds = pl.col("seconds_to_kickoff")
    timed = phase.is_in(["pre_match", "in_play"])
    phase_unknown = phase.is_null() | (phase == "unknown") | (timed & seconds.is_null())
    price = pl.when(pl.col("is_yes")).then(pl.col("price_yes")).otherwise(1.0 - pl.col("price_yes"))
    yes_out = pl.col("yes_outcome").cast(pl.Float64)
    outcome = pl.when(pl.col("is_yes")).then(yes_out).otherwise(1.0 - yes_out)
    price_bad = price.is_null() | (price < lo) | (price >= hi)
    reason = (
        pl.when(~pl.col("taker_buy").fill_null(False)).then(pl.lit("not_taker_buy"))
        .when(phase_unknown).then(pl.lit("phase_unknown"))
        .when(phase == "post").then(pl.lit("phase_post"))
        .when(outcome.is_null()).then(pl.lit("null_outcome"))
        .when(price_bad).then(pl.lit("price_out_of_grid"))
        .otherwise(pl.lit("kept"))
    )
    tagged = df.with_columns(reason.alias("_reason"), price.alias("price"), outcome.alias("outcome"))
    counts: dict[str, int] = {k: 0 for k in (*EXCLUSION_KEYS, "kept")}
    for name, n in tagged["_reason"].value_counts().rows():
        counts[name] = int(n)
    kept = tagged.filter(pl.col("_reason") == "kept")

    if params.weight == "shares":
        sh = kept["shares"]
        if sh.null_count() or (sh <= 0).any():
            raise ValueError("edge_map: shares weight needs non-null shares > 0 on every kept fill")

    if fee_rate_fn is None:
        kept = kept.with_columns(pl.lit(params.fee_rate, dtype=pl.Float64).alias("_rate"))
    else:
        rates = [float(fee_rate_fn(t)) for t in kept["ts"].to_list()]
        kept = kept.with_columns(pl.Series("_rate", rates, dtype=pl.Float64))

    p = pl.col("price")
    minutes_pre = seconds / 60.0
    minutes_in = -seconds / 60.0
    timing = pl.when(phase == "pre_match").then(
        _band(minutes_pre, g.pre_minutes_edges, _labels(g.pre_minutes_edges, "pre:"))
    ).otherwise(_band(minutes_in, g.inplay_minutes_edges, _labels(g.inplay_minutes_edges, "inplay:")))
    liquidity = (
        pl.when(pl.col("trailing_usd_1h").is_null()).then(pl.lit("liq:unknown")).otherwise(
            _band(pl.col("trailing_usd_1h"), g.liquidity_edges_usd, _liquidity_labels(g.liquidity_edges_usd))
        )
    )
    weight = pl.lit(1.0) if params.weight == "fill" else pl.col("shares")

    entries = kept.with_columns(
        pl.col("ts").dt.strftime("%Y-%m").alias("month"),
        pl.when(pl.col("is_yes")).then(pl.lit("YES")).otherwise(pl.lit("NO")).alias("side"),
        (pl.col("_rate") * params.fee_multiplier * p * (1.0 - p)).alias("fee_per_share"),
        p.alias("price"),
        weight.cast(pl.Float64).alias("weight"),
        _band(p, g.price_edges, _price_labels(g.price_edges)).alias("price_band"),
        timing.alias("timing"),
        liquidity.alias("liquidity_band"),
    ).with_columns(
        (pl.col("outcome") - pl.col("price") - pl.col("fee_per_share") - params.half_spread).alias(
            "edge_per_share"
        )
    ).select(ENTRY_COLUMNS)
    return entries, counts


# ----------------------------------------------------------------- tables


def bucket_table(entries: pl.DataFrame, params: EdgeMapParams, dims: Sequence[str]) -> pl.DataFrame:
    """One row per observed cell with weighted means, cluster-bootstrap CI and p-value."""
    dims = _check_dims(dims)
    _require(entries, ("match_id", "month", "weight", "price", "outcome", "edge_per_share", *dims), "entries")
    # Sorting by every column makes the sums independent of input row order.
    ent = entries.sort(by=list(entries.columns)).with_columns(
        (pl.col("weight") * pl.col("edge_per_share")).alias("_we"),
        (pl.col("weight") * pl.col("price")).alias("_wp"),
        (pl.col("weight") * pl.col("outcome")).alias("_wo"),
    )
    cells = ent.group_by(list(dims)).agg(
        pl.len().alias("n_entries"),
        pl.col("match_id").n_unique().alias("n_matches"),
        pl.col("month").n_unique().alias("n_months"),
        pl.col("weight").sum().alias("_sw"),
        pl.col("_we").sum().alias("_se"),
        pl.col("_wp").sum().alias("_sp"),
        pl.col("_wo").sum().alias("_so"),
    ).sort(list(dims))
    matches = (
        ent.group_by([*dims, "match_id"])
        .agg(pl.col("_we").sum().alias("se"), pl.col("weight").sum().alias("sw"))
        .sort([*dims, "match_id"])
    )
    per_cell: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}
    for key, part in matches.partition_by(list(dims), as_dict=True, maintain_order=True).items():
        k = key if isinstance(key, tuple) else (key,)
        per_cell[k] = (part["se"].to_numpy(), part["sw"].to_numpy())

    rows: list[dict] = []
    for row in cells.iter_rows(named=True):
        key = tuple(row[d] for d in dims)
        n_entries = int(row["n_entries"])
        n_matches = int(row["n_matches"])
        sw = float(row["_sw"])
        ok_w = sw > 0
        ci_lo = ci_hi = p_value = None
        if n_matches >= 2:
            se, sww = per_cell[key]
            boot = _bootstrap_means(se, sww, params.n_boot, _cell_rng(params.seed, dims, key))
            ci_lo = float(np.percentile(boot, 2.5))
            ci_hi = float(np.percentile(boot, 97.5))
            p_value = (int(np.count_nonzero(boot <= 0.0)) + 1) / (params.n_boot + 1)
        rec = dict(zip(dims, key))
        rec.update(
            n_entries=n_entries,
            n_matches=n_matches,
            n_months=int(row["n_months"]),
            mean_price=float(row["_sp"]) / sw if ok_w else None,
            win_rate=float(row["_so"]) / sw if ok_w else None,
            edge_mean=float(row["_se"]) / sw if ok_w else None,
            ci_lo=ci_lo,
            ci_hi=ci_hi,
            p_value=p_value,
            eligible=n_entries >= params.min_entries and n_matches >= params.min_matches,
        )
        rows.append(rec)
    schema = {d: cells.schema[d] for d in dims}
    schema.update(_BUCKET_SCHEMA_TAIL)
    return pl.DataFrame(rows, schema=schema)


def monthly_table(
    entries: pl.DataFrame, dims: Sequence[str], params: EdgeMapParams | None = None
) -> pl.DataFrame:
    """Per cell and UTC fill month: entry count, match count, weighted edge mean.

    With ``params``, also ``ci_lo``/``ci_hi``: the unadjusted 95% match-cluster bootstrap
    interval of the month's mean, seeded by cell key and month. Null when the month has
    fewer than two matches in the cell (or no weight).
    """
    dims = _check_dims(dims)
    _require(entries, ("match_id", "month", "weight", "edge_per_share", *dims), "entries")
    ent = entries.with_columns((pl.col("weight") * pl.col("edge_per_share")).alias("_we"))
    sw = pl.col("weight").sum()
    base = (
        ent.group_by([*dims, "month"])
        .agg(
            pl.len().alias("n_entries"),
            pl.col("match_id").n_unique().alias("n_matches"),
            pl.when(sw > 0).then(pl.col("_we").sum() / sw).otherwise(None).alias("edge_mean"),
            sw.alias("_sw"),
        )
        .sort([*dims, "month"])
    )
    if params is None:
        return base.drop("_sw")
    matches = (
        ent.group_by([*dims, "month", "match_id"])
        .agg(pl.col("_we").sum().alias("se"), pl.col("weight").sum().alias("sw"))
        .sort([*dims, "month", "match_id"])
    )
    per: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}
    for key, part in matches.partition_by([*dims, "month"], as_dict=True, maintain_order=True).items():
        k = key if isinstance(key, tuple) else (key,)
        per[k] = (part["se"].to_numpy(), part["sw"].to_numpy())
    lo: list[float | None] = []
    hi: list[float | None] = []
    for row in base.iter_rows(named=True):
        key = tuple(row[d] for d in (*dims, "month"))
        ci_lo = ci_hi = None
        if row["n_matches"] >= 2 and float(row["_sw"]) > 0:
            se, sww = per[key]
            boot = _bootstrap_means(se, sww, params.n_boot, _cell_rng(params.seed, (*dims, "month"), key))
            ci_lo = float(np.percentile(boot, 2.5))
            ci_hi = float(np.percentile(boot, 97.5))
        lo.append(ci_lo)
        hi.append(ci_hi)
    return base.with_columns(
        pl.Series("ci_lo", lo, dtype=pl.Float64),
        pl.Series("ci_hi", hi, dtype=pl.Float64),
    ).drop("_sw")


def bh_adjust(p_values: Sequence[float | None], q: float) -> list[tuple[float | None, bool]]:
    """Benjamini-Hochberg step-up over the non-null p-values.

    Returns ``(q_value, reject)`` per input; nulls pass through as ``(None, False)``.
    """
    n = len(p_values)
    out: list[tuple[float | None, bool]] = [(None, False)] * n
    idx = [i for i, p in enumerate(p_values) if p is not None]
    m = len(idx)
    if m == 0:
        return out
    order = sorted(idx, key=lambda i: float(p_values[i]))
    ps = [float(p_values[i]) for i in order]
    k_star = 0
    for rank, p in enumerate(ps, start=1):
        if p <= rank * q / m:
            k_star = rank
    adj = [0.0] * m
    running = 1.0
    for j in range(m - 1, -1, -1):
        running = min(running, ps[j] * m / (j + 1))
        adj[j] = min(running, 1.0)
    for j, i in enumerate(order):
        out[i] = (adj[j], (j + 1) <= k_star)
    return out


def mark_candidates(table: pl.DataFrame, params: EdgeMapParams) -> pl.DataFrame:
    """BH over eligible rows only; adds ``q_value``, ``bh_reject``, ``candidate_estimate``."""
    _require(table, ("p_value", "eligible"), "table")
    eligible = table["eligible"].to_list()
    family = [p if el else None for p, el in zip(table["p_value"].to_list(), eligible)]
    res = bh_adjust(family, params.fdr_q)
    rej = [bool(r) for _, r in res]
    cand = [bool(el) and r for el, r in zip(eligible, rej)]
    return table.with_columns(
        pl.Series("q_value", [q for q, _ in res], dtype=pl.Float64),
        pl.Series("bh_reject", rej, dtype=pl.Boolean),
        pl.Series("candidate_estimate", cand, dtype=pl.Boolean),
    )


def stability(monthly: pl.DataFrame, dims: Sequence[str], params: EdgeMapParams) -> pl.DataFrame:
    """Per cell: qualifying months (>= stable_min_entries), share with edge > 0, stable flag.

    ``stable`` is True only when the cell has at least ``stable_min_months`` qualifying
    months AND ``share_positive >= stable_share``. With no qualifying month,
    ``share_positive`` is null (not available) and ``stable`` is False. One or two
    qualifying months can never make a cell stable when ``stable_min_months`` is 3.
    """
    dims = _check_dims(dims)
    _require(monthly, ("n_entries", "edge_mean", *dims), "monthly")
    if params.stable_min_months < 1:
        raise ValueError(f"edge_map: stable_min_months must be >= 1, got {params.stable_min_months}")
    qual = pl.col("n_entries") >= params.stable_min_entries
    out = (
        monthly.with_columns(
            qual.alias("_qual"),
            (qual & (pl.col("edge_mean") > 0)).alias("_pos"),
        )
        .group_by(list(dims))
        .agg(
            pl.col("_qual").sum().cast(pl.Int64).alias("n_months_qualifying"),
            pl.col("_pos").sum().cast(pl.Int64).alias("_npos"),
        )
        .with_columns(
            pl.when(pl.col("n_months_qualifying") > 0)
            .then(pl.col("_npos") / pl.col("n_months_qualifying"))
            .otherwise(None)
            .cast(pl.Float64)
            .alias("share_positive")
        )
        .with_columns(
            (
                (pl.col("n_months_qualifying") > 0)
                & (pl.col("n_months_qualifying") >= params.stable_min_months)
                & (pl.col("share_positive") >= params.stable_share)
            )
            .fill_null(False)
            .alias("stable")
        )
        .drop("_npos")
        .sort(list(dims))
    )
    return out


def _canon(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _canon(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_canon(v) for v in obj]
    if isinstance(obj, float) and math.isinf(obj):
        return "inf" if obj > 0 else "-inf"
    return obj


def params_hash(params: EdgeMapParams) -> str:
    """SHA-256 hex of the canonical JSON of every parameter (sorted keys, inf as "inf")."""
    payload = json.dumps(_canon(asdict(params)), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
