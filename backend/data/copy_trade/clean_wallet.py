"""On-tape inventory coverage and naked-share bucketing.

A copied wallet's sell is *covered* only by a buy of the same token in the same
condition that printed earlier on the tape.  Polymarket conversions and
off-tape transfers leave no event record, so the uncovered remainder cannot be
attributed to a cause.  This module measures how much of each wallet's sell
notional the tape can account for, attaches that share to panel fills and
summarises markouts by fixed coverage bucket.

The clamp is the one :func:`backend.data.factors.tape.wallet_inventory_completeness`
applies: group by ``(wallet, condition_id, token_symbol)``, sort by
``(timestamp, log_index[, tie-break])``, take the cumulative signed tokens and
subtract the running minimum (a reflecting barrier at zero).  A sell the barrier
refused leaves ``delta - quantity`` tokens naked.  The share is
``naked_notional_usd / sell_notional_usd`` and is null when the wallet has no
priced sell -- never a fabricated zero.

Buckets are fixed by the pre-registration and are not tuned here:

``zero``      exactly 0 naked share (the clean set)
``le_5pct``   (0, 0.05]
``le_20pct``  (0.05, 0.2]
``gt_20pct``  (0.2, 1]

Pure functions only: no clock, no randomness, no I/O.  Wallet identifiers are
matched case-insensitively (they are ``0x`` hex addresses, where case is only a
checksum) and returned lowercased, so a panel and a tape that disagree on
address case still join.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Sequence
from typing import Final

import polars as pl

#: Frozen output column order of :func:`inventory_coverage`.
COVERAGE_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "naked_share",
    "naked_notional_usd",
    "sell_notional_usd",
    "buy_tokens",
    "sell_tokens",
    "naked_tokens",
    "n_fills",
)

#: Frozen output column order of :func:`fill_coverage`.
FILL_COVERAGE_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "log_index",
    "naked_tokens",
    "naked_usd",
    "cum_naked_usd",
)

#: Fixed pre-registered bucket labels, ordered from clean to most naked.
BUCKET_LABELS: Final[tuple[str, ...]] = (
    "zero",
    "le_5pct",
    "le_20pct",
    "gt_20pct",
)

#: Labels :func:`bucket_summary` aggregates over.  ``unknown`` is attached by
#: :func:`attach_buckets` when the panel row's wallet has no coverage row at
#: all; it is excluded from the summary rather than counted as clean.
UNKNOWN_BUCKET: Final[str] = "unknown"

EVENT_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "log_index",
    "signed_tokens",
    "exec_price",
)

#: Relative guard on the cumulative sums (noise ~1e-13 tokens), far below the
#: venue's 1e-6 token precision.
_NAKED_EPSILON: Final[float] = 1e-12

_CLAMP_GROUP: Final[tuple[str, ...]] = (
    "_wallet_key",
    "condition_id",
    "token_symbol",
)

_COVERAGE_SCHEMA: Final[dict[str, pl.DataType]] = {
    "wallet": pl.Utf8,
    "naked_share": pl.Float64,
    "naked_notional_usd": pl.Float64,
    "sell_notional_usd": pl.Float64,
    "buy_tokens": pl.Float64,
    "sell_tokens": pl.Float64,
    "naked_tokens": pl.Float64,
    "n_fills": pl.Int64,
}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _require_columns(
    frame: pl.DataFrame, columns: Sequence[str], what: str
) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{what} frame is missing column(s): {', '.join(missing)}")


def _order_tie_break(columns: Iterable[str]) -> str | None:
    """The final ordering key the frame carries, or ``None`` when it has none.

    Same precedence as the tape clamp: a prepared frame's ``_event_order``,
    then ``tx_fingerprint``, then a raw ``transaction_hash``.  Nothing is
    fabricated when the frame carries none.
    """

    present = set(columns)
    for column in ("_event_order", "tx_fingerprint", "transaction_hash"):
        if column in present:
            return column
    return None


def _wallet_key() -> pl.Expr:
    return pl.col("wallet").cast(pl.Utf8).str.to_lowercase()


def _wallet_keys(wallets: Collection[str]) -> list[str]:
    return sorted({str(wallet).lower() for wallet in wallets})


def _restrict(
    events: pl.DataFrame, wallets: Collection[str] | None
) -> pl.DataFrame:
    if wallets is None:
        return events
    keys = _wallet_keys(wallets)
    if not keys:
        return events.head(0)
    return events.filter(_wallet_key().is_in(keys))


def _clamped_events(events: pl.DataFrame) -> pl.DataFrame:
    """Add ``_quantity`` and ``_naked_tokens`` on the clamp's canonical order.

    ``position_k = cumsum_k - min(0, min_{j<=k} cumsum_j)`` so a sell larger
    than the tokens already held only pulls the position to zero: it never
    creates a short or credits proceeds for tokens the wallet did not hold in
    the slice.  A covered fill has ``delta == quantity``; a refused part of a
    sell is ``delta - quantity`` and is the only thing reported as naked.
    """

    tie_break = _order_tie_break(events.columns)
    order = [*_CLAMP_GROUP, "timestamp", "log_index"]
    if tie_break is not None:
        order.append(tie_break)
    ordered = events.with_columns(_wallet_key().alias("_wallet_key")).sort(order)

    quantity = pl.col("signed_tokens").fill_null(0.0)
    cumulative = quantity.cum_sum().over(list(_CLAMP_GROUP))
    floor = pl.min_horizontal(
        cumulative.cum_min().over(list(_CLAMP_GROUP)), pl.lit(0.0)
    )
    position = cumulative - floor
    previous = position.shift(1).over(list(_CLAMP_GROUP)).fill_null(0.0)
    delta = position - previous
    uncovered = delta - quantity
    naked = (
        pl.when(uncovered > quantity.abs().clip(lower_bound=1.0) * _NAKED_EPSILON)
        .then(uncovered)
        .otherwise(0.0)
    )
    price = pl.col("exec_price").cast(pl.Float64)
    return ordered.with_columns(
        quantity.alias("_quantity"),
        naked.alias("_naked_tokens"),
        (naked * price).alias("_naked_usd"),
        pl.when(quantity > 0)
        .then(quantity)
        .otherwise(0.0)
        .alias("_buy_tokens"),
        pl.when(quantity < 0)
        .then(-quantity)
        .otherwise(0.0)
        .alias("_sell_tokens"),
        pl.when(quantity < 0)
        .then(-quantity * price)
        .otherwise(0.0)
        .alias("_sell_usd"),
    )


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def inventory_coverage(
    events: pl.DataFrame, *, wallets: Collection[str] | None = None
) -> pl.DataFrame:
    """One row per wallet with its on-tape inventory coverage.

    ``wallets`` restricts the clamp to a subset *before* any arithmetic; the
    full tape is never clamped when only a panel's wallets are needed.
    ``naked_share`` is null when the wallet has no priced sell, and no other
    field is ever imputed.
    """

    _require_columns(events, EVENT_COLUMNS, "wallet events")
    restricted = _restrict(events, wallets)
    if restricted.height == 0:
        return pl.DataFrame(schema=_COVERAGE_SCHEMA)

    fills = _clamped_events(restricted)
    totals = (
        fills.group_by("_wallet_key")
        .agg(
            pl.col("_buy_tokens").sum().alias("buy_tokens"),
            pl.col("_sell_tokens").sum().alias("sell_tokens"),
            pl.col("_naked_tokens").sum().alias("naked_tokens"),
            pl.col("_naked_usd").sum().alias("naked_notional_usd"),
            pl.col("_sell_usd").sum().alias("sell_notional_usd"),
            pl.len().cast(pl.Int64).alias("n_fills"),
        )
        .with_columns(
            pl.when(
                pl.col("sell_notional_usd").is_not_null()
                & (pl.col("sell_notional_usd") > 0)
            )
            .then(pl.col("naked_notional_usd") / pl.col("sell_notional_usd"))
            .otherwise(None)
            .alias("naked_share"),
        )
        .with_columns(pl.col("_wallet_key").alias("wallet"))
        .select(*COVERAGE_COLUMNS)
        .sort("wallet")
    )
    return totals


def fill_coverage(
    events: pl.DataFrame, *, wallets: Collection[str] | None = None
) -> pl.DataFrame:
    """Per-fill naked tokens and USD, strictly causal within each wallet.

    Each row's ``naked_usd`` depends only on fills at or before it in the clamp
    order, and ``cum_naked_usd`` is that row's running total per wallet.  The
    output is sorted by ``(wallet, timestamp, log_index)`` so the causality is
    visible without re-deriving the order.
    """

    _require_columns(events, EVENT_COLUMNS, "wallet events")
    restricted = _restrict(events, wallets)
    if restricted.height == 0:
        return restricted.head(0).select(
            pl.col("wallet").cast(pl.Utf8),
            pl.col("condition_id"),
            pl.col("token_symbol"),
            pl.col("timestamp"),
            pl.col("log_index"),
            pl.lit(None, dtype=pl.Float64).alias("naked_tokens"),
            pl.lit(None, dtype=pl.Float64).alias("naked_usd"),
            pl.lit(None, dtype=pl.Float64).alias("cum_naked_usd"),
        )

    fills = _clamped_events(restricted).with_columns(
        pl.col("_naked_usd").fill_null(0.0).alias("_naked_usd_zero"),
    )
    return (
        fills.with_columns(
            pl.col("_naked_usd_zero")
            .cum_sum()
            .over(["_wallet_key"])
            .alias("cum_naked_usd"),
        )
        .with_columns(
            pl.col("_wallet_key").alias("wallet"),
            pl.col("_naked_tokens").alias("naked_tokens"),
            pl.col("_naked_usd").alias("naked_usd"),
        )
        .select(*FILL_COVERAGE_COLUMNS)
        .sort(["wallet", "timestamp", "log_index"])
    )


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------


def bucket_label(naked_share: float | None) -> str:
    """Fixed pre-registered bucket for one share; never tuned.

    ``None`` and non-positive values are ``zero`` (a share cannot be negative,
    so a negative is floating-point noise on a clean wallet).  Non-finite
    values are ``unknown``; a share above 1 lands in ``gt_20pct`` rather than
    being clamped, because the bucket bounds are fixed.
    """

    if naked_share is None:
        return "zero"
    value = float(naked_share)
    if not math.isfinite(value):
        return UNKNOWN_BUCKET
    if value <= 0.0:
        return "zero"
    if value <= 0.05:
        return "le_5pct"
    if value <= 0.2:
        return "le_20pct"
    return "gt_20pct"


def _bucket_expr() -> pl.Expr:
    share = pl.col("naked_share")
    return (
        pl.when(share.is_null())
        .then(pl.lit(UNKNOWN_BUCKET, dtype=pl.Utf8))
        .when(share.is_nan() | share.is_infinite())
        .then(pl.lit(UNKNOWN_BUCKET, dtype=pl.Utf8))
        .when(share <= 0.0)
        .then(pl.lit("zero", dtype=pl.Utf8))
        .when(share <= 0.05)
        .then(pl.lit("le_5pct", dtype=pl.Utf8))
        .when(share <= 0.2)
        .then(pl.lit("le_20pct", dtype=pl.Utf8))
        .otherwise(pl.lit("gt_20pct", dtype=pl.Utf8))
    )


def attach_buckets(panel: pl.DataFrame, coverage: pl.DataFrame) -> pl.DataFrame:
    """Join wallet coverage onto panel fills without changing the row count.

    Adds ``naked_share`` (null when the wallet has no coverage row),
    ``bucket`` (``unknown`` for a missing coverage row -- missing is not
    clean) and ``covered`` (true only when the share is exactly zero).
    """

    _require_columns(panel, ("wallet",), "panel")
    _require_columns(coverage, ("wallet", "naked_share"), "coverage")
    if coverage["wallet"].n_unique() != coverage.height:
        raise ValueError("coverage frame has more than one row per wallet")

    lookup = coverage.select(
        _wallet_key().alias("_wallet_key"),
        pl.col("naked_share").cast(pl.Float64),
    )
    joined = (
        panel.with_columns(_wallet_key().alias("_wallet_key"))
        .join(lookup, on="_wallet_key", how="left", maintain_order="left")
        .drop("_wallet_key")
    )
    if joined.height != panel.height:
        raise ValueError("coverage join changed the panel row count")
    return joined.with_columns(
        _bucket_expr().alias("bucket"),
        (
            pl.col("naked_share").is_not_null()
            & (pl.col("naked_share") == 0.0)
        ).alias("covered"),
    )


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _markout_column(horizon: str) -> str:
    return f"markout_bp_{horizon}"


def bucket_summary(
    panel_with_buckets: pl.DataFrame,
    *,
    horizons: tuple[str, ...] = ("5s", "15s", "30s", "300s"),
) -> pl.DataFrame:
    """Per bucket x role fill, wallet, notional and notional-weighted markout.

    Sums are ``math.fsum`` over each cell, so a large mixed-sign markout does
    not lose its small tail to naive accumulation.  Weights are ``|cost_usd|``;
    a fill with a null markout -- or a null cost and therefore no weight -- is
    excluded from the mean, counted, and never replaced by a zero.  A bucket
    with no fills still gets a row when its role appears elsewhere in the
    panel, so "the clean set is empty" is visible as ``n_fills = 0``.
    """

    markout_columns = [_markout_column(horizon) for horizon in horizons]
    _require_columns(
        panel_with_buckets,
        ("bucket", "role", "wallet", "cost_usd", *markout_columns),
        "panel with buckets",
    )

    rows: list[dict[str, object]] = []
    if panel_with_buckets.height == 0:
        return _summary_frame(rows, horizons)

    roles = sorted(
        str(role)
        for role in panel_with_buckets["role"].drop_nulls().unique().to_list()
    )
    for bucket in BUCKET_LABELS:
        for role in roles:
            cell = panel_with_buckets.filter(
                (pl.col("bucket") == bucket) & (pl.col("role") == role)
            )
            entry: dict[str, object] = {
                "bucket": bucket,
                "role": role,
                "n_fills": int(cell.height),
                "n_wallets": int(cell["wallet"].n_unique()),
                "notional_usd": _stable_sum(cell["cost_usd"].to_list()),
            }
            for horizon in horizons:
                column = _markout_column(horizon)
                marks = cell[column].to_list()
                costs = cell["cost_usd"].to_list()
                entry[f"n_null_{column}"] = sum(
                    1 for mark in marks if mark is None
                )
                numer: list[float] = []
                weights: list[float] = []
                for mark, cost in zip(marks, costs):
                    if mark is None or cost is None:
                        continue
                    numer.append(abs(float(cost)) * float(mark))
                    weights.append(abs(float(cost)))
                total_weight = math.fsum(weights)
                entry[f"n_{column}"] = len(weights)
                entry[f"mean_{column}"] = (
                    math.fsum(numer) / total_weight if total_weight > 0 else None
                )
            rows.append(entry)
    return _summary_frame(rows, horizons)


def _stable_sum(values: Sequence[float | None]) -> float:
    return math.fsum(float(value) for value in values if value is not None)


def _summary_frame(
    rows: Sequence[dict[str, object]], horizons: Sequence[str]
) -> pl.DataFrame:
    schema: dict[str, pl.DataType] = {
        "bucket": pl.Utf8,
        "role": pl.Utf8,
        "n_fills": pl.Int64,
        "n_wallets": pl.Int64,
        "notional_usd": pl.Float64,
    }
    for horizon in horizons:
        column = _markout_column(horizon)
        schema[f"mean_{column}"] = pl.Float64
        schema[f"n_{column}"] = pl.Int64
        schema[f"n_null_{column}"] = pl.Int64
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(rows, schema=schema)
