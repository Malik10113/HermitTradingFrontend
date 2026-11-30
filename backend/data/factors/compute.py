"""The 18 core trader factors, computed strictly before an observation time.

Every function here is causal: the input event table is cut to
``timestamp <= as_of`` before anything is aggregated, a forward markout needs
its full observation window (``timestamp + horizon <= as_of``) to count, and a
settlement-dependent factor only sees markets resolved at or before ``as_of``.
A factor that cannot be computed for a wallet is ``null``; it is never replaced
by a plausible-looking number.

The event table contract is shared with :mod:`backend.data.factors.tape`::

    wallet, condition_id, match_key, league, leg, token_symbol, role, side,
    timestamp, exec_price, price_yes, usd_amount, token_amount, signed_tokens,
    cost_usd, phase, time_to_kickoff_s, actual_kickoff_utc, close_token_price,
    clv, markout_1h, markout_6h, token_settlement, resolved_ts

A minimal table is accepted too: ``exec_price``, ``token_amount``,
``signed_tokens``, ``cost_usd``, ``close_token_price``, ``clv``,
``markout_1h``, ``markout_6h``, ``token_settlement``, ``resolved_ts``,
``phase`` and ``time_to_kickoff_s`` are derived when the columns they need are
present.  Nothing is derived from information outside the supplied events.
"""

from __future__ import annotations

import inspect
import math
from datetime import date, datetime, timezone
from typing import Any, Sequence

import numpy as np
import polars as pl

from . import CORE_18_FACTORS, DEFAULT_SHRINKAGE_LAMBDA

BIG4_LEAGUES: tuple[str, ...] = ("epl", "lal", "bun", "fl1")
LEGS: tuple[str, ...] = ("home", "draw", "away")
PRICE_BUCKETS: tuple[str, ...] = ("longshot", "mid", "favourite")

# Forward markout windows, in seconds, keyed by factor id.
MARKOUT_HORIZONS: dict[str, int] = {"markout_1h": 3_600, "markout_6h": 21_600}
LEAD_LAG_HORIZON_S = 3_600

_STRING_COLUMNS = (
    "wallet",
    "condition_id",
    "match_key",
    "league",
    "leg",
    "token_symbol",
    "role",
    "side",
    "phase",
)
_INT_COLUMNS = ("timestamp", "resolved_ts", "actual_kickoff_utc")
_FLOAT_COLUMNS = (
    "exec_price",
    "price_yes",
    "usd_amount",
    "token_amount",
    "signed_tokens",
    "cost_usd",
    "time_to_kickoff_s",
    "close_token_price",
    "clv",
    "markout_1h",
    "markout_6h",
    "token_settlement",
)

_SCHEMA: dict[str, Any] = {"wallet": pl.Utf8, "as_of_ts": pl.Int64}
_SCHEMA.update(
    {
        "resolved_markets_count": pl.Int64,
        "total_fills_count": pl.Int64,
        "total_notional_usd": pl.Float64,
        "net_pnl_usd": pl.Float64,
        "best_league": pl.Utf8,
        "best_leg": pl.Utf8,
        "best_price_bucket": pl.Utf8,
    }
)
_SCHEMA.update({factor: pl.Float64 for factor in CORE_18_FACTORS})
_SCHEMA.update({f"{factor}_z": pl.Float64 for factor in CORE_18_FACTORS})
_SCHEMA["factor_completeness"] = pl.Float64


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _mean(values: Sequence[float]) -> float | None:
    clean = [float(v) for v in values if _finite(v)]
    if not clean:
        return None
    return sum(clean) / len(clean)


def _std(values: Sequence[float]) -> float | None:
    clean = [float(v) for v in values if _finite(v)]
    if len(clean) < 2:
        return None
    centre = sum(clean) / len(clean)
    variance = sum((v - centre) ** 2 for v in clean) / len(clean)
    return math.sqrt(variance)


def _weighted_mean(values: Sequence[Any], weights: Sequence[Any]) -> float | None:
    numerator = 0.0
    denominator = 0.0
    for value, weight in zip(values, weights):
        if not _finite(value) or not _finite(weight) or weight <= 0.0:
            continue
        numerator += float(value) * float(weight)
        denominator += float(weight)
    if denominator <= 0.0:
        return None
    return numerator / denominator


def _correlation(xs: Sequence[Any], ys: Sequence[Any]) -> float | None:
    pairs = [
        (float(x), float(y))
        for x, y in zip(xs, ys)
        if _finite(x) and _finite(y)
    ]
    if len(pairs) < 3:
        return None
    mx = sum(x for x, _ in pairs) / len(pairs)
    my = sum(y for _, y in pairs) / len(pairs)
    cov = sum((x - mx) * (y - my) for x, y in pairs)
    vx = sum((x - mx) ** 2 for x, _ in pairs)
    vy = sum((y - my) ** 2 for _, y in pairs)
    if vx <= 0.0 or vy <= 0.0:
        return None
    return max(-1.0, min(1.0, cov / math.sqrt(vx * vy)))


def _shrink(value: float | None, n: float, prior: float | None, lam: float) -> float | None:
    """Empirical-Bayes ``n/(n+lambda)*value + lambda/(n+lambda)*prior``."""
    if value is None:
        return None
    if prior is None or not _finite(prior):
        return float(value)
    weight = n / (n + lam)
    return weight * float(value) + (1.0 - weight) * float(prior)


def _shrink_factor(value: float | None, n: float, lam: float) -> float | None:
    """Sample-size shrink of a factor: ``value * n / (n + lambda)``."""
    if value is None or n <= 0:
        return None
    return float(value) * n / (n + lam)


