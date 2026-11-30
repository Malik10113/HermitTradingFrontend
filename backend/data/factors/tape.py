"""Causal wallet tape extraction and point-in-time top-trader ranking.

One Polymarket fill is a match between a maker and a taker, so a fill is
exploded into two wallet events: the taker's side and the maker's side.  Each
event is expressed in the token the wallet actually traded (YES or NO), which
keeps ``AGENTS.md`` §5 explicit: buying NO is not an exit for YES.

Everything the ranking needs is attached here, strictly as of the trade time:

* lifecycle ``phase`` and ``time_to_kickoff_s`` from the observed ESPN
  kickoff/end wallclock, never a nominal duration;
* the condition's closing YES price, the last trade at or before kickoff;
* forward 1h/6h markout references, only when a trade actually printed inside
  the window (no interpolation, no forward fill);
* league, settlement and ``resolved_ts_utc``, which is the first moment the
  outcome is knowable (end of the match, never earlier than the last trade).

``rank_top_traders_as_of`` only counts a market as resolved once
``resolved_ts_utc <= as_of`` and only computes PnL from fills at or before
``as_of``.  Sales are clamped against the tokens already held per
``(wallet, condition, token)``, so a slice can never fabricate a naked short.
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import duckdb
import polars as pl
import pyarrow.parquet as pq

from backend import config
from backend.data._parquet import write_table
from backend.data.timeutil import as_utc

# Lifecycle phases this module can label.  ``settled`` is not emitted here:
# settlement is a separate observation, keyed by ``resolved_ts_utc``.
PHASES: tuple[str, ...] = ("pre_match", "in_play", "post_match", "unknown")

MARKOUT_WINDOWS_S: dict[str, int] = {"1h": 3600, "6h": 21600}

_TOKEN_FROM_VENUE_SIDE = {
    "token1": "YES",
    "token2": "NO",
    "yes": "YES",
    "no": "NO",
}

_DIRECTIONS = ("BUY", "SELL")

#: Every column a tape slice must carry before it can be exploded.
_TAPE_REQUIRED_COLUMNS: tuple[str, ...] = (
    "condition_id",
    "timestamp",
    "price_yes",
    "usd_amount",
    "token_amount",
    "match_key",
    "maker",
    "taker",
    "maker_direction",
    "taker_direction",
    "nonusdc_side",
)

#: Column order the event table is sorted by, everywhere it is produced.  The
#: writer streams chunks and lets DuckDB external-sort on exactly this key, so a
#: streamed artefact and the eager frame agree row for row.
_EVENT_SORT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "timestamp",
    "log_index",
    "transaction_hash",
    "role",
)

#: Rows per streamed chunk.  One chunk of the 33-column event contract is a few
#: hundred MiB; the full 15.5M-row table never exists in memory at once.
DEFAULT_STREAM_CHUNK_ROWS = 500_000

#: DuckDB is allowed to spill the external sort to disk rather than grow the
#: process to the OOM point on the full 7.7M-fill tape.
STREAM_MEMORY_LIMIT = "4GB"
STREAM_THREADS = 1

# Columns a caller may pass a pre-loaded frame with.  Extra columns are kept
# out of the event schema on purpose: downstream consumers get one contract.
_EVENT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "role",
    "condition_id",
    "match_key",
    "leg",
    "league",
    "timestamp",
    "timestamp_utc",
    "log_index",
    "transaction_hash",
    "token_symbol",
    "side",
    "exec_price",
    "signed_tokens",
    "cost_usd",
    "usd_amount",
    "token_amount",
    "price_yes",
    "phase",
    "time_to_kickoff_s",
    "actual_kickoff_utc",
    "actual_end_utc",
    "close_price_yes",
    "close_token_price",
    "clv",
    "price_yes_1h",
    "price_yes_6h",
    "markout_1h",
    "markout_6h",
    "yes_settlement",
    "token_settlement",
    "resolved_ts_utc",
    # Integer unix seconds mirror of ``resolved_ts_utc``.  Both are emitted so
    # ``compute`` (which reads integer ``resolved_ts``) and the ranking (which
    # reads the aware ``resolved_ts_utc``) consume the same row without a
    # second derivation.
    "resolved_ts",
    "event_date",
)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _as_frame(
    source: Path | str | pl.DataFrame | None,
    *,
    name: str,
    default: Path,
    required: bool = False,
) -> pl.DataFrame:
    """Coerce a path or pre-loaded frame to a Polars frame.

    ``required`` only applies to the tape itself.  A missing lifecycle,
    settlement or markets table is an explicit absence and yields an empty
    frame, never a different source and never a fabricated row.
    """
    if source is None:
        path = Path(default)
    elif isinstance(source, pl.DataFrame):
        return source
    else:
        path = Path(source)
    if not path.exists():
        if required:
            raise FileNotFoundError(
                f"{name} not found at {path}; register the dataset before the "
                "factor model reads it (see docs/DATA_REGISTER.md)"
            )
        return pl.DataFrame()
    return pl.read_parquet(path)


def _utc_expr(column: str) -> pl.Expr:
    return pl.col(column).dt.replace_time_zone("UTC")


def _epoch_utc(column: str) -> pl.Expr:
    """Unix seconds -> timezone-aware UTC datetime."""
    return pl.from_epoch(pl.col(column), time_unit="s").dt.replace_time_zone("UTC")


def _require_columns(frame: pl.DataFrame, columns: Iterable[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} is missing required columns: {missing}")


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def _canonical_tape(tape: pl.DataFrame) -> pl.DataFrame:
    """Validate a tape slice and attach the derived token/side columns.

    Called once for an eager frame and once per streamed chunk, so the
    validation sees the same union of venue values either way.
    """
    _require_columns(
        tape,
        _TAPE_REQUIRED_COLUMNS,
        "football moneyline tape",
    )

    canonical = tape.with_columns(
        pl.col("timestamp").cast(pl.Int64),
        pl.col("price_yes").cast(pl.Float64),
        pl.col("usd_amount").cast(pl.Float64),
        pl.col("token_amount").cast(pl.Float64),
        pl.col("log_index").cast(pl.Int64)
        if "log_index" in tape.columns
        else pl.lit(0, dtype=pl.Int64).alias("log_index"),
        pl.col("transaction_hash").cast(pl.Utf8)
        if "transaction_hash" in tape.columns
        else pl.lit("", dtype=pl.Utf8).alias("transaction_hash"),
        pl.col("leg").cast(pl.Utf8)
        if "leg" in tape.columns
        else pl.lit(None, dtype=pl.Utf8).alias("leg"),
        pl.col("event_date")
        if "event_date" in tape.columns
        else pl.lit(None, dtype=pl.Date).alias("event_date"),
    )

    venue_sides = {
        str(value).lower()
        for value in canonical.get_column("nonusdc_side").drop_nulls().unique().to_list()
    }
    unknown_sides = venue_sides.difference(_TOKEN_FROM_VENUE_SIDE)
    if unknown_sides:
        raise ValueError(
            f"unrecognised nonusdc_side values in the tape: {sorted(unknown_sides)}"
        )
    for column in ("maker_direction", "taker_direction"):
        values = {
            str(value).upper()
            for value in canonical.get_column(column).drop_nulls().unique().to_list()
        }
        if values.difference(_DIRECTIONS):
            raise ValueError(f"unrecognised {column} values: {sorted(values)}")

    return canonical.with_columns(
        pl.col("nonusdc_side")
        .cast(pl.Utf8)
        .str.to_lowercase()
        .replace_strict(_TOKEN_FROM_VENUE_SIDE, default=None)
        .alias("token_symbol"),
        pl.col("maker_direction").str.to_uppercase().alias("maker_direction"),
        pl.col("taker_direction").str.to_uppercase().alias("taker_direction"),
    )


def _role_events(
    canonical: pl.DataFrame,
    *,
    role: str,
    wallet_column: str,
    direction_column: str,
) -> pl.DataFrame:
    """One role's wallet events, expressed in the token it actually traded."""
    side = pl.col(direction_column)
    return canonical.select(
        pl.col(wallet_column).alias("wallet"),
        pl.lit(role).alias("role"),
        pl.col("condition_id"),
        pl.col("match_key"),
        pl.col("leg"),
        pl.col("timestamp"),
        pl.col("log_index"),
        pl.col("transaction_hash"),
        pl.col("token_symbol"),
        side.alias("side"),
        pl.col("price_yes"),
        pl.col("usd_amount"),
        pl.col("token_amount"),
        pl.col("event_date"),
        pl.when(pl.col("token_symbol") == "YES")
        .then(pl.col("price_yes"))
        .otherwise(1.0 - pl.col("price_yes"))
        .alias("exec_price"),
        pl.when(side == "BUY")
        .then(pl.col("token_amount"))
        .otherwise(-pl.col("token_amount"))
        .alias("signed_tokens"),
        pl.when(side == "BUY")
        .then(pl.col("usd_amount"))
        .otherwise(-pl.col("usd_amount"))
        .alias("cost_usd"),
    )


