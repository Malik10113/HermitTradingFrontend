"""Fixed-horizon forward targets for the top-trader snapshot panel.

The current regression expands every snapshot into one observation per fill,
which lets a single whale dominate the sample and answers "how did this fill
end?" rather than "how did this trader do next?".  This module replaces that
target with ONE row per ``(wallet, snapshot)``: given everything known at the
snapshot, how did the wallet's *realised* trading go over the next 7, 30 and 60
days?

Definitions, all derived from the two frames and nothing else:

``forward_net_roi_{h}d``
    Realised PnL of the wallet's fills placed in
    ``(snapshot_ts, snapshot_ts + h days]`` divided by the notional of those
    same fills.  A fill counts only when its round trip is *closed* inside the
    window: a sell that matches held tokens, or a position still held at the
    window end whose market settles inside the window (marked at settlement).
    Null when the window produced no such realised outcome, and null when the
    window is censored; never zero-filled.

``censored_{h}d``
    True when the window end lies beyond the last instant the frame knows about
    (the latest event *or* resolution timestamp): the future is not observed
    yet, so every target for that horizon is null.  A censored horizon is never
    zero-filled.  A market that was traded inside a *fully observed* window but
    has not resolved yet is **not** censoring; it is reported separately by
    ``n_unresolved_{h}d``.

``n_unresolved_{h}d``
    Distinct conditions traded inside the window whose resolution is missing or
    later than the window end: the window is observed, those outcomes are not
    knowable yet.  Null when censored.  It separates "traded but not yet
    knowable" from "no eligible fills at all".

``n_naked_sells_{h}d``
    Sells inside the window that found less inventory than they sold, including
    sells with no inventory at all.  The unmatched tokens are excluded from both
    PnL and notional, so an oversized sell can never book a fabricated profit.
    Null when censored.

``naked_tokens_{h}d`` / ``naked_notional_usd_{h}d``
    The magnitude of those unmatched sells: the token quantity that found no
    inventory and its USD value at the fill price, on the same
    ``quantity * exec_price`` basis the matched exposure uses.  Null when the
    window has no sell at all (nothing to be naked) and null when censored;
    zero when the window sold something and all of it matched.  Nothing is
    fabricated on the buy side to absorb them: Polymarket conversions are not
    in the tape, so a sell may legitimately exceed the mints and buys that are
    recorded.

``naked_share_{h}d``
    ``naked_notional_usd`` over the window's total sell USD (same basis).  Null,
    never ``0.0``, when the window has no sells at all, because "no sells" and
    "every sell matched" are different facts.

``n_fully_naked_sells_{h}d``
    Sells whose position was zero at fill time, so the whole quantity is naked.
    A subset of ``n_naked_sells_{h}d``, which also counts partially matched
    sells.  Null when censored.

``forward_clv_30d``
    Notional-weighted CLV of the 30-day fills, using the ``compute.py``
    convention ``direction * (close_token_price - exec_price)`` with the closing
    price being the last observed pre-kickoff trade.  CLV is a price mark per
    fill and does not depend on position size.

``forward_max_drawdown_30d``
    Largest peak-to-trough fall of the running cumulative realised PnL of the
    window's closed round trips (sell PnL in fill order, then any settlement
    mark at its resolution instant), expressed as a positive fraction of the
    window's notional.  The running peak starts at zero cumulative PnL, so a
    window that only loses money records its loss as drawdown; a path that never
    falls below its peak returns ``0.0``.  Null when censored or when the window
    has no notional to divide by.

``forward_notional_usd_30d`` / ``n_forward_fills_30d``
    The exposure base of the 30-day target: every eligible fill, meaning buys
    and the matched part of sells, so
    ``net_pnl = forward_net_roi_30d * forward_notional_usd_30d`` reconstructs
    the realised PnL.  Null when censored, zero when the window simply traded
    nothing.

Position accounting mirrors ``compute._market_table``.  Fills are replayed per
``(wallet, token)`` in ``(timestamp, row order)`` through the same reflecting
barrier at zero that ``compute._clamped_token_flows`` applies: a sell only
reduces tokens already held and never opens a short.  The position carries an
average cost, so a sell realises ``matched * (exec_price - average_cost)`` and a
position still held at the window end realises
``held * (settlement - average_cost)`` when its market settles inside the
window.  A position opened before the snapshot and closed inside the window
therefore realises its full ``exit - entry`` round trip: the entry price and
cost basis are part of the position state known at snapshot time, so the target
stays point-in-time safe.

Two consequences are deliberate and worth stating:

* a token held at the window end whose market has **no** settlement inside the
  window contributes no realised PnL, but its in-window notional stays in the
  exposure base -- the ROI is diluted by exposure whose outcome is not knowable
  yet, and ``n_unresolved_{h}d`` reports how many conditions that is;
* a token whose whole position predates the snapshot and merely settles inside
  the window contributes nothing: the window measures only the tokens the
  wallet actually traded in it.
"""