def _price_bucket(price: Any) -> str | None:
    if not _finite(price):
        return None
    value = float(price)
    if value < 0.25:
        return "longshot"
    if value <= 0.65:
        return "mid"
    return "favourite"


def _partition_label(label: Any) -> Any:
    """Polars 2.x returns a tuple key for ``partition_by(as_dict=True)``."""
    if isinstance(label, tuple):
        return label[0] if len(label) == 1 else label
    return label


def _argmax_label(scores: dict[str, float], preferred: Sequence[str]) -> str | None:
    if not scores:
        return None
    order = {key: index for index, key in enumerate(preferred)}
    return max(
        scores,
        key=lambda key: (scores[key], -order.get(key, len(order))),
    )


# ---------------------------------------------------------------------------
# Time handling
# ---------------------------------------------------------------------------


def _to_as_of_ts(as_of: str | int | float | datetime) -> int:
    """Normalise ``as_of`` to integer unix seconds (UTC)."""
    if isinstance(as_of, datetime):
        moment = as_of if as_of.tzinfo is not None else as_of.replace(tzinfo=timezone.utc)
        return int(moment.timestamp())
    if isinstance(as_of, date):
        moment = datetime(as_of.year, as_of.month, as_of.day, tzinfo=timezone.utc)
        return int(moment.timestamp())
    if isinstance(as_of, str):
        text = as_of.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return int(moment.timestamp())
    return int(float(as_of))


def _epoch_seconds(df: pl.DataFrame, column: str) -> pl.DataFrame:
    if column not in df.columns:
        return df.with_columns(pl.lit(None, dtype=pl.Int64).alias(column))
    dtype = df.schema[column]
    expr = pl.col(column)
    if dtype == pl.Utf8:
        expr = expr.str.to_datetime(time_unit="us", strict=False).dt.epoch("s")
    elif dtype == pl.Date or isinstance(dtype, pl.Datetime):
        expr = expr.cast(pl.Datetime("us")).dt.epoch("s")
    return df.with_columns(expr.cast(pl.Int64, strict=False).alias(column))


# ---------------------------------------------------------------------------
# Event normalisation
# ---------------------------------------------------------------------------


def _ensure_columns(df: pl.DataFrame) -> pl.DataFrame:
    missing = [
        column
        for column in (*_STRING_COLUMNS, *_INT_COLUMNS, *_FLOAT_COLUMNS)
        if column not in df.columns
    ]
    if missing:
        df = df.with_columns([pl.lit(None).alias(column) for column in missing])
    return df


def _window_sums(
    timestamps: np.ndarray,
    values: np.ndarray,
    lo_offset: int,
    hi_offset: int,
) -> np.ndarray:
    """Sum ``values[j]`` where ``timestamps[j] - timestamps[i]`` is in the window.

    ``timestamps`` must be sorted ascending.  Bounds are inclusive on both ends.
    """
    cumulative = np.concatenate(([0.0], np.cumsum(values, dtype=np.float64)))
    low = np.searchsorted(timestamps, timestamps + lo_offset, side="left")
    high = np.searchsorted(timestamps, timestamps + hi_offset, side="right")
    return cumulative[high] - cumulative[low]


def _attach_flow_context(df: pl.DataFrame) -> pl.DataFrame:
    """Attach previous price, forward flow and concurrent crowd flow per event.

    All of these read trades at or before ``as_of`` only, so they cannot leak
    future information; the forward window is additionally guarded by the
    caller when a trade's window is not fully observed.
    """
    n_rows = df.height
    previous_price = np.full(n_rows, np.nan)
    future_flow = np.full(n_rows, np.nan)
    trailing_flow = np.full(n_rows, np.nan)
    trailing_abs = np.full(n_rows, np.nan)

    for _, part in df.with_row_index("_row").partition_by(
        ["condition_id", "token_symbol"], as_dict=True, include_key=False
    ).items():
        part = part.sort("timestamp")
        rows = part["_row"].to_numpy()
        timestamps = part["timestamp"].to_numpy()
        prices = part["exec_price"].to_numpy()
        signed = part["_signed_usd"].to_numpy()

        first_at_ts = np.searchsorted(timestamps, timestamps, side="left")
        for position, row in enumerate(rows):
            index = int(first_at_ts[position])
            if index > 0:
                previous_price[row] = prices[index - 1]

        total_forward = _window_sums(timestamps, signed, 0, LEAD_LAG_HORIZON_S)
        total_trailing = _window_sums(timestamps, signed, -LEAD_LAG_HORIZON_S, 0)
        total_abs = _window_sums(
            timestamps, np.abs(signed), -LEAD_LAG_HORIZON_S, 0
        )

        own_forward = np.zeros(len(rows))
        own_trailing = np.zeros(len(rows))
        own_abs = np.zeros(len(rows))
        positions = np.arange(len(rows))
        for _, wallet_part in part.with_columns(
            pl.Series("_pos", positions)
        ).partition_by("wallet", as_dict=True, include_key=False).items():
            wallet_part = wallet_part.sort("timestamp")
            wallet_positions = wallet_part["_pos"].to_numpy()
            wallet_timestamps = wallet_part["timestamp"].to_numpy()
            wallet_signed = wallet_part["_signed_usd"].to_numpy()
            own_forward[wallet_positions] = _window_sums(
                wallet_timestamps, wallet_signed, 0, LEAD_LAG_HORIZON_S
            )
            own_trailing[wallet_positions] = _window_sums(
                wallet_timestamps, wallet_signed, -LEAD_LAG_HORIZON_S, 0
            )
            own_abs[wallet_positions] = _window_sums(
                wallet_timestamps, np.abs(wallet_signed), -LEAD_LAG_HORIZON_S, 0
            )

        future_flow[rows] = total_forward - own_forward
        trailing_flow[rows] = total_trailing - own_trailing
        trailing_abs[rows] = total_abs - own_abs

    return df.with_columns(
        [
            pl.Series("_previous_price", previous_price, dtype=pl.Float64),
            pl.Series("_future_flow", future_flow, dtype=pl.Float64),
            pl.Series("_trailing_net_flow", trailing_flow, dtype=pl.Float64),
            pl.Series("_trailing_abs_flow", trailing_abs, dtype=pl.Float64),
        ]
    )


