"""Factor artifact persistence and the read model behind the factor API.

``build_factor_artifacts`` owns the whole writer path: it explodes the fill tape
once, writes the cached wallet-event table, snapshots the 18 causal factors at
point-in-time checkpoints, assembles the forward observation panel those
snapshots predict, fits the walk-forward regression and stores the fit beside
the data version that produced it.  Every artefact is written atomically under
``var/factors`` (temp file + ``os.replace``); nothing outside ``var/`` is
touched and no source tape is ever modified.

The four read functions are pure projections over those artefacts (or an
on-the-fly build when the cache is cold): the ranked top traders, one wallet's
profile, the model diagnostics and the skill-weighted market consensus.  They
return plain dictionaries because the API layer owns the response models; the
field names here are the wire contract (see ``frontend/src/api/normalise.ts``).

Everything is UTC.  A timestamp the source did not observe stays ``None``; a
factor that cannot be computed is ``None`` and never a plausible placeholder.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import math
import os
import resource
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import duckdb
import numpy as np
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
from dataclasses import dataclass

from backend import config
from backend.data._parquet import write_metadata_file, write_table
from backend.data.timeutil import as_utc
from backend.data.versions import FACTOR_BUILDER_VERSION, factor_data_version

from . import (
    CORE_18_FACTORS,
    DEFAULT_MIN_NOTIONAL_USD,
    DEFAULT_MIN_RESOLVED_MARKETS,
    DEFAULT_SHRINKAGE_LAMBDA,
    DEFAULT_TOP_K,
    FACTOR_DEFINITIONS,
    FACTOR_IDS,
    HOLDOUT_END_UTC,
    RANKING_METRICS,
)
from .compute import (
    _UNCAPPED_AS_OF_TS,
    _partition_label,
    _clamped_token_flows,
    _compute_trader_factors_prepared,
    _market_table,
    compute_trader_factors_as_of,
    prepare_event_frame,
)
from .regression import (
    FACTOR_ORIENTATION,
    FactorRegressionError,
    fit_factor_regression,
    score_traders_and_consensus,
)
from .tape import (
    _CACHE_COLUMNS,
    _EVENT_COLUMNS,
    _bucket_case,
    _cache_frame,
    _epoch_seconds,
    _rank_many_from_buckets,
    _ranking_connection,
    extract_wallet_events,
    extract_wallet_events_to_parquet,
    rank_top_traders_as_of,
    rank_top_traders_many_as_of,
    read_event_cache,
)

#: How many recent markets a trader profile lists.
RECENT_MARKET_LIMIT = 20
#: Snapshots are spread over at most this many calendar days before switching
#: from a small fixed grid to monthly checkpoints.
SMALL_SPAN_DAYS = 90
SMALL_GRID_POINTS = 4

#: At most this many ``observations-<panel_hash>`` plans live in
#: ``<VAR_DIR>/cache/factors``; the oldest by mtime are evicted after a write.
MAX_OBSERVATIONS_PLANS = 8

#: One message for both guards: a sampled run rewrites the shared event cache
#: and its sidecar, so it may only ever target a redirected ``HTF_VAR``.
SAMPLE_VAR_MESSAGE = (
    "sample builds must write to a dev var: set HTF_VAR=var/dev "
    "(refusing to sample into var/)"
)


class SampleIntoCanonicalVarError(ValueError):
    """A sample build asked to write the events cache under the canonical var."""


#: Event columns the panel builder never reads.  Projects them away on the one
#: full-table read so a 15.5M-row table keeps a smaller footprint; every value
#: the panel, ranking and factor model consume survives.
_PANEL_OMITTED_COLUMNS = frozenset(
    {
        "event_date",
        "close_price_yes",
        "price_yes_1h",
        "price_yes_6h",
        "actual_end_utc",
    }
)
_PANEL_EVENT_COLUMNS = tuple(
    column for column in _EVENT_COLUMNS if column not in _PANEL_OMITTED_COLUMNS
)

#: Columns one observation row reads from the forward trade.
_OBSERVATION_COLUMNS = (
    "wallet",
    "condition_id",
    "match_key",
    "league",
    "leg",
    "resolved_ts",
    "timestamp",
    "token_settlement",
    "token_symbol",
    "exec_price",
    "time_to_kickoff_s",
    "phase",
    "clv",
    "markout_6h",
    # Present only on a frame from ``prepare_event_frame``: the canonical
    # cache's own CLV before ``_normalise_events`` fills in-play values.  The
    # observation target keeps the cache semantics, so a null in-play CLV stays
    # null rather than becoming a derived number.
    "_source_clv",
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _iso(value: Any) -> str | None:
    """Aware datetime / unix seconds -> ISO-8601 UTC with a ``Z`` suffix."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        moment = datetime.fromtimestamp(float(value), tz=timezone.utc)
    elif isinstance(value, date) and not isinstance(value, datetime):
        moment = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    else:
        moment = as_utc(value)
    return moment.isoformat().replace("+00:00", "Z")


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _jsonable(value: Any) -> Any:
    """Recursively coerce a payload to JSON-safe primitives."""
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return _jsonable(value.item())
        except (AttributeError, ValueError):
            pass
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _add_months(moment: datetime, months: int) -> datetime:
    month_index = moment.month - 1 + months
    year = moment.year + month_index // 12
    month = month_index % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def _float_frame(frame: pl.DataFrame) -> pl.DataFrame:
    """Pin every factor column to ``Float64`` so an all-null column keeps it."""
    casts = [
        pl.col(column).cast(pl.Float64)
        for column in (*FACTOR_IDS, *(f"{fid}_z" for fid in FACTOR_IDS))
        if column in frame.columns
    ]
    return frame.with_columns(casts) if casts else frame


# ---------------------------------------------------------------------------
# Event loading / caching
# ---------------------------------------------------------------------------


def _events_meta_path(events_path: Path) -> Path:
    """Sidecar beside the event cache: ``trader_tape_events.meta.json``."""
    return Path(events_path).with_suffix(".meta.json")