from __future__ import annotations

from typing import Any

import polars as pl

# Horizons are frozen for the whole run: a caller that needs another window
# passes it explicitly to the builder instead of editing these constants.
FORWARD_HORIZONS_DAYS: tuple[int, ...] = (7, 30, 60)
# The horizon whose extra diagnosis columns (CLV, drawdown, exposure) exist.
PRIMARY_HORIZON_DAYS = 30

SECONDS_PER_DAY: int = 86_400

_REQUIRED_EVENT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "timestamp",
    "side",
    "exec_price",
    "usd_amount",
)


def build_forward_snapshot_targets(
    panel: pl.DataFrame,
    events: pl.DataFrame,
    *,
    horizons: tuple[int, ...] = FORWARD_HORIZONS_DAYS,
) -> pl.DataFrame:
    """One forward-target row per ``(wallet, snapshot)`` of ``panel``.

    ``panel`` supplies the grid and is passed through untouched: its columns
    survive in their original order and the target columns are appended.  A
    ``as_of_ts`` (epoch seconds) column is added only when the panel carries
    none, because the window bounds are meaningless without it.

    ``events`` is the compact tape frame: at least ``wallet``, ``timestamp``,
    ``side``, ``exec_price`` and ``usd_amount``, plus a settlement and a
    resolution timestamp.  Missing columns raise ``ValueError`` naming them;
    there is no silent fallback to a different source.
    """
    windows = _validated_horizons(horizons)
    epochs = _snapshot_epochs(panel)
    keys = _grid_keys(panel, epochs)

    prepared = _prepared_fills(events)
    # Read the tape's horizon off the whole frame, before the grid filter: a
    # wallet with no forward fills still needs to know how far observation goes.
    last_known = _last_known_ts(prepared)
    # Only the wallets on the grid need a slice: the tape is 15.5M rows and the
    # panel grid a little over a thousand, so the per-wallet leaves stay small.
    grid_wallets = list(dict.fromkeys(wallet for wallet, _ in keys))
    if grid_wallets:
        prepared = prepared.filter(pl.col("wallet").is_in(grid_wallets))
    else:
        prepared = prepared.clear()
    prepared = _with_position_ledger(prepared)
    slices = _wallet_slices(prepared)

    columns: dict[str, list[Any]] = {}
    for horizon in windows:
        columns[f"forward_net_roi_{horizon}d"] = []
        columns[f"censored_{horizon}d"] = []
        columns[f"n_unresolved_{horizon}d"] = []
        columns[f"n_naked_sells_{horizon}d"] = []
        columns[f"naked_tokens_{horizon}d"] = []
        columns[f"naked_notional_usd_{horizon}d"] = []
        columns[f"naked_share_{horizon}d"] = []
        columns[f"n_fully_naked_sells_{horizon}d"] = []
    if PRIMARY_HORIZON_DAYS in windows:
        columns[f"forward_clv_{PRIMARY_HORIZON_DAYS}d"] = []
        columns[f"forward_max_drawdown_{PRIMARY_HORIZON_DAYS}d"] = []
        columns[f"forward_notional_usd_{PRIMARY_HORIZON_DAYS}d"] = []
        columns[f"n_forward_fills_{PRIMARY_HORIZON_DAYS}d"] = []

    for wallet, snapshot_ts in keys:
        wallet_fills = slices.get(wallet)
        for horizon in windows:
            window_end = snapshot_ts + horizon * SECONDS_PER_DAY
            censored = last_known is None or window_end > last_known
            columns[f"censored_{horizon}d"].append(censored)
            window = (
                None
                if censored
                else _window_metrics(
                    wallet_fills,
                    snapshot_ts,
                    window_end,
                    diagnostics=horizon == PRIMARY_HORIZON_DAYS,
                )
            )
            columns[f"forward_net_roi_{horizon}d"].append(
                None if window is None else _window_roi(window)
            )
            # A censored window is unobserved, so every diagnostic for it is
            # null; an observed window always reports its counts.
            columns[f"n_unresolved_{horizon}d"].append(
                None if window is None else window["n_unresolved"]
            )
            columns[f"n_naked_sells_{horizon}d"].append(
                None if window is None else window["n_naked_sells"]
            )
            columns[f"naked_tokens_{horizon}d"].append(
                None if window is None else window["naked_tokens"]
            )
            columns[f"naked_notional_usd_{horizon}d"].append(
                None if window is None else window["naked_notional_usd"]
            )
            columns[f"naked_share_{horizon}d"].append(
                None if window is None else window["naked_share"]
            )
            columns[f"n_fully_naked_sells_{horizon}d"].append(
                None if window is None else window["n_fully_naked_sells"]
            )
            if horizon != PRIMARY_HORIZON_DAYS:
                continue
            columns[f"forward_clv_{PRIMARY_HORIZON_DAYS}d"].append(
                None if window is None else window["clv"]
            )
            columns[f"forward_max_drawdown_{PRIMARY_HORIZON_DAYS}d"].append(
                None if window is None else _path_drawdown(window)
            )
            # Censored means "not observed yet" (null); an observed window that
            # simply traded nothing reports a zero exposure, never a null one.
            columns[f"forward_notional_usd_{PRIMARY_HORIZON_DAYS}d"].append(
                None if window is None else window["notional"]
            )
            columns[f"n_forward_fills_{PRIMARY_HORIZON_DAYS}d"].append(
                None if window is None else window["n_fills"]
            )

    target_frame = _target_columns(columns, windows)
    base = panel
    if "as_of_ts" not in panel.columns:
        base = panel.with_columns(
            pl.Series("as_of_ts", [ts for _, ts in keys], dtype=pl.Int64)
        )
    return base.hstack(target_frame)