def _price_after(df: pl.DataFrame, horizon: int) -> pl.Series:
    """Last observed price per condition in ``(t, t + horizon]``."""
    result = np.full(df.height, np.nan)
    for _, part in df.with_row_index("_row").partition_by(
        ["condition_id", "token_symbol"], as_dict=True, include_key=False
    ).items():
        part = part.sort("timestamp")
        rows = part["_row"].to_numpy()
        timestamps = part["timestamp"].to_numpy()
        prices = part["exec_price"].to_numpy()
        # First observation strictly after the trade and at or before the horizon.
        low = np.searchsorted(timestamps, timestamps, side="right")
        high = np.searchsorted(timestamps, timestamps + horizon, side="right")
        for position, row in enumerate(rows):
            start = int(low[position])
            stop = int(high[position])
            if stop > start:
                result[row] = prices[stop - 1]
    return pl.Series("_price", result, dtype=pl.Float64)


def _normalise_events(events: pl.DataFrame) -> pl.DataFrame:
    """Coerce the shared event contract and fill derivable columns."""
    if not isinstance(events, pl.DataFrame):
        events = pl.DataFrame(list(events))

    df = _ensure_columns(events)
    df = _epoch_seconds(df, "timestamp")
    df = _epoch_seconds(df, "resolved_ts")
    df = _epoch_seconds(df, "actual_kickoff_utc")

    df = df.with_columns(
        [
            pl.col(column).cast(pl.Utf8).alias(column) for column in _STRING_COLUMNS
        ]
        + [
            pl.col(column).cast(pl.Float64, strict=False).alias(column)
            for column in _FLOAT_COLUMNS
        ]
        + [
            pl.col("timestamp").cast(pl.Int64, strict=False).alias("timestamp"),
            pl.col("resolved_ts").cast(pl.Int64, strict=False).alias("resolved_ts"),
            pl.col("actual_kickoff_utc").cast(pl.Int64, strict=False).alias("actual_kickoff_utc"),
        ]
    )

    df = df.with_columns(
        [
            pl.coalesce(
                pl.col("token_symbol").str.to_uppercase(),
                pl.lit("YES"),
            ).alias("token_symbol"),
            pl.coalesce(
                pl.col("side").str.to_uppercase(),
                pl.lit("BUY"),
            ).alias("side"),
        ]
    )
    df = df.with_columns(
        pl.coalesce(
            pl.col("exec_price"),
            pl.when(pl.col("token_symbol") == "YES")
            .then(pl.col("price_yes"))
            .otherwise(1.0 - pl.col("price_yes")),
        )
        .clip(0.0, 1.0)
        .alias("exec_price"),
        pl.when(pl.col("side") == "SELL").then(-1.0).otherwise(1.0).alias("_dir"),
    )
    df = df.with_columns(
        pl.coalesce(
            pl.col("token_amount"),
            pl.col("usd_amount") / pl.col("exec_price"),
        ).alias("token_amount"),
        pl.coalesce(
            pl.col("time_to_kickoff_s"),
            (pl.col("actual_kickoff_utc") - pl.col("timestamp")).cast(pl.Float64),
        ).alias("time_to_kickoff_s"),
    )
    df = df.with_columns(
        pl.coalesce(
            pl.col("signed_tokens"),
            pl.col("token_amount") * pl.col("_dir"),
        ).alias("signed_tokens"),
        pl.coalesce(
            pl.col("cost_usd"),
            pl.col("usd_amount") * pl.col("_dir"),
        ).alias("cost_usd"),
        (pl.col("usd_amount") * pl.col("_dir")).alias("_signed_usd"),
        pl.coalesce(
            pl.col("phase"),
            pl.when(pl.col("time_to_kickoff_s") > 0.0)
            .then(pl.lit("pre_match"))
            .otherwise(
                pl.when(pl.col("time_to_kickoff_s").is_not_null())
                .then(pl.lit("in_play"))
                .otherwise(pl.lit("unknown"))
            ),
        ).alias("phase"),
    )

    # Pre-kickoff closing price from the last observed pre-match trade, and CLV
    # from it, only when the caller did not supply them.
    price_grid = (
        df.filter(
            pl.col("actual_kickoff_utc").is_not_null()
            & pl.col("exec_price").is_not_null()
            & (pl.col("timestamp") < pl.col("actual_kickoff_utc"))
        )
        .sort(["condition_id", "token_symbol", "timestamp"])
        .group_by(["condition_id", "token_symbol"])
        .agg(pl.col("exec_price").last().alias("_derived_close"))
    )
    if price_grid.height:
        df = df.join(price_grid, on=["condition_id", "token_symbol"], how="left")
    else:
        df = df.with_columns(pl.lit(None, dtype=pl.Float64).alias("_derived_close"))
    df = df.with_columns(
        pl.coalesce(pl.col("close_token_price"), pl.col("_derived_close")).alias(
            "close_token_price"
        )
    )
    df = df.with_columns(
        pl.coalesce(
            pl.col("clv"),
            pl.when(pl.col("close_token_price").is_not_null() & pl.col("exec_price").is_not_null())
            .then(pl.col("_dir") * (pl.col("close_token_price") - pl.col("exec_price")))
            .otherwise(None),
        ).alias("clv")
    )

    for factor, horizon in MARKOUT_HORIZONS.items():
        if df[factor].null_count() == df.height and "exec_price" in df.columns:
            observed = _price_after(df, horizon)
            df = df.with_columns(
                pl.coalesce(
                    pl.col(factor),
                    pl.col("_dir") * (observed - pl.col("exec_price")),
                ).alias(factor)
            )

    # Settlement can be supplied per token (contract) or per market.
    if df["token_settlement"].null_count() == df.height and "yes_settlement" in events.columns:
        yes = pl.col("yes_settlement").cast(pl.Float64, strict=False)
        df = df.with_columns(
            pl.when(pl.col("token_symbol") == "YES")
            .then(yes)
            .otherwise(1.0 - yes)
            .alias("token_settlement")
        )
    if df["resolved_ts"].null_count():
        # ``tape`` emits an aware ``resolved_ts_utc`` and the integer mirror
        # ``resolved_ts``; a settlement table supplies ``settled_ts_utc``.
        # Accept any of them, coalescing per row so a partially filled column
        # never loses the timestamps it does carry.
        for alternative in ("resolved_ts_utc", "settled_ts_utc"):
            if alternative in df.columns:
                converted = _epoch_seconds(df.select("resolved_ts", alternative), alternative)
                df = df.with_columns(
                    pl.coalesce(pl.col("resolved_ts"), converted[alternative]).alias(
                        "resolved_ts"
                    )
                )

    return df.drop_nulls(["wallet", "condition_id", "timestamp", "usd_amount"])