def _write_events_meta(
    events_path: Path,
    *,
    data_version: str,
    row_count: int,
    sample: dict[str, Any] | None = None,
) -> Path:
    """Atomically write the cache descriptor (no mtime, no clock).

    The descriptor is exactly ``data_version`` + ``row_count`` for a full build.
    A sampled cache adds one ``sample`` block naming the window it was extracted
    from, so an unsampled run never adopts a slice (and vice versa).
    """
    path = _events_meta_path(events_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "data_version": str(data_version),
        "row_count": int(row_count),
    }
    if sample is not None:
        payload["sample"] = dict(sample)
    fd, tmp = tempfile.mkstemp(
        dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def _read_events_meta(events_path: Path) -> dict[str, Any] | None:
    """The sidecar as a dict, or ``None`` when missing, empty or corrupt."""
    path = _events_meta_path(events_path)
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _load_events(*, write_cache: bool = True) -> pl.DataFrame:
    """Read the cached wallet events, extracting and caching them when absent.

    A path source is streamed through
    :func:`extract_wallet_events_to_parquet`, so the eager 9.3 GiB event frame
    is never built just to populate the cache.  An in-memory tape frame keeps
    the eager extractor: its memory is already the caller's.
    """
    path = Path(config.TRADER_TAPE_EVENTS_PATH)
    if path.exists():
        return read_event_cache(path)
    if isinstance(getattr(config, "FOOTBALL_TAPE", None), pl.DataFrame):
        events = extract_wallet_events()
        if write_cache and events.height:
            _write_events(events, path, data_version=factor_data_version())
        return events
    if write_cache:
        extract_wallet_events_to_parquet(path)
        row_count = int(pq.ParquetFile(path).metadata.num_rows)
        _write_events_meta(
            path, data_version=factor_data_version(), row_count=row_count
        )
        return read_event_cache(path)
    with tempfile.TemporaryDirectory(prefix=".factor-events-") as temp_dir:
        scratch = Path(temp_dir) / "events.parquet"
        extract_wallet_events_to_parquet(scratch)
        return read_event_cache(scratch)


def canonical_var_dir() -> Path:
    """The repo's production ``var/`` -- the tree a sample build must not touch."""
    return Path(config.ROOT) / "var"


def _resolved(path: Path | str) -> Path:
    """An absolute path even when the tree does not exist yet.

    ``HTF_VAR`` may be relative (``var/dev``) and a target's parents may be
    absent, so ``resolve`` is used for the symbolic answer and ``absolute``
    only when the filesystem refuses to answer.
    """
    target = Path(path).expanduser()
    try:
        return target.resolve()
    except OSError:
        return target.absolute()


#: The canonical artifacts, relative to the canonical ``var/``.
_CANONICAL_ARTIFACT_RELPATHS: tuple[str, ...] = (
    "factors/trader_tape_events.parquet",
    "factors/trader_tape_events.meta.json",
    "factors/trader_factor_panel.parquet",
    "factors/trader_model_fit.json",
)

#: The canonical observations-plan cache directory, relative to that ``var/``.
_CANONICAL_CACHE_RELPATH = "cache/factors"


def _canonical_write_targets() -> tuple[set[Path], Path]:
    """The canonical artifact files and the canonical factors cache directory.

    Both sides are resolved so a symlinked checkout still matches.  The
    canonical tree is the whole of ``var/``, not one nested directory: a dev
    tree may live *under* it (``HTF_VAR=var/dev``) without being it.
    """
    canonical = _resolved(canonical_var_dir())
    files = {
        _resolved(canonical / relative) for relative in _CANONICAL_ARTIFACT_RELPATHS
    }
    return files, _resolved(canonical / _CANONICAL_CACHE_RELPATH)


def is_canonical_write_target(path: Path | str) -> bool:
    """Whether the *resolved* ``path`` is a canonical artifact of the repo ``var/``.

    The check is on the file the build writes, not on ``VAR_DIR``: every
    generated path is a module constant frozen at import, so redirecting one of
    them is not redirecting the others.  A path merely *under* the canonical
    ``var/`` is not canonical -- a redirected dev tree nested there
    (``HTF_VAR=var/dev``) writes its own copies of the same names.
    """
    files, cache_dir = _canonical_write_targets()
    target = _resolved(path)
    return target in files or target == cache_dir or cache_dir in target.parents


def is_sampling_requested(
    sample_from: str | int | float | datetime | None = None,
    sample_to: str | int | float | datetime | None = None,
    max_wallets: int | None = None,
) -> bool:
    """Whether a build asked for any sample flag, including ``--max-wallets``.

    A capped build is a sample build: it ranks a smaller cohort and rewrites
    the shared panel and fit with the result.
    """
    return sample_from is not None or sample_to is not None or max_wallets is not None


def sample_write_targets(*, max_wallets: int | None = None) -> list[Path]:
    """Every artifact path a sampled build may write, in write order.

    The event cache and its sidecar are always written; a capped build also
    rewrites the panel and the fit.  The observations plans under
    ``<VAR_DIR>/cache/factors`` are written whenever the budget is reached.
    """
    events_path = Path(config.TRADER_TAPE_EVENTS_PATH)
    targets = [events_path, _events_meta_path(events_path), _factors_cache_dir()]
    if max_wallets is not None:
        targets.append(Path(config.TRADER_FACTOR_PANEL_PATH))
        targets.append(Path(config.TRADER_MODEL_FIT_PATH))
    return targets


def canonical_sample_targets(
    *,
    sample_from: str | int | float | datetime | None = None,
    sample_to: str | int | float | datetime | None = None,
    max_wallets: int | None = None,
) -> list[Path]:
    """The canonical paths a sampled build would write; empty when redirected."""
    if not is_sampling_requested(sample_from, sample_to, max_wallets):
        return []
    return [
        path
        for path in sample_write_targets(max_wallets=max_wallets)
        if is_canonical_write_target(path)
    ]


def guard_sample_write_targets(
    *,
    sample_from: str | int | float | datetime | None = None,
    sample_to: str | int | float | datetime | None = None,
    max_wallets: int | None = None,
) -> None:
    """Refuse a sampled build whose resolved targets reach the canonical var."""
    if canonical_sample_targets(
        sample_from=sample_from, sample_to=sample_to, max_wallets=max_wallets
    ):
        raise SampleIntoCanonicalVarError(SAMPLE_VAR_MESSAGE)


def _sample_block(
    sample_from: str | int | float | datetime | None,
    sample_to: str | int | float | datetime | None,
) -> dict[str, Any] | None:
    """The sidecar's ``sample`` block, or ``None`` when the build is complete.

    The block names the requested window as epoch seconds so two spellings of
    the same instant (``Z`` vs ``+00:00``) describe the same cache.
    """
    if sample_from is None and sample_to is None:
        return None
    return {
        "timestamp_from": _epoch_seconds(sample_from, "sample_from"),
        "timestamp_to": _epoch_seconds(sample_to, "sample_to"),
    }


def _sample_matches(
    sidecar_sample: Any, expected_sample: dict[str, Any] | None
) -> bool:
    """Whether a cache's recorded window is the one this build asked for.

    An unsampled build accepts only a sidecar with no ``sample`` block; a
    sampled build accepts only the identical block.  Both directions matter:
    a full run must never read a slice and a slice must never read the tape.
    """
    if expected_sample is None:
        return sidecar_sample is None
    if not isinstance(sidecar_sample, dict):
        return False
    return {
        "timestamp_from": sidecar_sample.get("timestamp_from"),
        "timestamp_to": sidecar_sample.get("timestamp_to"),
    } == expected_sample


def _ensure_events_cache(
    *,
    tape_path: Path | None = None,
    lifecycle_path: Path | None = None,
    settlement_path: Path | None = None,
    markets_path: Path | None = None,
    sample_from: str | int | float | datetime | None = None,
    sample_to: str | int | float | datetime | None = None,
) -> Path:
    """Return the on-disk event cache, re-extracting only when it is unusable.

    The cache is reusable when its footer carries the canonical event schema,
    its row count is non-zero and a ``.meta.json`` sidecar matches both the
    current data version and the footer row count.  A valid cache with no
    sidecar (the historical production state) is adopted by writing the
    sidecar from the footer; nothing re-streams the tape.

    ``sample_from`` / ``sample_to`` request a windowed extraction (see
    :func:`backend.data.factors.tape.extract_wallet_events_to_parquet`).  The
    sidecar records that window, so a cache extracted for one window is never
    reused for another -- or for a full build.
    """
    path = Path(config.TRADER_TAPE_EVENTS_PATH)
    expected_sample = _sample_block(sample_from, sample_to)
    if expected_sample is not None:
        guard_sample_write_targets(sample_from=sample_from, sample_to=sample_to)
    resolved_version = factor_data_version()
    row_count: int | None = None
    if path.exists() and path.stat().st_size > 0:
        try:
            parquet_file = pq.ParquetFile(path)
            row_count = int(parquet_file.metadata.num_rows)
            usable = (
                set(_CACHE_COLUMNS).issubset(set(parquet_file.schema_arrow.names))
                and row_count > 0
            )
            parquet_file.close()
        except (OSError, ValueError, pa.ArrowInvalid):
            usable = False
        if usable:
            meta_path = _events_meta_path(path)
            if not meta_path.exists() and expected_sample is None:
                # A valid cache with no descriptor (the historical production
                # state) is adopted; the footer is the authority.  A sampled
                # build cannot adopt it: nothing proves the slice is windowed.
                _write_events_meta(
                    path, data_version=resolved_version, row_count=row_count
                )
                return path
            meta = _read_events_meta(path)
            sidecar_rows = None if meta is None else meta.get("row_count")
            if (
                meta is not None
                and meta.get("data_version") == resolved_version
                and sidecar_rows is not None
                and isinstance(sidecar_rows, int)
                and not isinstance(sidecar_rows, bool)
                and sidecar_rows > 0
                and row_count is not None
                and sidecar_rows == row_count
                and _sample_matches(meta.get("sample"), expected_sample)
            ):
                return path
            # A descriptor that is present but stale or unreadable cannot prove
            # freshness, so the cache is re-extracted below.

    source: Path | pl.DataFrame | None = tape_path
    if source is None and isinstance(getattr(config, "FOOTBALL_TAPE", None), pl.DataFrame):
        # An in-memory tape has no path to stream; the writer keeps the eager
        # path for it, bounded by the caller's own frame.
        source = config.FOOTBALL_TAPE
    extract_wallet_events_to_parquet(
        path,
        tape_path=source,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
        markets_path=markets_path,
        timestamp_from=sample_from,
        timestamp_to=sample_to,
    )
    written_rows = int(pq.ParquetFile(path).metadata.num_rows)
    _write_events_meta(
        path,
        data_version=resolved_version,
        row_count=written_rows,
        sample=expected_sample,
    )
    return path


def _read_panel_events(path: Path) -> pl.DataFrame:
    """One projected read of the event cache for the panel builder."""
    return read_event_cache(path, columns=_PANEL_EVENT_COLUMNS)


def _write_events(events: pl.DataFrame, path: Path, *, data_version: str) -> Path:
    written = write_table(
        _cache_frame(events).to_arrow(),
        path,
        metadata={
            "data_version": data_version,
            "builder": FACTOR_BUILDER_VERSION,
            "rows": events.height,
        },
        use_dictionary=["wallet"],
    )
    _write_events_meta(path, data_version=data_version, row_count=events.height)
    return written


# ---------------------------------------------------------------------------
# Snapshot grid and observation panel
# ---------------------------------------------------------------------------


def _snapshot_moments(
    events: pl.DataFrame | None,
    snapshots: Sequence[str | int | float | datetime] | None,
    *,
    events_path: Path | None = None,
) -> list[datetime]:
    """Point-in-time checkpoints to snapshot the factor model at.

    A caller may pass explicit moments.  Otherwise a short tape gets four
    evenly spaced checkpoints across its event timestamps; a long one gets
    monthly checkpoints.  The latest knowable resolution is always included, so
    the final snapshot sees every settled market.

    When ``events`` is ``None`` and ``events_path`` is given, the bounds come
    from the Parquet footer through DuckDB instead of materialising 15.5M
    timestamps just to keep the first, last and resolved maximum.
    """
    if snapshots is not None:
        moments = sorted({as_utc(value) for value in snapshots})
        if not moments:
            raise ValueError("snapshots was empty; pass at least one checkpoint")
        return moments

    if events is None:
        if events_path is None:
            raise ValueError("pass events or events_path to derive the checkpoints")
        # Read only the bounds: materialising 15.5M timestamps as Python ints
        # just to keep the first and the last would cost a gigabyte for nothing.
        con = duckdb.connect()
        try:
            con.execute("SET memory_limit='2GB'")
            con.execute("SET threads=2")
            row = con.execute(
                "SELECT MIN(timestamp) AS low, MAX(timestamp) AS high, "
                "MAX(resolved_ts) AS resolved_high FROM read_parquet(?)",
                [str(events_path)],
            ).fetchone()
        finally:
            con.close()
        low, high, resolved_high = (None if row is None else row)
        has_resolved = "resolved_ts" in set(
            pq.ParquetFile(events_path).schema_arrow.names
        )
    else:
        bounds = (
            events.select(
                pl.col("timestamp").min().alias("low"),
                pl.col("timestamp").max().alias("high"),
            ).row(0)
            if "timestamp" in events.columns
            else (None, None)
        )
        low, high = bounds
        resolved_high = None
        if "resolved_ts" in events.columns:
            resolved_column = events.get_column("resolved_ts").drop_nulls()
            if resolved_column.len():
                resolved_high = resolved_column.max()
        has_resolved = True

    if low is None or high is None:
        raise ValueError("no wallet events; the factor model has nothing to snapshot")
    low, high = int(low), int(high)
    span_days = (high - low) / 86_400.0
    moments: list[datetime] = []
    if span_days <= SMALL_SPAN_DAYS:
        count = SMALL_GRID_POINTS if high > low else 1
        if count == 1:
            moments.append(datetime.fromtimestamp(high, tz=timezone.utc))
        else:
            for index in range(count):
                offset = (high - low) * index / (count - 1)
                moments.append(datetime.fromtimestamp(int(low + offset), tz=timezone.utc))
    else:
        cursor = datetime.fromtimestamp(low, tz=timezone.utc)
        while cursor.timestamp() <= high:
            moments.append(cursor)
            cursor = _add_months(cursor, 1)
        moments.append(datetime.fromtimestamp(high, tz=timezone.utc))

    if has_resolved and resolved_high is not None:
        moments.append(datetime.fromtimestamp(int(resolved_high), tz=timezone.utc))
    return sorted({moment for moment in moments})


def _factor_rows(
    events: pl.DataFrame,
    moment: datetime,
    *,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
    prepared: pl.DataFrame | None = None,
    ranking: list[dict[str, Any]] | None = None,
) -> tuple[pl.DataFrame, list[dict[str, Any]]]:
    """Factors for the ranked cohort at ``moment`` (all wallets if none rank).

    ``ranking`` and ``prepared`` are optional fast-path inputs: the builder
    passes the ranking it already computed and the frame whose flow context was
    attached once, so neither the ranking nor the per-row flow context is
    rebuilt for the snapshot.
    """
    if ranking is None:
        ranking = rank_top_traders_as_of(
            moment,
            events,
            metric="shrunk_roi",
            top_k=top_k,
            min_resolved_markets=min_resolved_markets,
            min_notional_usd=min_notional_usd,
            shrinkage_lambda=shrinkage_lambda,
        )
    wallets = [row["wallet"] for row in ranking] or None
    factors = compute_trader_factors_as_of(
        moment,
        events if prepared is None else prepared,
        wallets=wallets,
        shrinkage_lambda=shrinkage_lambda,
        prepared=prepared,
    )
    return factors, ranking


def _market_volume_rows(events: pl.DataFrame) -> pl.DataFrame:
    """The ``(timestamp, condition_id, usd_amount)`` rows volume is read from.

    Each fill is exploded into matching maker and taker events with the same
    notional, so only the taker leg counts.  When no role is present the frame
    is already one row per fill and is kept as-is.  Projecting once keeps the
    per-snapshot volume lookups off the 33-column table.
    """
    if "timestamp" not in events.columns or "condition_id" not in events.columns:
        return pl.DataFrame(
            schema={
                "timestamp": pl.Int64,
                "condition_id": pl.Utf8,
                "usd_amount": pl.Float64,
            }
        )
    volume = events
    if "role" in events.columns:
        takers = events.filter(pl.col("role") == "taker")
        if takers.height:
            volume = takers
    return volume.select("timestamp", "condition_id", "usd_amount")


def _market_volume_as_of(volume_rows: pl.DataFrame, moment: datetime) -> dict[str, float]:
    cutoff = int(moment.timestamp())
    if not volume_rows.height:
        return {}
    seen = volume_rows.filter(pl.col("timestamp") <= cutoff)
    if not seen.height:
        return {}
    totals = seen.group_by("condition_id").agg(
        pl.col("usd_amount").sum().alias("condition_usd")
    )
    return {
        str(row["condition_id"]): float(row["condition_usd"])
        for row in totals.iter_rows(named=True)
        if _finite(row["condition_usd"]) is not None
    }


def _condition_volume_by_moment(
    events: pl.DataFrame, moments: Sequence[datetime]
) -> list[dict[str, float]]:
    """Per-condition taker notional at or before each checkpoint, computed once.

    Each fill is bucketed by the first checkpoint at or after its timestamp and
    the per-``(condition, bucket)`` sums are cumulative-summed, so the result at
    ``moments[i]`` equals :func:`_market_volume_as_of` for the same instant.
    """
    if not moments:
        return []
    volume_rows = _market_volume_rows(events)
    if not volume_rows.height:
        return [{} for _ in moments]
    ordered_epochs = sorted({int(moment.timestamp()) for moment in moments})
    epoch_array = np.asarray(ordered_epochs, dtype=np.int64)
    position = {epoch: index for index, epoch in enumerate(ordered_epochs)}
    bucket = np.searchsorted(
        epoch_array, volume_rows.get_column("timestamp").to_numpy(), side="left"
    )
    rows = volume_rows.with_columns(pl.Series("_bucket", bucket)).filter(
        pl.col("_bucket") < len(ordered_epochs)
    )
    per_condition = (
        rows.group_by(["condition_id", "_bucket"])
        .agg(pl.col("usd_amount").sum().alias("_usd"))
        .sort(["condition_id", "_bucket"])
        .with_columns(pl.col("_usd").cum_sum().over("condition_id").alias("_cum"))
    )
    by_bucket: dict[int, dict[str, float]] = {}
    for index in range(len(ordered_epochs)):
        values: dict[str, float] = {}
        for row in per_condition.filter(pl.col("_bucket") == index).iter_rows(
            named=True
        ):
            total = _finite(row["_cum"])
            if total is not None:
                values[str(row["condition_id"])] = float(total)
        by_bucket[index] = values
    return [by_bucket[position[int(moment.timestamp())]] for moment in moments]


def _realised_net_return(row: dict[str, Any]) -> float | None:
    """Direction-signed realised return of one trade, ``None`` when unsettled."""
    settlement = _finite(row.get("token_settlement"))
    price = _finite(row.get("exec_price"))
    if settlement is None or price is None or price <= 0.0:
        return None
    side = str(row.get("side") or "").upper()
    direction = -1.0 if side == "SELL" else 1.0
    return direction * (settlement - price) / price


def _finite_expr(frame: pl.DataFrame, column: str) -> pl.Expr:
    """Columnar twin of :func:`_finite`: null for null, NaN and infinity."""

    if column not in frame.columns:
        return pl.lit(None, dtype=pl.Float64)
    values = pl.col(column).cast(pl.Float64, strict=False)
    return pl.when(values.is_finite()).then(values).otherwise(None)


def _realised_return_expr(frame: pl.DataFrame) -> pl.Expr:
    """Columnar twin of :func:`_realised_net_return`.

    ``_OBSERVATION_COLUMNS`` never projects ``side``, so the per-row helper
    always resolved a long direction here; the expression keeps that.
    """

    settlement = _finite_expr(frame, "token_settlement")
    price = _finite_expr(frame, "exec_price")
    usable = settlement.is_not_null() & price.is_not_null() & (price > 0.0)
    return (
        pl.when(usable)
        .then(1.0 * (settlement - price) / price)
        .otherwise(None)
        .cast(pl.Float64)
    )


def _iso_timestamp_expr(frame: pl.DataFrame, column: str) -> pl.Expr | None:
    """Columnar :func:`_iso` for an epoch-seconds or datetime column."""

    dtype = frame.schema.get(column)
    if isinstance(dtype, pl.Datetime):
        return pl.col(column).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if dtype in (
        pl.Int8,
        pl.Int16,
        pl.Int32,
        pl.Int64,
        pl.UInt8,
        pl.UInt16,
        pl.UInt32,
        pl.UInt64,
    ):
        return pl.from_epoch(pl.col(column), time_unit="s").dt.strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    return None


def _observation_rows(
    events: pl.DataFrame,
    moments: Sequence[datetime],
    *,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
    factor_frames: Sequence[pl.DataFrame] | None = None,
    condition_volume: Sequence[dict[str, float]] | None = None,
    wallets: set[str] | None = None,
) -> pl.DataFrame:
    """Pair each snapshot's factors with the wallet's later market outcomes.

    For every checkpoint the wallet's factors are frozen at that checkpoint and
    each trade the same wallet executes afterwards becomes an observation of
    the forward target.  Nothing in the factor block can see the outcome.

    Rows are materialised one checkpoint at a time and concatenated, so the
    peak is one checkpoint's observations rather than the whole panel's worth of
    Python dictionaries.  Everything except the snapshot label and the volume
    lookup is a columnar join, so a checkpoint with 370k forward trades costs
    a few arrays instead of 370k dicts.
    """
    if factor_frames is not None and len(factor_frames) != len(moments):
        raise ValueError("factor_frames must align one-to-one with moments")
    if condition_volume is not None and len(condition_volume) != len(moments):
        raise ValueError("condition_volume must align one-to-one with moments")
    volume_rows = (
        None if condition_volume is not None else _market_volume_rows(events)
    )
    observation_columns = [
        column for column in _OBSERVATION_COLUMNS if column in events.columns
    ]
    clv_column = "_source_clv" if "_source_clv" in observation_columns else "clv"
    factor_columns = [
        "wallet",
        *CORE_18_FACTORS,
        *(f"{fid}_z" for fid in CORE_18_FACTORS),
    ]
    timestamp_iso = _iso_timestamp_expr(events, "timestamp")
    frames: list[pl.DataFrame] = []
    for index, moment in enumerate(moments):
        cutoff = int(moment.timestamp())
        if factor_frames is not None:
            factors = factor_frames[index]
        else:
            factors, _ranking = _factor_rows(
                events,
                moment,
                top_k=top_k,
                min_resolved_markets=min_resolved_markets,
                min_notional_usd=min_notional_usd,
                shrinkage_lambda=shrinkage_lambda,
            )
        if factors.height == 0:
            continue
        # Only a ranked wallet's forward trades become observations; filtering
        # here keeps every other wallet out of the join.
        allowed = set(factors["wallet"].to_list())
        if wallets is not None:
            allowed &= wallets
        if not allowed:
            continue
        later = events.filter(
            (pl.col("timestamp") > cutoff) & pl.col("wallet").is_in(list(allowed))
        ).select(observation_columns)
        if later.height == 0:
            continue
        if condition_volume is not None:
            volume = condition_volume[index]
        else:
            volume = _market_volume_as_of(volume_rows, moment)
        # ``math.log1p`` per distinct market keeps the value bit-identical to
        # the per-row helper; there are only a few thousand markets.
        log_volume = {
            str(key): math.log1p(float(value)) for key, value in volume.items()
        }
        moment_iso = _iso(moment)
        if timestamp_iso is None:
            derived_observation_ts = pl.Series(
                "observation_ts",
                [_iso(value) for value in later["timestamp"].to_list()],
                dtype=pl.Utf8,
            )
        else:
            derived_observation_ts = timestamp_iso.alias("observation_ts")
        frame = later.with_columns(
            [
                pl.lit(1.0).alias("is_in_play")
                if "phase" not in later.columns
                else pl.when(pl.col("phase") == "in_play")
                .then(1.0)
                .otherwise(0.0)
                .alias("is_in_play"),
                _finite_expr(later, clv_column).alias("future_clv"),
                _finite_expr(later, "markout_6h").alias("future_markout_6h"),
                _realised_return_expr(later).alias("future_net_return"),
                derived_observation_ts,
                pl.lit(moment_iso).alias("snapshot_utc"),
            ]
        )
        frame = frame.with_columns(
            [
                pl.col("condition_id")
                .cast(pl.Utf8)
                .replace_strict(log_volume, default=0.0)
                .alias("log_market_volume"),
                _finite_expr(later, "token_settlement").alias("token_settlement"),
                _finite_expr(later, "exec_price").alias("exec_price"),
                _finite_expr(later, "time_to_kickoff_s").alias("time_to_kickoff_s"),
            ]
        )
        frame = frame.with_row_index("__observation_order__")
        frame = frame.with_columns(pl.col("wallet").cast(pl.Utf8))
        # A factor id can also be an observation column (``markout_6h``), so
        # the joined factor block is namespaced and renamed back on selection.
        factor_frame = factors.select(
            [
                pl.col("wallet").cast(pl.Utf8),
                *[
                    pl.col(name).alias(f"__factor_{name}")
                    for name in factor_columns
                    if name != "wallet"
                ],
            ]
        )
        frame = frame.join(
            factor_frame,
            on="wallet",
            how="left",
            validate="m:1",
            maintain_order="left",
        ).sort("__observation_order__")

        def label(name: str) -> pl.Expr:
            # The per-row path read every string cell into a Python ``str``;
            # a categorical source column must collapse to plain UTF-8.
            if name not in frame.columns:
                return pl.lit(None, dtype=pl.Utf8).alias(name)
            return pl.col(name).cast(pl.Utf8).alias(name)

        frames.append(
            frame.select(
                [
                    label("wallet"),
                    label("condition_id"),
                    label("match_key"),
                    label("league"),
                    label("leg"),
                    pl.col("resolved_ts"),
                    label("observation_ts"),
                    pl.col("token_settlement"),
                    label("token_symbol"),
                    pl.col("exec_price"),
                    pl.col("time_to_kickoff_s"),
                    pl.col("log_market_volume"),
                    pl.col("is_in_play"),
                    pl.col("future_clv"),
                    pl.col("future_markout_6h"),
                    pl.col("future_net_return"),
                    label("snapshot_utc"),
                    *[
                        name
                        for fid in CORE_18_FACTORS
                        for name in (
                            pl.col(f"__factor_{fid}").alias(fid),
                            pl.col(f"__factor_{fid}_z").alias(f"{fid}_z"),
                        )
                    ],
                ]
            )
        )
    if not frames:
        return pl.DataFrame()
    return pl.concat(frames, how="vertical_relaxed")


# ---------------------------------------------------------------------------
# Model fitting
# ---------------------------------------------------------------------------


def _fit_panel(
    observation_rows: Sequence[dict[str, Any]] | pl.DataFrame,
    *,
    target: str,
    l2_alpha: float,
    l1_ratio: float,
) -> dict[str, Any]:
    frame = (
        observation_rows
        if isinstance(observation_rows, pl.DataFrame)
        else pl.DataFrame(observation_rows)
    )
    if frame.height == 0:
        raise ValueError(
            "no point-in-time observations: every snapshot precedes every trade, "
            "so there is nothing to fit; pass earlier snapshots"
        )
    try:
        return fit_factor_regression(
            frame,
            target=target,
            l2_alpha=l2_alpha,
            l1_ratio=l1_ratio,
        )
    except FactorRegressionError as exc:
        raise ValueError(f"factor regression could not be estimated: {exc}") from exc


def _fit_from_events(
    events: pl.DataFrame,
    *,
    target: str,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
    l2_alpha: float,
    l1_ratio: float,
    as_of_ts: int | None = None,
) -> tuple[dict[str, Any], pl.DataFrame, list[datetime]]:
    moments = _snapshot_moments(events, None)
    if as_of_ts is not None:
        # Features may only use checkpoints known at the causal cutoff, and a
        # fit may only learn from outcomes the cutoff had already resolved.
        moments = [
            moment for moment in moments if int(moment.timestamp()) <= as_of_ts
        ]
    factor_frames = [
        _factor_rows(
            events,
            moment,
            top_k=top_k,
            min_resolved_markets=min_resolved_markets,
            min_notional_usd=min_notional_usd,
            shrinkage_lambda=shrinkage_lambda,
        )[0]
        for moment in moments
    ]
    observations = _observation_rows(
        events,
        moments,
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
        factor_frames=factor_frames,
    )
    if as_of_ts is not None:
        # A causal early ``as_of`` must not see an outcome resolved after it,
        # so the regression panel is cut on the outcome timestamp.
        observations = observations.filter(
            pl.col("resolved_ts").is_not_null()
            & (pl.col("resolved_ts") <= as_of_ts)
        )
    fit = _fit_panel(observations, target=target, l2_alpha=l2_alpha, l1_ratio=l1_ratio)
    return fit, observations, moments


def _load_model_fit() -> dict[str, Any] | None:
    path = Path(config.TRADER_MODEL_FIT_PATH)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("factors"):
        return None
    return payload


def _model_fit(
    events: pl.DataFrame,
    *,
    target: str,
    top_k: int = DEFAULT_TOP_K,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    shrinkage_lambda: float = DEFAULT_SHRINKAGE_LAMBDA,
    l2_alpha: float = 10.0,
    l1_ratio: float = 0.0,
    as_of: str | int | float | datetime | None = None,
) -> dict[str, Any]:
    as_of_ts = None if as_of is None else int(as_utc(as_of).timestamp())
    holdout_end_ts = int(as_utc(HOLDOUT_END_UTC).timestamp())
    # The stored fit is the full walk-forward object.  It is only reusable
    # when it was built from the current data version and the caller is not
    # asking for an earlier, causal cutoff.
    reusable = as_of_ts is None or as_of_ts >= holdout_end_ts
    if reusable:
        cached = _load_model_fit()
        if (
            cached is not None
            and cached.get("target") in (None, target)
            and cached.get("data_version") == factor_data_version()
        ):
            return cached
    fit, _observations, _moments = _fit_from_events(
        events,
        target=target,
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
        l2_alpha=l2_alpha,
        l1_ratio=l1_ratio,
        as_of_ts=None if reusable else as_of_ts,
    )
    return fit


# ---------------------------------------------------------------------------
# Instrument metadata and per-token economics
# ---------------------------------------------------------------------------


def _instrument_index() -> dict[tuple[str, int], dict[str, Any]]:
    """``(condition_id, token_index)`` -> index row, empty when not built."""
    path = Path(config.INDEX_PATH)
    if not path.exists():
        return {}
    try:
        frame = pl.read_parquet(path)
    except Exception:  # pragma: no cover - a corrupt index is an absence
        return {}
    if "condition_id" not in frame.columns:
        return {}
    lookup: dict[tuple[str, int], dict[str, Any]] = {}
    for row in frame.iter_rows(named=True):
        token_index = int(row.get("token_index") or 0)
        lookup[(str(row["condition_id"]), token_index)] = row
    return lookup


def _token_index(token_symbol: str | None) -> int:
    return 0 if str(token_symbol or "YES").upper() == "YES" else 1


def _instrument_id(
    condition_id: str,
    token_symbol: str | None,
    index: dict[tuple[str, int], dict[str, Any]],
) -> str:
    entry = index.get((condition_id, _token_index(token_symbol)))
    if entry and entry.get("instrument_id"):
        return str(entry["instrument_id"])
    return f"{condition_id}-{token_symbol or 'YES'}.POLYMARKET"


def _condition_index(
    index: dict[tuple[str, int], dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        condition_id: entry
        for (condition_id, token_index), entry in index.items()
        if token_index == 0
    }


# ---------------------------------------------------------------------------
# build_factor_artifacts
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Full-tape aggregates for the point-in-time build
# ---------------------------------------------------------------------------


class _FillSizeIndex:
    """Per-condition fill sizes, bucketed, as prefix views per checkpoint.

    ``relative_size`` compares a wallet's median fill with the median of every
    fill on the conditions it traded.  Rows are ordered by
    ``(condition, checkpoint)`` once, so a checkpoint is a prefix of each
    condition's slice and no per-snapshot copy of the tape is ever built.
    """

    def __init__(
        self,
        condition_ids: Sequence[str],
        sizes: np.ndarray,
        counts: np.ndarray,
    ):
        self.condition_ids = list(condition_ids)
        self._sizes = sizes
        self._counts = counts
        totals = counts[:, -1] if counts.size else np.zeros(0, dtype=np.int64)
        self._starts = np.concatenate(([0], np.cumsum(totals)[:-1])).astype(np.int64)

    def views(self, index: int) -> dict[str, np.ndarray]:
        """The fills of every condition visible at checkpoint ``index``."""
        views: dict[str, np.ndarray] = {}
        for position, condition in enumerate(self.condition_ids):
            visible = int(self._counts[position, index])
            if visible:
                start = int(self._starts[position])
                views[condition] = self._sizes[start : start + visible]
        return views


@dataclass
class _PointInTimeStats:
    """Small DuckDB aggregates the build reads once per checkpoint."""

    epochs: list[int]
    fill_stats: pl.DataFrame
    clv_stats: pl.DataFrame
    condition_stats: pl.DataFrame
    population_roi: pl.DataFrame
    pre_clv: pl.DataFrame
    inplay: pl.DataFrame
    condition_volume: pl.DataFrame
    baseline: pl.DataFrame
    fill_sizes: _FillSizeIndex


def _stats_temp_directory() -> Path:
    return Path(config.FACTORS_DIR) / "cache" / "duckdb"


def _point_in_time_stats(
    events_path: Path,
    moments: Sequence[datetime],
) -> _PointInTimeStats:
    """Every full-tape aggregate the checkpoint loop needs, computed in DuckDB.

    The event cache is never materialised: fill, CLV, realised PnL, market
    volume, baseline price and the market-median inputs are all reduced inside
    DuckDB against ``read_parquet``, and Polars receives only summaries.
    """
    epochs = sorted({int(moment.timestamp()) for moment in moments})
    if not epochs:
        raise ValueError("moments was empty; pass at least one checkpoint")
    path = str(events_path).replace("'", "''")
    count = len(epochs)
    last_epoch = epochs[-1]
    fill_bucket = _bucket_case("timestamp", epochs)
    res_bucket = _bucket_case("resolved_ts", epochs)
    kick_bucket = (
        "CASE WHEN actual_kickoff_utc IS NULL THEN -1 ELSE "
        + _bucket_case("epoch(actual_kickoff_utc)", epochs)
        + " END"
    )
    window = (
        "(PARTITION BY wallet_code, condition_code, token_code "
        "ORDER BY timestamp, log_index, file_row_number "
        "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"
    )
    connection = _ranking_connection(_stats_temp_directory())
    connection.execute("SET preserve_insertion_order=false")
    try:
        # Integer codes let the three window sorts run on 8-byte keys instead
        # of re-hashing 40-byte wallet addresses for 15.5M rows.
        connection.execute(
            f"CREATE TEMP TABLE wallet_dim AS SELECT wallet, "
            f"row_number() OVER (ORDER BY wallet) AS wallet_code "
            f"FROM (SELECT DISTINCT wallet FROM read_parquet('{path}'))"
        )
        connection.execute(
            f"CREATE TEMP TABLE condition_dim AS SELECT condition_id, "
            f"row_number() OVER (ORDER BY condition_id) AS condition_code, "
            f"any_value(league) AS league, any_value(leg) AS leg "
            f"FROM read_parquet('{path}') GROUP BY condition_id"
        )
        connection.execute(
            f"CREATE TEMP TABLE token_dim AS SELECT token_symbol, "
            f"row_number() OVER (ORDER BY token_symbol) AS token_code "
            f"FROM (SELECT DISTINCT token_symbol FROM read_parquet('{path}'))"
        )

        # One clamp pass over the settled fills.  A (wallet, condition) group
        # is either wholly settled or wholly not, so this is exactly the market
        # table the priors are means over: the only rows it drops are the ones
        # ``resolved`` excludes anyway.
        connection.execute(
            f"""
            CREATE TEMP TABLE priced AS
            WITH ev AS (
              SELECT w.wallet_code, c.condition_code, t.token_code,
                     timestamp, log_index, file_row_number,
                     coalesce(signed_tokens, 0.0) AS quantity,
                     coalesce(cost_usd, 0.0) AS cost_usd, token_settlement,
                     usd_amount, exec_price, {res_bucket} AS res_bucket
              FROM read_parquet('{path}', file_row_number = true) e
              JOIN wallet_dim w USING (wallet)
              JOIN condition_dim c USING (condition_id)
              JOIN token_dim t USING (token_symbol)
              WHERE role IN ('maker', 'taker')
                AND token_settlement IS NOT NULL AND yes_settlement IS NOT NULL
                AND resolved_ts IS NOT NULL
            ), cum AS (
              SELECT *, sum(quantity) OVER {window} AS cum
              FROM ev
            ), stepped AS (
              SELECT *, cum - least(min(cum) OVER {window}, 0.0) AS position
              FROM cum
            )
            SELECT wallet_code, condition_code, token_code, res_bucket,
                   quantity, cost_usd, token_settlement, usd_amount, exec_price,
                   position - coalesce(lag(position) OVER {window}, 0.0) AS delta
            FROM stepped
            """
        )

        # -- ranking aggregates (settled universe) ---------------------------
        condition_stats = connection.sql(
            f"""
            WITH tokens AS (
              SELECT wallet_code, condition_code,
                     sum(delta * token_settlement
                         - CASE WHEN quantity < 0
                                THEN cost_usd * ((-delta) / abs(quantity))
                                WHEN quantity = 0 THEN 0.0
                                ELSE cost_usd END) AS token_pnl,
                     sum(usd_amount) AS notional,
                     max(res_bucket) AS res_bucket
              FROM priced
              GROUP BY wallet_code, condition_code, token_code
            ), conditions AS (
              SELECT wallet_code, condition_code, sum(token_pnl) AS condition_pnl,
                     sum(notional) AS condition_notional,
                     max(res_bucket) AS res_bucket
              FROM tokens GROUP BY wallet_code, condition_code
            )
            SELECT w.wallet AS wallet, res_bucket AS _bucket,
                   sum(condition_pnl) AS _pnl,
                   sum(CASE WHEN condition_pnl > 0 THEN 1 ELSE 0 END) AS _wins,
                   count(*) AS _cond_n,
                   sum(condition_notional) AS _cond_notional
            FROM conditions JOIN wallet_dim w USING (wallet_code)
            GROUP BY w.wallet, res_bucket
            """
        ).pl()

        # -- the population the priors are means over ------------------------
        population_roi = connection.sql(
            f"""
            WITH tokens AS (
              SELECT wallet_code, condition_code, token_code,
                     sum(delta) AS net_tokens,
                     sum(CASE WHEN quantity < 0
                              THEN cost_usd * ((-delta) / abs(quantity))
                              WHEN quantity = 0 THEN 0.0
                              ELSE cost_usd END) AS net_cash,
                     sum(usd_amount) AS notional,
                     sum(exec_price * usd_amount) AS price_usd,
                     max(token_settlement) AS settlement,
                     max(res_bucket) AS res_bucket
              FROM priced GROUP BY wallet_code, condition_code, token_code
            ), market AS (
              SELECT wallet_code, condition_code,
                     sum(net_tokens * settlement - net_cash) AS pnl,
                     sum(notional) AS notional,
                     sum(price_usd) AS price_usd,
                     max(res_bucket) AS res_bucket
              FROM tokens GROUP BY wallet_code, condition_code
            )
            SELECT market.res_bucket AS _bucket,
                   coalesce(c.league, '') AS league, coalesce(c.leg, '') AS leg,
                   CASE WHEN price_usd / greatest(notional, 1e-9) < 0.25
                        THEN 'longshot'
                        WHEN price_usd / greatest(notional, 1e-9) <= 0.65 THEN 'mid'
                        ELSE 'favourite' END AS price_bucket,
                   count(*) AS _n,
                   sum(pnl / greatest(notional, 1e-9)) AS _roi_sum
            FROM market JOIN condition_dim c USING (condition_code)
            WHERE market.res_bucket < {count}
            GROUP BY market.res_bucket, c.league, c.leg, price_bucket
            """
        ).pl()

        fill_stats = connection.sql(
            f"""
            SELECT wallet, {fill_bucket} AS _bucket,
                   count(*) AS _fills, sum(usd_amount) AS _notional,
                   sum(CASE WHEN role = 'maker' THEN 1 ELSE 0 END) AS _maker,
                   min(timestamp) AS _first_ts, max(timestamp) AS _last_ts
            FROM read_parquet('{path}')
            WHERE timestamp <= {last_epoch} AND role IN ('maker', 'taker')
            GROUP BY wallet, _bucket
            """
        ).pl()
        clv_stats = connection.sql(
            f"""
            SELECT wallet, {fill_bucket} AS _bucket,
                   sum(clv * usd_amount) AS _clv_weighted,
                   sum(usd_amount) AS _clv_notional,
                   count(*) AS clv_trades_count
            FROM read_parquet('{path}')
            WHERE timestamp <= {last_epoch} AND clv IS NOT NULL
              AND role IN ('maker', 'taker')
            GROUP BY wallet, _bucket
            """
        ).pl()

        pre_clv = connection.sql(
            f"""
            SELECT {fill_bucket} AS _bucket, {kick_bucket} AS _kickoff_bucket,
                   sum(clv * usd_amount) AS _clv_usd, sum(usd_amount) AS _usd
            FROM read_parquet('{path}')
            WHERE phase = 'pre_match' AND clv IS NOT NULL
              AND isfinite(clv) AND usd_amount > 0 AND timestamp <= {last_epoch}
            GROUP BY _bucket, _kickoff_bucket
            """
        ).pl()
        inplay = connection.sql(
            f"""
            SELECT {fill_bucket} AS _bucket,
                   sum(CASE WHEN isfinite(markout_1h) THEN markout_1h * usd_amount END)
                     AS _m1_usd,
                   sum(CASE WHEN isfinite(markout_1h) THEN usd_amount END) AS _m1_w,
                   sum(CASE WHEN isfinite(markout_1h) THEN 1 ELSE 0 END) AS _m1_n,
                   sum(CASE WHEN isfinite(markout_6h) THEN markout_6h * usd_amount END)
                     AS _m6_usd,
                   sum(CASE WHEN isfinite(markout_6h) THEN usd_amount END) AS _m6_w
            FROM read_parquet('{path}')
            WHERE phase IS NOT NULL AND phase <> 'pre_match' AND usd_amount > 0
              AND timestamp <= {last_epoch}
            GROUP BY _bucket
            """
        ).pl()
        condition_volume = connection.sql(
            f"""
            SELECT condition_id, {fill_bucket} AS _bucket, sum(usd_amount) AS _usd
            FROM read_parquet('{path}')
            WHERE role = 'taker' AND timestamp <= {last_epoch}
            GROUP BY condition_id, _bucket
            """
        ).pl()
        baseline = connection.sql(
            f"""
            SELECT condition_id, token_symbol, {fill_bucket} AS _bucket,
                   sum(exec_price * usd_amount) AS _price_usd,
                   sum(usd_amount) AS _usd,
                   max(close_token_price) AS _close
            FROM read_parquet('{path}')
            WHERE exec_price IS NOT NULL AND timestamp <= {last_epoch}
            GROUP BY condition_id, token_symbol, _bucket
            """
        ).pl()
        condition_ids = (
            connection.sql("SELECT condition_id FROM condition_dim ORDER BY condition_code")
            .pl()
            .get_column("condition_id")
            .to_list()
        )
        narrow = connection.sql(
            f"""
            SELECT (c.condition_code - 1)::INT AS condition_code, timestamp,
                   usd_amount
            FROM read_parquet('{path}') e
            JOIN condition_dim c USING (condition_id)
            """
        ).pl()
    finally:
        connection.close()

    # The fill-size index needs the values themselves.  Rows are ordered by
    # ``(condition, checkpoint)`` with one int64 key sort, so memory stays at
    # one float64 column plus the index rather than a second 15.5M-row table.
    buckets = np.searchsorted(
        np.asarray(epochs, dtype=np.int64),
        narrow.get_column("timestamp").to_numpy(),
        side="left",
    )
    keys = (
        narrow.get_column("condition_code").to_numpy().astype(np.int64) * len(epochs)
        + buckets
    )
    del buckets
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    sizes = narrow.get_column("usd_amount").to_numpy()[order]
    del narrow, keys, order
    counts = np.cumsum(
        np.bincount(sorted_keys, minlength=len(condition_ids) * len(epochs)).reshape(
            len(condition_ids), len(epochs)
        ),
        axis=1,
    )
    del sorted_keys

    # DuckDB's parallel aggregation emits groups in an unstable order and every
    # downstream mean is a float sum over those rows, so each summary frame gets
    # its canonical order here.  Without it two builds of the same input can
    # differ in the last bit, which would also make the panel hash (and the
    # observations cache keyed on it) unstable.
    fill_stats = fill_stats.sort(["wallet", "_bucket"])
    clv_stats = clv_stats.sort(["wallet", "_bucket"])
    condition_stats = condition_stats.sort(["wallet", "_bucket"])
    population_roi = population_roi.sort(
        ["_bucket", "league", "leg", "price_bucket"]
    )
    pre_clv = pre_clv.sort(["_bucket", "_kickoff_bucket"])
    inplay = inplay.sort(["_bucket"])
    condition_volume = condition_volume.sort(["condition_id", "_bucket"])
    baseline = baseline.sort(["condition_id", "token_symbol", "_bucket"])

    return _PointInTimeStats(
        epochs=epochs,
        fill_stats=fill_stats,
        clv_stats=clv_stats,
        condition_stats=condition_stats,
        population_roi=population_roi,
        pre_clv=pre_clv,
        inplay=inplay,
        condition_volume=condition_volume,
        baseline=baseline,
        fill_sizes=_FillSizeIndex(condition_ids, sizes, counts),
    )


def _mean_roi_bucket(frame: pl.DataFrame) -> float | None:
    """``mean(roi)`` over the rows a grouped ``(count, sum)`` frame represents."""
    if frame.height == 0:
        return None
    count = int(frame.get_column("_n").sum())
    if count <= 0:
        return None
    return float(frame.get_column("_roi_sum").sum()) / count


def _point_in_time_context(
    stats: _PointInTimeStats, index: int
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """The population context at checkpoint ``index`` plus the fill-size views.

    Every value is the same aggregate the whole-frame path computes, only built
    from the cumulative summaries instead of a 15.5M-row slice: the cohort
    means, the gated pre-match CLV, the in-play markout, the per-condition
    volume, the baseline token price and the per-condition fill sizes.
    """
    roi_rows = stats.population_roi.filter(pl.col("_bucket") <= index)
    context: dict[str, Any] = {
        "roi": _mean_roi_bucket(roi_rows),
        "league": {},
        "leg": {},
        "bucket": {},
    }
    for column, key in (("league", "league"), ("leg", "leg"), ("price_bucket", "bucket")):
        for label, part in roi_rows.partition_by(column, as_dict=True).items():
            name = _partition_label(label)
            if name is None:
                continue
            context[key][str(name)] = _mean_roi_bucket(part)

    pre = stats.pre_clv.filter(
        (pl.col("_bucket") <= index)
        & ((pl.col("_kickoff_bucket") < 0) | (pl.col("_kickoff_bucket") <= index))
    )
    pre_usd = float(pre.get_column("_usd").sum()) if pre.height else 0.0
    context["pre_clv"] = (
        float(pre.get_column("_clv_usd").sum()) / pre_usd if pre_usd > 0.0 else None
    )

    live = stats.inplay.filter(pl.col("_bucket") <= index)
    one_hour = int(live.get_column("_m1_n").sum()) if live.height else 0
    if one_hour:
        numerator = float(live.get_column("_m1_usd").sum())
        weight = float(live.get_column("_m1_w").sum())
    else:
        numerator = float(live.get_column("_m6_usd").sum()) if live.height else 0.0
        weight = float(live.get_column("_m6_w").sum()) if live.height else 0.0
    context["inplay_markout"] = numerator / weight if weight > 0.0 else None

    volume = (
        stats.condition_volume.filter(pl.col("_bucket") <= index)
        .group_by("condition_id")
        .agg(pl.col("_usd").sum().alias("_usd"))
    )
    context["condition_usd"] = {
        str(row["condition_id"]): float(row["_usd"])
        for row in volume.iter_rows(named=True)
        if _finite(row["_usd"]) is not None
    }

    baseline = (
        stats.baseline.filter(pl.col("_bucket") <= index)
        .group_by(["condition_id", "token_symbol"])
        .agg(
            pl.col("_price_usd").sum().alias("_price_usd"),
            pl.col("_usd").sum().alias("_usd"),
            pl.col("_close").max().alias("_close"),
        )
    )
    prices: dict[tuple[str, str], float] = {}
    for row in baseline.iter_rows(named=True):
        close = row["_close"]
        if _finite(close):
            prices[(row["condition_id"], row["token_symbol"])] = float(close)
            continue
        total = float(row["_usd"] or 0.0)
        if total > 0.0 and _finite(row["_price_usd"]):
            prices[(row["condition_id"], row["token_symbol"])] = (
                float(row["_price_usd"]) / max(total, 1e-9)
            )
    context["baseline_price"] = prices
    return context, stats.fill_sizes.views(index)


def _condition_volume_by_moment_from_stats(stats: _PointInTimeStats) -> list[dict[str, float]]:
    """Per-condition taker notional at or before every checkpoint."""
    frame = stats.condition_volume.sort(["condition_id", "_bucket"]).with_columns(
        pl.col("_usd").cum_sum().over("condition_id").alias("_cum")
    )
    moments: list[dict[str, float]] = []
    for index in range(len(stats.epochs)):
        rows = frame.filter(pl.col("_bucket") <= index)
        totals = rows.group_by("condition_id").agg(
            pl.col("_cum").max().alias("_cum")
        )
        moments.append(
            {
                str(row["condition_id"]): float(row["_cum"])
                for row in totals.iter_rows(named=True)
                if _finite(row["_cum"]) is not None
            }
        )
    return moments


# ---------------------------------------------------------------------------
# Stage plan, panel hash and the observations cache
# ---------------------------------------------------------------------------

#: The builder's ordered stages.  ``stages`` stops after the last named one.
STAGE_ORDER: tuple[str, ...] = ("events", "panel", "observations", "fit")


def _resolve_stages(stages: Sequence[str] | str | None) -> tuple[str, ...]:
    """The stages to execute, in canonical order.

    ``None`` is the full build.  Otherwise the plan reaches the last named
    stage, so ``("events", "panel")`` and ``("panel",)`` are the same request --
    a stage cannot run without its inputs.
    """
    if stages is None:
        return STAGE_ORDER
    if isinstance(stages, str):
        names: list[str] = stages.split(",")
    else:
        names = list(stages)
    requested = [str(name).strip().lower() for name in names]
    requested = [name for name in requested if name]
    if not requested:
        raise ValueError(
            f"stages was empty; choose from {list(STAGE_ORDER)}"
        )
    unknown = [name for name in requested if name not in STAGE_ORDER]
    if unknown:
        raise ValueError(
            f"unknown stage(s) {sorted(set(unknown))}; choose from "
            f"{list(STAGE_ORDER)}"
        )
    last = max(requested, key=STAGE_ORDER.index)
    return STAGE_ORDER[: STAGE_ORDER.index(last) + 1]


def _cap_rankings(
    rankings: Sequence[list[dict[str, Any]]], max_wallets: int | None
) -> list[list[dict[str, Any]]]:
    """Cap each checkpoint's cohort to its top ``max_wallets`` rows.

    The ranking is already ordered by the ranking metric, then net PnL, then
    wallet, so the slice is the highest-ranked wallets with a deterministic
    wallet tie-break; ``rank`` stays contiguous from one.
    """
    if max_wallets is None:
        return list(rankings)
    limit = max(0, int(max_wallets))
    return [list(ranking[:limit]) for ranking in rankings]


def _rss_mb() -> float:
    """Peak resident set size of this process so far, in MiB."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _factors_cache_dir() -> Path:
    """``var/cache/factors`` -- derived at call time so ``HTF_VAR`` follows."""
    return Path(config.VAR_DIR) / "cache" / "factors"


def _panel_hash(panel_path: Path) -> str:
    """SHA-256 over the panel Parquet bytes as written."""
    digest = hashlib.sha256()
    with Path(panel_path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _observations_cache_paths(panel_hash: str) -> tuple[Path, Path]:
    """``observations-<panel_hash>.parquet`` and its ``.meta.json`` sibling."""
    frame_path = _factors_cache_dir() / f"observations-{panel_hash}.parquet"
    meta_path = frame_path.with_name(
        frame_path.name.replace(".parquet", ".meta.json")
    )
    return frame_path, meta_path


def _read_observations_cache(
    *, panel_hash: str, data_version: str
) -> pl.DataFrame | None:
    """The cached observations for this panel, or ``None`` on any mismatch.

    A hit requires the descriptor and the Parquet footer to agree with each
    other and with the current data version; anything less is a miss and the
    caller rebuilds the frame.
    """
    frame_path, meta_path = _observations_cache_paths(panel_hash)
    if not frame_path.exists() or not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    try:
        parquet_file = pq.ParquetFile(frame_path)
        footer_rows = int(parquet_file.metadata.num_rows)
        footer_meta = {
            key.decode(): value.decode()
            for key, value in (parquet_file.schema_arrow.metadata or {}).items()
        }
        parquet_file.close()
    except (OSError, ValueError, pa.ArrowInvalid):
        return None
    expected_rows = meta.get("rows")
    if (
        meta.get("data_version") != data_version
        or meta.get("panel_hash") != panel_hash
        or not isinstance(expected_rows, int)
        or isinstance(expected_rows, bool)
        or expected_rows != footer_rows
        or footer_meta.get("data_version") != data_version
        or footer_meta.get("panel_hash") != panel_hash
        or footer_meta.get("rows") != str(footer_rows)
    ):
        return None
    try:
        frame = pl.read_parquet(frame_path)
    except (OSError, ValueError, pa.ArrowInvalid):
        return None
    if frame.height != footer_rows:
        return None
    return frame


def _unlink_quiet(path: Path) -> None:
    """Best-effort unlink: a cache eviction never fails the build."""
    try:
        Path(path).unlink()
    except OSError:
        pass


def _evict_observations_cache(
    *, keep: int = MAX_OBSERVATIONS_PLANS, protect: Sequence[Path] = ()
) -> list[Path]:
    """Drop the oldest ``observations-*`` plans so at most ``keep`` remain.

    ``protect`` names the plan just written, which must survive even when the
    filesystem clock ties it with an older plan.  Both the Parquet frame and its
    ``.meta.json`` sibling are removed; a failed unlink is ignored because the
    next write evicts again.
    """
    if keep < 0:
        return []
    cache_dir = _factors_cache_dir()
    try:
        frames = [
            path for path in cache_dir.glob("observations-*.parquet") if path.is_file()
        ]
    except OSError:
        return []
    if len(frames) <= keep:
        return []
    protected = {Path(path) for path in protect}

    def order(path: Path) -> tuple[int, int, str]:
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = 0
        return (1 if path in protected else 0, mtime, path.name)

    evicted = sorted(frames, key=order)[: len(frames) - keep]
    for frame in evicted:
        _unlink_quiet(frame)
        _unlink_quiet(frame.with_name(frame.name.replace(".parquet", ".meta.json")))
    return evicted


def _write_observations_cache(
    observations: pl.DataFrame,
    *,
    panel_hash: str,
    data_version: str,
    moments: Sequence[datetime],
) -> tuple[Path, Path]:
    """Store the observations frame and its descriptor, atomically."""
    frame_path, meta_path = _observations_cache_paths(panel_hash)
    frame_path.parent.mkdir(parents=True, exist_ok=True)
    write_table(
        observations.to_arrow(),
        frame_path,
        metadata={
            "data_version": data_version,
            "panel_hash": panel_hash,
            "rows": observations.height,
        },
    )
    _write_json_atomic(
        meta_path,
        {
            "data_version": data_version,
            "panel_hash": panel_hash,
            "rows": int(observations.height),
            "moments": [_iso(moment) for moment in moments],
        },
    )
    _evict_observations_cache(protect=(frame_path,))
    return frame_path, meta_path


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> Path:
    """Write one small JSON descriptor through a temp file and ``os.replace``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def build_factor_artifacts(
    *,
    tape_path: Path | None = None,
    lifecycle_path: Path | None = None,
    settlement_path: Path | None = None,
    markets_path: Path | None = None,
    snapshots: Sequence[str | int | float | datetime] | None = None,
    top_k: int = DEFAULT_TOP_K,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    shrinkage_lambda: float = DEFAULT_SHRINKAGE_LAMBDA,
    target: str = "composite",
    l2_alpha: float = 10.0,
    l1_ratio: float = 0.0,
    sample_from: str | int | float | datetime | None = None,
    sample_to: str | int | float | datetime | None = None,
    max_wallets: int | None = None,
    stages: Sequence[str] | str | None = None,
) -> dict[str, Any]:
    """Build the event cache, the point-in-time panel and the model fit.

    Every argument is optional and defaults to the full historical build.

    ``sample_from`` / ``sample_to`` bound the extracted tape rows to a
    half-open window so a development loop does not restream fifteen million
    fills; ``max_wallets`` caps each checkpoint's ranked cohort and is likewise
    a sample flag (it rewrites the shared panel and fit).  Either one requires
    every resolved write target to live under a redirected ``HTF_VAR``; a
    canonical target raises :class:`SampleIntoCanonicalVarError`.  ``stages``
    stops the build after the last named stage (``events``, ``panel``,
    ``observations``, ``fit``) and returns the artifact paths reached so far.
    The caller (the CLI) prints the timings; this module never writes to stdout.
    """
    planned = _resolve_stages(stages)
    cap = None if max_wallets is None else max(0, int(max_wallets))
    # A capped build rewrites the shared panel and fit with a smaller cohort, so
    # it is a sample build: every resolved target must be redirected.
    guard_sample_write_targets(
        sample_from=sample_from, sample_to=sample_to, max_wallets=max_wallets
    )
    payload: dict[str, Any] = {
        "data_version": None,
        "events_path": None,
        "panel_path": None,
        "panel_hash": None,
        "observations_path": None,
        "observations_cached": False,
        "model_fit_path": None,
        "snapshot_count": None,
        "trader_count": None,
        "observation_count": None,
        "train_metrics": {},
        "holdout_metrics": {},
        "stages": list(planned),
        "completed_stage": None,
        "stage_timings": [],
    }
    marks: list[dict[str, Any]] = []
    last = time.perf_counter()

    def mark(stage: str) -> None:
        nonlocal last
        now = time.perf_counter()
        marks.append(
            {
                "stage": stage,
                "wall_s": round(now - last, 3),
                "rss_mb": round(_rss_mb(), 1),
            }
        )
        last = now

    def finish(stage: str) -> dict[str, Any]:
        payload["completed_stage"] = stage
        payload["stage_timings"] = [dict(item) for item in marks]
        return payload

    # Stream the tape into the cache instead of materialising the eager 9.3 GiB
    # event frame; then read its projected columns exactly once.
    events_path = _ensure_events_cache(
        tape_path=tape_path,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
        markets_path=markets_path,
        sample_from=sample_from,
        sample_to=sample_to,
    )
    payload["events_path"] = str(events_path)
    mark("events")
    if "panel" not in planned:
        return finish("events")

    # The checkpoints come from the Parquet footer, before the event frame
    # exists: a 15.5M-row table is never materialised just to read its bounds.
    moments = _snapshot_moments(None, snapshots, events_path=events_path)

    # Every full-tape aggregate the checkpoints read, from DuckDB: no 15.5M-row
    # Polars frame is ever built.
    stats = _point_in_time_stats(events_path, moments)

    # All checkpoints are ranked in one bucketed pass over those aggregates.
    rankings = _rank_many_from_buckets(
        stats.fill_stats,
        stats.clv_stats,
        stats.condition_stats,
        epochs=stats.epochs,
        moment_dts=moments,
        metric="shrunk_roi",
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
    )
    rankings = _cap_rankings(rankings, cap)
    if not any(rankings):
        raise ValueError(
            "the football tape produced no wallet events; register the dataset "
            "before building factor artifacts (see docs/DATA_REGISTER.md)"
        )

    # Only the wallets that were ever ranked need a prepared event frame: the
    # forward observations and the factor block both read those wallets alone.
    panel_wallets = {
        row["wallet"] for ranking in rankings for row in ranking
    }
    prepared = prepare_event_frame(events_path, wallets=panel_wallets)
    if prepared.height == 0:
        raise ValueError(
            "the football tape produced no wallet events; register the dataset "
            "before building factor artifacts (see docs/DATA_REGISTER.md)"
        )

    data_version = factor_data_version()
    market_all = _market_table(prepared, _UNCAPPED_AS_OF_TS)
    condition_volume = _condition_volume_by_moment_from_stats(stats)

    snapshot_rows: list[dict[str, Any]] = []
    factor_frames: list[pl.DataFrame] = []
    cohort_wallets: set[str] = set()
    for index, moment in enumerate(moments):
        ranking = rankings[index]
        cohort_wallets.update(row["wallet"] for row in ranking)
        context, fill_sizes = _point_in_time_context(stats, index)
        factors = _compute_trader_factors_prepared(
            moment,
            prepared,
            wallets=[row["wallet"] for row in ranking] or None,
            shrinkage_lambda=shrinkage_lambda,
            market_all=market_all,
            context=context,
            condition_fill_sizes=fill_sizes,
        )
        factor_frames.append(factors)
        ranked = {row["wallet"]: row for row in ranking}
        moment_iso = _iso(moment)
        for factor_row in factors.iter_rows(named=True):
            wallet = factor_row["wallet"]
            ranked_row = ranked.get(wallet, {})
            row = dict(factor_row)
            row.update(
                {
                    "snapshot_utc": moment_iso,
                    "rank": ranked_row.get("rank"),
                    "metric": ranked_row.get("metric", "shrunk_roi"),
                    "metric_value": ranked_row.get("metric_value"),
                }
            )
            snapshot_rows.append(row)

    if snapshot_rows:
        panel = _float_frame(pl.DataFrame(snapshot_rows)).sort(
            ["snapshot_utc", "wallet"]
        )
    else:
        panel = pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "as_of_ts": pl.Int64,
                "snapshot_utc": pl.Utf8,
                "rank": pl.Int64,
                "metric": pl.Utf8,
                "metric_value": pl.Float64,
                **{fid: pl.Float64 for fid in FACTOR_IDS},
                **{f"{fid}_z": pl.Float64 for fid in FACTOR_IDS},
                "factor_completeness": pl.Float64,
            }
        )
    panel_path = write_table(
        panel.to_arrow(),
        Path(config.TRADER_FACTOR_PANEL_PATH),
        metadata={"data_version": data_version, "builder": FACTOR_BUILDER_VERSION},
    )
    # The panel's identity is the bytes on disk; it is deliberately *not*
    # stamped into the panel's own metadata (that would change the bytes it
    # hashes).
    panel_hash = _panel_hash(panel_path)
    payload.update(
        {
            "data_version": data_version,
            "panel_path": str(panel_path),
            "panel_hash": panel_hash,
            "snapshot_count": len(moments),
            "trader_count": int(panel.get_column("wallet").n_unique())
            if "wallet" in panel.columns
            else 0,
        }
    )
    mark("panel")
    if "observations" not in planned:
        return finish("panel")

    observations_path, _observations_meta = _observations_cache_paths(panel_hash)
    observations = _read_observations_cache(
        panel_hash=panel_hash, data_version=data_version
    )
    payload["observations_cached"] = observations is not None
    if observations is None:
        observations = _observation_rows(
            prepared,
            moments,
            top_k=top_k,
            min_resolved_markets=min_resolved_markets,
            min_notional_usd=min_notional_usd,
            shrinkage_lambda=shrinkage_lambda,
            factor_frames=factor_frames,
            condition_volume=condition_volume,
            wallets=cohort_wallets or None,
        )
        if observations.height:
            _write_observations_cache(
                observations,
                panel_hash=panel_hash,
                data_version=data_version,
                moments=moments,
            )
    payload["observations_path"] = str(observations_path)
    payload["observation_count"] = int(observations.height)
    mark("observations")
    if "fit" not in planned:
        return finish("observations")

    fit = _fit_panel(
        observations, target=target, l2_alpha=l2_alpha, l1_ratio=l1_ratio
    )
    fit_payload = _jsonable({"data_version": data_version, **fit})
    fit_path = write_metadata_file(Path(config.TRADER_MODEL_FIT_PATH), fit_payload)
    payload.update(
        {
            "model_fit_path": str(fit_path),
            "train_metrics": fit["train_metrics"],
            "holdout_metrics": fit["holdout_metrics"],
        }
    )
    mark("fit")
    return finish("fit")


# ---------------------------------------------------------------------------
# Read model: scoring panel
# ---------------------------------------------------------------------------


def _scoring_panel(
    events: pl.DataFrame,
    factors: pl.DataFrame,
    as_of: datetime,
) -> pl.DataFrame:
    cutoff = int(as_of.timestamp())
    recent = events.filter(pl.col("timestamp") <= cutoff)
    last_trade: dict[str, Any] = {}
    if recent.height:
        totals = recent.group_by("wallet").agg(
            pl.col("timestamp").max().alias("last_trade_ts")
        )
        last_trade = {
            str(row["wallet"]): _iso(row["last_trade_ts"])
            for row in totals.iter_rows(named=True)
        }
    rows: list[dict[str, Any]] = []
    for factor_row in factors.iter_rows(named=True):
        row = dict(factor_row)
        row["observation_ts"] = _iso(as_of)
        row["n_resolved_markets"] = factor_row.get("resolved_markets_count")
        row["last_trade_ts"] = last_trade.get(row["wallet"])
        rows.append(row)
    return pl.DataFrame(rows)


def _consensus_fills(events: pl.DataFrame, as_of: datetime) -> pl.DataFrame:
    """One row per fill with the trade time in the ``ts`` column.

    ``score_traders_and_consensus`` prefers ``resolved_ts`` when it is present;
    the fills frame therefore carries the trade time only.  Grouping by a single
    YES token keeps one consensus row per condition.
    """
    cutoff = int(as_of.timestamp())
    fills = events.filter(pl.col("timestamp") <= cutoff)
    if not fills.height:
        return pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "condition_id": pl.Utf8,
                "direction": pl.Utf8,
                "price_yes": pl.Float64,
                "notional_usd": pl.Float64,
                "ts": pl.Int64,
            }
        )
    return fills.select(
        pl.col("wallet"),
        pl.col("condition_id"),
        # Collapse each fill to a YES-normalised direction before relabelling
        # the token: buying NO is a short-YES signal, not a long-YES one.
        pl.when(
            (
                (pl.col("side") == "BUY")
                & (pl.col("token_symbol") == "YES")
            )
            | ((pl.col("side") == "SELL") & (pl.col("token_symbol") == "NO"))
        )
        .then(pl.lit("BUY"))
        .otherwise(pl.lit("SELL"))
        .alias("direction"),
        pl.col("price_yes"),
        pl.col("usd_amount").alias("notional_usd"),
        pl.col("timestamp").alias("ts"),
        pl.lit("YES").alias("token_symbol"),
    )


