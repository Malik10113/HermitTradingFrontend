"""Order-flow imbalance and price-band reconciliation over the trader tape.

Two read-only analyses on the 34-column event frame produced by
``backend.data.factors.tape`` (see ``tape.py:94-133`` for the columns and
``tape.py:249-306`` for how one fill is exploded into a maker row and a taker
row):

* :func:`flow_imbalance` -- the hypothesis measure
  ``I_t = (V_yes_buy - V_no_buy) / (V_yes_buy + V_no_buy)`` per market and
  time bucket, where the volumes are BUY-side notional in each token.
* :func:`attach_imbalance` -- join a fill to its bucket's imbalance, optionally
  lagged, so a maker fill at ``t`` can be related to the flow that preceded it.
* :func:`reconcile_price_bands` -- quantify how much notional the two "core
  band" definitions (0.30-0.65 and 0.35-0.65) share and differ by.
* :func:`imbalance_quantiles` -- empirical quantiles of the imbalance series.

Side semantics (pinned from ``tape.py:249-306``): every event row is one wallet
role of a fill, expressed in the token that wallet traded.  ``side`` is that
wallet's direction, ``cost_usd`` is ``+usd_amount`` for a BUY and
``-usd_amount`` for a SELL, and ``exec_price`` is in the traded token's price
space.  Because a fill always has exactly one BUY row (buyer) and one SELL row
(seller), summing only BUY rows counts each fill's notional exactly once.

All bucket indices derive from the event timestamp and ``bucket_s`` only; no
wall-clock, no randomness.  Nothing here invents a value: a bucket with no buy
volume carries ``imbalance = None``, never ``0``.
"""

from __future__ import annotations

from collections.abc import Iterable

import polars as pl

__all__ = [
    "DEFAULT_BUCKET_S",
    "attach_imbalance",
    "flow_imbalance",
    "imbalance_quantiles",
    "reconcile_price_bands",
]

#: Bucket width in seconds (one hour) used when a caller does not choose one.
DEFAULT_BUCKET_S = 3600

#: Columns of an ``attach_imbalance`` join, in output order.
_JOIN_COLUMNS: tuple[str, ...] = (
    "v_yes_buy_usd",
    "v_no_buy_usd",
    "imbalance",
    "n_buy_fills",
)


def _require(events: pl.DataFrame, columns: Iterable[str], what: str) -> None:
    """Fail loudly when a frame does not carry the columns a step needs."""
    missing = [column for column in columns if column not in events.columns]
    if missing:
        raise ValueError(f"{what} is missing required columns: {missing}")


def _epoch_s(events: pl.DataFrame) -> pl.Expr:
    """Expression for the event time in integer unix seconds (UTC).

    ``timestamp`` (int64 unix seconds, the tape contract) wins; an aware
    ``timestamp_utc`` datetime is accepted as the mirror.  A naive datetime is
    a bug and is rejected.
    """
    if "timestamp" in events.columns:
        dtype = events.schema["timestamp"]
        if isinstance(dtype, pl.Datetime):
            if dtype.time_zone is None:
                raise ValueError("'timestamp' is naive; all timestamps must be UTC-aware")
            return pl.col("timestamp").dt.epoch("s").cast(pl.Int64)
        return pl.col("timestamp").cast(pl.Int64)
    if "timestamp_utc" in events.columns:
        dtype = events.schema["timestamp_utc"]
        if not isinstance(dtype, pl.Datetime) or dtype.time_zone is None:
            raise ValueError("'timestamp_utc' must be a UTC-aware datetime column")
        return pl.col("timestamp_utc").dt.epoch("s").cast(pl.Int64)
    raise ValueError(
        "events need a 'timestamp' (unix seconds) or 'timestamp_utc' (UTC datetime) column"
    )


