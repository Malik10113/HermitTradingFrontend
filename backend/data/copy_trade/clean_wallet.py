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

``clean``       exactly 0 naked share (the clean set)
``near_clean``  (0, 0.05]
``partial``     (0.05, 0.2]
``naked``       (0.2, 1]

A wallet with no priced sell has no share at all: it is ``not_applicable``,
never coerced to 0 or 1.  A panel row whose wallet has no coverage row at all
is ``unknown`` (missing is not clean).  Both are separate labels so the
wallet-level bucket and the row-level covered flag are never mixed.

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

from backend.data.copy_trade.research.columns import require_frame_columns

#: Frozen output column order of :func:`inventory_coverage`.
COVERAGE_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "naked_share",
    "naked_notional_usd",
    "sell_notional_usd",
    "buy_tokens",
    "sell_tokens",
    "naked_tokens",
    "unpriced_sell_fills",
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
    "clean",
    "near_clean",
    "partial",
    "naked",
)

#: Fixed upper edges registered with :data:`BUCKET_LABELS`: ``clean`` is
#: exactly 0, then ``(0, 0.05]``, ``(0.05, 0.2]`` and ``(0.2, 1]``.
BUCKET_EDGES: Final[tuple[float, ...]] = (0.0, 0.05, 0.2)

#: A wallet with no priced sell has no share: it is not clean and not naked.
NOT_APPLICABLE_BUCKET: Final[str] = "not_applicable"