# ---------------------------------------------------------------------------
# Market-level aggregation
# ---------------------------------------------------------------------------


def _clamped_token_flows(df: pl.DataFrame) -> pl.DataFrame:
    """Sequential position clamp per ``(wallet, condition, token)``.

    Mirrors :func:`backend.data.factors.tape._clamped_token_flows`: a reflecting
    barrier at zero means a sell larger than the tokens already held only
    reduces the position to zero.  It never opens a short or credits proceeds
    for tokens the wallet did not own, so no naked-short profit can be
    fabricated (``AGENTS.md`` section 5).
    """
    group = ["wallet", "condition_id", "token_symbol"]
    ordered = df.with_columns(pl.int_range(pl.len()).alias("_seq")).sort(
        group + ["timestamp", "_seq"], maintain_order=True
    )
    # A null or zero ``signed_tokens`` contributes no position change and no
    # cost: without the fill the cumulative sum would turn null for the rest of
    # the wallet, and pricing a token-less fill would inflate the cost basis.
    quantity = pl.col("signed_tokens").fill_null(0.0)
    cumulative = quantity.cum_sum().over(group)
    # The barrier includes zero, so an all-buy sequence keeps its full
    # positive position: subtract ``min(0, running min)``.
    floor = pl.min_horizontal(cumulative.cum_min().over(group), pl.lit(0.0))
    position = cumulative - floor
    previous = position.shift(1).over(group).fill_null(0.0)
    delta = position - previous
    sold = pl.when(quantity < 0).then(-delta).otherwise(0.0)
    effective_cost = (
        pl.when(quantity < 0)
        .then(pl.col("cost_usd") * (sold / quantity.abs()))
        .when(quantity == 0)
        .then(0.0)
        .otherwise(pl.col("cost_usd"))
        .fill_null(0.0)
    )
    return ordered.with_columns(
        delta.alias("_effective_tokens"),
        effective_cost.alias("_effective_cost"),
    )


def _market_table(df: pl.DataFrame, as_of_ts: int) -> pl.DataFrame:
    """Per-wallet, per-condition realised PnL and ROI (null until resolved)."""
    if df.height == 0:
        return pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "condition_id": pl.Utf8,
                "league": pl.Utf8,
                "leg": pl.Utf8,
                "pnl": pl.Float64,
                "notional": pl.Float64,
                "price": pl.Float64,
                "resolved_ts": pl.Int64,
                "resolved": pl.Boolean,
                "roi": pl.Float64,
                "bucket": pl.Utf8,
            }
        )

    flows = _clamped_token_flows(df)
    by_token = flows.group_by(["wallet", "condition_id", "token_symbol"]).agg(
        pl.col("_effective_tokens").sum().alias("_net_tokens"),
        pl.col("_effective_cost").sum().alias("_net_cash"),
        pl.col("usd_amount").sum().alias("_usd"),
        (pl.col("exec_price") * pl.col("usd_amount")).sum().alias("_price_usd"),
        pl.col("token_settlement").max().alias("_settlement"),
        pl.col("resolved_ts").max().alias("_resolved_ts"),
        pl.col("league").first().alias("league"),
        pl.col("leg").first().alias("leg"),
    )
    by_token = by_token.with_columns(
        pl.when(pl.col("_settlement").is_not_null())
        .then(pl.col("_net_tokens") * pl.col("_settlement") - pl.col("_net_cash"))
        .otherwise(None)
        .alias("_pnl")
    )

    market = by_token.group_by(["wallet", "condition_id"]).agg(
        pl.col("_pnl").sum().alias("pnl"),
        pl.col("_pnl").null_count().alias("_missing_pnl"),
        pl.col("_usd").sum().alias("notional"),
        pl.col("_price_usd").sum().alias("_price_usd"),
        pl.col("_resolved_ts").max().alias("resolved_ts"),
        pl.col("league").first().alias("league"),
        pl.col("leg").first().alias("leg"),
    )
    market = market.with_columns(
        (pl.col("pnl") / pl.col("notional").clip(lower_bound=1e-9)).alias("roi"),
        (pl.col("_price_usd") / pl.col("notional").clip(lower_bound=1e-9)).alias("price"),
        (
            (pl.col("_missing_pnl") == 0)
            & pl.col("resolved_ts").is_not_null()
            & (pl.col("resolved_ts") <= as_of_ts)
        ).alias("resolved"),
    )
    market = market.with_columns(
        pl.when(pl.col("price") < 0.25)
        .then(pl.lit("longshot"))
        .otherwise(
            pl.when(pl.col("price") <= 0.65).then(pl.lit("mid")).otherwise(pl.lit("favourite"))
        )
        .alias("bucket")
    )
    return market.select(
        "wallet",
        "condition_id",
        "league",
        "leg",
        "pnl",
        "notional",
        "price",
        "resolved_ts",
        "resolved",
        "roi",
        "bucket",
    )