def snapshot_target_summary(targets: pl.DataFrame) -> pl.DataFrame:
    """Per-horizon coverage, censoring and null counts of a target frame.

    ``n_rows`` counts every grid row, ``n_usable`` the rows whose window is
    fully observed, and ``n_null_roi`` the *usable* rows that still have no
    realised ROI because nothing qualified inside the window.  Censoring and
    missing trades are therefore reported apart.  Means and medians skip nulls;
    a horizon with no non-null ROI reports null, never zero.

    The artifact's naked-sell magnitude is reported alongside as
    ``naked_notional_usd`` (the horizon's total unmatched sell USD, over the
    *usable* rows) and ``naked_share`` (the mean of those rows' shares).  The
    frame carries no per-row sell notional, so an exact notional-weighted
    ratio cannot be reconstructed here; the row mean is used instead of
    inventing one.  Both are null, never ``0.0``, when no usable row in the
    horizon has a sell at all.
    """
    if targets.height == 0:
        raise ValueError("snapshot_target_summary got an empty target frame")

    rows: list[dict[str, Any]] = []
    for horizon in _summary_horizons(targets):
        roi_column = f"forward_net_roi_{horizon}d"
        censored_column = f"censored_{horizon}d"
        naked_usd_column = f"naked_notional_usd_{horizon}d"
        naked_share_column = f"naked_share_{horizon}d"
        usable = targets.filter(~pl.col(censored_column).fill_null(True))
        values = usable.get_column(roi_column).drop_nulls()
        naked_usd = usable.get_column(naked_usd_column).drop_nulls()
        naked_shares = usable.get_column(naked_share_column).drop_nulls()
        rows.append(
            {
                "horizon_d": horizon,
                "n_rows": targets.height,
                "n_usable": usable.height,
                "n_null_roi": usable.get_column(roi_column).null_count(),
                "mean_roi": float(values.mean()) if values.len() else None,
                "median_roi": float(values.median()) if values.len() else None,
                "naked_notional_usd": (
                    float(naked_usd.sum()) if naked_usd.len() else None
                ),
                "naked_share": (
                    float(naked_shares.mean()) if naked_shares.len() else None
                ),
            }
        )

    return pl.DataFrame(
        rows,
        schema={
            "horizon_d": pl.Int64,
            "n_rows": pl.Int64,
            "n_usable": pl.Int64,
            "n_null_roi": pl.Int64,
            "mean_roi": pl.Float64,
            "median_roi": pl.Float64,
            "naked_notional_usd": pl.Float64,
            "naked_share": pl.Float64,
        },
    ).sort("horizon_d")


# ---------------------------------------------------------------------------
# Grid
# ---------------------------------------------------------------------------


def _validated_horizons(horizons: tuple[int, ...]) -> tuple[int, ...]:
    if not horizons:
        raise ValueError("horizons was empty; pass at least one forward window")
    ordered: list[int] = []
    for horizon in horizons:
        if isinstance(horizon, bool) or not isinstance(horizon, int):
            raise ValueError(f"horizon {horizon!r} is not an integer day count")
        if horizon <= 0:
            raise ValueError(f"horizon {horizon} must be a positive day count")
        if horizon not in ordered:
            ordered.append(horizon)
    return tuple(ordered)


