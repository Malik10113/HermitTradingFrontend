"""Monthly point-in-time top-trader leaderboards.

The factor model's snapshot read model answers "who ranks where at one
instant".  This module answers the cumulative question the dashboard also
needs: for every month end from the first month of the tape to the last, rank
the top traders using every fill and every resolved market from the start of
the data through that month end.

The heavy work is deliberately split in two:

* Polars extracts a compact, numeric event frame (wallet/condition ids stay
  strings, but markouts and other factor-only columns are not computed);
* DuckDB clamps each wallet's per-token position and aggregates per
  condition and per wallet-month, spilling to ``var/cache`` when needed.

When the canonical wallet-event cache (``config.TRADER_TAPE_EVENTS_PATH``) is
present and current, the Polars step is skipped entirely and DuckDB projects
the compact columns straight from that Parquet file.

The resulting monthly rows keep the same causal semantics as
``rank_top_traders_as_of``: only trades at or before the month end enter a
month, and a market contributes only once ``resolved_ts <= month end``.  The
artifact is a deterministic JSON payload under ``var/factors``; the read
function never invents a value and never reads a stale data version.
"""

from __future__ import annotations

import calendar
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import duckdb
import polars as pl
import pyarrow.parquet as pq

from backend import config
from backend.data._parquet import read_metadata, write_metadata_file
from backend.data.sources import MissingDatasetError
from backend.data.versions import factor_data_version, fingerprint

from . import (
    ACTIVE_WINDOW_DAYS,
    DEFAULT_MIN_NOTIONAL_USD,
    DEFAULT_MIN_RESOLVED_MARKETS,
    DEFAULT_SHRINKAGE_LAMBDA,
    DEFAULT_TOP_K,
    MID_BAND_PRICE_HIGH,
    MID_BAND_PRICE_LOW,
    MONTHLY_COHORT_PRESETS,
    RANKING_METRICS,
    classify_sharp_cohorts,
    compute_notional_shrunk_roi,
)
from .tape import (
    _CACHE_COLUMNS,
    _DIRECTIONS,
    _EVENT_COLUMNS,
    _TOKEN_FROM_VENUE_SIDE,
    _as_frame,
    _closing_prices,
    _condition_cutoffs,
    _epoch_utc,
    _fingerprint_expr,
    _resolution_times,
    _settlement_map,
    _utc_expr,
)

BUILDER_VERSION = "trader_monthly_leaderboards_v2"
ARTIFACT_SCHEMA_VERSION = 3
#: The only markets columns ``_resolution_times`` reads.  The registered table
#: is 4.05 M rows wide, so the parquet read projects these two instead of
#: materialising the full width.
MARKETS_RESOLUTION_COLUMNS: tuple[str, ...] = ("condition_id", "end_date")
#: Register entry the markets input belongs to; a missing table or column is
#: reported under this name so the error points at ``docs/DATA_REGISTER.md``.
MARKETS_DATASET = "polymarket_markets"
#: DuckDB is allowed to spill to disk rather than grow the process to the OOM
#: point on the full 7.7M-fill tape.
DUCKDB_MEMORY_LIMIT = "4GB"
#: Fixed so a rebuild is bit-for-bit reproducible: parallel aggregation can
#: change the last floating-point bit of a sum.
DUCKDB_THREADS = 1


# ---------------------------------------------------------------------------
# Month grid
# ---------------------------------------------------------------------------


def _month_index(moment: datetime) -> int:
    return moment.year * 12 + (moment.month - 1)


def _month_start(index: int) -> datetime:
    year, month = divmod(index, 12)
    return datetime(year, month + 1, 1, tzinfo=timezone.utc)


def _month_end(index: int) -> datetime:
    start = _month_start(index)
    day = calendar.monthrange(start.year, start.month)[1]
    return datetime(
        start.year, start.month, day, 23, 59, 59, 999999, tzinfo=timezone.utc
    )


def month_ends_between(first_ts: int, last_ts: int) -> list[datetime]:
    """Every month end from the month containing ``first_ts`` to ``last_ts``.

    Month 0 is the month the tape starts in, month 1 the next calendar month,
    and so on through the month containing the last observed fill.  The end of
    the final month is used even when the tape stops mid-month: the ranking at
    that instant is the same set of fills the tape contains, and the caller sees
    the actual ``window_end_utc`` separately.
    """
    first = datetime.fromtimestamp(int(first_ts), tz=timezone.utc)
    last = datetime.fromtimestamp(int(last_ts), tz=timezone.utc)
    first_index, last_index = _month_index(first), _month_index(last)
    return [_month_end(index) for index in range(first_index, last_index + 1)]


def _iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Markets input (explicit, projected, fingerprinted)
# ---------------------------------------------------------------------------


def _resolve_markets_path(markets_path: Path | str | None) -> Path:
    """The markets table a call reads: the caller's override or the default.

    The default is read off ``config`` at call time, so a caller that rebinds
    ``config.MARKETS`` is hashed and read as the file it names.
    """
    return Path(markets_path) if markets_path is not None else Path(config.MARKETS)


def _markets_frame(
    markets_path: Path | str | pl.DataFrame | None,
) -> pl.DataFrame:
    """Only the markets columns the resolution step actually needs.

    ``_resolution_times`` reads ``condition_id`` and ``end_date`` and nothing
    else, so a path is read with those columns projected instead of
    materialising the full 4.05 M-row width.

    The markets table is a registered input to ``resolved_ts``, so absence is
    loud: a file named by the caller that does not exist, or any table (file or
    frame) without those columns, raises
    :class:`~backend.data.sources.MissingDatasetError` naming the registered
    dataset and the missing column.  An empty frame there would silently drop
    the ``end_date`` lower bound.  The one tolerated absence is the *default*
    (``config.MARKETS``), which the factor layer treats as an explicit absence
    exactly as ``tape._as_frame`` documents: only that un-restored default lets
    ``resolved_ts`` fall back to ``event_date + 1 day``.
    """
    if isinstance(markets_path, pl.DataFrame):
        missing = [
            column
            for column in MARKETS_RESOLUTION_COLUMNS
            if column not in markets_path.columns
        ]
        if missing:
            raise MissingDatasetError(
                MARKETS_DATASET,
                Path(config.MARKETS),
                f"The markets frame lacks the required column(s) {missing}; "
                "resolved_ts cannot be derived without them.",
            )
        return markets_path.select(list(MARKETS_RESOLUTION_COLUMNS))
    named = markets_path is not None
    path = _resolve_markets_path(markets_path)
    if not path.exists():
        if named:
            raise MissingDatasetError(MARKETS_DATASET, path)
        return pl.DataFrame()
    available = pq.ParquetFile(path).schema_arrow.names
    missing = [
        column for column in MARKETS_RESOLUTION_COLUMNS if column not in available
    ]
    if missing:
        raise MissingDatasetError(
            MARKETS_DATASET,
            path,
            f"The table lacks the required column(s) {missing}; "
            "resolved_ts cannot be derived without them.",
        )
    return pl.read_parquet(path, columns=list(MARKETS_RESOLUTION_COLUMNS))