def _available_snapshots() -> list[str]:
    path = Path(config.TRADER_FACTOR_PANEL_PATH)
    if not path.exists():
        return []
    try:
        frame = pl.read_parquet(path, columns=["snapshot_utc"])
    except Exception:  # pragma: no cover - an unreadable panel is an absence
        return []
    if "snapshot_utc" not in frame.columns:
        return []
    return sorted(
        {str(value) for value in frame["snapshot_utc"].drop_nulls().to_list()}
    )


def _as_of_or_last(events: pl.DataFrame, as_of: Any) -> datetime:
    if as_of is not None:
        return as_utc(as_of)
    if "timestamp_utc" in events.columns and events.height:
        value = events.get_column("timestamp_utc").max()
        if value is not None:
            return as_utc(value)
    if "timestamp" in events.columns and events.height:
        value = events.get_column("timestamp").max()
        if value is not None:
            return datetime.fromtimestamp(int(value), tz=timezone.utc)
    raise ValueError("no events to derive an as_of time from; pass as_of explicitly")


# ---------------------------------------------------------------------------
# query_top_traders
# ---------------------------------------------------------------------------


def query_top_traders(
    *,
    as_of: str | int | float | datetime | None = None,
    metric: str = "shrunk_roi",
    top_k: int = DEFAULT_TOP_K,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    shrinkage_lambda: float = DEFAULT_SHRINKAGE_LAMBDA,
    league: str | None = None,
    include_maker: bool = True,
    include_taker: bool = True,
) -> dict[str, Any]:
    if metric not in RANKING_METRICS:
        raise ValueError(f"metric must be one of {RANKING_METRICS}, got {metric!r}")

    events = _load_events()
    moment = _as_of_or_last(events, as_of)
    ranking = rank_top_traders_as_of(
        moment,
        events,
        metric=metric,
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
        include_maker=include_maker,
        include_taker=include_taker,
        league=league,
    )
    if not ranking:
        return {
            "data_version": factor_data_version(),
            "as_of_utc": _iso(moment),
            "metric": metric,
            "top_k": top_k,
            "min_resolved_markets": min_resolved_markets,
            "min_notional_usd": min_notional_usd,
            "shrinkage_lambda": shrinkage_lambda,
            "league": league,
            "available_snapshots": _available_snapshots(),
            "factor_definitions": list(FACTOR_DEFINITIONS),
            "traders": [],
        }

    wallets = [row["wallet"] for row in ranking]
    factors = compute_trader_factors_as_of(
        moment, events, wallets=wallets, shrinkage_lambda=shrinkage_lambda
    )
    by_wallet = {row["wallet"]: row for row in factors.iter_rows(named=True)}

    fit = _model_fit(
        events,
        target="composite",
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
    )
    scored = score_traders_and_consensus(
        _scoring_panel(events, factors, moment),
        fit,
        fills=_consensus_fills(events, moment),
        as_of_ts=moment,
    )
    scores = {item["wallet"]: item for item in scored["trader_scores"]}

    traders: list[dict[str, Any]] = []
    for ranked_row in ranking:
        wallet = ranked_row["wallet"]
        factor_row = by_wallet.get(wallet, {})
        score = scores.get(wallet, {})
        traders.append(
            {
                "rank": ranked_row["rank"],
                "wallet": wallet,
                "metric": ranked_row.get("metric", metric),
                "metric_value": ranked_row.get("metric_value"),
                "shrunk_roi": ranked_row.get("shrunk_roi"),
                "raw_roi": ranked_row.get("raw_roi"),
                "net_pnl_usd": ranked_row.get("net_pnl_usd"),
                "shrunk_clv": ranked_row.get("shrunk_clv"),
                "raw_clv": ranked_row.get("raw_clv"),
                "resolved_markets_count": ranked_row.get("resolved_markets_count"),
                "total_fills_count": ranked_row.get("total_fills_count"),
                "total_notional_usd": ranked_row.get("total_notional_usd"),
                "win_rate": ranked_row.get("win_rate"),
                "maker_share": ranked_row.get("maker_share"),
                "predicted_alpha": score.get("predicted_alpha"),
                "confidence_score": score.get("confidence_score"),
                "composite_skill_score": score.get("composite_skill_score"),
                "normalized_weight": score.get("normalized_weight"),
                "best_league": factor_row.get("best_league"),
                "best_leg": factor_row.get("best_leg"),
                "best_price_bucket": factor_row.get("best_price_bucket"),
                "first_trade_ts_utc": ranked_row.get("first_trade_ts_utc"),
                "last_trade_ts_utc": ranked_row.get("last_trade_ts_utc"),
                "factors": {
                    fid: factor_row.get(fid) for fid in CORE_18_FACTORS
                },
                "factor_z_scores": {
                    fid: factor_row.get(f"{fid}_z") for fid in CORE_18_FACTORS
                },
                "factor_completeness": factor_row.get("factor_completeness"),
            }
        )

    return {
        "data_version": factor_data_version(),
        "as_of_utc": _iso(moment),
        "metric": metric,
        "top_k": top_k,
        "min_resolved_markets": min_resolved_markets,
        "min_notional_usd": min_notional_usd,
        "shrinkage_lambda": shrinkage_lambda,
        "league": league,
        "available_snapshots": _available_snapshots(),
        "factor_definitions": list(FACTOR_DEFINITIONS),
        "traders": traders,
    }