def _grid_keys(
    panel: pl.DataFrame, epochs: pl.Series
) -> list[tuple[str, int]]:
    if "wallet" not in panel.columns:
        raise ValueError("panel has no 'wallet' column to key the snapshots by")
    wallets = panel.get_column("wallet")
    if wallets.null_count():
        raise ValueError("panel has null wallets; the snapshot grid is unusable")
    keys: list[tuple[str, int]] = []
    for wallet, snapshot_ts in zip(
        wallets.to_list(), epochs.to_list(), strict=True
    ):
        keys.append((str(wallet), int(snapshot_ts)))
    return keys


def _snapshot_epochs(panel: pl.DataFrame) -> pl.Series:
    """Epoch-second snapshot moments from either panel convention."""
    if "as_of_ts" in panel.columns:
        column = panel.get_column("as_of_ts")
        if column.dtype != pl.Int64:
            raise ValueError("panel 'as_of_ts' must be Int64 epoch seconds")
        if column.null_count():
            raise ValueError("panel 'as_of_ts' has nulls; snapshots need a time")
        return column

    if "snapshot_utc" not in panel.columns:
        raise ValueError(
            "panel needs an 'as_of_ts' or 'snapshot_utc' column to place each "
            "snapshot in time"
        )
    try:
        parsed = (
            panel.get_column("snapshot_utc")
            .cast(pl.Utf8)
            .str.to_datetime(time_zone="UTC", strict=True)
            .dt.epoch("s")
            .cast(pl.Int64)
        )
    except pl.exceptions.PolarsError as error:  # pragma: no cover - defensive
        raise ValueError(
            f"panel 'snapshot_utc' is not parseable ISO-8601 UTC: {error}"
        ) from error
    if parsed.null_count():
        raise ValueError("panel 'snapshot_utc' has nulls; snapshots need a time")
    return parsed


# ---------------------------------------------------------------------------
# Fills
# ---------------------------------------------------------------------------


def _prepared_fills(events: pl.DataFrame) -> pl.DataFrame:
    """Normalise the tape frame to the columns the position ledger needs.

    ``timestamp`` accepts epoch seconds (any integer width) or a timezone-aware
    ``Datetime``; a naive datetime or any other dtype is rejected by name rather
    than cast to whatever its physical representation happens to be.
    """
    missing = [name for name in _REQUIRED_EVENT_COLUMNS if name not in events.columns]
    if missing:
        raise ValueError(
            "events is missing required column(s): " + ", ".join(missing)
        )

    direction = (
        pl.when(pl.col("side").cast(pl.Utf8).str.to_uppercase() == "SELL")
        .then(-1.0)
        .otherwise(1.0)
    )
    tokens = (
        pl.col("token_amount").cast(pl.Float64).abs()
        if "token_amount" in events.columns
        else (
            pl.col("usd_amount").cast(pl.Float64)
            / pl.col("exec_price").cast(pl.Float64)
        )
    )
    settlement = _settlement_column(events)
    resolved = _resolved_column(events)
    prepared = events.select(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        _epoch_seconds_column(events, "timestamp", "events").alias("timestamp"),
        direction.alias("_dir"),
        pl.col("exec_price").cast(pl.Float64).alias("exec_price"),
        pl.col("usd_amount").cast(pl.Float64).abs().alias("notional"),
        tokens.alias("_tokens"),
        settlement.alias("_settlement"),
        resolved.alias("resolved_ts"),
        _token_key_column(events).alias("_token_key"),
        _condition_key_column(events).alias("_condition_key"),
        _clv_column(events, direction).alias("_clv"),
    )
    return prepared.sort(["_token_key", "timestamp"], maintain_order=True)


def _epoch_seconds_column(frame: pl.DataFrame, name: str, owner: str) -> pl.Expr:
    """Epoch-second ints from an integer column or a tz-aware datetime one."""
    dtype = frame.schema[name]
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone is None:
            raise ValueError(
                f"{owner} '{name}' is a naive datetime; it must be timezone-aware "
                "UTC so the forward windows are unambiguous"
            )
        return pl.col(name).dt.epoch("s").cast(pl.Int64)
    if dtype.is_integer():
        return pl.col(name).cast(pl.Int64)
    raise ValueError(
        f"{owner} '{name}' has dtype {dtype}; expected epoch-second integers or a "
        "timezone-aware Datetime column"
    )


def _token_key_column(events: pl.DataFrame) -> pl.Expr:
    """Per-fill token identity for the position ledger."""
    if "condition_id" in events.columns and "token_symbol" in events.columns:
        return (
            pl.col("condition_id").cast(pl.Utf8)
            + pl.lit("|")
            + pl.col("token_symbol").cast(pl.Utf8)
        )
    for name in ("condition_id", "token_symbol"):
        if name in events.columns:
            return pl.col(name).cast(pl.Utf8)
    return pl.lit("__all__")