def _explode_roles(canonical: pl.DataFrame) -> pl.DataFrame:
    """Both wallet roles of every fill, with the UTC mirror of the trade time."""
    events = pl.concat(
        [
            _role_events(
                canonical,
                role="taker",
                wallet_column="taker",
                direction_column="taker_direction",
            ),
            _role_events(
                canonical,
                role="maker",
                wallet_column="maker",
                direction_column="maker_direction",
            ),
        ]
    )
    return events.with_columns(_epoch_utc("timestamp").alias("timestamp_utc"))


def _lifecycle_frame(lifecycle: pl.DataFrame) -> pl.DataFrame | None:
    """Observed kickoff/end per match key, or ``None`` when there is no row."""
    if lifecycle.height == 0:
        return None
    _require_columns(
        lifecycle, ("match_key", "actual_kickoff_utc", "actual_end_utc"), "lifecycle"
    )
    return lifecycle.select(
        pl.col("match_key"),
        _utc_expr("actual_kickoff_utc").alias("actual_kickoff_utc"),
        _utc_expr("actual_end_utc").alias("actual_end_utc"),
    ).unique(subset=["match_key"], keep="first")


def _join_lifecycle_and_phase(
    events: pl.DataFrame, lifecycle: pl.DataFrame | None
) -> pl.DataFrame:
    """Attach the observed kickoff/end and the causal lifecycle phase."""
    if lifecycle is not None:
        events = events.join(lifecycle, on="match_key", how="left")
    else:
        events = events.with_columns(
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_kickoff_utc"),
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_end_utc"),
        )

    return events.with_columns(
        pl.when(pl.col("actual_kickoff_utc").is_null())
        .then(pl.lit("unknown"))
        .when(pl.col("timestamp_utc") < pl.col("actual_kickoff_utc"))
        .then(pl.lit("pre_match"))
        .when(
            pl.col("actual_end_utc").is_not_null()
            & (pl.col("timestamp_utc") > pl.col("actual_end_utc"))
        )
        .then(pl.lit("post_match"))
        .otherwise(pl.lit("in_play"))
        .alias("phase"),
        (pl.col("actual_kickoff_utc") - pl.col("timestamp_utc"))
        .dt.total_seconds()
        .cast(pl.Int64)
        .alias("time_to_kickoff_s"),
    )


def _join_settlement_league_resolution(
    events: pl.DataFrame,
    *,
    settlement_map: pl.DataFrame,
    league_map: pl.DataFrame,
    resolution: pl.DataFrame,
) -> pl.DataFrame:
    """Attach settlement, league and the first knowable resolution moment."""
    events = events.join(settlement_map, on="condition_id", how="left")
    if league_map.height:
        events = events.join(league_map, on="condition_id", how="left")
    else:
        events = events.with_columns(pl.lit(None, dtype=pl.Utf8).alias("league"))

    # Prefix of a football match key is the league when no richer source says
    # otherwise; it is a stable one-to-four letter code (epl, lal, bun, fl1).
    events = events.with_columns(
        pl.coalesce(
            pl.col("league"),
            pl.col("match_key").str.split("-").list.first(),
        ).alias("league")
    )
    return events.join(resolution, on="condition_id", how="left")