# ---------------------------------------------------------------------------
# get_trader_profile
# ---------------------------------------------------------------------------


def _wallet_token_rows(events: pl.DataFrame, wallet: str, cutoff: int) -> pl.DataFrame:
    owns = events.filter(
        (pl.col("wallet") == wallet) & (pl.col("timestamp") <= cutoff)
    )
    if not owns.height:
        return owns
    clamped = _clamped_token_flows(owns)
    grouped = clamped.group_by(["condition_id", "token_symbol"]).agg(
        pl.col("_effective_tokens").sum().alias("net_tokens"),
        pl.col("_effective_cost").sum().alias("net_cost"),
        pl.col("usd_amount").sum().alias("notional_usd"),
        (pl.col("exec_price") * pl.col("usd_amount")).sum().alias("_price_usd"),
        pl.col("token_settlement").max().alias("token_settlement"),
        pl.col("resolved_ts").max().alias("resolved_ts"),
        pl.col("match_key").last().alias("match_key"),
        pl.col("league").last().alias("league"),
        pl.col("leg").last().alias("leg"),
        pl.col("phase").last().alias("phase"),
        pl.col("timestamp").max().alias("last_trade_ts"),
        pl.col("clv").drop_nulls().mean().alias("clv"),
    )
    return grouped.with_columns(
        (pl.col("_price_usd") / pl.col("notional_usd").clip(lower_bound=1e-9)).alias(
            "avg_exec_price"
        ),
        pl.when(pl.col("token_settlement").is_not_null())
        .then(
            pl.col("net_tokens") * pl.col("token_settlement") - pl.col("net_cost")
        )
        .otherwise(None)
        .alias("realized_pnl_usd"),
        (
            pl.col("token_settlement").is_not_null()
            & pl.col("resolved_ts").is_not_null()
            & (pl.col("resolved_ts") <= cutoff)
        ).alias("settled"),
    )


