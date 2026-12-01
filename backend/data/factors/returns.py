"""Wallet-month realised returns, pairwise correlation and allocation weights.

Trader-level allocation (``docs/top-trader-factor-model-plan.md`` section 4)
needs a return series per wallet and month before it can size anything.  This
module builds exactly that from the shared wallet-event contract
(``tape.extract_wallet_events``): one row per observed ``(wallet, month)``, the
pairwise correlation of those series, a concentration measure, three allocation
schemes and the resulting portfolio return series.

Accounting conventions (they mirror ``compute._market_table`` and
``leaderboards._aggregate``, so a wallet's monthly figure reconciles with the
panel):

* A fill's **notional** is its ``usd_amount`` (unsigned USD traded).
* A condition's **realised PnL** is ``sum(net_tokens * token_settlement) -
  sum(net_cash)`` over its token legs, with the sequential position clamp of
  ``compute._clamped_token_flows`` (a sell larger than the tokens held only
  reduces the position to zero; no naked short is ever priced).
* A condition's **notional travels with its PnL**: both are booked in the month
  the outcome becomes **knowable**, the later of the condition's ``resolved_ts``
  month and its last fill month.  This is the ``leaderboards._aggregate``
  convention, which rolls ``condition_stats`` -- notional *and* PnL summed per
  condition -- into the ``resolved_ts`` month, so a wallet's monthly figure
  reconciles with the panel.  A condition filled in January and resolved in
  February contributes its whole notional and its PnL to February, never a
  notional to one month and a PnL to another: split attribution would leave
  ``roi`` undefined in both months.  It is counted once, in the later month, so
  no look-ahead leaks into the earlier one.  The gate ``resolved_ts <=
  month_end`` is applied explicitly; it can only fail for malformed input (a
  fill after its own resolution).
* The fills of a condition that never settles in the frame stay with their own
  fill month: they were traded, but nothing about them is knowable yet, so that
  month carries notional and a null ``pnl_usd``.
* A month with no settled condition has ``pnl_usd = null``, never ``0``: an
  unrealised month is not a flat month.
* ``roi = pnl_usd / notional_usd`` and is null when the month's notional is
  zero, because a ratio with no denominator has no value.

``month`` is the ISO ``YYYY-MM`` string of the UTC calendar month; it sorts
chronologically as text and survives JSON unchanged.

Everything here is pure Polars plus the standard library: no wall clock, no
network, no randomness, and no dependence on row order beyond an explicit sort.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Any

import polars as pl

__all__ = [
    "allocation_weights",
    "concentration_hhi",
    "portfolio_month_returns",
    "wallet_correlation",
    "wallet_month_returns",
]

_MONTH_FORMAT = "%Y-%m"
_SCHEMES = ("equal", "inverse_vol", "capped_rank")
_HHI_KEYS = ("wallet", "month")
_WEIGHT_ACCEPT_TOLERANCE = 1e-6
_MAX_REDISTRIBUTION_ITERATIONS = 100

# Event columns the monthly return matrix cannot be derived without.
_EVENT_COLUMNS = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "usd_amount",
    "signed_tokens",
    "cost_usd",
    "token_settlement",
    "resolved_ts",
)

_RETURN_COLUMNS = ("wallet", "month", "roi")

_RETURNS_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "month": pl.Utf8,
    "notional_usd": pl.Float64,
    "pnl_usd": pl.Float64,
    "roi": pl.Float64,
    "n_conditions": pl.Int64,
}

_CORRELATION_SCHEMA: dict[str, pl.DataType] = {
    "wallet_a": pl.Utf8,
    "wallet_b": pl.Utf8,
    "corr": pl.Float64,
    "n_overlap_months": pl.Int64,
}

_PORTFOLIO_SCHEMA: dict[str, pl.DataType] = {
    "month": pl.Utf8,
    "portfolio_roi": pl.Float64,
    "missing_weight": pl.Float64,
    "n_wallets_active": pl.Int64,
}


# ---------------------------------------------------------------------------
# Frame helpers
# ---------------------------------------------------------------------------


def _require_columns(
    frame: pl.DataFrame, columns: Iterable[str], name: str
) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} is missing required columns: {sorted(missing)}")


def _empty(schema: dict[str, pl.DataType]) -> pl.DataFrame:
    return pl.DataFrame(schema=schema)


def _as_frame(frame: pl.DataFrame | Iterable[dict[str, Any]], name: str) -> pl.DataFrame:
    if isinstance(frame, pl.DataFrame):
        return frame
    try:
        return pl.DataFrame(list(frame))
    except TypeError as exc:  # pragma: no cover - defensive
        raise ValueError(f"{name} is not a Polars DataFrame") from exc


def _epoch_seconds(frame: pl.DataFrame, column: str) -> pl.DataFrame:
    """Coerce a timestamp column to integer epoch seconds (UTC).

    A naive ``pl.Datetime`` column is a bug and is rejected, matching
    :mod:`backend.data.microstructure.imbalance`; a date or an explicit
    timezone string is unambiguous and accepted.
    """
    dtype = frame.schema[column]
    if dtype in (pl.Int64, pl.Int32, pl.UInt32, pl.UInt64):
        return frame.with_columns(pl.col(column).cast(pl.Int64).alias(column))
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone is None:
            raise ValueError(
                f"{column} is naive; all timestamps must be UTC-aware"
            )
        return frame.with_columns(
            pl.col(column).dt.epoch("s").cast(pl.Int64).alias(column)
        )
    if dtype == pl.Date:
        return frame.with_columns(
            pl.col(column)
            .cast(pl.Datetime("us"))
            .dt.epoch("s")
            .cast(pl.Int64)
            .alias(column)
        )
    if dtype in (pl.Float32, pl.Float64):
        return frame.with_columns(
            pl.col(column).cast(pl.Int64, strict=False).alias(column)
        )
    if dtype == pl.Utf8:
        return frame.with_columns(
            pl.col(column)
            .str.to_datetime(time_unit="us", time_zone="UTC", strict=False)
            .dt.epoch("s")
            .cast(pl.Int64)
            .alias(column)
        )
    raise ValueError(f"{column} has unsupported dtype {dtype!r}; epoch seconds required")


def _month_index(expr: pl.Expr) -> pl.Expr:
    moment = pl.from_epoch(expr, time_unit="s")
    return (moment.dt.year() * 12 + moment.dt.month() - 1).cast(pl.Int64)


def _month_label(expr: pl.Expr) -> pl.Expr:
    return pl.from_epoch(expr, time_unit="s").dt.strftime(_MONTH_FORMAT)


def _month_end(expr: pl.Expr) -> pl.Expr:
    """Epoch second of the last instant of the month containing ``expr``."""
    moment = pl.from_epoch(expr, time_unit="s")
    return moment.dt.truncate("1mo").dt.offset_by("1mo").dt.epoch("s") - 1


# ---------------------------------------------------------------------------
# Wallet-month return matrix
# ---------------------------------------------------------------------------


def _clamped_flows(events: pl.DataFrame) -> pl.DataFrame:
    """Sequential position clamp per ``(wallet, condition, token)``.

    Identical in effect to :func:`backend.data.factors.compute._clamped_token_flows`:
    a reflecting barrier at zero means a sell larger than the tokens already
    held only reduces the position to zero, so no naked-short profit is priced.
    """
    group = ["wallet", "condition_id", "token_symbol"]
    ordered = events.with_columns(pl.int_range(pl.len()).alias("_seq")).sort(
        group + ["timestamp", "_seq"], maintain_order=True
    )
    quantity = pl.col("signed_tokens").fill_null(0.0)
    cumulative = quantity.cum_sum().over(group)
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


def _condition_pnl(flows: pl.DataFrame) -> pl.DataFrame:
    """One row per ``(wallet, condition)`` with its realised PnL when settled.

    ``pnl`` is null unless every token leg of the condition has a settlement:
    a partially priced market is not a realised result.
    """
    legs = flows.group_by(["wallet", "condition_id", "token_symbol"]).agg(
        pl.col("_effective_tokens").sum().alias("_net_tokens"),
        pl.col("_effective_cost").sum().alias("_net_cash"),
        pl.col("token_settlement").max().alias("_settlement"),
    )
    legs = legs.with_columns(
        pl.when(pl.col("_settlement").is_not_null())
        .then(pl.col("_net_tokens") * pl.col("_settlement") - pl.col("_net_cash"))
        .otherwise(None)
        .alias("_pnl")
    )
    return legs.group_by(["wallet", "condition_id"]).agg(
        pl.col("_pnl").sum().alias("pnl_usd"),
        pl.col("_pnl").null_count().alias("_missing_pnl"),
    ).with_columns(
        pl.when(pl.col("_missing_pnl") == 0)
        .then(pl.col("pnl_usd"))
        .otherwise(None)
        .alias("pnl_usd")
    )


def wallet_month_returns(
    events: pl.DataFrame, *, min_notional_usd: float = 0.0
) -> pl.DataFrame:
    """Long-form realised return per ``(wallet, month)``.

    Parameters
    ----------
    events:
        The shared wallet-event frame: one row per wallet fill, with
        ``wallet, condition_id, token_symbol, side``, ``timestamp`` (epoch
        seconds, a UTC-aware datetime or a date string), ``usd_amount``,
        ``signed_tokens``, ``cost_usd``, ``token_settlement`` and
        ``resolved_ts``.  A naive datetime is a bug and raises ``ValueError``.
    min_notional_usd:
        Drop wallet-months whose traded notional is below this threshold.  The
        default of ``0.0`` keeps every row; a positive threshold also drops a
        month whose only booked condition carried no notional at all.

    Returns
    -------
    A frame with ``wallet, month, notional_usd, pnl_usd, roi, n_conditions``,
    one row per observed ``(wallet, month)``, sorted by ``wallet`` then
    ``month``.  A month appears when the wallet filled a condition that is
    still unsettled anywhere in the window, or when a condition it held became
    knowable in it; a month whose only fills belong to conditions booked later
    has nothing left to report.  A condition's notional and PnL are booked
    together, in the month the outcome became knowable, so a cross-month trade
    has one defined ``roi`` instead of two undefined ones.  ``pnl_usd`` is null
    when nothing settled for that wallet by that month's end, and ``roi`` is
    null when the month carries no notional.
    ``n_conditions`` counts the conditions the wallet traded or had booked in
    the month.
    """
    if not math.isfinite(min_notional_usd):
        raise ValueError("min_notional_usd must be finite")

    frame = _as_frame(events, "events")
    _require_columns(frame, _EVENT_COLUMNS, "events")
    if frame.height == 0:
        return _empty(_RETURNS_SCHEMA)

    frame = _epoch_seconds(frame, "timestamp")
    frame = _epoch_seconds(frame, "resolved_ts")
    frame = frame.with_columns(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("condition_id").cast(pl.Utf8).alias("condition_id"),
        pl.col("usd_amount").cast(pl.Float64, strict=False).fill_null(0.0),
        pl.col("signed_tokens").cast(pl.Float64, strict=False),
        pl.col("cost_usd").cast(pl.Float64, strict=False),
        pl.col("token_settlement").cast(pl.Float64, strict=False),
    )
    if frame["timestamp"].null_count():
        raise ValueError("events contains rows with a null timestamp")

    flows = _clamped_flows(frame)
    conditions = _condition_pnl(flows)

    last_fill = flows.group_by(["wallet", "condition_id"]).agg(
        pl.col("timestamp").max().alias("_last_fill_ts"),
        pl.col("resolved_ts").max().alias("_resolved_ts"),
        pl.col("usd_amount").sum().alias("_notional_usd"),
    )
    conditions = conditions.join(
        last_fill, on=["wallet", "condition_id"], how="left"
    ).with_columns(
        pl.max_horizontal(pl.col("_resolved_ts"), pl.col("_last_fill_ts")).alias(
            "_book_ts"
        )
    )

    booked = (
        conditions.filter(
            pl.col("pnl_usd").is_not_null()
            & pl.col("_resolved_ts").is_not_null()
            & pl.col("_book_ts").is_not_null()
        )
        .with_columns(
            _month_index(pl.col("_book_ts")).alias("_month_idx"),
            _month_label(pl.col("_book_ts")).alias("month"),
        )
        # No look-ahead: an outcome known after the month end never enters it.
        .filter(pl.col("_resolved_ts") <= _month_end(pl.col("_book_ts")))
        .select(
            "wallet",
            "condition_id",
            "_month_idx",
            "month",
            pl.col("_notional_usd").alias("notional_usd"),
            "pnl_usd",
        )
    )

    fills = frame.with_columns(
        _month_index(pl.col("timestamp")).alias("_month_idx"),
        _month_label(pl.col("timestamp")).alias("month"),
    )

    keys = ["wallet", "_month_idx", "month"]

    # A booked condition's notional was moved to its booking month above, so
    # only the fills of still-unsettled conditions stay with the fill month.
    open_fills = (
        fills.join(
            booked.select("wallet", "condition_id"),
            on=["wallet", "condition_id"],
            how="anti",
        )
        .group_by(keys)
        .agg(pl.col("usd_amount").sum().alias("notional_usd"))
    )
    booked_rows = booked.group_by(keys).agg(
        pl.col("notional_usd").sum().alias("notional_usd"),
        pl.col("pnl_usd").sum().alias("pnl_usd"),
    )

    observed = pl.concat(
        [
            fills.select(
                "wallet",
                "_month_idx",
                "month",
                pl.col("condition_id").alias("_condition_id"),
            ),
            booked.select(
                "wallet",
                "_month_idx",
                "month",
                pl.col("condition_id").alias("_condition_id"),
            ),
        ]
    ).unique()
    observed_rows = observed.group_by(keys).agg(
        pl.len().cast(pl.Int64).alias("n_conditions")
    )

    rows = (
        booked_rows.join(
            open_fills, on=keys, how="full", coalesce=True, suffix="_open"
        )
        .with_columns(
            (
                pl.col("notional_usd").fill_null(0.0)
                + pl.col("notional_usd_open").fill_null(0.0)
            ).alias("notional_usd")
        )
        .drop("notional_usd_open")
        .join(observed_rows, on=keys, how="left")
        .with_columns(pl.col("n_conditions").fill_null(0).cast(pl.Int64))
    )
    rows = rows.with_columns(
        pl.when((pl.col("notional_usd") > 0.0) & pl.col("pnl_usd").is_not_null())
        .then(pl.col("pnl_usd") / pl.col("notional_usd"))
        .otherwise(None)
        .alias("roi")
    )
    if min_notional_usd > 0.0:
        rows = rows.filter(pl.col("notional_usd") >= min_notional_usd)

    return rows.select(
        "wallet", "month", "notional_usd", "pnl_usd", "roi", "n_conditions"
    ).sort(["wallet", "month"])


# ---------------------------------------------------------------------------
# Pairwise correlation
# ---------------------------------------------------------------------------


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Pearson product-moment correlation; ``None`` when undefined."""
    n = len(xs)
    if n < 2:
        return None
    mean_x = math.fsum(xs) / n
    mean_y = math.fsum(ys) / n
    cov = math.fsum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    var_x = math.fsum((x - mean_x) ** 2 for x in xs)
    var_y = math.fsum((y - mean_y) ** 2 for y in ys)
    if var_x <= 0.0 or var_y <= 0.0:
        return None
    value = cov / math.sqrt(var_x * var_y)
    return max(-1.0, min(1.0, value))