def _token_derivations(events: pl.DataFrame) -> pl.DataFrame:
    """Token-price, settlement, CLV and forward-markout columns.

    A value is null when the reference observation does not exist; nothing is
    interpolated or carried forward.
    """
    events = events.with_columns(
        pl.when(pl.col("token_symbol") == "YES")
        .then(pl.col("close_price_yes"))
        .otherwise(1.0 - pl.col("close_price_yes"))
        .alias("close_token_price"),
        pl.when(pl.col("token_symbol") == "YES")
        .then(pl.col("yes_settlement"))
        .otherwise(1.0 - pl.col("yes_settlement"))
        .alias("token_settlement"),
    )

    before_kickoff = pl.col("actual_kickoff_utc").is_null() | (
        pl.col("timestamp_utc") <= pl.col("actual_kickoff_utc")
    )
    return events.with_columns(
        pl.when(
            pl.col("close_token_price").is_not_null()
            & before_kickoff
        )
        .then(
            pl.when(pl.col("side") == "BUY")
            .then(pl.col("close_token_price") - pl.col("exec_price"))
            .otherwise(pl.col("exec_price") - pl.col("close_token_price"))
        )
        .otherwise(None)
        .alias("clv"),
        pl.when(pl.col("price_yes_1h").is_not_null())
        .then(
            pl.when(pl.col("side") == "BUY")
            .then(
                (
                    pl.when(pl.col("token_symbol") == "YES")
                    .then(pl.col("price_yes_1h"))
                    .otherwise(1.0 - pl.col("price_yes_1h"))
                )
                - pl.col("exec_price")
            )
            .otherwise(
                pl.col("exec_price")
                - (
                    pl.when(pl.col("token_symbol") == "YES")
                    .then(pl.col("price_yes_1h"))
                    .otherwise(1.0 - pl.col("price_yes_1h"))
                )
            )
        )
        .otherwise(None)
        .alias("markout_1h"),
        pl.when(pl.col("price_yes_6h").is_not_null())
        .then(
            pl.when(pl.col("side") == "BUY")
            .then(
                (
                    pl.when(pl.col("token_symbol") == "YES")
                    .then(pl.col("price_yes_6h"))
                    .otherwise(1.0 - pl.col("price_yes_6h"))
                )
                - pl.col("exec_price")
            )
            .otherwise(
                pl.col("exec_price")
                - (
                    pl.when(pl.col("token_symbol") == "YES")
                    .then(pl.col("price_yes_6h"))
                    .otherwise(1.0 - pl.col("price_yes_6h"))
                )
            )
        )
        .otherwise(None)
        .alias("markout_6h"),
    )