def _markets_inputs(
    markets_path: Path | str | pl.DataFrame | None = None,
) -> dict[str, Any]:
    """Path plus content fingerprint of the markets table, for the artifact.

    ``factor_data_version`` hashes the markets table too, so a markets edit
    already changes the data version.  The ``(path, size, mtime_ns, rows)``
    fingerprint the rest of the data layer uses is kept as belt and braces: it
    records which file the stored artifact's ``resolved_ts`` was derived from
    and lets the read path reject that artifact even before the version is
    recalculated.  An unchanged file keeps an identical fingerprint.
    """
    if isinstance(markets_path, pl.DataFrame):
        return {"markets_path": None, "markets_fingerprint": None}
    path = _resolve_markets_path(markets_path)
    if not path.exists():
        return {"markets_path": None, "markets_fingerprint": None}
    stat = fingerprint(path)
    try:
        rows: int | None = int(pq.ParquetFile(path).metadata.num_rows)
    except Exception:  # noqa: BLE001 - a malformed footer must not decide validity
        rows = None
    return {
        "markets_path": stat.path,
        "markets_fingerprint": [stat.path, stat.size, stat.mtime_ns, rows],
    }


# ---------------------------------------------------------------------------
# Compact event extraction
# ---------------------------------------------------------------------------