def wallet_correlation(
    returns: pl.DataFrame, *, min_overlap_months: int = 3
) -> pl.DataFrame:
    """Pairwise Pearson correlation of the wallet-month return series.

    ``returns`` is the output of :func:`wallet_month_returns` (or any frame with
    ``wallet, month, roi``).  Every unordered wallet pair is reported once, with
    ``wallet_a < wallet_b``; ``corr`` is computed over the months both wallets
    have a non-null ``roi`` and is null when that overlap is shorter than
    ``min_overlap_months`` or when either series has zero variance over it (a
    wallet with an identical return every month is correlated with nobody in a
    meaningful sense).  ``n_overlap_months`` always reports the actual overlap,
    so a null ``corr`` is never mistaken for a missing pair.

    Two wallets that trade the same markets have correlated returns by
    construction; that is exactly what this matrix is for.
    """
    if min_overlap_months < 1:
        raise ValueError("min_overlap_months must be at least 1")

    frame = _as_frame(returns, "returns")
    _require_columns(frame, _RETURN_COLUMNS, "returns")
    if frame.height == 0:
        return _empty(_CORRELATION_SCHEMA)

    frame = frame.select(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("month").cast(pl.Utf8).alias("month"),
        pl.col("roi").cast(pl.Float64, strict=False).alias("roi"),
    )
    if frame.select(pl.struct("wallet", "month").n_unique()).item() != frame.height:
        raise ValueError("returns must hold one row per (wallet, month)")

    wide = frame.pivot(
        index="month", on="wallet", values="roi", aggregate_function="first"
    ).sort("month")
    wallets = sorted(wide.columns[1:])
    series: dict[str, list[float | None]] = {
        wallet: wide[wallet].to_list() for wallet in wallets
    }

    rows: list[dict[str, Any]] = []
    for i, wallet_a in enumerate(wallets):
        values_a = series[wallet_a]
        for wallet_b in wallets[i + 1 :]:
            values_b = series[wallet_b]
            xs: list[float] = []
            ys: list[float] = []
            for left, right in zip(values_a, values_b):
                if left is not None and right is not None:
                    xs.append(float(left))
                    ys.append(float(right))
            overlap = len(xs)
            rows.append(
                {
                    "wallet_a": wallet_a,
                    "wallet_b": wallet_b,
                    "corr": (
                        _pearson(xs, ys)
                        if overlap >= min_overlap_months
                        else None
                    ),
                    "n_overlap_months": overlap,
                }
            )

    return pl.DataFrame(rows, schema=_CORRELATION_SCHEMA)