def _condition_key_column(events: pl.DataFrame) -> pl.Expr:
    for name in ("condition_id", "token_symbol"):
        if name in events.columns:
            return pl.col(name).cast(pl.Utf8)
    return pl.lit("__all__")


def _settlement_column(events: pl.DataFrame) -> pl.Expr:
    if "token_settlement" in events.columns:
        settlement = pl.col("token_settlement").cast(pl.Float64, strict=False)
        if "yes_settlement" in events.columns:
            fallback = (
                pl.when(pl.col("token_symbol").cast(pl.Utf8) == "YES")
                .then(pl.col("yes_settlement").cast(pl.Float64, strict=False))
                .otherwise(
                    1.0 - pl.col("yes_settlement").cast(pl.Float64, strict=False)
                )
            )
            return pl.coalesce(settlement, fallback)
        return settlement
    if "yes_settlement" in events.columns and "token_symbol" in events.columns:
        yes = pl.col("yes_settlement").cast(pl.Float64, strict=False)
        return (
            pl.when(pl.col("token_symbol").cast(pl.Utf8) == "YES")
            .then(yes)
            .otherwise(1.0 - yes)
        )
    raise ValueError(
        "events is missing a settlement column: expected 'token_settlement' "
        "(or 'yes_settlement' with 'token_symbol')"
    )


def _resolved_column(events: pl.DataFrame) -> pl.Expr:
    if "resolved_ts" in events.columns:
        resolved = (
            _epoch_seconds_column(events, "resolved_ts", "events")
            if isinstance(events.schema["resolved_ts"], pl.Datetime)
            else pl.col("resolved_ts").cast(pl.Int64, strict=False)
        )
        if "resolved_ts_utc" in events.columns:
            return pl.coalesce(
                resolved,
                pl.col("resolved_ts_utc")
                .cast(pl.Datetime(time_unit="us", time_zone="UTC"), strict=False)
                .dt.epoch("s")
                .cast(pl.Int64),
            )
        return resolved
    for alternative in ("resolved_ts_utc", "settled_ts_utc"):
        if alternative in events.columns:
            return (
                pl.col(alternative)
                .cast(pl.Datetime(time_unit="us", time_zone="UTC"), strict=False)
                .dt.epoch("s")
                .cast(pl.Int64)
            )
    raise ValueError(
        "events is missing a resolution timestamp: expected 'resolved_ts' "
        "(or 'resolved_ts_utc' / 'settled_ts_utc')"
    )


def _clv_column(events: pl.DataFrame, direction: pl.Expr) -> pl.Expr:
    """``direction * (close - exec)`` from ``compute.py``, reused when stored."""
    derived: pl.Expr | None = None
    if "close_token_price" in events.columns:
        derived = direction * (
            pl.col("close_token_price").cast(pl.Float64)
            - pl.col("exec_price").cast(pl.Float64)
        )
    if "clv" in events.columns:
        stored = pl.col("clv").cast(pl.Float64, strict=False)
        return stored if derived is None else pl.coalesce(stored, derived)
    return derived if derived is not None else pl.lit(None, dtype=pl.Float64)


def _last_known_ts(prepared: pl.DataFrame) -> int | None:
    """The latest instant the frame can observe: an event or a resolution.

    Read off the whole normalised tape, before the grid filter, so a wallet with
    no forward fills still knows how far observation reaches.  A window ending
    after this instant is censored; a market that merely resolves later is not.
    """
    stamps: list[int] = []
    for column in ("timestamp", "resolved_ts"):
        values = prepared.get_column(column).drop_nulls()
        if values.len():
            stamps.append(int(values.max()))
    return max(stamps) if stamps else None