def extract_wallet_events(
    tape_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
    settlement_path: Path | str | pl.DataFrame | None = None,
    markets_path: Path | str | pl.DataFrame | None = None,
    *,
    results_path: Path | str | pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Explode the football fill tape into one row per wallet, per token.

    ``tape_path`` defaults to ``config.FOOTBALL_TAPE``.  The EPL tape is a
    subset of the football tape, so it is never read here: reading both would
    double-count every EPL fill.
    """
    tape = _as_frame(
        tape_path,
        name="football moneyline tape",
        default=config.FOOTBALL_TAPE,
        required=True,
    )
    lifecycle = _as_frame(
        lifecycle_path,
        name="match lifecycle",
        default=config.LIFECYCLE_PATH,
    )
    settlement = _as_frame(
        settlement_path,
        name="settlement",
        default=config.SETTLEMENT_PATH,
    )
    markets = _as_frame(
        markets_path,
        name="polymarket markets",
        default=config.MARKETS,
    )
    results = _as_frame(
        results_path,
        name="polymarket results",
        default=config.POLYMARKET_MARKETS,
    )

    canonical = _canonical_tape(tape)
    if canonical.height == 0:
        return pl.DataFrame(schema=_empty_event_schema())

    events = _explode_roles(canonical)

    lifecycle_frame = _lifecycle_frame(lifecycle)
    events = _join_lifecycle_and_phase(events, lifecycle_frame)

    # -- closing price and forward markouts --------------------------------
    trade_reference = canonical.select(
        pl.col("condition_id"),
        pl.col("timestamp"),
        pl.col("log_index"),
        pl.col("price_yes"),
    )

    cutoffs = _condition_cutoffs(canonical, lifecycle if lifecycle.height else None)
    closing = _closing_prices(trade_reference, cutoffs)
    events = events.join(closing, on="condition_id", how="left")

    events = events.with_columns(pl.int_range(pl.len()).alias("_event_row"))
    reference_1h = _forward_reference(events, trade_reference, window_s=3600)
    reference_6h = _forward_reference(events, trade_reference, window_s=21600)
    events = (
        events.join(reference_1h, on="_event_row", how="left")
        .join(reference_6h, on="_event_row", how="left")
        .drop("_event_row")
    )

    # -- settlement, league, resolution time -------------------------------
    settlement_map = _settlement_map(settlement, results)
    league_map = _league_map(results, markets)
    resolution = _resolution_times(canonical, lifecycle if lifecycle.height else None)
    events = _join_settlement_league_resolution(
        events,
        settlement_map=settlement_map,
        league_map=league_map,
        resolution=resolution,
    )

    # -- per-event derived values ------------------------------------------
    events = _token_derivations(events)

    return (
        events.select(pl.col(column) for column in _EVENT_COLUMNS)
        .sort(list(_EVENT_SORT_COLUMNS))
    )


def _write_events_frame(events: pl.DataFrame, destination: Path) -> Path:
    """Atomically write a fully-materialised event frame (small tapes)."""
    return write_table(events.to_arrow(), destination)


def _ordered_arrow(events: pl.DataFrame):
    """Pin a streamed chunk to the declared event contract before appending."""
    schema = _empty_event_schema()
    cast = events.select(
        pl.col(column).cast(dtype, strict=False) for column, dtype in schema.items()
    )
    return cast.to_arrow()


def _stream_chunk(
    frame: pl.DataFrame,
    *,
    lifecycle_frame: pl.DataFrame | None,
    closing: pl.DataFrame,
    forward: pl.DataFrame,
    settlement_map: pl.DataFrame,
    league_map: pl.DataFrame,
    resolution: pl.DataFrame,
) -> pl.DataFrame:
    """Explode and enrich one bounded slice of the tape."""
    canonical = _canonical_tape(frame)
    if canonical.height == 0:
        return pl.DataFrame(schema=_empty_event_schema())
    events = _explode_roles(canonical)
    events = _join_lifecycle_and_phase(events, lifecycle_frame)
    events = events.join(closing, on="condition_id", how="left")
    # The forward markout only depends on ``(condition_id, timestamp)``, so the
    # global map joins without materialising the full event table.
    events = events.join(forward, on=["condition_id", "timestamp"], how="left")
    events = _join_settlement_league_resolution(
        events,
        settlement_map=settlement_map,
        league_map=league_map,
        resolution=resolution,
    )
    events = _token_derivations(events)
    return events.select(pl.col(column) for column in _EVENT_COLUMNS)


def _forward_reference_map(
    trade_reference: pl.DataFrame,
) -> pl.DataFrame:
    """``(condition_id, timestamp)`` -> forward YES price at 1h and 6h.

    Each key is unique, so mapping by key is identical to the per-event-row
    as-of join the eager path performs: the reference depends on nothing else.
    """
    keys = (
        trade_reference.select("condition_id", "timestamp")
        .unique(maintain_order=True)
        .with_columns(pl.int_range(pl.len(), dtype=pl.Int64).alias("_event_row"))
    )
    reference_1h = _forward_reference(keys, trade_reference, window_s=3600)
    reference_6h = _forward_reference(keys, trade_reference, window_s=21600)
    return (
        keys.join(reference_1h, on="_event_row", how="left")
        .join(reference_6h, on="_event_row", how="left")
        .drop("_event_row")
    )


def _sort_with_duckdb(raw_path: Path, sorted_path: Path, *, temp_directory: Path) -> None:
    """External-sort the streamed chunks on the canonical event order.

    DuckDB is capped at ``STREAM_MEMORY_LIMIT`` and spills to
    ``temp_directory``; the 15.5M-row table is never held in Python memory.
    """
    order = ", ".join(f'"{column}" NULLS FIRST' for column in _EVENT_SORT_COLUMNS)
    source = raw_path.as_posix().replace("'", "''")
    destination = sorted_path.as_posix().replace("'", "''")
    spill = temp_directory.as_posix().replace("'", "''")
    connection = duckdb.connect()
    try:
        connection.execute(f"SET memory_limit='{STREAM_MEMORY_LIMIT}'")
        connection.execute(f"SET threads={STREAM_THREADS}")
        connection.execute(f"SET temp_directory='{spill}'")
        connection.execute(
            f"COPY (SELECT * FROM read_parquet('{source}') ORDER BY {order}) "
            f"TO '{destination}' (FORMAT PARQUET, COMPRESSION SNAPPY)"
        )
    finally:
        connection.close()


def extract_wallet_events_to_parquet(
    destination: Path | str,
    tape_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
    settlement_path: Path | str | pl.DataFrame | None = None,
    markets_path: Path | str | pl.DataFrame | None = None,
    *,
    results_path: Path | str | pl.DataFrame | None = None,
    chunk_rows: int = DEFAULT_STREAM_CHUNK_ROWS,
) -> Path:
    """Write the wallet-event table to one Parquet file with bounded memory.

    A path tape is read in ``chunk_rows`` batches; only the small per-condition
    lookups and one chunk's events exist in memory at a time.  Rows are
    external-sorted by :data:`_EVENT_SORT_COLUMNS`, so the result matches
    :func:`extract_wallet_events` row for row.  An in-memory frame keeps the
    eager path, which is already bounded by the caller's own frame.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if chunk_rows <= 0:
        raise ValueError("chunk_rows must be positive")

    lifecycle = _as_frame(
        lifecycle_path, name="match lifecycle", default=config.LIFECYCLE_PATH
    )
    settlement = _as_frame(
        settlement_path, name="settlement", default=config.SETTLEMENT_PATH
    )
    markets = _as_frame(
        markets_path, name="polymarket markets", default=config.MARKETS
    )
    results = _as_frame(
        results_path, name="polymarket results", default=config.POLYMARKET_MARKETS
    )

    if isinstance(tape_path, pl.DataFrame):
        events = extract_wallet_events(
            tape_path,
            lifecycle_path=lifecycle,
            settlement_path=settlement,
            markets_path=markets,
            results_path=results,
        )
        return _write_events_frame(events, destination)

    path = Path(config.FOOTBALL_TAPE) if tape_path is None else Path(tape_path)
    if not path.exists():
        raise FileNotFoundError(
            f"football moneyline tape not found at {path}; register the dataset "
            "before the factor model reads it (see docs/DATA_REGISTER.md)"
        )

    parquet = pq.ParquetFile(path)
    available = tuple(parquet.schema_arrow.names)
    missing = [column for column in _TAPE_REQUIRED_COLUMNS if column not in available]
    if missing:
        raise ValueError(
            f"football moneyline tape is missing required columns: {missing}"
        )

    # -- small, global lookups (never the full-width tape) ------------------
    global_columns = [
        column
        for column in (
            "condition_id",
            "timestamp",
            "price_yes",
            "log_index",
            "match_key",
            "event_date",
        )
        if column in available
    ]
    view = pl.scan_parquet(str(path)).select(global_columns).collect()
    if "log_index" not in view.columns:
        view = view.with_columns(pl.lit(0, dtype=pl.Int64).alias("log_index"))
    if "event_date" not in view.columns:
        view = view.with_columns(pl.lit(None, dtype=pl.Date).alias("event_date"))
    view = view.with_columns(
        pl.col("timestamp").cast(pl.Int64),
        pl.col("price_yes").cast(pl.Float64),
        pl.col("log_index").cast(pl.Int64),
    )

    lifecycle_frame = _lifecycle_frame(lifecycle)
    settlement_map = _settlement_map(settlement, results)
    league_map = _league_map(results, markets)
    has_lifecycle = lifecycle_frame is not None
    cutoffs = _condition_cutoffs(view, lifecycle if has_lifecycle else None)
    trade_reference = view.select(
        "condition_id", "timestamp", "log_index", "price_yes"
    )
    closing = _closing_prices(trade_reference, cutoffs)
    forward = _forward_reference_map(trade_reference)
    resolution = _resolution_times(view, lifecycle if has_lifecycle else None)
    del view, trade_reference, cutoffs

    chunk_columns = [
        column
        for column in (
            "condition_id",
            "timestamp",
            "price_yes",
            "usd_amount",
            "token_amount",
            "match_key",
            "maker",
            "taker",
            "maker_direction",
            "taker_direction",
            "nonusdc_side",
            "log_index",
            "transaction_hash",
            "leg",
            "event_date",
        )
        if column in available
    ]

    # -- streamed chunks -> one external-sorted artefact --------------------
    work_root = destination.parent
    work_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".factor-events-", dir=work_root) as temp_dir:
        scratch = Path(temp_dir)
        raw_path = scratch / "events_raw.parquet"
        sorted_path = scratch / "events_sorted.parquet"
        writer = None
        wrote_rows = False
        try:
            for batch in parquet.iter_batches(
                batch_size=chunk_rows, columns=chunk_columns
            ):
                events = _stream_chunk(
                    pl.from_arrow(batch),
                    lifecycle_frame=lifecycle_frame,
                    closing=closing,
                    forward=forward,
                    settlement_map=settlement_map,
                    league_map=league_map,
                    resolution=resolution,
                )
                if events.height == 0:
                    continue
                table = _ordered_arrow(events)
                if writer is None:
                    writer = pq.ParquetWriter(raw_path, table.schema)
                writer.write_table(table)
                wrote_rows = True
        finally:
            if writer is not None:
                writer.close()

        if not wrote_rows:
            return _write_events_frame(
                pl.DataFrame(schema=_empty_event_schema()), destination
            )

        _sort_with_duckdb(raw_path, sorted_path, temp_directory=scratch / "duckdb")
        os.replace(sorted_path, destination)
    return destination