# ---------------------------------------------------------------------------
# Concentration
# ---------------------------------------------------------------------------


def concentration_hhi(returns: pl.DataFrame, *, by: str = "wallet") -> dict[str, float]:
    """Herfindahl-Hirschman index of realised PnL contribution.

    ``by="wallet"`` measures how much of the universe's result a single wallet
    produced; ``by="month"`` measures how much of it a single month produced.
    Shares are taken on the **absolute** PnL of each group, so the index stays
    defined for a loss-making universe and always lies in ``[1 / n, 1]``.

    Returns ``hhi`` (the sum of squared shares), ``n_groups`` (groups with at
    least one settled month) and ``top_share`` (the largest share).  An empty
    frame, no settled group, or a universe whose PnL is exactly zero raises
    ``ValueError``: there is no concentration to report, and a fabricated
    ``0.0`` would read as perfect diversification.
    """
    if by not in _HHI_KEYS:
        raise ValueError(f"by must be one of {_HHI_KEYS}, got {by!r}")

    frame = _as_frame(returns, "returns")
    _require_columns(frame, ("wallet", "month", "pnl_usd"), "returns")
    if frame.height == 0:
        raise ValueError("returns is empty: no PnL to measure concentration for")

    frame = frame.with_columns(
        pl.col("pnl_usd").cast(pl.Float64, strict=False).alias("pnl_usd")
    )
    grouped = (
        frame.drop_nulls("pnl_usd")
        .group_by(by)
        .agg(pl.col("pnl_usd").sum().alias("_pnl"))
    )
    if grouped.height == 0:
        raise ValueError(
            "no settled PnL in returns: concentration is undefined until a market resolves"
        )

    magnitude = grouped["_pnl"].abs()
    total = float(magnitude.sum())
    if not math.isfinite(total) or total <= 0.0:
        raise ValueError("total PnL magnitude is zero: concentration is undefined")

    shares = [float(value) / total for value in magnitude.to_list()]
    return {
        "hhi": math.fsum(share * share for share in shares),
        "n_groups": float(len(shares)),
        "top_share": max(shares),
    }