# ---------------------------------------------------------------------------
# Population reference values
# ---------------------------------------------------------------------------


def _population_context(
    df: pl.DataFrame, market: pl.DataFrame, as_of_ts: int
) -> dict[str, Any]:
    resolved = market.filter(pl.col("resolved")) if market.height else market
    context: dict[str, Any] = {
        "roi": _mean(resolved["roi"].to_list()) if resolved.height else None,
        "league": {},
        "leg": {},
        "bucket": {},
    }
    if resolved.height:
        for group, column in (
            ("league", "league"),
            ("leg", "leg"),
            ("bucket", "bucket"),
        ):
            for label, part in resolved.partition_by(
                column, as_dict=True
            ).items():
                label = _partition_label(label)
                if label is not None:
                    context[group][str(label)] = _mean(part["roi"].to_list())

    pre = df.filter(pl.col("phase") == "pre_match")
    post = df.filter(pl.col("phase") != "pre_match")
    if pre.height:
        gated = pre.with_columns(
            pl.when(
                pl.col("actual_kickoff_utc").is_null()
                | (pl.col("actual_kickoff_utc") <= as_of_ts)
            )
            .then(pl.col("clv"))
            .otherwise(None)
            .alias("_gated_clv")
        )
    else:
        gated = pre.with_columns(pl.lit(None, dtype=pl.Float64).alias("_gated_clv"))
    context["pre_clv"] = _weighted_mean(
        gated["_gated_clv"].to_list(), gated["usd_amount"].to_list()
    )
    markout = post["markout_1h"].to_list()
    if all(not _finite(value) for value in markout):
        markout = post["markout_6h"].to_list()
    context["inplay_markout"] = _weighted_mean(markout, post["usd_amount"].to_list())

    # Participation share for the liquidity factor: total USD per condition.
    # The tape explodes every fill into a maker and a taker event carrying the
    # same notional, so summing both double-counts market volume.  Count the
    # taker leg only; fall back to the full frame when no role is recorded so a
    # caller that supplies un-exploded events still gets a correct total.
    if df.height:
        volume_df = df
        if "role" in df.columns:
            takers = df.filter(pl.col("role") == "taker")
            if takers.height:
                volume_df = takers
        totals = volume_df.group_by("condition_id").agg(
            pl.col("usd_amount").sum().alias("condition_usd")
        )
    else:
        totals = pl.DataFrame({"condition_id": [], "condition_usd": []}, schema={
            "condition_id": pl.Utf8, "condition_usd": pl.Float64
        })
    context["condition_usd"] = {
        row["condition_id"]: float(row["condition_usd"])
        for row in totals.iter_rows(named=True)
        if _finite(row["condition_usd"])
    }

    # Market baseline token price for the Brier factor: the closing price when
    # known, else the cross-wallet notional-weighted mean execution price.
    baseline = df.filter(pl.col("exec_price").is_not_null()).group_by(
        ["condition_id", "token_symbol"]
    ).agg(
        pl.col("close_token_price").max().alias("_close"),
        (
            (pl.col("exec_price") * pl.col("usd_amount")).sum()
            / pl.col("usd_amount").sum().clip(lower_bound=1e-9)
        ).alias("_consensus"),
    )
    context["baseline_price"] = {
        (row["condition_id"], row["token_symbol"]): (
            float(row["_close"]) if _finite(row["_close"]) else float(row["_consensus"])
        )
        for row in baseline.iter_rows(named=True)
        if _finite(row["_close"]) or _finite(row["_consensus"])
    }
    return context


# ---------------------------------------------------------------------------
# Per-wallet factors
# ---------------------------------------------------------------------------