def _empty_event_schema() -> dict[str, pl.DataType]:
    return {
        "wallet": pl.Utf8,
        "role": pl.Utf8,
        "condition_id": pl.Utf8,
        "match_key": pl.Utf8,
        "leg": pl.Utf8,
        "league": pl.Utf8,
        "timestamp": pl.Int64,
        "timestamp_utc": pl.Datetime("us", "UTC"),
        "log_index": pl.Int64,
        "transaction_hash": pl.Utf8,
        "token_symbol": pl.Utf8,
        "side": pl.Utf8,
        "exec_price": pl.Float64,
        "signed_tokens": pl.Float64,
        "cost_usd": pl.Float64,
        "usd_amount": pl.Float64,
        "token_amount": pl.Float64,
        "price_yes": pl.Float64,
        "phase": pl.Utf8,
        "time_to_kickoff_s": pl.Int64,
        "actual_kickoff_utc": pl.Datetime("us", "UTC"),
        "actual_end_utc": pl.Datetime("us", "UTC"),
        "close_price_yes": pl.Float64,
        "close_token_price": pl.Float64,
        "clv": pl.Float64,
        "price_yes_1h": pl.Float64,
        "price_yes_6h": pl.Float64,
        "markout_1h": pl.Float64,
        "markout_6h": pl.Float64,
        "yes_settlement": pl.Float64,
        "token_settlement": pl.Float64,
        "resolved_ts_utc": pl.Datetime("us", "UTC"),
        "resolved_ts": pl.Int64,
        "event_date": pl.Date,
    }


def _condition_cutoffs(
    tape: pl.DataFrame, lifecycle: pl.DataFrame | None
) -> pl.DataFrame:
    """The point at or before which a condition's closing YES price is read.

    With an observed kickoff that is the kickoff.  Without one the brief's
    fallback is ``event_date + 24h`` (a market close), still an observed tape
    cutoff, never an interpolated price.  No cutoff means no closing price.
    """
    base = tape.select(
        pl.col("condition_id"),
        pl.col("match_key"),
        pl.col("event_date"),
    ).unique(subset=["condition_id"], keep="first")

    if lifecycle is not None:
        kickoffs = lifecycle.select(
            pl.col("match_key"),
            _utc_expr("actual_kickoff_utc").alias("actual_kickoff_utc"),
        ).unique(subset=["match_key"], keep="first")
        base = base.join(kickoffs, on="match_key", how="left")
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_kickoff_utc")
        )

    fallback = (
        pl.col("event_date").cast(pl.Datetime("us"))
        + pl.duration(days=1)
    ).dt.replace_time_zone("UTC")
    return base.select(
        pl.col("condition_id"),
        pl.coalesce(
            pl.col("actual_kickoff_utc"), fallback
        ).alias("cutoff_utc"),
    )


def _closing_prices(
    trades: pl.DataFrame, cutoffs: pl.DataFrame
) -> pl.DataFrame:
    cutoff_ns = pl.col("cutoff_utc").dt.epoch("s")
    pre = (
        trades.join(cutoffs, on="condition_id", how="inner")
        .filter(pl.col("timestamp") <= cutoff_ns)
        .sort(["condition_id", "timestamp", "log_index"])
    )
    if pre.height == 0:
        return pl.DataFrame(
            schema={"condition_id": pl.Utf8, "close_price_yes": pl.Float64}
        )
    return pre.group_by("condition_id").agg(
        pl.col("price_yes").last().alias("close_price_yes")
    )