# ---------------------------------------------------------------------------
# Allocation
# ---------------------------------------------------------------------------


def _sample_std(values: Sequence[float]) -> float | None:
    n = len(values)
    if n < 2:
        return None
    mean = math.fsum(values) / n
    variance = math.fsum((value - mean) ** 2 for value in values) / (n - 1)
    if variance <= 0.0 or not math.isfinite(variance):
        return None
    return math.sqrt(variance)


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        raise ValueError("median of an empty sequence")
    middle = n // 2
    if n % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _ranked_universe(returns: pl.DataFrame, top_n: int | None) -> pl.DataFrame:
    """Wallets ranked by cumulative realised PnL, descending, nulls last."""
    ranked = returns.with_columns(
        pl.col("pnl_usd").cast(pl.Float64, strict=False).alias("pnl_usd"),
        pl.col("roi").cast(pl.Float64, strict=False).alias("roi"),
    ).group_by("wallet").agg(
        pl.when(pl.col("pnl_usd").is_not_null().any())
        .then(pl.col("pnl_usd").sum())
        .otherwise(None)
        .alias("cum_pnl_usd"),
        pl.col("roi").drop_nulls().alias("roi_values"),
    )
    ranked = ranked.sort(
        ["cum_pnl_usd", "wallet"], descending=[True, False], nulls_last=True
    )
    if top_n is not None:
        if top_n < 1:
            raise ValueError("top_n must be a positive integer when given")
        ranked = ranked.head(top_n)
    return ranked