def _wallet_factors(
    wallet_df: pl.DataFrame,
    wallet_market: pl.DataFrame,
    context: dict[str, Any],
    weights_df: pl.DataFrame,
    lam: float,
    as_of_ts: int,
) -> dict[str, Any]:
    factors: dict[str, Any] = {factor: None for factor in CORE_18_FACTORS}
    row: dict[str, Any] = {
        "wallet": None,
        "as_of_ts": as_of_ts,
        "resolved_markets_count": 0,
        "total_fills_count": wallet_df.height,
        "total_notional_usd": (
            float(wallet_df["usd_amount"].sum()) if wallet_df.height else 0.0
        ),
        "net_pnl_usd": None,
        "best_league": None,
        "best_leg": None,
        "best_price_bucket": None,
    }

    columns = wallet_df.select(
        "condition_id",
        "token_symbol",
        "league",
        "leg",
        "phase",
        "side",
        "timestamp",
        "exec_price",
        "usd_amount",
        "token_settlement",
        "resolved_ts",
        "close_token_price",
        "clv",
        "markout_1h",
        "markout_6h",
        "time_to_kickoff_s",
        "actual_kickoff_utc",
        "_dir",
        "_signed_usd",
        "_previous_price",
        "_future_flow",
        "_trailing_net_flow",
        "_trailing_abs_flow",
    ).to_dict(as_series=False)

    condition_ids = columns["condition_id"]
    phases = columns["phase"]
    usd = columns["usd_amount"]
    clv = columns["clv"]
    exec_price = columns["exec_price"]
    markout_1h = columns["markout_1h"]
    markout_6h = columns["markout_6h"]
    lead_time = columns["time_to_kickoff_s"]
    direction = columns["_dir"]
    timestamps = columns["timestamp"]
    token_settlement = columns["token_settlement"]
    resolved_ts = columns["resolved_ts"]
    kickoff = columns["actual_kickoff_utc"]

    def clv_observed(index: int) -> bool:
        """A closing price only exists once kick-off has happened."""
        moment = kickoff[index]
        return moment is None or int(moment) <= as_of_ts

    clv_gated = [
        clv[i] if _finite(clv[i]) and clv_observed(i) else None
        for i in range(len(timestamps))
    ]

    def pre_indices() -> list[int]:
        return [i for i, phase in enumerate(phases) if phase == "pre_match"]

    def inplay_indices() -> list[int]:
        return [i for i, phase in enumerate(phases) if phase == "in_play"]

    def pick(values: Sequence[Any], indices: Sequence[int]) -> list[Any]:
        return [values[i] for i in indices]

    # 1. net_clv -----------------------------------------------------------
    pre = pre_indices()
    pre_clv_rows = [i for i in pre if _finite(clv_gated[i])]
    n_pre = len(pre_clv_rows)
    raw = _weighted_mean(pick(clv_gated, pre_clv_rows), pick(usd, pre_clv_rows))
    factors["net_clv"] = _shrink(raw, n_pre, context["pre_clv"], lam)

    # 2/3. forward markouts, only where the whole window was observed ------
    for factor, horizon in MARKOUT_HORIZONS.items():
        values = markout_1h if factor == "markout_1h" else markout_6h
        valid = [
            i
            for i in range(len(timestamps))
            if _finite(values[i]) and timestamps[i] + horizon <= as_of_ts
        ]
        factors[factor] = _weighted_mean(pick(values, valid), pick(usd, valid))

    # 4. net_roi -----------------------------------------------------------
    resolved = wallet_market.filter(pl.col("resolved")) if wallet_market.height else wallet_market
    n_resolved = resolved.height
    row["resolved_markets_count"] = n_resolved
    resolved_conditions = (
        set(resolved["condition_id"].to_list()) if n_resolved else set()
    )
    if n_resolved:
        market_rois = resolved["roi"].to_list()
        raw_roi = _mean(market_rois)
        factors["net_roi"] = _shrink(raw_roi, n_resolved, context["roi"], lam)
        row["net_pnl_usd"] = float(resolved["pnl"].sum())

        # 5. risk_adjusted_return -----------------------------------------
        if n_resolved >= 2 and raw_roi is not None:
            negative = [roi for roi in market_rois if _finite(roi) and roi < 0.0]
            dispersion = _std(negative) if len(negative) >= 2 else _std(market_rois)
            denominator = max(dispersion or 0.0, 0.05)
            factors["risk_adjusted_return"] = _shrink_factor(
                raw_roi / denominator, n_resolved, lam
            )

        # 17. max_drawdown ------------------------------------------------
        ordered = resolved.sort(["resolved_ts", "condition_id"])
        equity = 0.0
        peak = 0.0
        worst = 0.0
        for pnl in ordered["pnl"].to_list():
            if not _finite(pnl):
                continue
            equity += float(pnl)
            peak = max(peak, equity)
            worst = max(worst, peak - equity)
        denominator = max(peak, row["total_notional_usd"] or 0.0, 1e-9)
        factors["max_drawdown"] = worst / denominator

        # 18. liquidity_adjusted_return ------------------------------------
        adjusted = []
        for record in ordered.iter_rows(named=True):
            condition_usd = context["condition_usd"].get(record["condition_id"], 1.0)
            share = record["notional"] / max(condition_usd, 1.0)
            adjusted.append(record["roi"] - 0.01 * share)
        factors["liquidity_adjusted_return"] = _shrink_factor(
            _mean(adjusted), n_resolved, lam
        )

        # 12/13/14. specialisation alphas --------------------------------
        for factor, column, population in (
            ("league_alpha", "league", context["league"]),
            ("leg_alpha", "leg", context["leg"]),
            ("price_bucket_alpha", "price_bucket", context["bucket"]),
        ):
            if column == "price_bucket":
                group_column = "bucket"
                preferred: Sequence[str] = PRICE_BUCKETS
                label_key = "best_price_bucket"
            elif column == "league":
                group_column = "league"
                preferred = BIG4_LEAGUES
                label_key = "best_league"
            else:
                group_column = "leg"
                preferred = LEGS
                label_key = "best_leg"
            scores: dict[str, float] = {}
            for label, part in resolved.partition_by(
                group_column, as_dict=True
            ).items():
                name = _partition_label(label)
                if name is None:
                    continue
                name = str(name)
                if column == "league" and name not in BIG4_LEAGUES:
                    continue
                if column == "leg" and name not in LEGS:
                    continue
                shrunk = _shrink(
                    _mean(part["roi"].to_list()),
                    part.height,
                    raw_roi,
                    lam,
                )
                population_roi = population.get(name)
                if shrunk is None:
                    continue
                excess = shrunk - (population_roi if population_roi is not None else 0.0)
                scores[name] = excess
            if scores:
                best = _argmax_label(scores, preferred)
                factors[factor] = scores[best] if best is not None else None
                row[label_key] = best

    # 6. calibration_brier_skill ------------------------------------------
    buys = [
        i
        for i in range(len(timestamps))
        if (phases[i] is not None)
        and _finite(token_settlement[i])
        and resolved_ts[i] is not None
        and int(resolved_ts[i]) <= as_of_ts
        and str(columns["side"][i]).upper() == "BUY"
        and _finite(exec_price[i])
    ]
    if buys:
        wallet_score = 0.0
        baseline_score = 0.0
        total_weight = 0.0
        for i in buys:
            settlement = float(token_settlement[i])
            weight = float(usd[i])
            key = (condition_ids[i], columns["token_symbol"][i])
            baseline = context["baseline_price"].get(key, exec_price[i])
            wallet_score += weight * (settlement - float(exec_price[i])) ** 2
            baseline_score += weight * (settlement - float(baseline)) ** 2
            total_weight += weight
        if total_weight > 0.0:
            wallet_brier = wallet_score / total_weight
            baseline_brier = baseline_score / total_weight
            skill = 1.0 - wallet_brier / max(baseline_brier, 1e-6)
            factors["calibration_brier_skill"] = _shrink_factor(
                skill, len(buys), lam
            )

    # 7. early_mover_score -------------------------------------------------
    lead_scores = []
    lead_weights = []
    for i in pre:
        if not _finite(lead_time[i]):
            continue
        score = max(0.0, min(7.0, float(lead_time[i]) / 86_400.0))
        conviction = (
            1.0 + max(float(clv_gated[i]), 0.0)
            if _finite(clv_gated[i])
            else 1.0
        )
        lead_scores.append(score)
        lead_weights.append(float(usd[i]) * conviction)
    factors["early_mover_score"] = _weighted_mean(lead_scores, lead_weights)

    # 8. momentum_sensitivity ---------------------------------------------
    previous = columns["_previous_price"]
    deltas = [
        float(exec_price[i]) - float(previous[i])
        if _finite(exec_price[i]) and _finite(previous[i])
        else None
        for i in range(len(timestamps))
    ]
    factors["momentum_sensitivity"] = _correlation(direction, deltas)

    # 9. pre_vs_inplay_edge ------------------------------------------------
    # The contract treats this factor as settlement-dependent, so only markets
    # resolved by ``as_of`` contribute - never an open position.
    live = [
        i for i in inplay_indices() if condition_ids[i] in resolved_conditions
    ]
    resolved_pre_rows = [
        i for i in pre_clv_rows if condition_ids[i] in resolved_conditions
    ]
    pre_edge = _weighted_mean(
        pick(clv_gated, resolved_pre_rows), pick(usd, resolved_pre_rows)
    )
    n_pre_edge = len(resolved_pre_rows)
    pre_edge = _shrink(pre_edge, n_pre_edge, context["pre_clv"], lam)
    live_values = [
        markout_1h[i] if _finite(markout_1h[i]) else markout_6h[i] for i in live
    ]
    live_edge = _weighted_mean(live_values, pick(usd, live))
    n_live = len([value for value in live_values if _finite(value)])
    live_edge = _shrink(live_edge, n_live, context["inplay_markout"], lam)
    if pre_edge is not None and live_edge is not None:
        factors["pre_vs_inplay_edge"] = pre_edge - live_edge
    elif pre_edge is not None:
        factors["pre_vs_inplay_edge"] = pre_edge
    elif live_edge is not None:
        factors["pre_vs_inplay_edge"] = -live_edge

    # 10. conviction_calibration ------------------------------------------
    edge = (
        clv_gated
        if any(_finite(value) for value in clv_gated)
        else markout_1h
    )
    edge_rows = [
        i
        for i in range(len(timestamps))
        if _finite(edge[i]) and condition_ids[i] in resolved_conditions
    ]
    if len(edge_rows) >= 2:
        sizes = [float(usd[i]) for i in edge_rows]
        median_size = float(np.median(sizes))
        top = [float(edge[i]) for i in edge_rows if float(usd[i]) >= median_size]
        bottom = [float(edge[i]) for i in edge_rows if float(usd[i]) < median_size]
        if top and bottom:
            spread = _mean(top) - _mean(bottom)
            factors["conviction_calibration"] = _shrink_factor(
                spread, len(top) + len(bottom), lam
            )

    # 11. relative_size ----------------------------------------------------
    if wallet_df.height:
        wallet_median = float(np.median([float(value) for value in usd]))
        conditions = set(condition_ids)
        market_fills = weights_df.filter(
            pl.col("condition_id").is_in(list(conditions))
        )["usd_amount"].to_list()
        if market_fills:
            market_median = float(np.median([float(value) for value in market_fills]))
            if market_median >= 0.0 and wallet_median >= 0.0:
                factors["relative_size"] = math.log1p(wallet_median) - math.log1p(
                    market_median
                )

    # 15. lead_lag_consensus ----------------------------------------------
    forward_rows = [
        i
        for i in range(len(timestamps))
        if _finite(columns["_future_flow"][i]) and timestamps[i] + LEAD_LAG_HORIZON_S <= as_of_ts
    ]
    factors["lead_lag_consensus"] = _correlation(
        [columns["_signed_usd"][i] for i in forward_rows],
        [columns["_future_flow"][i] for i in forward_rows],
    )

    # 16. unique_contribution ---------------------------------------------
    contributions = []
    contribution_weights = []
    for i in range(len(timestamps)):
        edge_value = clv_gated[i] if _finite(clv_gated[i]) else markout_1h[i]
        if not _finite(edge_value):
            continue
        net_flow = columns["_trailing_net_flow"][i]
        abs_flow = columns["_trailing_abs_flow"][i]
        if not _finite(net_flow) or not _finite(abs_flow) or abs_flow <= 1e-12:
            continue
        agreement = max(-1.0, min(1.0, float(net_flow) / float(abs_flow)))
        contributions.append(float(edge_value) * (1.0 - abs(agreement)))
        contribution_weights.append(float(usd[i]))
    factors["unique_contribution"] = _weighted_mean(
        contributions, contribution_weights
    )

    row.update(factors)
    return row


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _resolve_events(events: pl.DataFrame | None, as_of_ts: int) -> pl.DataFrame:
    if events is not None:
        return events if isinstance(events, pl.DataFrame) else pl.DataFrame(list(events))
    from .tape import extract_wallet_events  # lazy: F1-E1 owns the module

    parameters = inspect.signature(extract_wallet_events).parameters
    for name in ("as_of_ts", "as_of"):
        if name in parameters:
            return extract_wallet_events(**{name: as_of_ts})
    return extract_wallet_events()