def _forward_reference(
    events: pl.DataFrame, trades: pl.DataFrame, *, window_s: int
) -> pl.DataFrame:
    """Last YES price printed in ``(trade_ts, trade_ts + window]``.

    Missing means no trade printed in the window: the value stays null rather
    than being interpolated or carried forward.
    """
    label = f"price_yes_{window_s // 3600}h"
    left = (
        events.select(
            pl.int_range(pl.len()).alias("_event_row"),
            pl.col("condition_id"),
            pl.col("timestamp"),
        )
        .with_columns((pl.col("timestamp") + window_s).alias("_threshold"))
        .sort(["condition_id", "_threshold"])
    )
    right = (
        trades.select(
            pl.col("condition_id"),
            pl.col("timestamp").alias("_ref_ts"),
            pl.col("price_yes").alias(label),
        )
        .sort(["condition_id", "_ref_ts"])
    )
    joined = left.join_asof(
        right,
        left_on="_threshold",
        right_on="_ref_ts",
        by="condition_id",
        strategy="backward",
        # Both sides are explicitly sorted above; Polars cannot verify `by`
        # group sortedness, so silence the "cannot be checked" warning.
        check_sortedness=False,
    )
    # join_asof is inclusive; the window is strictly after the trade, so a
    # reference at the same second is not a forward observation.
    return joined.select(
        pl.col("_event_row"),
        pl.when(pl.col("_ref_ts") > pl.col("timestamp"))
        .then(pl.col(label))
        .otherwise(None)
        .alias(label),
    )


def _settlement_map(settlement: pl.DataFrame, results: pl.DataFrame) -> pl.DataFrame:
    frames: list[pl.DataFrame] = []
    if settlement.height and {"condition_id", "yes_settlement"}.issubset(settlement.columns):
        frames.append(
            settlement.select(
                pl.col("condition_id").cast(pl.Utf8),
                pl.col("yes_settlement").cast(pl.Float64),
            )
        )
    if results.height and {"market_id", "selection_index", "settlement_value"}.issubset(
        results.columns
    ):
        yes_rows = results.filter(
            pl.col("selection_index").cast(pl.Int64) == 0
        ).select(
            pl.col("market_id").cast(pl.Utf8).alias("condition_id"),
            pl.col("settlement_value").cast(pl.Float64).alias("yes_settlement"),
        )
        # A one-sided publication that only carries the NO leg still pins YES
        # to ``1 - NO`` without inventing the missing leg.
        no_rows = results.filter(
            pl.col("selection_index").cast(pl.Int64) == 1
        ).select(
            pl.col("market_id").cast(pl.Utf8).alias("condition_id"),
            (1.0 - pl.col("settlement_value").cast(pl.Float64)).alias("yes_settlement"),
        )
        frames.extend([yes_rows, no_rows])
    if not frames:
        return pl.DataFrame(
            schema={"condition_id": pl.Utf8, "yes_settlement": pl.Float64}
        )
    return (
        pl.concat(frames)
        .filter(pl.col("yes_settlement").is_not_null())
        .unique(subset=["condition_id"], keep="first")
    )


def _league_map(
    results: pl.DataFrame, markets: pl.DataFrame | None = None
) -> pl.DataFrame:
    frames: list[pl.DataFrame] = []
    if results.height and {"market_id", "league"}.issubset(results.columns):
        frames.append(
            results.select(
                pl.col("market_id").cast(pl.Utf8).alias("condition_id"),
                pl.col("league").cast(pl.Utf8),
            ).drop_nulls("league")
        )
    if (
        markets is not None
        and markets.height
        and {"condition_id", "event_slug"}.issubset(markets.columns)
    ):
        frames.append(
            markets.select(
                pl.col("condition_id").cast(pl.Utf8),
                pl.col("event_slug")
                .cast(pl.Utf8)
                .str.split("-")
                .list.first()
                .alias("league"),
            ).drop_nulls("league")
        )
    if not frames:
        return pl.DataFrame(schema={"condition_id": pl.Utf8, "league": pl.Utf8})
    return pl.concat(frames).unique(subset=["condition_id"], keep="first")


def _resolution_times(
    tape: pl.DataFrame, lifecycle: pl.DataFrame | None
) -> pl.DataFrame:
    """When an outcome becomes knowable.

    ``max(actual_end_utc, last_trade_ts)`` when the observed end is known;
    otherwise ``max(event_date + 1 day, last_trade_ts)``.  A market is never
    treated as resolved before its last trade or before the match ended.
    """
    last_trade = tape.group_by("condition_id").agg(
        pl.col("timestamp").max().alias("_last_trade_ts")
    )
    base = tape.select(
        pl.col("condition_id"),
        pl.col("match_key"),
        pl.col("event_date"),
    ).unique(subset=["condition_id"], keep="first")

    if lifecycle is not None:
        ends = lifecycle.select(
            pl.col("match_key"),
            _utc_expr("actual_end_utc").alias("actual_end_utc"),
        ).unique(subset=["match_key"], keep="first")
        base = base.join(ends, on="match_key", how="left")
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_end_utc")
        )

    fallback_utc = (
        pl.col("event_date").cast(pl.Datetime("us")) + pl.duration(days=1)
    ).dt.replace_time_zone("UTC")

    base = base.join(last_trade, on="condition_id", how="left").with_columns(
        pl.coalesce(
            pl.col("actual_end_utc"), fallback_utc
        ).alias("_base_utc"),
        pl.col("_last_trade_ts"),
    )
    resolved_epoch = pl.max_horizontal(
        pl.col("_base_utc").dt.epoch("s"),
        pl.col("_last_trade_ts"),
    )
    return base.select(
        pl.col("condition_id"),
        resolved_epoch.cast(pl.Int64).alias("resolved_ts"),
        pl.from_epoch(resolved_epoch.cast(pl.Int64), time_unit="s")
        .dt.replace_time_zone("UTC")
        .alias("resolved_ts_utc"),
    ).select("condition_id", "resolved_ts_utc", "resolved_ts")


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def _prepare_events(events: pl.DataFrame) -> pl.DataFrame:
    """Normalise a caller-supplied event frame without changing its values."""
    frame = events
    if "timestamp_utc" not in frame.columns:
        frame = frame.with_columns(_epoch_utc("timestamp").alias("timestamp_utc"))
    if "resolved_ts_utc" not in frame.columns:
        if "resolved_ts" in frame.columns:
            # A caller that only kept the integer mirror still yields the aware
            # timestamp the ranking filters on; null stays null.
            frame = frame.with_columns(
                pl.when(pl.col("resolved_ts").is_not_null())
                .then(
                    pl.from_epoch(pl.col("resolved_ts").cast(pl.Int64), time_unit="s")
                    .dt.replace_time_zone("UTC")
                )
                .otherwise(None)
                .alias("resolved_ts_utc")
            )
        else:
            frame = frame.with_columns(
                pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("resolved_ts_utc")
            )
    required = (
        "wallet",
        "role",
        "condition_id",
        "token_symbol",
        "timestamp",
        "timestamp_utc",
        "signed_tokens",
        "cost_usd",
        "usd_amount",
        "yes_settlement",
        "token_settlement",
        "resolved_ts_utc",
        "clv",
        "phase",
    )
    _require_columns(frame, required, "wallet events")
    return frame