def _notional_expr(events: pl.DataFrame) -> pl.Expr:
    """Unsigned USD notional of one event row."""
    if "usd_amount" in events.columns:
        return pl.col("usd_amount").cast(pl.Float64).abs()
    if "cost_usd" in events.columns:
        return pl.col("cost_usd").cast(pl.Float64).abs()
    raise ValueError("events need a 'usd_amount' or 'cost_usd' column")


def _buy_notional_expr(events: pl.DataFrame) -> pl.Expr:
    """Signed-cost notional that is positive exactly for a BUY row."""
    if "cost_usd" in events.columns:
        return pl.col("cost_usd").cast(pl.Float64)
    _require(events, ("side", "usd_amount"), "events")
    return (
        pl.when(pl.col("side").cast(pl.Utf8).str.to_uppercase() == "BUY")
        .then(pl.col("usd_amount").cast(pl.Float64))
        .otherwise(-pl.col("usd_amount").cast(pl.Float64))
    )


def _bucket_expr(events: pl.DataFrame, bucket_s: int) -> pl.Expr:
    """Floor bucket index for one event row: ``epoch_s // bucket_s``."""
    return (_epoch_s(events) // bucket_s).cast(pl.Int64).alias("bucket_index")


def _check_bucket_s(bucket_s: int) -> int:
    if not isinstance(bucket_s, int) or bucket_s <= 0:
        raise ValueError(f"bucket_s must be a positive int, got {bucket_s!r}")
    return bucket_s


def flow_imbalance(
    events: pl.DataFrame, *, bucket_s: int = DEFAULT_BUCKET_S
) -> pl.DataFrame:
    """Buy-side order-flow imbalance per market and time bucket.

    ``I_t = (V_yes_buy - V_no_buy) / (V_yes_buy + V_no_buy)`` where
    ``V_token_buy`` is the BUY-side USD notional in that outcome token during
    the bucket.  Only buys count; sell rows contribute nothing to either side.

    Returns one row per ``(condition_id, bucket_index)`` with columns:
    ``condition_id``, ``bucket_index`` (integer floor of ``epoch_s / bucket_s``),
    ``v_yes_buy_usd``, ``v_no_buy_usd``, ``imbalance``, ``n_buy_fills``.

    ``bucket_index`` derives from the event timestamp and ``bucket_s`` only.
    Every bucket that saw any event is reported, so a bucket holding only sells
    is a row with zero buy volume and ``imbalance = None`` -- never ``0``, which
    would be a fabricated "balanced" reading.  A fill appears as two rows
    (maker + taker) but only the buyer's row carries positive signed cost, so
    notional is not double counted and ``n_buy_fills`` is the buy-side fill
    count.
    """
    _check_bucket_s(bucket_s)
    _require(events, ("condition_id", "token_symbol"), "events")
    if events.height == 0:
        return pl.DataFrame(
            schema={
                "condition_id": pl.Utf8,
                "bucket_index": pl.Int64,
                "v_yes_buy_usd": pl.Float64,
                "v_no_buy_usd": pl.Float64,
                "imbalance": pl.Float64,
                "n_buy_fills": pl.UInt32,
            }
        )

    buys = events.select(
        pl.col("condition_id").cast(pl.Utf8),
        _bucket_expr(events, bucket_s),
        pl.col("token_symbol").cast(pl.Utf8).str.to_uppercase().alias("token_symbol"),
        _buy_notional_expr(events).alias("signed_usd"),
    )
    is_buy = pl.col("signed_usd") > 0.0
    is_token = pl.col("token_symbol").is_in(["YES", "NO"])

    yes = pl.col("signed_usd").filter(is_buy & (pl.col("token_symbol") == "YES")).sum()
    no = pl.col("signed_usd").filter(is_buy & (pl.col("token_symbol") == "NO")).sum()

    return (
        buys.group_by(["condition_id", "bucket_index"])
        .agg(
            yes.fill_null(0.0).alias("v_yes_buy_usd"),
            no.fill_null(0.0).alias("v_no_buy_usd"),
            (is_buy & is_token).sum().cast(pl.UInt32).alias("n_buy_fills"),
        )
        .with_columns(
            pl.when((pl.col("v_yes_buy_usd") + pl.col("v_no_buy_usd")) > 0.0)
            .then(
                (pl.col("v_yes_buy_usd") - pl.col("v_no_buy_usd"))
                / (pl.col("v_yes_buy_usd") + pl.col("v_no_buy_usd"))
            )
            .otherwise(None)
            .alias("imbalance")
        )
        .select(
            "condition_id",
            "bucket_index",
            "v_yes_buy_usd",
            "v_no_buy_usd",
            "imbalance",
            "n_buy_fills",
        )
        .sort("condition_id", "bucket_index")
    )


def attach_imbalance(
    events: pl.DataFrame,
    imbalance: pl.DataFrame,
    *,
    lag_buckets: int = 0,
    bucket_s: int = DEFAULT_BUCKET_S,
) -> pl.DataFrame:
    """Join each fill's bucket to its ``flow_imbalance`` row.

    ``lag_buckets=0`` joins the fill to the bucket it traded in; ``1`` joins it
    to the previous bucket, so a maker fill can be matched against the flow that
    preceded it.  A bucket with no imbalance row (or a null imbalance) leaves
    the joined columns null; nothing is filled forward.

    ``bucket_s`` must equal the width the ``imbalance`` frame was built with
    (``DEFAULT_BUCKET_S`` unless the caller chose otherwise); it is the only
    way to recover the bucket index of an event, and a mismatch shows up as
    null joins rather than silently wrong numbers.

    Row order and every existing column are preserved; the joined columns
    ``v_yes_buy_usd``, ``v_no_buy_usd``, ``imbalance`` and ``n_buy_fills`` are
    appended.  Events already carrying one of those names are rejected rather
    than silently overwritten.
    """
    if not isinstance(lag_buckets, int) or lag_buckets < 0:
        raise ValueError(f"lag_buckets must be a non-negative int, got {lag_buckets!r}")
    _check_bucket_s(bucket_s)
    _require(events, ("condition_id",), "events")
    _require(imbalance, ("condition_id", "bucket_index", *_JOIN_COLUMNS), "imbalance")
    collisions = [
        column for column in (*_JOIN_COLUMNS, "bucket_index") if column in events.columns
    ]
    if collisions:
        raise ValueError(f"events already carry join columns: {collisions}")

    right = imbalance.select(
        pl.col("condition_id").cast(pl.Utf8),
        (pl.col("bucket_index").cast(pl.Int64) + lag_buckets).alias("bucket_index"),
        *[pl.col(column) for column in _JOIN_COLUMNS],
    )

    if events.height == 0:
        return events.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("v_yes_buy_usd"),
            pl.lit(None, dtype=pl.Float64).alias("v_no_buy_usd"),
            pl.lit(None, dtype=pl.Float64).alias("imbalance"),
            pl.lit(None, dtype=pl.UInt32).alias("n_buy_fills"),
        )

    left = events.with_row_index("_row").with_columns(
        _bucket_expr(events, bucket_s).alias("bucket_index")
    )
    joined = left.join(right, on=["condition_id", "bucket_index"], how="left")

    return (
        joined.sort("_row")
        .drop("_row")
        .select(
            *[column for column in events.columns],
            *[pl.col(column) for column in _JOIN_COLUMNS],
        )
    )