def _capped_rank_weights(n: int, max_weight: float) -> list[float]:
    """``1/sqrt(rank)`` weights clipped at ``max_weight`` with redistribution.

    The excess above the cap is spread proportionally over the unclipped
    wallets; the loop repeats until no weight breaches the cap (a clipped set
    only grows, so this terminates in at most ``n`` rounds and is deterministic
    for a fixed rank order).
    """
    if n * max_weight < 1.0 - 1e-12:
        raise ValueError(
            f"max_weight={max_weight} is infeasible for {n} wallets: "
            f"n * max_weight must be at least 1"
        )
    raw = [1.0 / math.sqrt(rank) for rank in range(1, n + 1)]
    total = math.fsum(raw)
    weights = [value / total for value in raw]

    clipped: set[int] = set()
    for _ in range(_MAX_REDISTRIBUTION_ITERATIONS):
        newly = [
            index
            for index, weight in enumerate(weights)
            if index not in clipped and weight > max_weight + 1e-15
        ]
        if not newly:
            break
        clipped.update(newly)
        for index in clipped:
            weights[index] = max_weight
        excess = 1.0 - max_weight * len(clipped)
        free = [index for index in range(n) if index not in clipped]
        free_total = math.fsum(weights[index] for index in free)
        if not free or free_total <= 0.0 or excess < 0.0:
            raise ValueError("capped rank redistribution has no feasible fixed point")
        for index in free:
            weights[index] = weights[index] * excess / free_total
    else:  # pragma: no cover - the clipped set is monotone, so this is unreachable
        raise ValueError("capped rank redistribution did not converge")

    if any(weight > max_weight + 1e-12 for weight in weights):
        raise ValueError("capped rank redistribution left a weight above max_weight")
    return weights