def _profile_summary(
    ranked_row: dict[str, Any] | None,
    factor_row: dict[str, Any],
    wallet: str,
    *,
    metric: str,
) -> dict[str, Any]:
    if ranked_row is not None:
        row = dict(ranked_row)
    else:
        resolved = factor_row.get("resolved_markets_count") or 0
        notional = factor_row.get("total_notional_usd") or 0.0
        pnl = factor_row.get("net_pnl_usd")
        roi = None if pnl is None or not notional else float(pnl) / float(notional)
        row = {
            "rank": None,
            "wallet": wallet,
            "resolved_markets_count": resolved,
            "total_fills_count": factor_row.get("total_fills_count") or 0,
            "total_notional_usd": notional,
            "net_pnl_usd": pnl,
            "raw_roi": roi,
            "shrunk_roi": roi,
            "raw_clv": factor_row.get("net_clv"),
            "shrunk_clv": factor_row.get("net_clv"),
            "win_rate": None,
            "maker_share": None,
            "first_trade_ts_utc": None,
            "last_trade_ts_utc": None,
        }
    row.setdefault("metric", metric)
    row.setdefault("metric_value", row.get(metric))
    return row


def get_trader_profile(
    wallet: str,
    *,
    as_of: str | int | float | datetime | None = None,
    metric: str = "shrunk_roi",
) -> dict[str, Any]:
    if metric not in RANKING_METRICS:
        raise ValueError(f"metric must be one of {RANKING_METRICS}, got {metric!r}")

    events = _load_events()
    moment = _as_of_or_last(events, as_of)
    cutoff = int(moment.timestamp())
    owns = events.filter(
        (pl.col("wallet") == wallet) & (pl.col("timestamp") <= cutoff)
    )
    if not owns.height:
        raise KeyError(f"wallet {wallet!r} has no trades at or before {_iso(moment)}")

    # Score the same top-50 ranked cohort ``query_top_traders`` uses, with the
    # requested wallet appended so a profile is always computable.  Computing
    # the whole tape here would be O(all wallets) for one row and would make
    # the profile z-scores incomparable with the leaderboard.
    ranking = rank_top_traders_as_of(
        moment,
        events,
        metric=metric,
        top_k=DEFAULT_TOP_K,
        min_resolved_markets=0,
        min_notional_usd=0.0,
    )
    cohort_wallets = [row["wallet"] for row in ranking]
    if wallet not in cohort_wallets:
        cohort_wallets.append(wallet)

    factors = compute_trader_factors_as_of(
        moment, events, wallets=cohort_wallets
    )
    factor_row = next(
        (
            row
            for row in factors.iter_rows(named=True)
            if row.get("wallet") == wallet
        ),
        {},
    )
    ranked_row = next(
        (row for row in ranking if row["wallet"] == wallet), None
    )
    summary = _profile_summary(ranked_row, factor_row, wallet, metric=metric)

    fit = _model_fit(events, target="composite")
    scored = score_traders_and_consensus(
        _scoring_panel(events, factors, moment),
        fit,
        fills=_consensus_fills(events, moment),
        as_of_ts=moment,
    )
    score = next(
        (
            item
            for item in scored["trader_scores"]
            if item.get("wallet") == wallet
        ),
        {},
    )
    # Mirror ``query_top_traders`` exactly: the profile summary carries the
    # same score and factor fields, so the UI never shows "not available"
    # for a value the leaderboard already computed.
    summary.update(
        {
            "predicted_alpha": score.get("predicted_alpha"),
            "confidence_score": score.get("confidence_score"),
            "composite_skill_score": score.get("composite_skill_score"),
            "normalized_weight": score.get("normalized_weight"),
            "best_league": factor_row.get("best_league"),
            "best_leg": factor_row.get("best_leg"),
            "best_price_bucket": factor_row.get("best_price_bucket"),
            "factors": {
                fid: factor_row.get(fid) for fid in CORE_18_FACTORS
            },
            "factor_z_scores": {
                fid: factor_row.get(f"{fid}_z") for fid in CORE_18_FACTORS
            },
            "factor_completeness": factor_row.get("factor_completeness"),
        }
    )

    betas = {
        str(item.get("factor_id")): float(item.get("beta") or 0.0)
        for item in fit.get("factors", [])
    }
    factor_breakdown: list[dict[str, Any]] = []
    for definition in FACTOR_DEFINITIONS:
        fid = definition["id"]
        z_score = _finite(factor_row.get(f"{fid}_z"))
        beta = betas.get(fid)
        contribution = None
        if z_score is not None and beta is not None:
            contribution = beta * z_score * FACTOR_ORIENTATION[fid]
        factor_breakdown.append(
            {
                "factor_id": fid,
                "label": definition["label"],
                "group": definition["group"],
                "raw_value": _finite(factor_row.get(fid)),
                "z_score": z_score,
                "beta": beta,
                "contribution": contribution,
                "unit": definition["unit"],
                "higher_is_better": definition["higher_is_better"],
            }
        )

    token_rows = _wallet_token_rows(events, wallet, cutoff)
    overall_raw = _finite(summary.get("raw_roi")) or 0.0
    league_breakdown = _league_breakdown(token_rows, overall_raw)

    index = _instrument_index()
    recent_markets: list[dict[str, Any]] = []
    if token_rows.height:
        recent = token_rows.sort("last_trade_ts", descending=True).head(
            RECENT_MARKET_LIMIT
        )
        for row in recent.iter_rows(named=True):
            condition_id = str(row["condition_id"])
            recent_markets.append(
                {
                    "condition_id": condition_id,
                    "instrument_id": _instrument_id(
                        condition_id, row.get("token_symbol"), index
                    ),
                    "match_key": row.get("match_key"),
                    "league": row.get("league"),
                    "leg": row.get("leg"),
                    "token_symbol": row.get("token_symbol"),
                    "phase": row.get("phase") or "unknown",
                    "net_tokens": float(row.get("net_tokens") or 0.0),
                    "notional_usd": float(row.get("notional_usd") or 0.0),
                    "avg_exec_price": _finite(row.get("avg_exec_price")),
                    "clv": _finite(row.get("clv")),
                    "realized_pnl_usd": _finite(row.get("realized_pnl_usd")),
                    "settled": bool(row.get("settled")),
                    "last_trade_ts_utc": _iso(row.get("last_trade_ts")),
                }
            )

    return {
        "data_version": factor_data_version(),
        "as_of_utc": _iso(moment),
        "wallet": wallet,
        "metric": metric,
        "summary": summary,
        "factor_breakdown": factor_breakdown,
        "league_breakdown": league_breakdown,
        "recent_markets": recent_markets,
    }