def _with_position_ledger(fills: pl.DataFrame) -> pl.DataFrame:
    """Replay each ``(wallet, token)`` position and price every fill.

    The arithmetic is the one ``compute._clamped_token_flows`` and
    ``_market_table`` use: a reflecting barrier at zero keeps the position
    non-negative, so a sell only reduces held tokens.  The after-fill position
    and cash basis are carried so a later window can read the state at any
    cut-off without re-deriving it.

    Emitted columns
    ----------------
    ``_position`` / ``_cash``
        Held tokens and their signed cost basis *after* the fill.
    ``_realised``
        ``matched * (exec_price - average_cost)`` on sells, ``0.0`` on buys.
    ``_naked``
        Tokens a sell could not match against inventory (``0.0`` on buys).
    ``_naked_notional`` / ``_sold_notional``
        The unmatched tokens priced at the fill, and the fill's whole sell
        quantity priced at the fill; both ``0.0`` on buys.  The pair gives the
        naked share without re-deriving the position.
    ``_fully_naked``
        True when the position was zero at fill time, so the sell is naked in
        full rather than in part.
    ``_exposure`` / ``_eligible``
        The fill's contribution to the window's notional base and whether it
        has one at all -- a fully naked sell has neither.
    """
    group = ["wallet", "_token_key"]
    if fills.height == 0:
        return fills.with_columns(
            pl.lit(0.0).alias("_position"),
            pl.lit(0.0).alias("_cash"),
            pl.lit(0.0).alias("_realised"),
            pl.lit(0.0).alias("_naked"),
            pl.lit(0.0).alias("_naked_notional"),
            pl.lit(0.0).alias("_sold_notional"),
            pl.lit(False).alias("_fully_naked"),
            pl.lit(0.0).alias("_exposure"),
            pl.lit(False).alias("_eligible"),
            pl.lit(False).alias("_closes"),
        )

    ordered = fills.with_row_index("_seq").sort(
        group + ["timestamp", "_seq"], maintain_order=True
    )
    signed = (
        pl.when(pl.col("_dir") > 0.0)
        .then(pl.col("_tokens"))
        .otherwise(-pl.col("_tokens"))
    )
    quantity = signed.cum_sum().over(group)
    floor = pl.min_horizontal(quantity.cum_min().over(group), pl.lit(0.0))
    position = quantity - floor
    previous = position.shift(1).over(group).fill_null(0.0)
    delta = position - previous
    # A sell can only reduce held tokens: ``matched`` is the reduction that
    # actually happened, ``naked`` the part of the order that found no
    # inventory and is therefore ignored.
    matched = pl.when(signed < 0.0).then(-delta).otherwise(0.0)
    naked = (
        pl.when(signed < 0.0)
        .then((-signed - matched).clip(lower_bound=0.0))
        .otherwise(0.0)
    )
    # The magnitude of the same unmatchable sell, in USD and as a share of the
    # whole sell: a position of zero at fill time makes the sell fully naked.
    naked_notional = naked * pl.col("exec_price")
    sold_notional = (
        pl.when(signed < 0.0)
        .then(-signed * pl.col("exec_price"))
        .otherwise(0.0)
    )
    fully_naked = (signed < 0.0) & (naked > 0.0) & (previous <= 0.0)
    cash_flow = (
        pl.when(signed < 0.0)
        .then(delta * pl.col("exec_price"))
        .otherwise(pl.col("_tokens") * pl.col("exec_price"))
    )
    running_cash = cash_flow.cum_sum().over(group)
    cash_before = running_cash.shift(1).over(group).fill_null(0.0)
    average_cost = (
        pl.when(previous > 0.0).then(cash_before / previous).otherwise(None)
    )
    realised = (
        pl.when(signed < 0.0)
        .then((-delta) * (pl.col("exec_price") - average_cost))
        .otherwise(0.0)
        .fill_null(0.0)
    )
    exposure = (
        pl.when(signed < 0.0)
        .then(-delta * pl.col("exec_price"))
        .otherwise(pl.col("notional"))
    )
    closes = (signed < 0.0) & (-delta > 0.0)
    return ordered.with_columns(
        position.alias("_position"),
        running_cash.alias("_cash"),
        realised.alias("_realised"),
        naked.alias("_naked"),
        naked_notional.alias("_naked_notional"),
        sold_notional.alias("_sold_notional"),
        fully_naked.alias("_fully_naked"),
        exposure.alias("_exposure"),
        ((signed > 0.0) | closes).alias("_eligible"),
        closes.alias("_closes"),
    ).sort(["timestamp", "_seq"], maintain_order=True)


def _wallet_slices(prepared: pl.DataFrame) -> dict[str, pl.DataFrame]:
    leaves: dict[str, pl.DataFrame] = {}
    for key, frame in prepared.partition_by("wallet", as_dict=True).items():
        wallet = key[0] if isinstance(key, tuple) else key
        leaves[str(wallet)] = frame
    return leaves


# ---------------------------------------------------------------------------
# Window aggregates
# ---------------------------------------------------------------------------