def allocation_weights(
    returns: pl.DataFrame,
    *,
    scheme: str,
    top_n: int | None = None,
    max_weight: float = 0.15,
) -> pl.DataFrame:
    """Allocation weights over the wallets ranked by cumulative PnL.

    The universe is every wallet in ``returns`` ordered by cumulative
    ``pnl_usd`` descending (wallets with no settled month rank last, by wallet
    id); ``top_n`` truncates it.  Schemes:

    ``equal``
        1 / n for every wallet.
    ``inverse_vol``
        ``1 / sigma(roi)`` with ``sigma`` the sample standard deviation of the
        wallet's non-null monthly ROI, renormalised over the universe.  A
        wallet with fewer than two ROI months, or zero volatility, has no
        inverse volatility; it receives the **median inverse-volatility score**
        of the wallets that do (``1.0`` when none does), and the whole vector is
        renormalised, so those wallets end up sharing the median weight.
    ``capped_rank``
        ``w_i ∝ 1/sqrt(rank_i)`` with ``rank_i`` the position in the PnL
        ranking (1 = best), clipped at ``max_weight`` and the excess
        redistributed proportionally over the unclipped wallets until a fixed
        point (deterministic, at most 100 rounds).  ``n * max_weight`` must be
        at least 1, otherwise the cap cannot be honoured and the call raises.

    Returns ``wallet, weight`` in ranking order; weights sum to 1.0 within
    1e-9.  An empty universe or an unknown scheme raises ``ValueError``.
    """
    if scheme not in _SCHEMES:
        raise ValueError(f"scheme must be one of {_SCHEMES}, got {scheme!r}")
    if not math.isfinite(max_weight) or max_weight <= 0.0 or max_weight > 1.0:
        raise ValueError("max_weight must be in (0, 1]")

    frame = _as_frame(returns, "returns")
    _require_columns(frame, ("wallet", "month", "pnl_usd", "roi"), "returns")
    if frame.height == 0:
        raise ValueError("returns is empty: no universe to allocate over")

    universe = _ranked_universe(frame, top_n)
    n = universe.height
    if n == 0:
        raise ValueError("returns is empty: no universe to allocate over")

    if scheme == "equal":
        weights = [1.0 / n] * n
    elif scheme == "inverse_vol":
        scores: list[float | None] = []
        for values in universe["roi_values"].to_list():
            sigma = _sample_std([float(value) for value in values])
            scores.append(None if sigma is None else 1.0 / sigma)
        defined = [score for score in scores if score is not None and math.isfinite(score)]
        fallback = _median(defined) if defined else 1.0
        resolved = [
            fallback if score is None or not math.isfinite(score) else score
            for score in scores
        ]
        total = math.fsum(resolved)
        if total <= 0.0:
            raise ValueError("inverse volatility scores sum to zero")
        weights = [score / total for score in resolved]
    else:
        weights = _capped_rank_weights(n, max_weight)

    total = math.fsum(weights)
    if total <= 0.0 or not math.isfinite(total):
        raise ValueError("allocation weights are degenerate")
    weights = [weight / total for weight in weights]

    return pl.DataFrame(
        {
            "wallet": universe["wallet"].to_list(),
            "weight": weights,
        },
        schema={"wallet": pl.Utf8, "weight": pl.Float64},
    )