def _league_breakdown(
    token_rows: pl.DataFrame, overall_raw_roi: float
) -> list[dict[str, Any]]:
    if token_rows.height == 0:
        return []
    settled = token_rows.filter(pl.col("settled"))
    if settled.height == 0:
        return []
    per_league = settled.group_by("league").agg(
        pl.col("realized_pnl_usd").sum().alias("net_pnl_usd"),
        pl.col("notional_usd").sum().alias("notional_usd"),
        pl.col("condition_id").n_unique().alias("resolved_markets"),
    )
    rows: list[dict[str, Any]] = []
    for row in per_league.sort("league").iter_rows(named=True):
        notional = float(row.get("notional_usd") or 0.0)
        pnl = _finite(row.get("net_pnl_usd"))
        raw_roi = None if pnl is None or notional <= 0.0 else pnl / notional
        n = int(row.get("resolved_markets") or 0)
        shrunk = None
        if raw_roi is not None:
            weight = n / (n + DEFAULT_SHRINKAGE_LAMBDA)
            shrunk = weight * raw_roi + (1.0 - weight) * overall_raw_roi
        rows.append(
            {
                "league": row.get("league"),
                "resolved_markets": n,
                "notional_usd": notional,
                "raw_roi": raw_roi,
                "shrunk_roi": shrunk,
                "net_pnl_usd": pnl if pnl is not None else 0.0,
            }
        )
    return rows