def _clamped_token_flows(resolved: pl.DataFrame) -> pl.DataFrame:
    """Sequential position clamp per ``(wallet, condition, token)``.

    With a reflecting barrier at zero and the barrier included in the running
    minimum, ``position_k = cumsum_k - min(0, min_{j<=k} cumsum_j)``, so a sell
    larger than the tokens already held only reduces the position to zero: it
    never creates a short or credits proceeds for tokens the wallet did not
    own in the slice.
    """
    group = ["wallet", "condition_id", "token_symbol"]
    # Stable on the caller's row order: a frame already in the canonical event
    # order keeps its fill-index tie-break, so ``log_index`` and
    # ``transaction_hash`` need not be present.
    ordered = resolved.sort(group + ["timestamp"], maintain_order=True)
    # A null or zero ``signed_tokens`` contributes no position change and no
    # cost: without the fill the cumulative sum would turn null for the rest of
    # the wallet, and pricing a token-less fill would inflate the cost basis.
    quantity = pl.col("signed_tokens").fill_null(0.0)
    cumulative = quantity.cum_sum().over(group)
    # The barrier starts at zero as well: an all-buy sequence must keep its
    # full positive position, which means subtracting ``min(0, running min)``.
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
    return ordered.select(
        *group,
        delta.alias("_effective_tokens"),
        effective_cost.alias("_effective_cost"),
        pl.col("token_settlement"),
    ).with_columns(
        (
            pl.col("_effective_tokens") * pl.col("token_settlement")
            - pl.col("_effective_cost")
        ).alias("_token_pnl_usd")
    )