# ---------------------------------------------------------------------------
# Portfolio return series
# ---------------------------------------------------------------------------


def _validated_weights(weights: pl.DataFrame) -> pl.DataFrame:
    frame = _as_frame(weights, "weights")
    _require_columns(frame, ("wallet", "weight"), "weights")
    if frame.height == 0:
        raise ValueError("weights is empty: a portfolio needs at least one wallet")

    frame = frame.select(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("weight").cast(pl.Float64, strict=False).alias("weight"),
    )
    if frame["weight"].null_count():
        raise ValueError("weights contains a null weight")
    if frame["wallet"].n_unique() != frame.height:
        raise ValueError("weights contains a duplicated wallet")
    values = frame["weight"].to_list()
    if any(not math.isfinite(value) or value < 0.0 for value in values):
        raise ValueError("weights must be finite and non-negative")
    total = math.fsum(values)
    if abs(total - 1.0) > _WEIGHT_ACCEPT_TOLERANCE:
        raise ValueError(f"weights sum to {total!r}, not 1")
    return frame


def portfolio_month_returns(
    returns: pl.DataFrame, weights: pl.DataFrame
) -> pl.DataFrame:
    """Monthly return of a fixed-weight portfolio of wallets.

    For each month observed in ``returns``: ``portfolio_roi`` is the
    weight-average of the wallet ROIs that are defined that month (null when no
    held wallet has a return), ``missing_weight`` is the total weight of the
    held wallets with no row or a null ROI that month -- parked, never
    redistributed across the others -- and ``n_wallets_active`` counts the
    wallets that contributed.  Wallets in ``returns`` but not in ``weights``
    are ignored; weights must be non-negative and sum to 1.
    """
    frame = _as_frame(returns, "returns")
    _require_columns(frame, _RETURN_COLUMNS, "returns")
    held = _validated_weights(weights)

    if frame.height == 0:
        return _empty(_PORTFOLIO_SCHEMA)

    frame = frame.select(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("month").cast(pl.Utf8).alias("month"),
        pl.col("roi").cast(pl.Float64, strict=False).alias("roi"),
    )
    if frame.select(pl.struct("wallet", "month").n_unique()).item() != frame.height:
        raise ValueError("returns must hold one row per (wallet, month)")
    months = frame["month"].unique().sort()

    grid = months.to_frame("month").join(held, how="cross").join(
        frame, on=["wallet", "month"], how="left"
    )
    grid = grid.with_columns(
        (pl.col("weight") * pl.col("roi")).alias("_weighted_roi")
    )

    grouped = grid.group_by("month").agg(
        pl.when(pl.col("roi").is_not_null().any())
        .then(
            pl.col("_weighted_roi")
            .filter(pl.col("roi").is_not_null())
            .sum()
        )
        .otherwise(None)
        .alias("portfolio_roi"),
        pl.when(pl.col("roi").is_null())
        .then(pl.col("weight"))
        .otherwise(0.0)
        .sum()
        .alias("missing_weight"),
        pl.col("roi").is_not_null().sum().cast(pl.Int64).alias("n_wallets_active"),
    )

    return grouped.select(
        "month", "portfolio_roi", "missing_weight", "n_wallets_active"
    ).sort("month")