def _window_metrics(
    wallet_fills: pl.DataFrame | None,
    snapshot_ts: int,
    window_end: int,
    *,
    diagnostics: bool = False,
) -> dict[str, Any]:
    """Everything one horizon needs from one wallet's fills.

    Returns ``pnl`` (realised, closed round trips only), ``notional`` (the
    eligible exposure base), ``n_fills``, ``n_naked_sells`` and its magnitude
    (``naked_tokens``, ``naked_notional_usd``, ``naked_share``,
    ``n_fully_naked_sells``), ``n_unresolved``, and, when ``diagnostics`` is
    set, ``clv`` and ``path`` -- the ``(timestamp, pnl)`` steps the drawdown
    walks.

    Counts of events that did not happen are zero; a magnitude is not.  A
    window with no sell at all reports ``naked_tokens`` and
    ``naked_notional_usd`` as ``None``, matching the forward twins in
    ``walkforward.py``, because "nothing was sold" and "every sell matched"
    are different facts.
    """
    metrics: dict[str, Any] = {
        "pnl": 0.0,
        "notional": 0.0,
        "n_fills": 0,
        "n_naked_sells": 0,
        "naked_tokens": None,
        "naked_notional_usd": None,
        "naked_share": None,
        "n_fully_naked_sells": 0,
        "n_unresolved": 0,
        "clv": None,
        "path": [],
        "has_outcome": False,
    }
    if wallet_fills is None or wallet_fills.height == 0:
        return metrics

    # Fills up to the window end establish the position state; only the ones
    # after the snapshot are the window's exposure.
    history = wallet_fills.filter(pl.col("timestamp") <= window_end)
    in_window = history.filter(pl.col("timestamp") > snapshot_ts)
    if in_window.height == 0:
        return metrics

    state = history.group_by("_token_key").agg(
        pl.col("_position").last().alias("_pos_end"),
        pl.col("_cash").last().alias("_cash_end"),
        pl.col("_settlement").max().alias("_settlement"),
        pl.col("resolved_ts").max().alias("_resolved_ts"),
    )
    traded = in_window.group_by("_token_key").agg(
        pl.col("_condition_key").last().alias("_condition_key"),
        pl.col("_realised").sum().alias("_pnl_in"),
        pl.col("_exposure").filter(pl.col("_eligible")).sum().alias("_notional_in"),
        pl.col("_eligible").sum().alias("_n_fills"),
        (pl.col("_naked") > 0.0).sum().alias("_n_naked"),
        pl.col("_naked").sum().alias("_naked_tokens_in"),
        pl.col("_naked_notional").sum().alias("_naked_usd_in"),
        pl.col("_sold_notional").sum().alias("_sold_usd_in"),
        pl.col("_fully_naked").sum().alias("_n_fully_naked_in"),
        pl.col("_closes").sum().alias("_n_closes"),
    )
    joined = traded.join(state, on="_token_key", how="left").with_columns(
        # Held at the window end and settled inside it: the round trip is
        # completed by resolution, so the remaining position is marked at
        # settlement.
        (
            (pl.col("_pos_end") > 0.0)
            & pl.col("_settlement").is_not_null()
            & pl.col("_resolved_ts").is_not_null()
            & (pl.col("_resolved_ts") > snapshot_ts)
            & (pl.col("_resolved_ts") <= window_end)
        ).alias("_settled"),
        (
            pl.col("_resolved_ts").is_null() | (pl.col("_resolved_ts") > window_end)
        ).alias("_unresolved"),
    )
    joined = joined.with_columns(
        pl.when(pl.col("_settled"))
        .then(
            pl.col("_pos_end").fill_null(0.0)
            * (
                pl.col("_settlement")
                - pl.col("_cash_end") / pl.col("_pos_end")
            )
        )
        .otherwise(0.0)
        .alias("_mark")
    )

    metrics["pnl"] = float(joined["_pnl_in"].sum() + joined["_mark"].sum())
    metrics["notional"] = float(joined["_notional_in"].sum())
    metrics["n_fills"] = int(joined["_n_fills"].sum())
    metrics["n_naked_sells"] = int(joined["_n_naked"].sum())
    metrics["n_fully_naked_sells"] = int(joined["_n_fully_naked_in"].sum())
    # A window with no sell flow has no naked magnitude to report -- neither a
    # token count nor a USD value -- and no share to divide by: null, never
    # zero.  A window that sold something but matched all of it reports 0.0.
    sold_usd = float(joined["_sold_usd_in"].sum())
    if sold_usd > 0.0:
        metrics["naked_tokens"] = float(joined["_naked_tokens_in"].sum())
        metrics["naked_notional_usd"] = float(joined["_naked_usd_in"].sum())
        metrics["naked_share"] = metrics["naked_notional_usd"] / sold_usd
    metrics["n_unresolved"] = int(
        joined.filter(pl.col("_unresolved"))["_condition_key"].n_unique()
    )
    metrics["has_outcome"] = bool(
        int(joined["_n_closes"].sum()) or bool(joined["_settled"].any())
    )
    if not diagnostics:
        return metrics

    path = [
        (int(ts), float(pnl))
        for ts, pnl in in_window.filter(pl.col("_closes"))
        .select("timestamp", "_realised")
        .rows()
    ]
    for ts, pnl in (
        joined.filter(pl.col("_settled")).select("_resolved_ts", "_mark").rows()
    ):
        path.append((int(ts), float(pnl)))
    path.sort()
    metrics["path"] = path
    metrics["clv"] = _window_clv(in_window)
    return metrics