def _compact_events(
    *,
    tape_path: Path | None = None,
    lifecycle_path: Path | None = None,
    settlement_path: Path | None = None,
    results_path: Path | None = None,
    markets_path: Path | pl.DataFrame | None = None,
    include_maker: bool = True,
    include_taker: bool = True,
) -> tuple[pl.DataFrame, int, int]:
    """Explode the tape into the numeric columns the monthly ranking needs.

    This mirrors the causal derivations in :mod:`backend.data.factors.tape`
    (closing token price, settlement, resolution time, CLV) but deliberately
    omits the factor-only markout columns.  The returned frame is small enough
    to hand to DuckDB without materialising the full 33-column contract.

    ``markets_path`` is the markets table ``resolved_ts`` is derived from.  It
    defaults to ``config.MARKETS`` (read at call time) and is read with only
    :data:`MARKETS_RESOLUTION_COLUMNS` projected, so the input is explicit and
    the full-width table is never materialised; the same path is fingerprinted
    into the artifact by :func:`_markets_inputs`.
    """
    if not include_maker and not include_taker:
        raise ValueError("include_maker and include_taker cannot both be false")

    tape = _as_frame(
        tape_path,
        name="football moneyline tape",
        default=config.FOOTBALL_TAPE,
        required=True,
    )
    lifecycle = _as_frame(
        lifecycle_path, name="match lifecycle", default=config.LIFECYCLE_PATH
    )
    settlement = _as_frame(
        settlement_path, name="settlement", default=config.SETTLEMENT_PATH
    )
    results = _as_frame(
        results_path, name="polymarket results", default=config.POLYMARKET_MARKETS
    )

    required = (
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
    missing = [column for column in required if column not in tape.columns]
    if missing:
        raise ValueError(
            f"football moneyline tape is missing required columns: {missing}"
        )

    canonical = tape.with_columns(
        pl.col("timestamp").cast(pl.Int64),
        pl.col("price_yes").cast(pl.Float64),
        pl.col("usd_amount").cast(pl.Float64),
        pl.col("token_amount").cast(pl.Float64),
        pl.col("log_index").cast(pl.Int64)
        if "log_index" in tape.columns
        else pl.lit(0, dtype=pl.Int64),
        pl.col("transaction_hash").cast(pl.Utf8)
        if "transaction_hash" in tape.columns
        else pl.lit("", dtype=pl.Utf8),
        pl.col("event_date")
        if "event_date" in tape.columns
        else pl.lit(None, dtype=pl.Date),
    ).with_columns(
        pl.col("nonusdc_side")
        .cast(pl.Utf8)
        .str.to_lowercase()
        .replace_strict(_TOKEN_FROM_VENUE_SIDE, default=None)
        .alias("token_symbol"),
        pl.col("maker_direction").str.to_uppercase().alias("maker_direction"),
        pl.col("taker_direction").str.to_uppercase().alias("taker_direction"),
    )

    venue_sides = {
        str(value).lower()
        for value in canonical.get_column("nonusdc_side").drop_nulls().unique().to_list()
    }
    unknown = venue_sides.difference(_TOKEN_FROM_VENUE_SIDE)
    if unknown:
        raise ValueError(
            f"unrecognised nonusdc_side values in the tape: {sorted(unknown)}"
        )
    for column in ("maker_direction", "taker_direction"):
        values = {
            str(value).upper()
            for value in canonical.get_column(column).drop_nulls().unique().to_list()
        }
        if values.difference(_DIRECTIONS):
            raise ValueError(f"unrecognised {column} values: {sorted(values)}")

    if canonical.height == 0:
        raise ValueError(
            "the football tape produced no fills; register the dataset before "
            "building monthly leaderboards (see docs/DATA_REGISTER.md)"
        )

    # Small per-condition maps.  These reuse the exact helpers the point-in-time
    # ranking uses, so the monthly path never re-implements the closing price,
    # settlement or resolution-time rules.
    cutoffs = _condition_cutoffs(
        canonical, lifecycle if lifecycle.height else None
    )
    closing = _closing_prices(
        canonical.select(
            pl.col("condition_id"),
            pl.col("timestamp"),
            pl.col("log_index"),
            pl.col("price_yes"),
        ),
        cutoffs,
    )
    settlement_map = _settlement_map(settlement, results)
    resolution = _resolution_times(
        canonical,
        lifecycle if lifecycle.height else None,
        _markets_frame(markets_path),
    )

    # Free the full tape before the role explosion; `canonical` keeps only the
    # columns both sides actually need.
    canonical = canonical.select(
        "condition_id",
        "match_key",
        "timestamp",
        "log_index",
        "transaction_hash",
        "token_symbol",
        "price_yes",
        "usd_amount",
        "token_amount",
        "maker",
        "taker",
        "maker_direction",
        "taker_direction",
    )

    def role_events(role: str, wallet_column: str, direction_column: str) -> pl.DataFrame:
        side = pl.col(direction_column)
        return canonical.select(
            pl.col(wallet_column).alias("wallet"),
            pl.lit(role).alias("role"),
            pl.col("condition_id"),
            pl.col("match_key"),
            pl.col("timestamp"),
            pl.col("log_index"),
            pl.col("transaction_hash"),
            pl.col("token_symbol"),
            side.alias("side"),
            pl.col("price_yes"),
            pl.col("usd_amount"),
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

    events = pl.concat(
        [
            role_events("taker", "taker", "taker_direction"),
            role_events("maker", "maker", "maker_direction"),
        ]
    )
    canonical = None
    tape = None
    del canonical, tape

    events = events.with_columns(_epoch_utc("timestamp").alias("timestamp_utc"))
    if lifecycle.height:
        lifecycle_frame = lifecycle.select(
            pl.col("match_key"),
            _utc_expr("actual_kickoff_utc").alias("actual_kickoff_utc"),
            _utc_expr("actual_end_utc").alias("actual_end_utc"),
        ).unique(subset=["match_key"], keep="first")
        events = events.join(lifecycle_frame, on="match_key", how="left")
    else:
        events = events.with_columns(
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_kickoff_utc"),
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_end_utc"),
        )
    events = events.join(closing, on="condition_id", how="left")
    events = events.join(settlement_map, on="condition_id", how="left")
    events = events.join(resolution, on="condition_id", how="left")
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
    # The frozen definition only calls a fill pre-kickoff when the kickoff is
    # actually known; a missing lifecycle row stays NULL and is excluded from
    # both the pre-kickoff and the in-play bucket downstream (never fabricated
    # into in-play, per AGENTS.md §5).
    pre_kickoff = (
        pl.when(pl.col("actual_kickoff_utc").is_null())
        .then(None)
        .otherwise(before_kickoff)
        .alias("pre_kickoff")
    )
    events = events.with_columns(
        pl.when(pl.col("close_token_price").is_not_null() & before_kickoff)
        .then(
            pl.when(pl.col("side") == "BUY")
            .then(pl.col("close_token_price") - pl.col("exec_price"))
            .otherwise(pl.col("exec_price") - pl.col("close_token_price"))
        )
        .otherwise(None)
        .alias("clv")
    )

    first_ts = int(events.get_column("timestamp").min())
    last_ts = int(events.get_column("timestamp").max())

    compact = events.select(
        pl.col("wallet"),
        pl.col("condition_id"),
        pl.col("timestamp"),
        pl.col("log_index"),
        _fingerprint_expr().alias("tx_hash"),
        (pl.col("token_symbol") == "YES").alias("is_yes"),
        (pl.col("role") == "maker").alias("is_maker"),
        pl.col("signed_tokens"),
        pl.col("cost_usd"),
        pl.col("usd_amount"),
        pl.col("clv"),
        pl.col("yes_settlement"),
        pl.col("token_settlement"),
        pl.col("resolved_ts"),
        pl.col("side"),
        pl.col("exec_price"),
        pre_kickoff,
    )
    if not include_maker:
        compact = compact.filter(~pl.col("is_maker"))
    if not include_taker:
        compact = compact.filter(pl.col("is_maker"))
    if compact.height == 0:
        raise ValueError("no wallet events remain after the role filter")
    return compact, first_ts, last_ts


# ---------------------------------------------------------------------------
# Canonical event cache fast path
# ---------------------------------------------------------------------------


def _event_cache_path(
    *,
    tape_path: Path | pl.DataFrame | None,
    lifecycle_path: Path | pl.DataFrame | None,
    settlement_path: Path | pl.DataFrame | None,
    results_path: Path | pl.DataFrame | None,
    markets_path: Path | pl.DataFrame | None = None,
) -> Path | None:
    """The canonical wallet-event cache, but only when it is provably current.

    The cache bakes in the default tape/lifecycle/settlement/results/markets
    joins, so any custom input (or an in-memory tape/markets frame) falls back
    to ``_compact_events``.  A missing, empty, malformed, wrong-schema or
    versionless cache is never an error: the caller keeps the Polars path,
    which computes the same numbers.
    """
    if isinstance(tape_path, pl.DataFrame):
        return None
    if tape_path is not None and Path(tape_path) != Path(config.FOOTBALL_TAPE):
        return None
    if isinstance(markets_path, pl.DataFrame):
        return None
    if markets_path is not None:
        # The cache's ``resolved_ts`` was derived from the default markets
        # table; a caller naming another one must not inherit those rows.
        return None
    if any(
        path is not None
        for path in (lifecycle_path, settlement_path, results_path)
    ):
        return None

    path = Path(config.TRADER_TAPE_EVENTS_PATH)
    try:
        if not path.exists() or path.stat().st_size <= 0:
            return None
        parquet = pq.ParquetFile(path)
        metadata = parquet.metadata
        if metadata is None or metadata.num_rows <= 0:
            return None
        if not set(_CACHE_COLUMNS).issubset(parquet.schema_arrow.names):
            return None

        version = factor_data_version()
        if read_metadata(path).get("data_version") == version:
            return path
        sidecar = path.with_suffix(".meta.json")
        if sidecar.exists():
            marker = json.loads(sidecar.read_text())
            if (
                isinstance(marker, dict)
                and marker.get("data_version") == version
                and int(marker.get("row_count", -1)) == metadata.num_rows
            ):
                return path
        return None
    except Exception:  # a malformed cache footer or sidecar must never raise
        return None


def _cache_timestamp_bounds(path: Path) -> tuple[int, int] | None:
    """First and last wallet-event timestamps in the cache, ``None`` if empty.

    Computed before the role filter, matching ``_compact_events`` where the
    bounds come from every exploded event.
    """
    connection = duckdb.connect()
    try:
        connection.execute("SET TimeZone='UTC'")
        connection.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
        connection.execute(f"SET threads={DUCKDB_THREADS}")
        source = path.as_posix().replace("'", "''")
        row = connection.execute(
            f"SELECT MIN(timestamp), MAX(timestamp) FROM read_parquet('{source}') "
            "WHERE role IN ('maker', 'taker')"
        ).fetchone()
    finally:
        connection.close()
    if row is None or row[0] is None or row[1] is None:
        return None
    return int(row[0]), int(row[1])


# ---------------------------------------------------------------------------
# DuckDB aggregation
# ---------------------------------------------------------------------------


def _aggregate(
    events: pl.DataFrame | Path,
    *,
    cache_dir: Path,
    include_maker: bool = True,
    include_taker: bool = True,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Clamp token positions and return per-condition and wallet-month stats.

    ``events`` is either the compact Polars frame produced by
    ``_compact_events`` or the canonical wallet-event Parquet cache read
    directly in DuckDB.  ``condition_stats`` has one row per
    ``(wallet, condition)`` with the final realised PnL of that market, its
    resolved notional and the moment the outcome became knowable.
    ``fill_months`` has one row per ``(wallet, month)`` with counts, notional,
    maker fills and CLV sums.
    """
    if not include_maker and not include_taker:
        raise ValueError("include_maker and include_taker cannot both be false")
    cache_dir.mkdir(parents=True, exist_ok=True)
    temp_path = cache_dir / f".monthly-events.{os.getpid()}.parquet"
    try:
        con = duckdb.connect()
        try:
            con.execute("SET TimeZone='UTC'")
            con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
            con.execute(f"SET temp_directory='{cache_dir.as_posix()}'")
            con.execute(f"SET threads={DUCKDB_THREADS}")
            con.execute("SET preserve_insertion_order=false")
            if isinstance(events, Path):
                source = events.as_posix().replace("'", "''")
                roles = ""
                if not include_maker:
                    roles += " AND role <> 'maker'"
                if not include_taker:
                    roles += " AND role <> 'taker'"
                con.execute(
                    f"""
                    CREATE TEMP TABLE events AS
                    SELECT wallet, condition_id, timestamp, log_index,
                           tx_fingerprint AS tx_hash,
                           (token_symbol = 'YES') AS is_yes,
                           (role = 'maker') AS is_maker,
                           signed_tokens, cost_usd, usd_amount, clv,
                           yes_settlement, token_settlement, resolved_ts,
                           side, exec_price,
                           CASE WHEN actual_kickoff_utc IS NULL THEN NULL
                                ELSE to_timestamp(timestamp) <= actual_kickoff_utc
                           END AS pre_kickoff
                    FROM read_parquet('{source}')
                    WHERE role IN ('maker', 'taker'){roles}
                    """
                )
                if (
                    int(con.execute("SELECT count(*) FROM events").fetchone()[0])
                    == 0
                ):
                    raise ValueError("no wallet events remain after the role filter")
            else:
                # Deterministic scan order: the row order pins the floating
                # point summation order, so the frame path and the cache path
                # (written in ``tape._EVENT_SORT_COLUMNS`` order) agree bit for
                # bit.  ``is_maker`` descending mirrors the cache's
                # ``role`` ascending order (``maker`` before ``taker``).
                ordered = events.sort(
                    by=[
                        "condition_id",
                        "timestamp",
                        "log_index",
                        "tx_hash",
                        "is_maker",
                        "wallet",
                    ],
                    descending=[False, False, False, False, True, False],
                    nulls_last=False,
                )
                ordered.write_parquet(temp_path, compression="zstd")
                path = temp_path.as_posix().replace("'", "''")
                con.execute(
                    f"""
                    CREATE TEMP TABLE events AS
                    SELECT wallet, condition_id, timestamp, log_index, tx_hash,
                           is_yes, is_maker, signed_tokens, cost_usd, usd_amount,
                           clv, yes_settlement, token_settlement, resolved_ts,
                           side, exec_price, pre_kickoff
                    FROM read_parquet('{path}')
                    """
                )
            con.execute(
                """
                CREATE TEMP TABLE cum AS
                SELECT *,
                  sum(coalesce(signed_tokens, 0)) OVER (
                    PARTITION BY wallet, condition_id, is_yes
                    ORDER BY timestamp, log_index, tx_hash
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                  ) AS cum
                FROM events
                """
            )
            con.execute(
                """
                CREATE TEMP TABLE pos AS
                SELECT *,
                  cum - least(0, min(cum) OVER (
                    PARTITION BY wallet, condition_id, is_yes
                    ORDER BY timestamp, log_index, tx_hash
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                  )) AS position
                FROM cum
                """
            )
            con.execute("DROP TABLE cum")
            con.execute(
                """
                CREATE TEMP TABLE deltas AS
                SELECT *,
                  position - coalesce(lag(position) OVER (
                    PARTITION BY wallet, condition_id, is_yes
                    ORDER BY timestamp, log_index, tx_hash
                  ), 0) AS delta
                FROM pos
                """
            )
            con.execute("DROP TABLE pos")
            con.execute(
                """
                CREATE TEMP TABLE condition_stats AS
                SELECT wallet, condition_id,
                  sum(
                    delta * token_settlement
                    - (CASE
                         WHEN signed_tokens < 0
                           THEN cost_usd * ((-delta) / abs(signed_tokens))
                         WHEN signed_tokens = 0 THEN 0
                         ELSE cost_usd
                       END)
                  ) AS pnl,
                  sum(usd_amount) AS notional,
                  max(resolved_ts) AS resolved_ts,
                  max(yes_settlement) AS yes_settlement
                FROM deltas
                GROUP BY wallet, condition_id
                """
            )
            con.execute("DROP TABLE deltas")
            con.execute(
                f"""
                CREATE TEMP TABLE fill_months AS
                SELECT wallet,
                  year(to_timestamp(timestamp)) * 12
                    + month(to_timestamp(timestamp)) - 1 AS month_idx,
                  count(*) AS fills,
                  sum(usd_amount) AS notional,
                  sum(CASE WHEN is_maker THEN 1 ELSE 0 END) AS maker_fills,
                  sum(CASE WHEN clv IS NOT NULL THEN clv * usd_amount ELSE 0 END)
                    AS clv_weighted,
                  sum(CASE WHEN clv IS NOT NULL THEN usd_amount ELSE 0 END)
                    AS clv_notional,
                  count(clv) AS clv_count,
                  min(timestamp) AS first_ts,
                  max(timestamp) AS last_ts,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                           THEN usd_amount ELSE 0 END) AS resolved_notional,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                            AND pre_kickoff IS TRUE
                           THEN usd_amount ELSE 0 END) AS pre_notional,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                            AND pre_kickoff IS TRUE
                           THEN (token_settlement - exec_price) * signed_tokens
                           ELSE 0 END) AS pre_pnl,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                            AND pre_kickoff IS FALSE
                           THEN usd_amount ELSE 0 END) AS inplay_notional,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                            AND pre_kickoff IS FALSE
                           THEN (token_settlement - exec_price) * signed_tokens
                           ELSE 0 END) AS inplay_pnl,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                            AND NOT is_yes AND side = 'BUY'
                           THEN usd_amount ELSE 0 END) AS no_buy_notional,
                  sum(CASE WHEN token_settlement IS NOT NULL
                            AND resolved_ts IS NOT NULL
                            AND exec_price >= {float(MID_BAND_PRICE_LOW)}
                            AND exec_price <= {float(MID_BAND_PRICE_HIGH)}
                           THEN usd_amount ELSE 0 END) AS mid_band_notional
                FROM events
                GROUP BY wallet, month_idx
                """
            )
            conditions = con.sql("SELECT * FROM condition_stats").pl()
            fills = con.sql("SELECT * FROM fill_months").pl()
        finally:
            con.close()
        return conditions, fills
    finally:
        temp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Monthly ranking
# ---------------------------------------------------------------------------


def _sentinel_null(column: str, sentinel: int) -> pl.Expr:
    return (
        pl.when(pl.col(column) == sentinel)
        .then(None)
        .otherwise(pl.col(column))
        .alias(column)
    )


def _rank_payload(
    conditions: pl.DataFrame,
    fills: pl.DataFrame,
    *,
    first_ts: int,
    last_ts: int,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
    inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    window_start = datetime.fromtimestamp(int(first_ts), tz=timezone.utc)
    window_end = datetime.fromtimestamp(int(last_ts), tz=timezone.utc)
    months = month_ends_between(first_ts, last_ts)
    month_index = [_month_index(moment) for moment in months]

    resolved = conditions.filter(
        pl.col("yes_settlement").is_not_null()
        & pl.col("resolved_ts").is_not_null()
    )
    if resolved.height:
        resolved = resolved.with_columns(
            (
                pl.from_epoch(pl.col("resolved_ts").cast(pl.Int64), time_unit="s")
                .dt.year()
                * 12
                + pl.from_epoch(pl.col("resolved_ts").cast(pl.Int64), time_unit="s").dt.month()
                - 1
            ).alias("month_idx")
        )
        condition_m = resolved.group_by(["wallet", "month_idx"]).agg(
            pl.col("pnl").sum().alias("net_pnl_usd"),
            (pl.col("pnl") > 0).sum().alias("wins"),
            pl.len().alias("resolved_markets_count"),
            pl.col("notional").sum().alias("total_notional_usd"),
        )
    else:
        condition_m = pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "month_idx": pl.Int32,
                "net_pnl_usd": pl.Float64,
                "wins": pl.UInt32,
                "resolved_markets_count": pl.UInt32,
                "total_notional_usd": pl.Float64,
            }
        )

    fill_m = fills.group_by(["wallet", "month_idx"]).agg(
        pl.col("fills").sum().alias("fills"),
        pl.col("notional").sum().alias("notional"),
        pl.col("maker_fills").sum().alias("maker_fills"),
        pl.col("clv_weighted").sum().alias("clv_weighted"),
        pl.col("clv_notional").sum().alias("clv_notional"),
        pl.col("clv_count").sum().alias("clv_count"),
        pl.col("first_ts").min().alias("first_ts"),
        pl.col("last_ts").max().alias("last_ts"),
        pl.col("resolved_notional").sum().alias("resolved_notional"),
        pl.col("pre_notional").sum().alias("pre_notional"),
        pl.col("pre_pnl").sum().alias("pre_pnl"),
        pl.col("inplay_notional").sum().alias("inplay_notional"),
        pl.col("inplay_pnl").sum().alias("inplay_pnl"),
        pl.col("no_buy_notional").sum().alias("no_buy_notional"),
        pl.col("mid_band_notional").sum().alias("mid_band_notional"),
    )

    wallets = pl.concat(
        [condition_m.select("wallet"), fill_m.select("wallet")]
    ).unique()
    if wallets.height == 0:
        return _empty_payload(
            window_start,
            window_end,
            months,
            top_k=top_k,
            min_resolved_markets=min_resolved_markets,
            min_notional_usd=min_notional_usd,
            shrinkage_lambda=shrinkage_lambda,
            inputs=inputs,
        )

    month_frame = pl.DataFrame(
        {"month_idx": month_index, "month": months}
    ).with_row_index("period_index")
    grid = wallets.join(month_frame.select("month_idx"), how="cross")
    grid = grid.join(
        fill_m.rename(
            {
                "fills": "f_fills",
                "notional": "f_notional",
                "maker_fills": "f_maker",
                "clv_weighted": "f_clv_w",
                "clv_notional": "f_clv_n",
                "clv_count": "f_clv_c",
                "first_ts": "f_first",
                "last_ts": "f_last",
                "resolved_notional": "f_resolved_notional",
                "pre_notional": "f_pre_notional",
                "pre_pnl": "f_pre_pnl",
                "inplay_notional": "f_inplay_notional",
                "inplay_pnl": "f_inplay_pnl",
                "no_buy_notional": "f_no_buy_notional",
                "mid_band_notional": "f_mid_band_notional",
            }
        ),
        on=["wallet", "month_idx"],
        how="left",
    )
    grid = grid.join(
        condition_m.rename(
            {
                "net_pnl_usd": "c_pnl",
                "wins": "c_wins",
                "resolved_markets_count": "c_n",
                "total_notional_usd": "c_notional",
            }
        ),
        on=["wallet", "month_idx"],
        how="left",
    )

    max_ts = 2**62
    grid = grid.with_columns(
        pl.col("f_fills").fill_null(0),
        pl.col("f_notional").fill_null(0.0),
        pl.col("f_maker").fill_null(0.0),
        pl.col("f_clv_w").fill_null(0.0),
        pl.col("f_clv_n").fill_null(0.0),
        pl.col("f_clv_c").fill_null(0),
        pl.col("f_first").fill_null(max_ts),
        pl.col("f_last").fill_null(-max_ts),
        pl.col("c_pnl").fill_null(0.0),
        pl.col("c_wins").fill_null(0),
        pl.col("c_n").fill_null(0),
        pl.col("c_notional").fill_null(0.0),
        pl.col("f_resolved_notional").fill_null(0.0),
        pl.col("f_pre_notional").fill_null(0.0),
        pl.col("f_pre_pnl").fill_null(0.0),
        pl.col("f_inplay_notional").fill_null(0.0),
        pl.col("f_inplay_pnl").fill_null(0.0),
        pl.col("f_no_buy_notional").fill_null(0.0),
        pl.col("f_mid_band_notional").fill_null(0.0),
    ).sort(["wallet", "month_idx"])

    # Keep the uncumulated fill count before the running totals overwrite it:
    # ``active_in_month`` is a per-month fact, not a cumulative one.
    grid = grid.with_columns(pl.col("f_fills").alias("f_fills_month"))

    cumulative = [
        "f_fills",
        "f_notional",
        "f_maker",
        "f_clv_w",
        "f_clv_n",
        "f_clv_c",
        "c_pnl",
        "c_wins",
        "c_n",
        "c_notional",
        "f_resolved_notional",
        "f_pre_notional",
        "f_pre_pnl",
        "f_inplay_notional",
        "f_inplay_pnl",
        "f_no_buy_notional",
        "f_mid_band_notional",
    ]
    grid = grid.with_columns(
        [pl.col(column).cum_sum().over("wallet").alias(column) for column in cumulative]
        + [
            pl.col("f_first").cum_min().over("wallet").alias("f_first"),
            pl.col("f_last").cum_max().over("wallet").alias("f_last"),
        ]
    )
    grid = grid.with_columns(
        _sentinel_null("f_first", max_ts),
        _sentinel_null("f_last", -max_ts),
        pl.when(pl.col("c_n") > 0)
        .then(pl.col("c_wins") / pl.col("c_n"))
        .otherwise(0.0)
        .alias("win_rate"),
        pl.when(pl.col("c_notional") > 0)
        .then(pl.col("c_pnl") / pl.col("c_notional"))
        .otherwise(0.0)
        .alias("raw_roi"),
        pl.when((pl.col("f_clv_n") > 0.0) & (pl.col("f_clv_c") > 0))
        .then(pl.col("f_clv_w") / pl.col("f_clv_n"))
        .otherwise(None)
        .alias("raw_clv"),
        pl.when(pl.col("f_fills") > 0)
        .then(pl.col("f_maker") / pl.col("f_fills"))
        .otherwise(0.0)
        .alias("maker_share"),
    )

    periods: list[dict[str, Any]] = []
    for period in month_frame.iter_rows(named=True):
        index = int(period["period_index"])
        moment = period["month"]
        end = months[index]
        current = grid.filter(pl.col("month_idx") == month_index[index])
        eligible = current.filter(
            (pl.col("c_n") > 0)
            & (pl.col("c_n") >= min_resolved_markets)
            & (pl.col("c_notional") >= min_notional_usd)
        ).sort("wallet")
        leaderboards: dict[str, list[dict[str, Any]]] = {
            metric: [] for metric in RANKING_METRICS
        }
        if eligible.height:
            weight = eligible.get_column("c_notional")
            weight_sum = float(weight.sum())
            population_mean_roi = (
                float((eligible.get_column("raw_roi") * weight).sum() / weight_sum)
                if weight_sum > 0
                else float(eligible.get_column("raw_roi").mean() or 0.0)
            )
            clv_rows = eligible.filter(pl.col("raw_clv").is_not_null())
            clv_weight = clv_rows.get_column("f_clv_n")
            clv_weight_sum = float(clv_weight.sum())
            if clv_weight_sum > 0:
                population_mean_clv = float(
                    (clv_rows.get_column("raw_clv") * clv_weight).sum()
                    / clv_weight_sum
                )
            elif clv_rows.height:
                population_mean_clv = float(
                    clv_rows.get_column("raw_clv").mean() or 0.0
                )
            else:
                population_mean_clv = 0.0

            n = pl.col("c_n").cast(pl.Float64)
            n_clv = pl.col("f_clv_c").cast(pl.Float64)
            lam = float(shrinkage_lambda)
            notional_shrunk = [
                compute_notional_shrunk_roi(
                    float(row["raw_roi"]),
                    population_mean_roi,
                    int(row["c_n"]),
                    float(row["c_notional"]),
                )
                for row in eligible.iter_rows(named=True)
            ]
            scored = eligible.with_columns(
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
                pl.Series("notional_shrunk_roi", notional_shrunk, dtype=pl.Float64),
            )
            for metric in RANKING_METRICS:
                metric_column = "c_pnl" if metric == "net_pnl_usd" else metric
                ranked = (
                    scored.sort(
                        [metric_column, "c_pnl", "wallet"],
                        descending=[True, True, False],
                        nulls_last=True,
                    )
                    .head(top_k)
                    .with_row_index("_zero_based")
                    .with_columns((pl.col("_zero_based") + 1).alias("rank"))
                )
                leaderboards[metric] = [
                    _period_row(row, metric, end)
                    for row in ranked.iter_rows(named=True)
                ]

        periods.append(
            {
                "month": _month_start(month_index[index]).strftime("%Y-%m"),
                "month_start_utc": _iso(_month_start(month_index[index])),
                "month_end_utc": _iso(end),
                "as_of_utc": _iso(end),
                "window_start_utc": _iso(window_start),
                "leaderboards": leaderboards,
            }
        )

    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "builder": BUILDER_VERSION,
        "data_version": factor_data_version(),
        "window_start_utc": _iso(window_start),
        "window_end_utc": _iso(window_end),
        "top_k": top_k,
        "min_resolved_markets": min_resolved_markets,
        "min_notional_usd": min_notional_usd,
        "shrinkage_lambda": shrinkage_lambda,
        "metrics": list(RANKING_METRICS),
        **(inputs if inputs is not None else _markets_inputs()),
        "months": periods,
    }


def _period_row(
    row: dict[str, Any], metric: str, end: datetime
) -> dict[str, Any]:
    def finite(value: Any) -> float | None:
        if value is None:
            return None
        number = float(value)
        return number if math.isfinite(number) else None

    def value(metric: str) -> Any:
        return row.get("c_pnl") if metric == "net_pnl_usd" else row.get(metric)

    def ratio(numerator: Any, denominator: Any) -> float | None:
        if numerator is None or denominator is None:
            return None
        top = float(numerator)
        bottom = float(denominator)
        if bottom <= 0.0:
            return None
        return finite(top / bottom)

    month_end_ns = int(end.timestamp()) * 1_000_000_000 + end.microsecond * 1_000
    if row["f_last"] is None:
        days_since_last_trade: float | None = None
    else:
        last_trade_ns = int(row["f_last"]) * 1_000_000_000
        days_since_last_trade = max(
            0.0, (month_end_ns - last_trade_ns) / 86_400_000_000_000
        )
    active_within_31d = (
        days_since_last_trade is not None
        and days_since_last_trade <= ACTIVE_WINDOW_DAYS
    )

    resolved_notional = float(row["f_resolved_notional"] or 0.0)
    total_notional = float(row["c_notional"] or 0.0)
    n_fills = int(row["f_fills"] or 0)
    clv_trades = int(row["f_clv_c"] or 0)
    shrunk_roi = finite(row["shrunk_roi"])
    shrunk_clv = finite(row["shrunk_clv"])
    is_a2, is_a3 = classify_sharp_cohorts(
        active_within_31d, total_notional, shrunk_roi, shrunk_clv
    )

    return {
        "rank": int(row["rank"]),
        "wallet": row["wallet"],
        "metric": metric,
        "metric_value": finite(value(metric)),
        "resolved_markets_count": int(row["c_n"]),
        "total_fills_count": int(row["f_fills"]),
        "total_notional_usd": finite(row["c_notional"]),
        "all_notional_usd": finite(row["f_notional"]),
        "net_pnl_usd": finite(row["c_pnl"]),
        "raw_roi": finite(row["raw_roi"]),
        "population_mean_roi": finite(row["population_mean_roi"]),
        "shrunk_roi": shrunk_roi,
        "raw_clv": finite(row["raw_clv"]),
        "shrunk_clv": shrunk_clv,
        "clv_trades_count": clv_trades,
        "population_mean_clv": finite(row["population_mean_clv"]),
        "win_rate": finite(row["win_rate"]),
        "maker_share": finite(row["maker_share"]),
        "notional_shrunk_roi": finite(row["notional_shrunk_roi"]),
        "days_since_last_trade": days_since_last_trade,
        "active_within_31d": active_within_31d,
        "active_in_month": int(row["f_fills_month"] or 0) > 0,
        "pre_kickoff_roi": ratio(row["f_pre_pnl"], row["f_pre_notional"]),
        "in_play_roi": ratio(row["f_inplay_pnl"], row["f_inplay_notional"]),
        "no_buy_notional_share": (
            float(row["f_no_buy_notional"] or 0.0) / resolved_notional
            if resolved_notional > 0.0
            else 0.0
        ),
        "mid_band_notional_share": (
            float(row["f_mid_band_notional"] or 0.0) / resolved_notional
            if resolved_notional > 0.0
            else 0.0
        ),
        "clv_coverage_ratio": (
            min(1.0, clv_trades / n_fills) if n_fills > 0 else 0.0
        ),
        "is_a2_scalable_sharp": is_a2,
        "is_a3_whale_sharp": is_a3,
        "first_trade_ts_utc": _iso(
            datetime.fromtimestamp(int(row["f_first"]), tz=timezone.utc)
        )
        if row["f_first"] is not None
        else None,
        "last_trade_ts_utc": _iso(
            datetime.fromtimestamp(int(row["f_last"]), tz=timezone.utc)
        )
        if row["f_last"] is not None
        else None,
    }


def _empty_payload(
    window_start: datetime,
    window_end: datetime,
    months: Sequence[datetime],
    *,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
    inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "builder": BUILDER_VERSION,
        "data_version": factor_data_version(),
        "window_start_utc": _iso(window_start),
        "window_end_utc": _iso(window_end),
        "top_k": top_k,
        "min_resolved_markets": min_resolved_markets,
        "min_notional_usd": min_notional_usd,
        "shrinkage_lambda": shrinkage_lambda,
        "metrics": list(RANKING_METRICS),
        **(inputs if inputs is not None else _markets_inputs()),
        "months": [
            {
                "month": moment.strftime("%Y-%m"),
                "month_start_utc": _iso(_month_start(_month_index(moment))),
                "month_end_utc": _iso(moment),
                "as_of_utc": _iso(moment),
                "window_start_utc": _iso(window_start),
                "leaderboards": {metric: [] for metric in RANKING_METRICS},
            }
            for moment in months
        ],
    }


# ---------------------------------------------------------------------------
# Public build / read
# ---------------------------------------------------------------------------


def build_monthly_leaderboards(
    *,
    tape_path: Path | None = None,
    lifecycle_path: Path | None = None,
    settlement_path: Path | None = None,
    results_path: Path | None = None,
    markets_path: Path | pl.DataFrame | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    shrinkage_lambda: float = DEFAULT_SHRINKAGE_LAMBDA,
    include_maker: bool = True,
    include_taker: bool = True,
    write: bool = True,
) -> dict[str, Any]:
    """Build the monthly top-50 artifact under ``var/factors``.

    ``markets_path`` is the markets table the resolution instants come from;
    it defaults to ``config.MARKETS`` (resolved at call time) and is recorded
    with its content fingerprint on the artifact.  That fingerprint is belt and
    braces on top of ``factor_data_version``, which hashes the markets table
    too: a stored artifact built on a previous file is caught even before the
    version is recalculated.  A missing or malformed markets table raises
    ``MissingDatasetError`` rather than degrading to a shorter resolution bound.

    ``write=False`` is used by the read path when the artifact is absent or its
    ``data_version`` is stale; the computed payload is still returned.
    """
    if top_k < 1:
        raise ValueError("top_k must be at least 1")
    if min_resolved_markets < 0:
        raise ValueError("min_resolved_markets must be >= 0")
    if min_notional_usd < 0:
        raise ValueError("min_notional_usd must be >= 0")
    if shrinkage_lambda < 0:
        raise ValueError("shrinkage_lambda must be >= 0")
    if not include_maker and not include_taker:
        raise ValueError("include_maker and include_taker cannot both be false")

    cache_dir = Path(config.VAR_DIR) / "cache" / "monthly_leaderboards"
    inputs = _markets_inputs(markets_path)
    cache = _event_cache_path(
        tape_path=tape_path,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
        results_path=results_path,
        markets_path=markets_path,
    )
    bounds = _cache_timestamp_bounds(cache) if cache is not None else None
    if bounds is not None:
        first_ts, last_ts = bounds
        conditions, fills = _aggregate(
            cache,
            cache_dir=cache_dir,
            include_maker=include_maker,
            include_taker=include_taker,
        )
    else:
        events, first_ts, last_ts = _compact_events(
            tape_path=tape_path,
            lifecycle_path=lifecycle_path,
            settlement_path=settlement_path,
            results_path=results_path,
            markets_path=markets_path,
            include_maker=include_maker,
            include_taker=include_taker,
        )
        conditions, fills = _aggregate(
            events,
            cache_dir=cache_dir,
            include_maker=include_maker,
            include_taker=include_taker,
        )
    payload = _rank_payload(
        conditions,
        fills,
        first_ts=first_ts,
        last_ts=last_ts,
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
        inputs=inputs,
    )
    if write:
        write_metadata_file(
            Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH),
            payload,
        )
    return payload


def _load_artifact() -> dict[str, Any] | None:
    path = Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def query_top_traders_monthly(
    *,
    metric: str = "shrunk_roi",
    top_k: int | None = None,
    min_resolved_markets: int | None = None,
    min_notional_usd: float | None = None,
    shrinkage_lambda: float | None = None,
    active_only: bool = False,
    cohort: str = "all",
) -> dict[str, Any]:
    """Read the monthly leaderboards and project one ranking metric.

    The artifact carries all three frozen metrics so the dashboard can switch
    without a rebuild.  A missing, stale or parameter-mismatched artifact is
    rebuilt on demand and written back; a malformed request is rejected before
    any data is read.
    """
    if metric not in RANKING_METRICS:
        raise ValueError(f"metric must be one of {RANKING_METRICS}, got {metric!r}")
    if cohort not in MONTHLY_COHORT_PRESETS:
        raise ValueError(
            f"cohort must be one of {MONTHLY_COHORT_PRESETS}, got {cohort!r}"
        )

    artifact = _load_artifact()
    current_version = factor_data_version()
    current_inputs = _markets_inputs()
    source = "stored"
    changed = False
    if (
        artifact is None
        or artifact.get("data_version") != current_version
        or artifact.get("schema_version") != ARTIFACT_SCHEMA_VERSION
        # ``resolved_ts`` is derived from the markets table, which
        # ``factor_data_version`` hashes too; the recorded path and
        # fingerprint are belt and braces, so a stored artifact built on a
        # previous file is caught even before version recalculation.
        or artifact.get("markets_path") != current_inputs["markets_path"]
        or artifact.get("markets_fingerprint") != current_inputs["markets_fingerprint"]
    ):
        changed = True
    else:
        if (
            min_resolved_markets is not None
            and int(artifact.get("min_resolved_markets") or 0) != int(min_resolved_markets)
        ):
            changed = True
        if (
            min_notional_usd is not None
            and float(artifact.get("min_notional_usd") or 0.0)
            != float(min_notional_usd)
        ):
            changed = True
        if (
            shrinkage_lambda is not None
            and float(artifact.get("shrinkage_lambda") or 0.0) != float(shrinkage_lambda)
        ):
            changed = True
    if changed:
        artifact = build_monthly_leaderboards(
            top_k=int(top_k) if top_k is not None else DEFAULT_TOP_K,
            min_resolved_markets=(
                int(min_resolved_markets)
                if min_resolved_markets is not None
                else DEFAULT_MIN_RESOLVED_MARKETS
            ),
            min_notional_usd=(
                float(min_notional_usd)
                if min_notional_usd is not None
                else DEFAULT_MIN_NOTIONAL_USD
            ),
            shrinkage_lambda=(
                float(shrinkage_lambda)
                if shrinkage_lambda is not None
                else DEFAULT_SHRINKAGE_LAMBDA
            ),
            write=True,
        )
        source = "rebuilt"

    stored_top_k = int(artifact.get("top_k") or 0)
    requested_top_k = stored_top_k if top_k is None else int(top_k)
    if requested_top_k < 1:
        raise ValueError("top_k must be at least 1")
    if requested_top_k > stored_top_k:
        raise ValueError(
            f"top_k {requested_top_k} exceeds the built leaderboard size "
            f"{stored_top_k}; rebuild with a larger --top-k"
        )

    months = []
    for period in artifact.get("months", []):
        boards = period.get("leaderboards", {})
        # Filter the stored board first, then take the requested slice: a
        # stored period may hold far more rows than ``top_k``, and slicing
        # before filtering would silently return fewer than ``top_k`` rows.
        rows = list(boards.get(metric, []))
        if active_only:
            rows = [row for row in rows if row.get("active_within_31d")]
        if cohort == "a2_scalable_sharp":
            rows = [row for row in rows if row.get("is_a2_scalable_sharp")]
        elif cohort == "a3_whale_sharp":
            rows = [row for row in rows if row.get("is_a3_whale_sharp")]
        rows = rows[:requested_top_k]
        months.append(
            {
                "month": period.get("month"),
                "month_start_utc": period.get("month_start_utc"),
                "month_end_utc": period.get("month_end_utc"),
                "as_of_utc": period.get("as_of_utc"),
                "window_start_utc": period.get("window_start_utc"),
                "traders": rows,
            }
        )

    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "builder": BUILDER_VERSION,
        "source": source,
        "data_version": artifact.get("data_version", current_version),
        "window_start_utc": artifact.get("window_start_utc"),
        "window_end_utc": artifact.get("window_end_utc"),
        "metric": metric,
        "top_k": requested_top_k,
        "min_resolved_markets": artifact.get("min_resolved_markets"),
        "min_notional_usd": artifact.get("min_notional_usd"),
        "shrinkage_lambda": artifact.get("shrinkage_lambda"),
        "active_only": active_only,
        "cohort": cohort,
        "months": months,
    }


__all__ = [
    "BUILDER_VERSION",
    "build_monthly_leaderboards",
    "month_ends_between",
    "query_top_traders_monthly",
]
