"""Fixed-horizon forward targets for the top-trader snapshot panel.

The current regression expands every snapshot into one observation per fill,
which lets a single whale dominate the sample and answers "how did this fill
end?" rather than "how did this trader do next?".  This module replaces that
target with ONE row per ``(wallet, snapshot)``: given everything known at the
snapshot, how did the wallet's *realised* trading go over the next 7, 30 and 60
days?

Definitions, all derived from the two frames and nothing else:

``forward_net_roi_{h}d``
    Realised PnL of the fills placed in ``(snapshot_ts, snapshot_ts + h days]``
    whose market also resolved inside that same window, divided by the notional
    of those fills.  Null when no fill qualifies.

``censored_{h}d``
    True when the window end lies beyond the last event *or* resolution
    timestamp the frame knows about: the future is not observed yet, so every
    target for that horizon is null.  A censored horizon is never zero-filled.

``forward_clv_30d``
    Notional-weighted CLV of the same 30-day fill set, using the
    ``compute.py`` convention ``direction * (close_token_price - exec_price)``
    with the closing price being the last observed pre-kickoff trade.

``forward_max_drawdown_30d``
    Largest peak-to-trough fall of the running cumulative realised PnL of those
    fills, expressed as a positive fraction of the window's notional.  The
    running peak starts at zero cumulative PnL, so a window that only loses
    money records its loss as drawdown; a path that never falls below its peak
    returns ``0.0``.  Null when no fill qualifies.

``forward_notional_usd_30d`` / ``n_forward_fills_30d``
    The exposure base of the 30-day target (the same qualifying fills), so
    ``net_pnl = forward_net_roi_30d * forward_notional_usd_30d`` reconstructs
    the realised PnL.  Null when censored, zero when the window simply traded
    nothing.

Per-fill PnL uses the same accounting as ``compute._market_table``: a fill buys
or sells ``tokens`` at ``exec_price`` and the position settles at
``token_settlement``, so the realised contribution of the fill is
``direction * (settlement - exec_price) * tokens``.  Buys and sells of the same
position therefore sum to the closed round-trip PnL while every fill keeps its
own timestamp, which is what the forward window and the drawdown path need.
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
    last_known = _last_known_ts(prepared, events)
    # Only the wallets on the grid need a slice: the tape is 15.5M rows and the
    # panel grid a little over a thousand, so the per-wallet leaves stay small.
    grid_wallets = list(dict.fromkeys(wallet for wallet, _ in keys))
    if grid_wallets:
        prepared = prepared.filter(pl.col("wallet").is_in(grid_wallets))
    else:
        prepared = prepared.clear()
    slices = _wallet_slices(prepared)

    columns: dict[str, list[Any]] = {}
    for horizon in windows:
        columns[f"forward_net_roi_{horizon}d"] = []
        columns[f"censored_{horizon}d"] = []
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
                else _window_fills(wallet_fills, snapshot_ts, window_end)
            )
            columns[f"forward_net_roi_{horizon}d"].append(
                None if window is None else _window_roi(window)
            )
            if horizon != PRIMARY_HORIZON_DAYS:
                continue
            columns[f"forward_clv_{PRIMARY_HORIZON_DAYS}d"].append(
                None if window is None else _window_clv(window)
            )
            columns[f"forward_max_drawdown_{PRIMARY_HORIZON_DAYS}d"].append(
                None if window is None else _window_drawdown(window)
            )
            # Censored means "not observed yet" (null); an observed window that
            # simply traded nothing reports a zero exposure, never a null one.
            columns[f"forward_notional_usd_{PRIMARY_HORIZON_DAYS}d"].append(
                None
                if censored
                else (0.0 if window is None else float(window["notional"].sum()))
            )
            columns[f"n_forward_fills_{PRIMARY_HORIZON_DAYS}d"].append(
                None if censored else (0 if window is None else int(window.height))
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
    """
    if targets.height == 0:
        raise ValueError("snapshot_target_summary got an empty target frame")

    rows: list[dict[str, Any]] = []
    for horizon in _summary_horizons(targets):
        roi_column = f"forward_net_roi_{horizon}d"
        censored_column = f"censored_{horizon}d"
        usable = targets.filter(~pl.col(censored_column).fill_null(True))
        values = usable.get_column(roi_column).drop_nulls()
        rows.append(
            {
                "horizon_d": horizon,
                "n_rows": targets.height,
                "n_usable": usable.height,
                "n_null_roi": usable.get_column(roi_column).null_count(),
                "mean_roi": float(values.mean()) if values.len() else None,
                "median_roi": float(values.median()) if values.len() else None,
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
    """Normalise the tape frame to the five columns the windows need."""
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
        pl.col("timestamp").cast(pl.Int64).alias("timestamp"),
        direction.alias("_dir"),
        pl.col("exec_price").cast(pl.Float64).alias("exec_price"),
        pl.col("usd_amount").cast(pl.Float64).abs().alias("notional"),
        tokens.alias("_tokens"),
        settlement.alias("_settlement"),
        resolved.alias("resolved_ts"),
        *[
            pl.col(name)
            for name in ("condition_id", "token_symbol")
            if name in events.columns
        ],
        _clv_column(events, direction).alias("_clv"),
    )

    prepared = prepared.with_columns(
        pl.when(pl.col("_settlement").is_not_null())
        .then(
            pl.col("_dir")
            * (pl.col("_settlement") - pl.col("exec_price"))
            * pl.col("_tokens")
        )
        .otherwise(None)
        .alias("_pnl")
    )

    order = [
        name
        for name in ("timestamp", "condition_id", "token_symbol")
        if name in prepared.columns
    ]
    return prepared.sort(order, maintain_order=True)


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
        resolved = pl.col("resolved_ts").cast(pl.Int64, strict=False)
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


def _last_known_ts(prepared: pl.DataFrame, events: pl.DataFrame) -> int | None:
    """The latest instant the frame can observe: an event or a resolution.

    Read off ``events`` rather than the filled subset so a wallet with no
    forward fills still knows how far the tape reaches.
    """
    stamps: list[int] = []
    timestamp = events.get_column("timestamp")
    highest = timestamp.max()
    if highest is not None:
        stamps.append(int(highest))
    if "resolved_ts" in prepared.columns:
        resolved = prepared.get_column("resolved_ts").drop_nulls()
        if resolved.len():
            stamps.append(int(resolved.max()))
    return max(stamps) if stamps else None


def _wallet_slices(prepared: pl.DataFrame) -> dict[str, pl.DataFrame]:
    leaves: dict[str, pl.DataFrame] = {}
    for key, frame in prepared.partition_by("wallet", as_dict=True).items():
        wallet = key[0] if isinstance(key, tuple) else key
        leaves[str(wallet)] = frame
    return leaves


# ---------------------------------------------------------------------------
# Window aggregates
# ---------------------------------------------------------------------------


def _window_fills(
    wallet_fills: pl.DataFrame | None, snapshot_ts: int, window_end: int
) -> pl.DataFrame | None:
    """Fills placed AND resolved inside ``(snapshot_ts, window_end]``."""
    if wallet_fills is None or wallet_fills.height == 0:
        return None
    window = wallet_fills.filter(
        (pl.col("timestamp") > snapshot_ts)
        & (pl.col("timestamp") <= window_end)
        & pl.col("resolved_ts").is_not_null()
        & (pl.col("resolved_ts") > snapshot_ts)
        & (pl.col("resolved_ts") <= window_end)
        & pl.col("_pnl").is_not_null()
    )
    return window if window.height else None


def _window_roi(window: pl.DataFrame) -> float | None:
    notional = float(window["notional"].sum())
    if notional <= 0.0:
        return None
    return float(window["_pnl"].sum()) / notional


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


def _window_drawdown(window: pl.DataFrame) -> float:
    notional = float(window["notional"].sum())
    if notional <= 0.0:
        return 0.0
    cumulative = 0.0
    peak = 0.0
    worst = 0.0
    for pnl in window["_pnl"].to_list():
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