# ---------------------------------------------------------------------------
# get_factor_model_summary
# ---------------------------------------------------------------------------


def _flat_fixed_effects(payload: dict[str, Any]) -> dict[str, float]:
    if isinstance(payload.get("fixed_effects_flat"), dict):
        return {
            str(key): float(value)
            for key, value in payload["fixed_effects_flat"].items()
            if _finite(value) is not None
        }
    fixed = payload.get("fixed_effects")
    flat: dict[str, float] = {}
    if isinstance(fixed, dict):
        for group in ("league", "leg"):
            block = fixed.get(group)
            coefficients = block.get("coefficients") if isinstance(block, dict) else None
            if isinstance(coefficients, dict):
                for level, value in coefficients.items():
                    number = _finite(value)
                    if number is not None:
                        flat[f"{group}:{level}"] = number
    return flat


def get_factor_model_summary(
    *,
    as_of: str | int | float | datetime | None = None,
    target: str = "composite",
) -> dict[str, Any]:
    """Return the stored fit, estimating it on demand when the cache is cold.

    An ``as_of`` earlier than the fixed holdout end fits the regression panel
    on outcomes resolved by that moment only; at or after it the single full
    walk-forward fit is reused.
    """
    events = _load_events()
    fit = _model_fit(events, target=target, as_of=as_of)

    estimator = fit.get("estimator")
    if isinstance(estimator, dict):  # legacy shape: {l2_alpha, l1_ratio, ...}
        estimator_config = estimator
        estimator = "elastic_net" if estimator.get("l1_ratio") else "ridge"
    else:
        estimator_config = fit.get("estimator_config") or {}
    l2_alpha = _finite(fit.get("l2_alpha"))
    if l2_alpha is None:
        l2_alpha = _finite(estimator_config.get("l2_alpha")) or 0.0
    l1_ratio = _finite(fit.get("l1_ratio"))
    if l1_ratio is None:
        l1_ratio = _finite(estimator_config.get("l1_ratio")) or 0.0

    train_window = fit.get("train_window") or {
        "start_utc": fit.get("train_start_ts"),
        "end_utc": fit.get("train_end_ts"),
    }
    holdout_window = fit.get("holdout_window") or {
        "start_utc": fit.get("holdout_start_ts"),
        "end_utc": fit.get("holdout_end_ts"),
    }
    coefficients = fit.get("coefficients") or fit.get("factors") or []

    return {
        "data_version": fit.get("data_version") or factor_data_version(),
        "estimator": str(estimator or "ridge"),
        "target": fit.get("target", target),
        "l2_alpha": float(l2_alpha or 0.0),
        "l1_ratio": float(l1_ratio or 0.0),
        "split_mode": fit.get("split_mode"),
        "train_window": train_window,
        "holdout_window": holdout_window,
        "right_censored_excluded_count": fit.get(
            "right_censored_excluded_count", 0
        ),
        "train_metrics": fit.get("train_metrics"),
        "holdout_metrics": fit.get("holdout_metrics"),
        "coefficients": coefficients,
        "fixed_effects": _flat_fixed_effects(fit),
    }


