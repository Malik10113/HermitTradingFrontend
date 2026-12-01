"""Sub-hour markouts and execution-regime ROI decomposition for the trader tape.

Two independent readings of the same compact event frame
(``backend/data/factors/tape.py``, ``_EVENT_COLUMNS``):

* **Markouts** — what the same token printed *after* a fill.  A markout is the
  last traded ``exec_price`` of the same token inside the half-open window
  ``(ts, ts + window]``; no print means the value is null, never carried
  forward, never interpolated.  Settlement is the one non-trade reference: it
  is the token's own settlement value (``token_settlement``), so a YES fill and
  a NO fill each get the value of the token they actually traded.
* **Regime ROI** — realised PnL per fill, held to settlement, grouped by
  execution role, entry price band, lifecycle phase and token.  The signed
  convention is the tape's own (``tape.py:249-306``): ``signed_tokens`` is
  ``+token_amount`` on a buy and ``-token_amount`` on a sell, ``cost_usd`` is
  ``+usd_amount`` on a buy and ``-usd_amount`` on a sell, and ``exec_price`` is
  ``price_yes`` for the YES token and ``1 - price_yes`` for the NO token.

Nothing here writes to the tape: markout columns are computed on demand and are
deliberately *not* stored alongside it.

Token identity is ``(condition_id, token_symbol)`` — the YES token and the NO
token of one market are different instruments and never reference each other's
prints.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from backend.config import TRADER_TAPE_EVENTS_PATH
from backend.data.factors import MID_BAND_PRICE_HIGH, MID_BAND_PRICE_LOW
from backend.data.microstructure import DEFAULT_BATCH_ROWS, iter_event_batches

__all__ = [
    "MARKOUT_WINDOWS_S",
    "SETTLEMENT_LABEL",
    "compute_markouts",
    "compute_markouts_from_tape",
    "roi_by_regime",
]

#: Markout horizons, in seconds, measured from the fill that is being marked.
MARKOUT_WINDOWS_S: tuple[int, ...] = (60, 300, 1800, 3600, 21600)

#: Column suffix used for the settlement reference (not a time window).
SETTLEMENT_LABEL = "settlement"

#: Price band edges for :func:`roi_by_regime`: a low tail, the two edges of the
#: frozen mid band (``MID_BAND_PRICE_LOW``/``MID_BAND_PRICE_HIGH``, inclusive on
#: both ends) and a high tail.  Four edges produce five bands.
PRICE_BAND_EDGES: tuple[float, ...] = (
    0.05,
    MID_BAND_PRICE_LOW,
    MID_BAND_PRICE_HIGH,
    0.95,
)

#: Candidate names of the epoch-time column, in priority order.  The tape calls
#: it ``timestamp``; a projected research frame calls it ``ts``.
_TIME_COLUMNS: tuple[str, ...] = ("ts", "timestamp")

#: Columns a markout computation needs from an event frame.
_MARKOUT_REQUIRED_COLUMNS: tuple[str, ...] = ("condition_id", "token_symbol", "exec_price")

#: Columns streamed out of the tape: the keys, the markout reference and the
#: settlement observation.  Nothing else is read from the 34-column tape.
_STREAM_COLUMNS: tuple[str, ...] = (
    "condition_id",
    "token_symbol",
    "role",
    "side",
    "exec_price",
    "token_settlement",
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _time_column(frame: pl.DataFrame) -> str:
    for name in _TIME_COLUMNS:
        if name in frame.columns:
            return name
    raise ValueError(
        f"event frame has none of the time columns {list(_TIME_COLUMNS)}"
        f" (has {frame.columns})"
    )


def _ts_seconds(frame: pl.DataFrame, column: str) -> pl.Series:
    """The event time as integer unix seconds, whatever the stored dtype."""
    dtype = frame.schema[column]
    if dtype == pl.Date or isinstance(dtype, pl.Datetime):
        return frame[column].dt.epoch("s").cast(pl.Int64, strict=False)
    return frame[column].cast(pl.Int64, strict=False)


def _require_columns(frame: pl.DataFrame, columns: Sequence[str], *, what: str) -> None:
    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise ValueError(f"{what} is missing columns {missing} (has {frame.columns})")


def _with_event_time(
    frame: pl.DataFrame, *, time_column: str | None = None
) -> pl.DataFrame:
    """Attach the private ``_ts_s`` epoch-seconds mirror used for windowing."""
    if "_ts_s" in frame.columns and time_column is None:
        return frame
    column = time_column or _time_column(frame)
    return frame.with_columns(_ts_seconds(frame, column).alias("_ts_s"))


# ---------------------------------------------------------------------------
# Markouts
# ---------------------------------------------------------------------------


def _window_markout(
    events: pl.DataFrame, prints: pl.DataFrame, window_s: int
) -> pl.DataFrame:
    """Last same-token print in ``(ts, ts + window]``, keyed by ``_markout_row``.

    The join is a backward as-of on ``ts + window`` — the last print at or
    before the threshold.  ``join_asof`` is inclusive, so a print at the fill's
    own second (or earlier) is discarded: the window is strictly forward.  A
    token with no print in the window keeps a null, never a carried value.

    Several prints can share one second.  ``_seq`` — the row's position in the
    tape order — breaks the tie, so "last print" means the last row of the
    second, exactly as a full-frame scan would read it.
    """
    label = f"markout_{window_s}s"
    left = (
        events.select(
            pl.col("_markout_row"),
            pl.col("condition_id"),
            pl.col("token_symbol"),
            pl.col("_ts_s"),
            (pl.col("_ts_s") + window_s).alias("_threshold"),
        )
        .sort(["condition_id", "token_symbol", "_threshold", "_markout_row"])
    )
    right = (
        prints.select(
            pl.col("condition_id"),
            pl.col("token_symbol"),
            pl.col("_ts_s").alias("_ref_ts"),
            pl.col("_seq"),
            pl.col("exec_price").cast(pl.Float64).alias("_ref_price"),
        )
        .filter(
            pl.col("_ref_ts").is_not_null()
            & pl.col("_ref_price").is_not_null()
            & pl.col("condition_id").is_not_null()
            & pl.col("token_symbol").is_not_null()
        )
        .sort(["condition_id", "token_symbol", "_ref_ts", "_seq"])
    )
    joined = left.join_asof(
        right,
        left_on="_threshold",
        right_on="_ref_ts",
        by=["condition_id", "token_symbol"],
        strategy="backward",
        # Both frames are explicitly sorted above; Polars cannot verify the
        # per-group sortedness of a `by` key and would warn.
        check_sortedness=False,
    )
    return joined.select(
        pl.col("_markout_row"),
        pl.when(pl.col("_ref_ts").is_not_null() & (pl.col("_ref_ts") > pl.col("_ts_s")))
        .then(pl.col("_ref_price"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias(label),
    )


def _attach_markouts(
    events: pl.DataFrame,
    *,
    windows: Sequence[int],
    include_settlement: bool,
    references: pl.DataFrame | None = None,
    time_column: str | None = None,
    seq_column: str | None = None,
) -> pl.DataFrame:
    """Append ``markout_<w>s`` (and ``markout_settlement``) to ``events``.

    ``references`` is the frame the markouts are read from; it defaults to
    ``events`` itself (complete-frame mode) and is passed explicitly by the
    streaming entry, where the prints of later batches arrive separately.  Row
    order and every input column are preserved.  ``seq_column`` names the tape
    row order used to break same-second ties (``_stream_row`` when streaming);
    it defaults to the frame's own row index.
    """
    base = _with_event_time(events, time_column=time_column).with_row_index(
        "_markout_row"
    )
    if seq_column is None:
        base = base.with_columns(pl.col("_markout_row").alias("_seq"))
    else:
        base = base.with_columns(pl.col(seq_column).alias("_seq"))

    if references is None:
        refs = base
    elif "_ts_s" in references.columns:
        refs = (
            references
            if "_seq" in references.columns
            else references.with_row_index("_seq")
        )
    else:
        refs = _with_event_time(references, time_column=time_column)
        if "_seq" not in refs.columns:
            refs = refs.with_row_index("_seq")

    # Rows whose token key or time is unknown have no window at all; they are
    # excluded from the as-of join and keep null markouts.
    eligible = base.filter(
        pl.col("condition_id").is_not_null()
        & pl.col("token_symbol").is_not_null()
        & pl.col("_ts_s").is_not_null()
    )

    for window in windows:
        if eligible.height == 0:
            break
        base = base.join(
            _window_markout(eligible, refs, window), on="_markout_row", how="left"
        )

    if include_settlement:
        _require_columns(
            base,
            ("token_settlement",),
            what="compute_markouts(include_settlement=True)",
        )
        base = base.with_columns(
            pl.when(pl.col("token_settlement").is_not_null())
            .then(pl.col("token_settlement").cast(pl.Float64))
            .otherwise(None)
            .alias(f"markout_{SETTLEMENT_LABEL}")
        )

    return base.drop("_markout_row", "_ts_s", "_seq")


def compute_markouts(
    events: pl.DataFrame,
    *,
    windows: tuple[int, ...] = MARKOUT_WINDOWS_S,
    include_settlement: bool = True,
) -> pl.DataFrame:
    """Mark a complete event frame: forward prints per horizon plus settlement.

    The frame must carry ``condition_id``, ``token_symbol``, ``exec_price`` and
    a time column (``ts``, or the tape's ``timestamp``); ``token_settlement`` is
    required when ``include_settlement`` is true.  It must also be *complete*: a
    follow-on print that lives in a later chunk is invisible here — use
    :func:`compute_markouts_from_tape` for the full tape.
    """
    _require_columns(events, _MARKOUT_REQUIRED_COLUMNS, what="compute_markouts")
    return _attach_markouts(
        events, windows=tuple(windows), include_settlement=include_settlement
    )


def _band_labels(edges: Sequence[float]) -> list[str]:
    """Labels for the band partition (n edges → n+1 bands).

    Boundary rule: an edge is owned by the band **below** it (right-closed),
    except the mid band's lower edge (``MID_BAND_PRICE_LOW``), which is owned by
    the mid band so the mid band is closed at both ends.  The mid band's upper
    edge is right-closed already, so a value exactly on a shared edge lands in
    the mid band and no value is dropped.
    """
    labels: list[str] = []
    previous: float | None = None
    for edge in edges:
        if previous is None:
            labels.append(f"<={edge:.2f}")
        elif previous == MID_BAND_PRICE_LOW:
            labels.append(f"[{previous:.2f},{edge:.2f}]")
        elif edge == MID_BAND_PRICE_LOW:
            labels.append(f"({previous:.2f},{edge:.2f})")
        else:
            labels.append(f"({previous:.2f},{edge:.2f}]")
        previous = edge
    labels.append(f">{edges[-1]:.2f}")
    return labels


def _price_band(edges: Sequence[float]) -> pl.Expr:
    """Price band label for ``exec_price`` (null stays null).

    The mid band ``[MID_BAND_PRICE_LOW, MID_BAND_PRICE_HIGH]`` is inclusive at
    both ends; every other band is open on the side facing it, so the bands
    partition the price axis and ``0.30`` is a mid-band fill, not a low-band one.
    """
    labels = _band_labels(edges)
    price = pl.col("exec_price")
    expression = pl.when(price.is_null()).then(pl.lit(None, dtype=pl.Utf8))
    expression = expression.when(price <= edges[0]).then(
        pl.lit(labels[0], dtype=pl.Utf8)
    )
    for index in range(1, len(edges)):
        lower, upper = edges[index - 1], edges[index]
        lower_ok = price >= lower if lower == MID_BAND_PRICE_LOW else price > lower
        upper_ok = price < upper if upper == MID_BAND_PRICE_LOW else price <= upper
        expression = expression.when(lower_ok & upper_ok).then(
            pl.lit(labels[index], dtype=pl.Utf8)
        )
    return expression.otherwise(pl.lit(labels[-1], dtype=pl.Utf8))


def _stream_columns(names: Sequence[str]) -> tuple[list[str], str]:
    """Columns to read from the tape plus the resolved time column name."""
    time_column = next((name for name in _TIME_COLUMNS if name in names), None)
    if time_column is None:
        raise ValueError(
            f"trader tape has no time column among {list(_TIME_COLUMNS)}"
            f" (has {list(names)})"
        )
    wanted: list[str] = [time_column]
    for name in _STREAM_COLUMNS:
        if name in names and name not in wanted:
            wanted.append(name)
    return wanted, time_column


def _empty_markout_frame(
    schema: pa.Schema,
    columns: Sequence[str],
    windows: Sequence[int],
    include_settlement: bool,
) -> pl.DataFrame:
    """Zero-row markout frame carrying the populated path's dtypes.

    The keys keep the tape's own arrow dtypes rather than defaulting to
    ``Null``, so an empty tape yields exactly the schema a non-empty one does.
    """
    selected = pa.schema([schema.field(name) for name in columns])
    frame = pl.from_arrow(pa.Table.from_batches([], schema=selected))
    if not isinstance(frame, pl.DataFrame):  # pragma: no cover - a Table is a frame
        raise TypeError(f"expected a DataFrame from the tape schema, got {type(frame)!r}")
    for window in windows:
        frame = frame.with_columns(
            pl.lit(None, dtype=pl.Float64).alias(f"markout_{window}s")
        )
    if include_settlement:
        frame = frame.with_columns(
            pl.lit(None, dtype=pl.Float64).alias(f"markout_{SETTLEMENT_LABEL}")
        )
    return frame


def compute_markouts_from_tape(
    tape_path: Path | str | None = None,
    *,
    columns: list[str] | None = None,
    batch_rows: int = DEFAULT_BATCH_ROWS,
    windows: tuple[int, ...] = MARKOUT_WINDOWS_S,
    include_settlement: bool = True,
) -> pl.DataFrame:
    """Streaming markouts over the full tape, equivalent to the in-memory call.

    The tape is sorted by ``(condition_id, timestamp, ...)`` (``tape.py:74-81``),
    so each token's own print times are non-decreasing.  The watermark is
    therefore kept **per token**, not per file: an event is released once its
    token's own last-seen print is at least ``max(windows)`` seconds later, which
    is the only point at which no future print can enter its window.

    Retention bound: prints are kept only for tokens that still have pending
    events, and only those at or after the earliest pending event of that token.
    A token whose events have all been released drops its prints entirely, so
    the carry state is bounded by ``max(windows)`` of trade prints for the
    handful of tokens with an open window — never the whole tape.

    The result carries the requested ``columns`` (when given) plus the columns
    the markout needs, in tape row order.
    """
    path = Path(tape_path) if tape_path is not None else Path(TRADER_TAPE_EVENTS_PATH)
    if not path.exists():
        raise FileNotFoundError(f"trader tape events not found: {path}")

    schema = pq.ParquetFile(path).schema_arrow
    names = list(schema.names)
    needed, time_column = _stream_columns(names)
    requested = set(columns or []) | set(needed)
    # Keep the tape's own column order so a streamed frame and the in-memory
    # call over the same projection agree column for column.
    effective: list[str] = [name for name in names if name in requested]
    missing = [
        name for name in (*_MARKOUT_REQUIRED_COLUMNS, time_column) if name not in effective
    ]
    if missing:
        raise ValueError(f"trader tape is missing columns {missing} (has {names})")
    absent = sorted(set(columns or []) - set(names))
    if absent:
        raise ValueError(f"requested columns absent from the tape: {absent}")

    horizons = tuple(windows)
    retention_s = max(horizons) if horizons else 0
    keys = ["condition_id", "token_symbol"]

    prints: pl.DataFrame | None = None
    pending: pl.DataFrame | None = None
    watermarks: pl.DataFrame | None = None
    emitted: list[pl.DataFrame] = []
    row_offset = 0

    def _emit(frame: pl.DataFrame) -> None:
        if frame.height:
            emitted.append(
                _attach_markouts(
                    frame,
                    windows=horizons,
                    include_settlement=include_settlement,
                    references=prints if prints is not None else frame,
                    time_column=time_column,
                    seq_column="_stream_row",
                )
            )

    for batch in iter_event_batches(path, columns=effective, batch_rows=batch_rows):
        batch = _with_event_time(batch, time_column=time_column).with_row_index(
            "_stream_row", offset=row_offset
        )
        row_offset += batch.height

        batch_prints = batch.select(
            *keys, "_ts_s", "exec_price", pl.col("_stream_row").alias("_seq")
        ).filter(
            pl.col("_ts_s").is_not_null()
            & pl.col("exec_price").is_not_null()
            & pl.col("condition_id").is_not_null()
            & pl.col("token_symbol").is_not_null()
        )
        if batch_prints.height:
            prints = (
                batch_prints
                if prints is None
                else pl.concat([prints, batch_prints], how="vertical")
            )

        batch_max = (
            batch.select(*keys, "_ts_s")
            .filter(pl.col("_ts_s").is_not_null())
            .group_by(keys)
            .agg(pl.col("_ts_s").max().alias("_token_max"))
        )
        if batch_max.height:
            watermarks = (
                batch_max
                if watermarks is None
                else pl.concat([watermarks, batch_max], how="vertical")
            )
            watermarks = watermarks.group_by(keys).agg(
                pl.col("_token_max").max().alias("_token_max")
            )

        # Rows with no token key or no time cannot have a window: release now.
        unkeyed = batch.filter(
            pl.col("_ts_s").is_null()
            | pl.col("condition_id").is_null()
            | pl.col("token_symbol").is_null()
        )
        _emit(unkeyed)
        keyed = batch.filter(
            pl.col("_ts_s").is_not_null()
            & pl.col("condition_id").is_not_null()
            & pl.col("token_symbol").is_not_null()
        )
        pending = keyed if pending is None else pl.concat([pending, keyed], how="vertical")
        if pending.height == 0 or watermarks is None:
            continue

        ready_ids = (
            pending.join(watermarks, on=keys, how="left")
            .filter(pl.col("_ts_s") <= pl.col("_token_max") - retention_s)
            .select("_stream_row")
        )
        if ready_ids.height:
            ready = pending.join(ready_ids, on="_stream_row", how="semi")
            _emit(ready)
            pending = pending.join(ready_ids, on="_stream_row", how="anti")
            # Prints are only needed to mark an *open* window: they may be
            # dropped for any token with no pending event, and for a pending
            # token only prints at or after its earliest pending event matter.
            if pending.height == 0:
                prints = None
            elif prints is not None and prints.height:
                floor = pending.group_by(keys).agg(
                    pl.col("_ts_s").min().alias("_pending_from")
                )
                prints = (
                    prints.join(floor, on=keys, how="inner")
                    .filter(pl.col("_ts_s") >= pl.col("_pending_from"))
                    .drop("_pending_from")
                )

    if pending is not None and pending.height:
        _emit(pending)

    if not emitted:
        return _empty_markout_frame(schema, effective, horizons, include_settlement)
    return pl.concat(emitted, how="vertical").sort("_stream_row").drop("_stream_row")


# ---------------------------------------------------------------------------
# Regime ROI
# ---------------------------------------------------------------------------


def _with_signed_flow(frame: pl.DataFrame) -> pl.DataFrame:
    """Attach ``_signed_tokens`` / ``_cost_usd`` and the ``_side_known`` flag.

    The tape's convention is ``+token_amount`` on a buy and ``-token_amount`` on
    a sell.  A null (or otherwise unrecognised) ``side`` has no sign at all: it
    is never guessed as a sell, and ``_side_known`` marks it for exclusion.
    """
    if {"signed_tokens", "cost_usd"}.issubset(frame.columns):
        frame = frame.with_columns(
            pl.col("signed_tokens").cast(pl.Float64).alias("_signed_tokens"),
            pl.col("cost_usd").cast(pl.Float64).alias("_cost_usd"),
        )
    else:
        _require_columns(
            frame,
            ("side", "token_amount", "usd_amount"),
            what="roi_by_regime (no signed_tokens/cost_usd)",
        )
        buy = pl.col("side").cast(pl.Utf8).str.to_uppercase() == "BUY"
        frame = frame.with_columns(
            pl.when(buy)
            .then(pl.col("token_amount").cast(pl.Float64))
            .otherwise(-pl.col("token_amount").cast(pl.Float64))
            .alias("_signed_tokens"),
            pl.when(buy)
            .then(pl.col("usd_amount").cast(pl.Float64))
            .otherwise(-pl.col("usd_amount").cast(pl.Float64))
            .alias("_cost_usd"),
        )
    if "side" not in frame.columns:
        return frame.with_columns(pl.lit(True).alias("_side_known"))
    known = (
        pl.col("side")
        .cast(pl.Utf8)
        .str.to_uppercase()
        .is_in(["BUY", "SELL"])
        .fill_null(False)
    )
    return frame.with_columns(known.alias("_side_known"))


def roi_by_regime(
    events: pl.DataFrame,
    *,
    price_band_edges: tuple[float, ...] = PRICE_BAND_EDGES,
) -> pl.DataFrame:
    """Realised ROI of every fill, held to settlement, by execution regime.

    Grouping keys are ``role`` (taker/maker, a null role groups as
    ``"unknown"``), ``price_band`` (the fill's own ``exec_price``, banded by
    ``price_band_edges``), ``phase`` and ``token_symbol``.  A fill's realised PnL
    is its signed tokens valued at ``token_settlement`` minus the cash it cost:
    ``signed_tokens * token_settlement - cost_usd`` — the tape's convention, so
    buying NO at ``c`` pays the NO settlement, never the YES one.

    Only *resolved* fills with a known side enter the money columns: a fill with
    no ``token_settlement`` has no realised PnL, and a fill with a null side has
    no sign at all (it is counted in ``n_unknown_side``, never guessed as a
    sell).  ``notional_usd`` is therefore gross traded cash (``|cost_usd|``) over
    exactly the resolved, side-known fills, ``pnl_usd`` covers the same set, and
    ``roi`` is ``pnl_usd / notional_usd`` — null, never zero, when that notional
    is zero.  ``n_fills`` counts every row in the group, ``n_resolved`` and
    ``n_unresolved`` split it by settlement, and ``n_unknown_side`` counts the
    rows the money columns skip.
    """
    frame = _with_signed_flow(events)
    _require_columns(
        frame, ("role", "exec_price", "token_settlement"), what="roi_by_regime"
    )
    if "token_symbol" not in frame.columns:
        frame = frame.with_columns(pl.lit("unknown").alias("token_symbol"))

    if price_band_edges:
        band = _price_band(price_band_edges)
    else:  # pragma: no cover - defensive: an empty edge set means one band
        band = pl.lit("all", dtype=pl.Utf8)
    phase = (
        pl.col("phase").cast(pl.Utf8)
        if "phase" in frame.columns
        else pl.lit(None, dtype=pl.Utf8)
    )

    resolved = pl.col("token_settlement").is_not_null()
    usable = resolved & pl.col("_side_known")
    realised = (
        pl.col("_signed_tokens") * pl.col("token_settlement").cast(pl.Float64)
        - pl.col("_cost_usd")
    )

    return (
        frame.with_columns(
            band.cast(pl.Utf8).fill_null("unknown").alias("price_band"),
            pl.col("role").cast(pl.Utf8).fill_null("unknown").alias("role"),
            phase.fill_null("unknown").alias("phase"),
            pl.when(usable).then(pl.col("_cost_usd").abs()).otherwise(None).alias(
                "_notional_usd"
            ),
            pl.when(usable).then(realised).otherwise(None).alias("_pnl_usd"),
        )
        .group_by(["role", "price_band", "phase", "token_symbol"])
        .agg(
            pl.col("_notional_usd").sum().alias("notional_usd"),
            pl.col("_pnl_usd").sum().alias("pnl_usd"),
            pl.len().alias("n_fills"),
            resolved.sum().alias("n_resolved"),
            (~resolved).sum().alias("n_unresolved"),
            (~pl.col("_side_known")).sum().alias("n_unknown_side"),
            pl.col("_pnl_usd").is_not_null().sum().alias("_n_priced"),
        )
        .with_columns(
            # A group with nothing priced has no realised PnL at all: null, not 0.
            pl.when(pl.col("_n_priced") > 0)
            .then(pl.col("pnl_usd"))
            .otherwise(None)
            .alias("pnl_usd"),
        )
        .with_columns(
            pl.when(pl.col("notional_usd") > 0)
            .then(pl.col("pnl_usd") / pl.col("notional_usd"))
            .otherwise(None)
            .alias("roi")
        )
        .select(
            "role",
            "price_band",
            "phase",
            "token_symbol",
            "notional_usd",
            "pnl_usd",
            "roi",
            "n_fills",
            "n_resolved",
            "n_unresolved",
            "n_unknown_side",
        )
        .sort(["role", "price_band", "phase", "token_symbol"])
    )