def _window_roi(window: dict[str, Any]) -> float | None:
    """Realised PnL over the exposure base, null when nothing was realised."""
    notional = float(window["notional"])
    if notional <= 0.0 or not window["has_outcome"]:
        return None
    return float(window["pnl"]) / notional


def _window_clv(window: pl.DataFrame) -> float | None:
    weights = window["notional"]
    values = window["_clv"]
    mask = values.is_not_null() & (weights > 0.0)
    if not bool(mask.any()):
        return None
    total = float(weights.filter(mask).sum())
    if total <= 0.0:
        return None
    weighted = float((weights.filter(mask) * values.filter(mask)).sum())
    return weighted / total


def _path_drawdown(window: dict[str, Any]) -> float | None:
    """Peak-to-trough of the realised PnL path, as a fraction of notional."""
    notional = float(window["notional"])
    if notional <= 0.0 or not window["path"]:
        return None
    cumulative = 0.0
    peak = 0.0
    worst = 0.0
    for _, pnl in window["path"]:
        cumulative += float(pnl)
        peak = max(peak, cumulative)
        worst = max(worst, peak - cumulative)
    return worst / notional


# ---------------------------------------------------------------------------
# Frame assembly
# ---------------------------------------------------------------------------


_TARGET_DTYPES: dict[str, pl.DataType] = {
    "forward_net_roi": pl.Float64,
    "censored": pl.Boolean,
    "forward_clv": pl.Float64,
    "forward_max_drawdown": pl.Float64,
    "forward_notional_usd": pl.Float64,
    "n_forward_fills": pl.Int64,
    "n_naked_sells": pl.Int64,
    "naked_tokens": pl.Float64,
    "naked_notional_usd": pl.Float64,
    "naked_share": pl.Float64,
    "n_fully_naked_sells": pl.Int64,
    "n_unresolved": pl.Int64,
}


def _dtype_for(column: str) -> pl.DataType:
    for prefix, dtype in _TARGET_DTYPES.items():
        if column.startswith(prefix):
            return dtype
    raise KeyError(f"unknown target column {column!r}")


def _target_columns(
    columns: dict[str, list[Any]], windows: tuple[int, ...]
) -> pl.DataFrame:
    ordered: dict[str, pl.Series] = {}
    for horizon in windows:
        ordered[f"forward_net_roi_{horizon}d"] = pl.Series(
            columns[f"forward_net_roi_{horizon}d"], dtype=pl.Float64
        )
        ordered[f"censored_{horizon}d"] = pl.Series(
            columns[f"censored_{horizon}d"], dtype=pl.Boolean
        )
        for prefix in ("n_unresolved", "n_naked_sells"):
            name = f"{prefix}_{horizon}d"
            ordered[name] = pl.Series(columns[name], dtype=pl.Int64)
        for prefix in (
            "naked_tokens",
            "naked_notional_usd",
            "naked_share",
            "n_fully_naked_sells",
        ):
            name = f"{prefix}_{horizon}d"
            ordered[name] = pl.Series(columns[name], dtype=_dtype_for(name))
    for name in (
        f"forward_clv_{PRIMARY_HORIZON_DAYS}d",
        f"forward_max_drawdown_{PRIMARY_HORIZON_DAYS}d",
        f"forward_notional_usd_{PRIMARY_HORIZON_DAYS}d",
        f"n_forward_fills_{PRIMARY_HORIZON_DAYS}d",
    ):
        if name in columns:
            ordered[name] = pl.Series(columns[name], dtype=_dtype_for(name))
    return pl.DataFrame(ordered)


def _summary_horizons(targets: pl.DataFrame) -> list[int]:
    found: list[int] = []
    for name in targets.columns:
        if not name.startswith("forward_net_roi_") or not name.endswith("d"):
            continue
        suffix = name[len("forward_net_roi_") : -1]
        if not suffix.isdigit():
            continue
        horizon = int(suffix)
        if f"censored_{horizon}d" not in targets.columns:
            raise ValueError(
                f"targets has {name!r} without 'censored_{horizon}d'; the "
                "censoring flag is not optional"
            )
        found.append(horizon)
    if not found:
        raise ValueError(
            "targets has no 'forward_net_roi_<h>d' column; nothing to summarise"
        )
    return sorted(found)