# ---------------------------------------------------------------------------
# get_market_consensus
# ---------------------------------------------------------------------------


def _event_market_meta(events: pl.DataFrame, cutoff: int) -> dict[str, dict[str, Any]]:
    seen = events.filter(pl.col("timestamp") <= cutoff)
    if not seen.height:
        return {}
    ordered = seen.sort(["condition_id", "timestamp"])
    meta: dict[str, dict[str, Any]] = {}
    for condition, part in ordered.partition_by("condition_id", as_dict=True).items():
        condition_id = str(condition[0] if isinstance(condition, tuple) else condition)
        last = part.row(-1, named=True)
        first = part.row(0, named=True)
        meta[condition_id] = {
            "league": first.get("league"),
            "leg": first.get("leg"),
            "match_key": first.get("match_key"),
            "event_date": first.get("event_date"),
            "phase": last.get("phase") or "unknown",
            "yes_settlement": next(
                (
                    value
                    for value in (
                        part.get_column("yes_settlement").to_list()
                        if "yes_settlement" in part.columns
                        else []
                    )
                    if value is not None
                ),
                None,
            ),
        }
    return meta


def get_market_consensus(
    *,
    as_of: str | int | float | datetime | None = None,
    league: str | None = None,
    condition_id: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    if limit < 0:
        raise ValueError("limit must be non-negative")

    events = _load_events()
    moment = _as_of_or_last(events, as_of)
    cutoff = int(moment.timestamp())

    ranking = rank_top_traders_as_of(moment, events, top_k=DEFAULT_TOP_K)
    wallets = [row["wallet"] for row in ranking] or None
    factors = compute_trader_factors_as_of(
        moment, events, wallets=wallets, shrinkage_lambda=DEFAULT_SHRINKAGE_LAMBDA
    )
    fit = _model_fit(events, target="composite")
    scored = score_traders_and_consensus(
        _scoring_panel(events, factors, moment),
        fit,
        fills=_consensus_fills(events, moment),
        as_of_ts=moment,
    )

    meta = _event_market_meta(events, cutoff)
    index = _instrument_index()
    condition_rows = _condition_index(index)

    markets: list[dict[str, Any]] = []
    for row in scored["market_consensus"]:
        if limit is not None and len(markets) >= limit:
            break
        condition = str(row["condition_id"])
        if condition_id is not None and condition != condition_id:
            continue
        detail = meta.get(condition, {})
        market_league = detail.get("league")
        if league is not None and market_league != league:
            continue
        token_symbol = row.get("token_symbol") or "YES"
        entry = condition_rows.get(condition) or {}
        event_date = detail.get("event_date")
        markets.append(
            {
                "condition_id": condition,
                "instrument_id": _instrument_id(condition, token_symbol, index),
                "slug": entry.get("slug"),
                "question": entry.get("question"),
                "match_key": detail.get("match_key") or entry.get("match_key"),
                "league": market_league or entry.get("league"),
                "leg": detail.get("leg"),
                "event_date_utc": (
                    _iso(event_date)
                    if event_date is not None
                    else _iso(entry.get("event_date"))
                ),
                "phase": detail.get("phase") or "unknown",
                "market_price_yes": row.get("market_price_yes"),
                "raw_crowd_prob": row.get("raw_crowd_prob"),
                "skill_weighted_prob": row.get("skill_weighted_prob"),
                "consensus_edge": row.get("consensus_edge"),
                "disagreement_index": row.get("disagreement_index"),
                "participating_top_traders": row.get(
                    "participating_top_traders", 0
                ),
                "settlement_value": _finite(detail.get("yes_settlement")),
            }
        )

    return {
        "data_version": factor_data_version(),
        "as_of_utc": _iso(moment),
        "league": league,
        "markets": markets,
    }


__all__ = [
    "build_factor_artifacts",
    "get_factor_model_summary",
    "get_market_consensus",
    "get_trader_profile",
    "query_top_traders",
]