def rank_top_traders_as_of(
    as_of: str | int | float | datetime,
    events: pl.DataFrame | None = None,
    *,
    metric: str = "shrunk_roi",
    top_k: int = 50,
    min_resolved_markets: int = 20,
    min_notional_usd: float = 1000.0,
    shrinkage_lambda: float = 30.0,
    include_maker: bool = True,
    include_taker: bool = True,
    league: str | None = None,
    assume_sorted: bool = False,
) -> list[dict[str, Any]]:
    """Rank wallets using only what was knowable at ``as_of``.

    Trades executed after ``as_of`` and markets whose outcome was not yet
    knowable (``resolved_ts_utc > as_of``) are excluded, so the ranking is
    strictly point-in-time: no survivorship and no lookahead.
    """
    from . import RANKING_METRICS

    if metric not in RANKING_METRICS:
        raise ValueError(
            f"metric must be one of {RANKING_METRICS}, got {metric!r}"
        )
    if top_k < 0:
        raise ValueError("top_k must be non-negative")
    if shrinkage_lambda < 0:
        raise ValueError("shrinkage_lambda must be non-negative")

    as_of_dt = as_utc(as_of)
    if events is None:
        events = extract_wallet_events()
    frame = _prepare_events(events)

    roles: list[str] = []
    if include_maker:
        roles.append("maker")
    if include_taker:
        roles.append("taker")
    if not roles:
        return []

    fills = frame.filter(
        (pl.col("timestamp_utc") <= as_of_dt) & pl.col("role").is_in(roles)
    )
    # Release the caller's frame: on a 15.5M-row table the original frame, the
    # fill copy and the resolved copy would otherwise coexist.
    frame = None
    events = None
    if league is not None:
        fills = fills.filter(pl.col("league") == league)
    if fills.height == 0:
        return []
    # Stable input order makes every grouped reduction below reproducible
    # even when the caller hands us an unsorted event frame.
    if not assume_sorted:
        fills = fills.sort(
            [
                "wallet",
                "condition_id",
                "token_symbol",
                "timestamp",
                "log_index",
                "transaction_hash",
                "role",
            ]
        )

    resolved = fills.filter(
        pl.col("yes_settlement").is_not_null()
        & pl.col("token_settlement").is_not_null()
        & pl.col("resolved_ts_utc").is_not_null()
        & (pl.col("resolved_ts_utc") <= as_of_dt)
    )

    all_stats = fills.group_by("wallet").agg(
        pl.len().alias("total_fills_count"),
        pl.col("usd_amount").sum().alias("all_notional_usd"),
        (pl.col("role") == "maker").mean().alias("maker_share"),
        pl.col("timestamp_utc").min().alias("first_trade_ts_utc"),
        pl.col("timestamp_utc").max().alias("last_trade_ts_utc"),
    )

    if resolved.height == 0:
        return []

    token_flows = _clamped_token_flows(resolved)
    condition_pnl = (
        token_flows.group_by(["wallet", "condition_id"])
        .agg(pl.col("_token_pnl_usd").sum().alias("condition_pnl_usd"))
    )
    per_condition = condition_pnl.group_by("wallet").agg(
        pl.col("condition_pnl_usd").sum().alias("net_pnl_usd"),
        (pl.col("condition_pnl_usd") > 0).sum().alias("_wins"),
        pl.len().alias("resolved_markets_count"),
    )

    resolved_notional = resolved.group_by("wallet").agg(
        pl.col("usd_amount").sum().alias("total_notional_usd")
    )

    clv_fills = fills.select("wallet", "clv", "usd_amount").filter(
        pl.col("clv").is_not_null()
    )
    clv_stats = clv_fills.group_by("wallet").agg(
        (pl.col("clv") * pl.col("usd_amount")).sum().alias("_clv_weighted"),
        pl.col("usd_amount").sum().alias("_clv_notional"),
        pl.len().alias("clv_trades_count"),
    )

    table = (
        all_stats.join(resolved_notional, on="wallet", how="inner")
        .join(per_condition, on="wallet", how="inner")
        .join(clv_stats, on="wallet", how="left")
    )

    table = table.with_columns(
        pl.col("resolved_markets_count").cast(pl.Int64),
        pl.col("total_fills_count").cast(pl.Int64),
        (pl.col("_wins") / pl.col("resolved_markets_count")).alias("win_rate"),
        pl.when(pl.col("total_notional_usd") > 0)
        .then(pl.col("net_pnl_usd") / pl.col("total_notional_usd"))
        .otherwise(0.0)
        .alias("raw_roi"),
        pl.when(
            pl.col("_clv_notional").is_not_null() & (pl.col("_clv_notional") > 0)
        )
        .then(pl.col("_clv_weighted") / pl.col("_clv_notional"))
        .otherwise(None)
        .alias("raw_clv"),
        pl.col("clv_trades_count").fill_null(0).cast(pl.Int64),
        pl.col("_clv_notional").fill_null(0.0),
    )

    eligible = table.filter(
        (pl.col("resolved_markets_count") >= min_resolved_markets)
        & (pl.col("total_notional_usd") >= min_notional_usd)
    ).sort("wallet")
    # Shrink toward the eligible population at ``as_of``.  Volume weighting
    # keeps a handful of tiny wallets from setting the prior.  Sorting by
    # wallet makes the floating-point reduction order stable across calls.
    if eligible.height:
        weight = eligible.get_column("total_notional_usd")
        weight_sum = float(weight.sum())
        if weight_sum > 0:
            population_mean_roi = float(
                (eligible.get_column("raw_roi") * weight).sum() / weight_sum
            )
        else:
            population_mean_roi = float(eligible.get_column("raw_roi").mean() or 0.0)
        clv_rows = eligible.filter(pl.col("raw_clv").is_not_null()).sort("wallet")
        clv_weight = clv_rows.get_column("_clv_notional")
        clv_weight_sum = float(clv_weight.sum())
        if clv_weight_sum > 0:
            population_mean_clv = float(
                (clv_rows.get_column("raw_clv") * clv_weight).sum() / clv_weight_sum
            )
        elif clv_rows.height:
            population_mean_clv = float(clv_rows.get_column("raw_clv").mean() or 0.0)
        else:
            population_mean_clv = 0.0
    else:
        population_mean_roi = 0.0
        population_mean_clv = 0.0

    n = pl.col("resolved_markets_count").cast(pl.Float64)
    n_clv = pl.col("clv_trades_count").cast(pl.Float64)
    lam = float(shrinkage_lambda)
    table = eligible.with_columns(
        pl.lit(population_mean_roi).alias("population_mean_roi"),
        pl.lit(population_mean_clv).alias("population_mean_clv"),
        (
            (n / (n + lam)) * pl.col("raw_roi")
            + (lam / (n + lam)) * population_mean_roi
        ).alias("shrunk_roi"),
        pl.when(pl.col("raw_clv").is_not_null())
        .then(
            (n_clv / (n_clv + lam)) * pl.col("raw_clv")
            + (lam / (n_clv + lam)) * population_mean_clv
        )
        .otherwise(None)
        .alias("shrunk_clv"),
    )

    table = table.sort(
        [metric, "net_pnl_usd", "wallet"],
        descending=[True, True, False],
        nulls_last=True,
    ).with_row_index("_zero_based").with_columns(
        (pl.col("_zero_based") + 1).cast(pl.Int64).alias("rank")
    )

    if top_k:
        table = table.head(top_k)
    else:
        table = table.head(0)

    output: list[dict[str, Any]] = []
    for row in table.iter_rows(named=True):
        output.append(
            {
                "rank": int(row["rank"]),
                "wallet": row["wallet"],
                # The ranking metric travels with the row so a normaliser never
                # has to guess which stored metric produced the order.
                "metric": metric,
                "metric_value": None
                if row[metric] is None
                else float(row[metric]),
                "resolved_markets_count": int(row["resolved_markets_count"]),
                "total_fills_count": int(row["total_fills_count"]),
                "total_notional_usd": float(row["total_notional_usd"]),
                "all_notional_usd": float(row["all_notional_usd"]),
                "net_pnl_usd": float(row["net_pnl_usd"]),
                "raw_roi": float(row["raw_roi"]),
                "population_mean_roi": float(row["population_mean_roi"]),
                "shrunk_roi": float(row["shrunk_roi"]),
                "raw_clv": None if row["raw_clv"] is None else float(row["raw_clv"]),
                "shrunk_clv": None
                if row["shrunk_clv"] is None
                else float(row["shrunk_clv"]),
                "clv_trades_count": int(row["clv_trades_count"]),
                "population_mean_clv": float(row["population_mean_clv"]),
                "win_rate": float(row["win_rate"]),
                "maker_share": float(row["maker_share"]),
                "first_trade_ts_utc": _iso(row["first_trade_ts_utc"]),
                "last_trade_ts_utc": _iso(row["last_trade_ts_utc"]),
            }
        )
    return output


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


__all__ = [
    "DEFAULT_STREAM_CHUNK_ROWS",
    "MARKOUT_WINDOWS_S",
    "PHASES",
    "STREAM_MEMORY_LIMIT",
    "STREAM_THREADS",
    "extract_wallet_events",
    "extract_wallet_events_to_parquet",
    "rank_top_traders_as_of",
]