#: Label :func:`attach_buckets` attaches when the panel row's wallet has no
#: coverage row at all; missing is not clean and is never imputed.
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
    "unpriced_sell_fills": pl.Int64,
    "n_fills": pl.Int64,
}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _require_columns(
    frame: pl.DataFrame, columns: Sequence[str], what: str
) -> None:
    """Positional ``what`` kept: the golden test calls this copy positionally."""

    require_frame_columns(frame, columns, what=what)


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
    return (
        ordered.with_columns(
            quantity.alias("_quantity"),
            naked.alias("_naked_tokens"),
        )
        .with_columns(
            # A covered fill has no naked notional whatever its price: nothing
            # is bought or sold naked, so an unknown price cannot poison the
            # running total.  A refused sell at an unknown price stays null:
            # its USD exposure is unknown, never zero.
            pl.when(pl.col("_naked_tokens") == 0.0)
            .then(pl.lit(0.0))
            .otherwise(pl.col("_naked_tokens") * price)
            .alias("_naked_usd"),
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
            (quantity < 0)
            .and_(price.is_null())
            .cast(pl.Int64)
            .alias("_unpriced_sell"),
        )
    )


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def inventory_coverage(
    events: pl.DataFrame, *, wallets: Collection[str] | None = None
) -> pl.DataFrame:
    """One row per wallet with its on-tape inventory coverage.

    This is an **ex-post diagnostic**: each share is clamped over the whole
    tape, so a wallet's figure depends on fills that occur after any decision
    time.  It must not be used as an entry filter or any other causal input.
    For a causal, as-of measure use :func:`fill_coverage`.

    ``wallets`` restricts the clamp to a subset *before* any arithmetic; the
    full tape is never clamped when only a panel's wallets are needed.
    ``naked_share`` is null when the wallet has no priced sell, and no other
    field is ever imputed.  A wallet with any unpriced sell also has a null
    share: its sold notional is incomplete, so a priced ratio would be a lower
    bound masquerading as the registered share.
    """

    _require_columns(events, EVENT_COLUMNS, what="wallet events")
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
            pl.col("_unpriced_sell").sum().cast(pl.Int64).alias(
                "unpriced_sell_fills"
            ),
            pl.len().cast(pl.Int64).alias("n_fills"),
        )
        .with_columns(
            pl.when(
                pl.col("sell_notional_usd").is_not_null()
                & (pl.col("sell_notional_usd") > 0)
                & (pl.col("unpriced_sell_fills") == 0)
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
    """Per-fill naked tokens and USD, strictly causal within each clamp group.

    Each row's ``naked_usd`` depends only on fills at or before it in the clamp
    order, and ``cum_naked_usd`` is that row's running total **per
    ``(wallet, condition_id, token_symbol)`` group** -- a naked sell in one
    market never marks a fill in another market uncovered.  A group with an
    unknown-priced naked sell keeps a null cumulative figure from that fill
    onward: unknown is not zero.  The output is sorted by
    ``(wallet, condition_id, token_symbol, timestamp, log_index[, tie-break])``
    so the causality is visible without re-deriving the order.
    """

    _require_columns(events, EVENT_COLUMNS, what="wallet events")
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

    group = list(_CLAMP_GROUP)
    fills = (
        _clamped_events(restricted)
        .with_columns(
            pl.col("_naked_usd").is_null().cast(pl.Int64).alias("_unknown_naked")
        )
        .with_columns(
            pl.col("_naked_usd")
            .fill_null(0.0)
            .cum_sum()
            .over(group)
            .alias("_cum_known"),
            pl.col("_unknown_naked")
            .cum_sum()
            .over(group)
            .alias("_unknown_seen"),
        )
        .with_columns(
            pl.when(pl.col("_unknown_seen") > 0)
            .then(pl.lit(None, dtype=pl.Float64))
            .otherwise(pl.col("_cum_known"))
            .alias("cum_naked_usd"),
        )
        .with_columns(
            pl.col("_wallet_key").alias("wallet"),
            pl.col("_naked_tokens").alias("naked_tokens"),
            pl.col("_naked_usd").alias("naked_usd"),
        )
    )
    tie_break = _order_tie_break(fills.columns)
    order = ["wallet", "condition_id", "token_symbol", "timestamp", "log_index"]
    if tie_break is not None:
        order.append(tie_break)
    return fills.sort(order).select(*FILL_COVERAGE_COLUMNS)


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------


def bucket_label(naked_share: float | None) -> str:
    """Fixed pre-registered bucket for one share; never tuned.

    ``None`` is ``not_applicable``: a wallet with no priced sell has no share
    and is never coerced to clean.  Non-positive values are ``clean`` (a share
    cannot be negative, so a negative is floating-point noise on a clean
    wallet).  Non-finite values are ``unknown``; a share above 1 lands in
    ``naked`` rather than being clamped silently, because the bucket bounds
    are fixed and the caller counts the defect.
    """

    if naked_share is None:
        return NOT_APPLICABLE_BUCKET
    value = float(naked_share)
    if not math.isfinite(value):
        return UNKNOWN_BUCKET
    if value <= 0.0:
        return "clean"
    if value <= 0.05:
        return "near_clean"
    if value <= 0.2:
        return "partial"
    return "naked"


def _bucket_expr() -> pl.Expr:
    share = pl.col("naked_share")
    return (
        pl.when(share.is_null())
        .then(pl.lit(NOT_APPLICABLE_BUCKET, dtype=pl.Utf8))
        .when(share.is_nan() | share.is_infinite())
        .then(pl.lit(UNKNOWN_BUCKET, dtype=pl.Utf8))
        .when(share <= 0.0)
        .then(pl.lit("clean", dtype=pl.Utf8))
        .when(share <= 0.05)
        .then(pl.lit("near_clean", dtype=pl.Utf8))
        .when(share <= 0.2)
        .then(pl.lit("partial", dtype=pl.Utf8))
        .otherwise(pl.lit("naked", dtype=pl.Utf8))
    )


def tie_break_column(columns: Iterable[str]) -> str | None:
    """Public alias of the tape clamp's tie-break precedence, or ``None``."""

    return _order_tie_break(columns)


def attach_buckets(panel: pl.DataFrame, coverage: pl.DataFrame) -> pl.DataFrame:
    """Join wallet coverage onto panel fills without changing the row count.

    Adds ``naked_share`` (null when the wallet has no priced sell),
    ``wallet_bucket`` (``not_applicable`` for a null share, ``unknown`` for a
    missing coverage row -- missing is not clean) and ``wallet_covered`` (true
    only when the wallet share is exactly zero).  The row-level ``row_covered``
    flag is a separate question and is never written here.
    """

    _require_columns(panel, ("wallet",), what="panel")
    _require_columns(coverage, ("wallet", "naked_share"), what="coverage")
    if coverage["wallet"].n_unique() != coverage.height:
        raise ValueError("coverage frame has more than one row per wallet")

    lookup = coverage.select(
        _wallet_key().alias("_wallet_key"),
        pl.col("naked_share").cast(pl.Float64),
        pl.lit(True).alias("_has_coverage"),
    )
    joined = (
        panel.with_columns(_wallet_key().alias("_wallet_key"))
        .join(lookup, on="_wallet_key", how="left", maintain_order="left")
        .drop("_wallet_key")
    )
    if joined.height != panel.height:
        raise ValueError("coverage join changed the panel row count")
    return joined.with_columns(
        pl.when(pl.col("_has_coverage").is_null())
        .then(pl.lit(UNKNOWN_BUCKET, dtype=pl.Utf8))
        .otherwise(_bucket_expr())
        .alias("wallet_bucket"),
        (
            pl.col("naked_share").is_not_null()
            & (pl.col("naked_share") == 0.0)
        ).alias("wallet_covered"),
    ).drop("_has_coverage")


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
        ("wallet_bucket", "role", "wallet", "cost_usd", *markout_columns),
        what="panel with buckets",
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
                (pl.col("wallet_bucket") == bucket) & (pl.col("role") == role)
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


def wallet_bucket_counts(
    panel_with_buckets: pl.DataFrame,
) -> pl.DataFrame:
    """Wallet and fill counts for every label, including the non-bucket rows.

    ``clean``/``near_clean``/``partial``/``naked`` are the registered wallet
    buckets; ``not_applicable`` carries the wallets with no priced sell (their
    fill count is reported but they contribute no fill to the registered
    markout table) and ``unknown`` carries panel wallets with no coverage row.
    The priced bucket counts reconcile with the priced-sell wallet count.
    """

    _require_columns(
        panel_with_buckets,
        ("wallet_bucket", "wallet", "markout_bp_30s"),
        what="panel with buckets",
    )
    schema = {
        "bucket": pl.Utf8,
        "n_wallets": pl.Int64,
        "n_fills": pl.Int64,
        "n_markout_bp_30s": pl.Int64,
    }
    rows: list[dict[str, object]] = []
    labels = (*BUCKET_LABELS, NOT_APPLICABLE_BUCKET, UNKNOWN_BUCKET)
    for bucket in labels:
        cell = panel_with_buckets.filter(pl.col("wallet_bucket") == bucket)
        rows.append(
            {
                "bucket": bucket,
                "n_wallets": int(cell["wallet"].n_unique()),
                "n_fills": int(cell.height),
                "n_markout_bp_30s": int(
                    cell["markout_bp_30s"].is_not_null().sum()
                ),
            }
        )
    return pl.DataFrame(rows, schema=schema)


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