def reconcile_price_bands(
    events: pl.DataFrame,
    *,
    edges_a: tuple[float, float] = (0.30, 0.65),
    edges_b: tuple[float, float] = (0.35, 0.65),
) -> pl.DataFrame:
    """Compare the two "core band" price definitions on the same fills.

    Band membership uses the market's YES probability (``price_yes``), so both
    outcome tokens of a fill land on the same price, and edges are inclusive at
    both ends.  Each definition yields an ``in_band`` row and an
    ``out_of_band`` row; every fill appears exactly once per definition, and
    ``notional_share`` is that row's notional over the definition's total
    (``None`` when the definition has no notional, never ``0``).

    Columns: ``band_definition`` (``"0.30-0.65"`` / ``"0.35-0.65"``),
    ``band_low``, ``band_high``, ``price_band``, ``notional_usd``, ``n_fills``,
    ``notional_share``.  ``n_fills`` counts fills, not event rows: when the
    frame carries ``role`` only the taker row of each fill is counted.
    """
    for name, edges in (("edges_a", edges_a), ("edges_b", edges_b)):
        if len(edges) != 2 or not edges[0] < edges[1]:
            raise ValueError(f"{name} must be an ascending (low, high) pair, got {edges!r}")
    _require(events, ("price_yes",), "events")

    if "role" in events.columns:
        fills = events.filter(pl.col("role").cast(pl.Utf8).str.to_lowercase() == "taker")
    else:
        fills = events

    notional = _notional_expr(events)
    priced = (
        fills.select(
            pl.col("price_yes").cast(pl.Float64).alias("_price"),
            notional.alias("_notional"),
        )
        .filter(pl.col("_price").is_not_null())
        .filter(pl.col("_notional").is_not_null())
    )

    rows: list[dict[str, object]] = []
    for low, high in (edges_a, edges_b):
        label = f"{low:.2f}-{high:.2f}"
        inside = priced.filter(
            (pl.col("_price") >= low) & (pl.col("_price") <= high)
        )
        outside = priced.filter(
            (pl.col("_price") < low) | (pl.col("_price") > high)
        )
        in_notional = float(inside["_notional"].sum() or 0.0)
        out_notional = float(outside["_notional"].sum() or 0.0)
        definition_total = in_notional + out_notional
        for band, band_rows, notional_usd in (
            ("in_band", inside, in_notional),
            ("out_of_band", outside, out_notional),
        ):
            rows.append(
                {
                    "band_definition": label,
                    "band_low": float(low),
                    "band_high": float(high),
                    "price_band": band,
                    "notional_usd": notional_usd,
                    "n_fills": band_rows.height,
                    "notional_share": (
                        notional_usd / definition_total if definition_total > 0.0 else None
                    ),
                }
            )

    return pl.DataFrame(
        rows,
        schema={
            "band_definition": pl.Utf8,
            "band_low": pl.Float64,
            "band_high": pl.Float64,
            "price_band": pl.Utf8,
            "notional_usd": pl.Float64,
            "n_fills": pl.UInt32,
            "notional_share": pl.Float64,
        },
    ).sort("band_definition", "price_band")


def imbalance_quantiles(
    imbalance: pl.DataFrame, *, q: tuple[float, ...] = (0.25, 0.5, 0.75)
) -> dict[str, float]:
    """Empirical quantiles of the non-null ``imbalance`` column.

    Linear interpolation between order statistics (the ``linear`` /
    ``type 7`` definition, matching :meth:`polars.Series.quantile`): for
    ``q`` and ``n`` ordered values the position is ``q * (n - 1)`` and the
    result is interpolated between the two neighbouring values.  Null rows
    (buckets with no buy volume) are excluded, not treated as zero.

    Keys are ``"q<quantile>"`` (``q0.25``, ``q0.5``, ...).  A frame with no
    non-null value returns ``{}``: there is no quantile to report.
    """
    for value in q:
        if not 0.0 <= value <= 1.0:
            raise ValueError(f"quantiles must lie in [0, 1], got {value!r}")
    _require(imbalance, ("imbalance",), "imbalance")

    series = imbalance["imbalance"].drop_nulls().cast(pl.Float64)
    if series.len() == 0:
        return {}
    return {f"q{value:g}": float(series.quantile(value, interpolation="linear")) for value in q}