def compute_trader_factors_as_of(
    as_of: str | int | float | datetime,
    events: pl.DataFrame | None = None,
    *,
    wallets: Sequence[str] | None = None,
    shrinkage_lambda: float = DEFAULT_SHRINKAGE_LAMBDA,
) -> pl.DataFrame:
    """Compute all 18 core factors for each wallet as of ``as_of``.

    Parameters
    ----------
    as_of:
        Observation time.  Nothing with ``timestamp > as_of`` is read; a
        forward markout only counts once its full window has elapsed and a
        settlement-dependent factor only sees markets resolved by then.
    events:
        Shared event table (see the module docstring).  When ``None`` the
        table is extracted lazily from :mod:`backend.data.factors.tape`.
    wallets:
        Restrict the computation and output rows to these wallets.  Requested
        wallets with no events still get a row whose raw factors are ``null``.
        The ``*_z`` columns are standardised over this requested cohort; when
        ``wallets`` is ``None`` the cohort is every active wallet in ``events``
        at ``as_of``.
    shrinkage_lambda:
        Empirical-Bayes pseudo-count.

    Returns
    -------
    polars.DataFrame
        One row per wallet with the summary columns, the 18 raw factors, their
        cohort z-scores and ``factor_completeness``.
    """
    as_of_ts = _to_as_of_ts(as_of)
    lam = float(shrinkage_lambda)
    if not math.isfinite(lam) or lam < 0.0:
        raise ValueError("shrinkage_lambda must be a finite, non-negative number")

    raw_events = _resolve_events(events, as_of_ts)
    normalised = _normalise_events(raw_events)

    if normalised.height:
        normalised = normalised.filter(pl.col("timestamp") <= as_of_ts)
    normalised = normalised.sort(["wallet", "condition_id", "timestamp"])

    normalised = _attach_flow_context(normalised)

    market = _market_table(normalised, as_of_ts)
    context = _population_context(normalised, market, as_of_ts)

    requested = (
        list(dict.fromkeys(str(wallet) for wallet in wallets))
        if wallets is not None
        else None
    )

    # Standardise against the requested cohort (the ranked top traders), or
    # against the whole active population when no restriction was given.
    population = (
        sorted(set(normalised["wallet"].to_list()))
        if normalised.height
        else []
    )
    computation_cohort = list(requested) if requested is not None else population

    # Partition both frames once instead of scanning the full frame for every
    # wallet in the loop: O(N) for the whole cohort, not O(W * N).
    events_by_wallet = (
        {
            str(key[0]): frame
            for key, frame in normalised.partition_by(
                "wallet", as_dict=True
            ).items()
        }
        if normalised.height
        else {}
    )
    market_by_wallet = (
        {
            str(key[0]): frame
            for key, frame in market.partition_by("wallet", as_dict=True).items()
        }
        if market.height
        else {}
    )

    rows: list[dict[str, Any]] = []
    for wallet in computation_cohort:
        wallet_df = events_by_wallet.get(wallet)
        if wallet_df is None:
            wallet_df = normalised.head(0)
        wallet_market = market_by_wallet.get(wallet)
        if wallet_market is None:
            wallet_market = market.head(0)
        row = _wallet_factors(
            wallet_df, wallet_market, context, normalised, lam, as_of_ts
        )
        row["wallet"] = wallet
        rows.append(row)

    # Cohort z-scores: impute 0.0 (population mean) for missing raw factors,
    # and record how many of the 18 were actually computable per wallet.
    for factor in CORE_18_FACTORS:
        values = [row[factor] for row in rows if _finite(row[factor])]
        centre = _mean(values)
        spread = _std(values)
        for row in rows:
            value = row[factor]
            if not _finite(value) or centre is None or not spread:
                row[f"{factor}_z"] = 0.0
            else:
                row[f"{factor}_z"] = (float(value) - centre) / spread
        if not values:
            for row in rows:
                row[f"{factor}_z"] = 0.0

    for row in rows:
        present = sum(1 for factor in CORE_18_FACTORS if _finite(row[factor]))
        row["factor_completeness"] = present / len(CORE_18_FACTORS)

    if requested is not None:
        by_wallet = {row["wallet"]: row for row in rows}
        rows = [by_wallet[wallet] for wallet in requested]

    if not rows:
        return pl.DataFrame(schema=_SCHEMA)

    ordered = [{column: row.get(column) for column in _SCHEMA} for row in rows]
    return pl.DataFrame(ordered, schema=_SCHEMA)


__all__ = ["compute_trader_factors_as_of"]
