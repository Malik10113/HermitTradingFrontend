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
import json
import math
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend import config
from backend.data._parquet import write_metadata_file, write_table
from backend.data.timeutil import as_utc
from backend.data.versions import factor_data_version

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
from .compute import _clamped_token_flows, compute_trader_factors_as_of
from .regression import (
    FACTOR_ORIENTATION,
    FactorRegressionError,
    fit_factor_regression,
    score_traders_and_consensus,
)
from .tape import (
    _EVENT_COLUMNS,
    extract_wallet_events,
    extract_wallet_events_to_parquet,
    rank_top_traders_as_of,
)

#: How many recent markets a trader profile lists.
RECENT_MARKET_LIMIT = 20
#: Snapshots are spread over at most this many calendar days before switching
#: from a small fixed grid to monthly checkpoints.
SMALL_SPAN_DAYS = 90
SMALL_GRID_POINTS = 4

#: Columns the per-snapshot factor computation reads from the event cache.
#: Sort-only columns (``log_index``, ``transaction_hash``), the derived timestamp
#: mirrors and ``match_key`` are omitted: ``compute`` derives its own timestamps,
#: never reads ``match_key``, and consumes the cache in its written order.
_FACTOR_EVENT_COLUMNS = (
    "wallet",
    "role",
    "condition_id",
    "token_symbol",
    "timestamp",
    "side",
    "exec_price",
    "price_yes",
    "signed_tokens",
    "cost_usd",
    "usd_amount",
    "token_amount",
    "phase",
    "time_to_kickoff_s",
    "actual_kickoff_utc",
    "close_token_price",
    "clv",
    "markout_1h",
    "markout_6h",
    "yes_settlement",
    "token_settlement",
    "resolved_ts",
    "league",
    "leg",
)

#: Columns the point-in-time ranking reads (a subset of the factor projection).
_RANK_EVENT_COLUMNS = (
    "wallet",
    "role",
    "condition_id",
    "token_symbol",
    "timestamp",
    "signed_tokens",
    "cost_usd",
    "usd_amount",
    "yes_settlement",
    "token_settlement",
    "resolved_ts",
    "clv",
    "phase",
    "league",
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


def _load_events(*, write_cache: bool = True) -> pl.DataFrame:
    """Read the cached wallet events, extracting and caching them when absent.

    A path source is streamed through
    :func:`extract_wallet_events_to_parquet`, so the eager 9.3 GiB event frame
    is never built just to populate the cache.  An in-memory tape frame keeps
    the eager extractor: its memory is already the caller's.
    """
    path = Path(config.TRADER_TAPE_EVENTS_PATH)
    if path.exists():
        return pl.read_parquet(path)
    if isinstance(getattr(config, "FOOTBALL_TAPE", None), pl.DataFrame):
        events = extract_wallet_events()
        if write_cache and events.height:
            _write_events(events, path, data_version=factor_data_version())
        return events
    if write_cache:
        extract_wallet_events_to_parquet(path)
        return pl.read_parquet(path)
    with tempfile.TemporaryDirectory(prefix=".factor-events-") as temp_dir:
        scratch = Path(temp_dir) / "events.parquet"
        extract_wallet_events_to_parquet(scratch)
        return pl.read_parquet(scratch)


def _ensure_events_cache(
    *,
    tape_path: Path | None = None,
    lifecycle_path: Path | None = None,
    settlement_path: Path | None = None,
    markets_path: Path | None = None,
) -> Path:
    """Stream the wallet events into the on-disk cache and return its path."""
    path = Path(config.TRADER_TAPE_EVENTS_PATH)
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
    )
    return path


def _scan_events(
    path: Path,
    columns: Sequence[str],
    *,
    cutoff: int | None = None,
    after: int | None = None,
    wallets: Sequence[str] | None = None,
) -> pl.DataFrame:
    """Read one projected, time-bounded slice of the event cache.

    The predicate and projection are pushed into the Parquet scan, so a
    checkpoint pass only materialises the rows and columns it consumes.  The
    full 15.5M-row table never exists in memory during the build.
    """
    frame = pl.scan_parquet(path).select(list(columns))
    if cutoff is not None:
        frame = frame.filter(pl.col("timestamp") <= cutoff)
    if after is not None:
        frame = frame.filter(pl.col("timestamp") > after)
    if wallets is not None:
        frame = frame.filter(pl.col("wallet").is_in(list(wallets)))
    return frame.collect()


def _write_events(events: pl.DataFrame, path: Path, *, data_version: str) -> Path:
    return write_table(
        events.to_arrow(),
        path,
        metadata={
            "data_version": data_version,
            "builder": "trader_factors_v1",
            "rows": events.height,
        },
    )


# ---------------------------------------------------------------------------
# Snapshot grid and observation panel
# ---------------------------------------------------------------------------


def _moments_from_bounds(
    low: int | None,
    high: int | None,
    resolved_high: int | None,
    snapshots: Sequence[str | int | float | datetime] | None,
) -> list[datetime]:
    """The checkpoint grid for one tape, from its three timestamp bounds."""
    if snapshots is not None:
        moments = sorted({as_utc(value) for value in snapshots})
        if not moments:
            raise ValueError("snapshots was empty; pass at least one checkpoint")
        return moments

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

    if resolved_high is not None:
        moments.append(datetime.fromtimestamp(int(resolved_high), tz=timezone.utc))
    return sorted({moment for moment in moments})


def _snapshot_moments(
    events: pl.DataFrame,
    snapshots: Sequence[str | int | float | datetime] | None,
) -> list[datetime]:
    """Point-in-time checkpoints to snapshot the factor model at.

    A caller may pass explicit moments.  Otherwise a short tape gets four
    evenly spaced checkpoints across its event timestamps; a long one gets
    monthly checkpoints.  The latest knowable resolution is always included, so
    the final snapshot sees every settled market.
    """
    # Read only the bounds: materialising 15.5M timestamps as Python ints just
    # to keep the first and the last would cost a gigabyte for nothing.
    if "timestamp" not in events.columns:
        return _moments_from_bounds(None, None, None, snapshots)
    bounds = events.select(
        pl.col("timestamp").min().alias("low"),
        pl.col("timestamp").max().alias("high"),
        (
            pl.col("resolved_ts").max().alias("resolved_high")
            if "resolved_ts" in events.columns
            else pl.lit(None, dtype=pl.Int64).alias("resolved_high")
        ),
    ).row(0)
    low, high, resolved_high = bounds
    return _moments_from_bounds(low, high, resolved_high, snapshots)


def _factor_rows(
    events: pl.DataFrame,
    moment: datetime,
    *,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
) -> tuple[pl.DataFrame, list[dict[str, Any]]]:
    """Factors for the ranked cohort at ``moment`` (all wallets if none rank)."""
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
        events,
        wallets=wallets,
        shrinkage_lambda=shrinkage_lambda,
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


def _realised_net_return(row: dict[str, Any]) -> float | None:
    """Direction-signed realised return of one trade, ``None`` when unsettled."""
    settlement = _finite(row.get("token_settlement"))
    price = _finite(row.get("exec_price"))
    if settlement is None or price is None or price <= 0.0:
        return None
    side = str(row.get("side") or "").upper()
    direction = -1.0 if side == "SELL" else 1.0
    return direction * (settlement - price) / price


def _observation_frame(
    later: pl.DataFrame,
    factors: pl.DataFrame,
    volume: dict[str, float],
    moment: datetime,
) -> pl.DataFrame:
    """One checkpoint's forward-trade observations, or an empty frame."""
    if factors.height == 0 or later.height == 0:
        return pl.DataFrame()
    by_wallet = {row["wallet"]: row for row in factors.iter_rows(named=True)}
    moment_iso = _iso(moment)
    rows: list[dict[str, Any]] = []
    for trade in later.iter_rows(named=True):
        wallet = trade.get("wallet")
        frozen = by_wallet.get(wallet)
        if frozen is None:
            continue
        settlement = _finite(trade.get("token_settlement"))
        row: dict[str, Any] = {
            "wallet": wallet,
            "condition_id": trade.get("condition_id"),
            "match_key": trade.get("match_key"),
            "league": trade.get("league"),
            "leg": trade.get("leg"),
            # Regression censoring reads this integer; ``observation_ts``
            # records when the forward trade actually happened.
            "resolved_ts": trade.get("resolved_ts"),
            "observation_ts": _iso(trade.get("timestamp")),
            "token_settlement": settlement,
            "token_symbol": trade.get("token_symbol"),
            "exec_price": _finite(trade.get("exec_price")),
            "time_to_kickoff_s": _finite(trade.get("time_to_kickoff_s")),
            "log_market_volume": math.log1p(
                volume.get(str(trade.get("condition_id")), 0.0)
            ),
            "is_in_play": 1.0 if trade.get("phase") == "in_play" else 0.0,
            "future_clv": _finite(trade.get("clv")),
            "future_markout_6h": _finite(trade.get("markout_6h")),
            "future_net_return": _realised_net_return(trade),
            "snapshot_utc": moment_iso,
        }
        for fid in CORE_18_FACTORS:
            row[fid] = frozen.get(fid)
            row[f"{fid}_z"] = frozen.get(f"{fid}_z")
        rows.append(row)
    return pl.DataFrame(rows) if rows else pl.DataFrame()


def _observation_rows(
    events: pl.DataFrame,
    moments: Sequence[datetime],
    *,
    top_k: int,
    min_resolved_markets: int,
    min_notional_usd: float,
    shrinkage_lambda: float,
    factor_frames: Sequence[pl.DataFrame] | None = None,
) -> pl.DataFrame:
    """Pair each snapshot's factors with the wallet's later market outcomes.

    For every checkpoint the wallet's factors are frozen at that checkpoint and
    each trade the same wallet executes afterwards becomes an observation of
    the forward target.  Nothing in the factor block can see the outcome.
    ``build_factor_artifacts`` streams the forward trades per snapshot instead.
    """
    if factor_frames is not None and len(factor_frames) != len(moments):
        raise ValueError("factor_frames must align one-to-one with moments")
    volume_rows = _market_volume_rows(events)
    observation_columns = [
        column for column in _OBSERVATION_COLUMNS if column in events.columns
    ]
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
        later = events.filter(
            (pl.col("timestamp") > cutoff)
            & pl.col("wallet").is_in(list(factors["wallet"]))
        ).select(observation_columns)
        frame = _observation_frame(
            later, factors, _market_volume_as_of(volume_rows, moment), moment
        )
        if frame.height:
            frames.append(frame)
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
) -> dict[str, Any]:
    """Build the event cache, the point-in-time panel and the model fit."""
    # Stream the tape into the cache instead of materialising the eager 9.3 GiB
    # event frame.  Every checkpoint then reads only its own projected, time-cut
    # slice, so the 15.5M-row table never exists in memory at once.
    events_path = _ensure_events_cache(
        tape_path=tape_path,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
        markets_path=markets_path,
    )
    low, high, resolved_high, event_rows = pl.scan_parquet(events_path).select(
        pl.col("timestamp").min().alias("low"),
        pl.col("timestamp").max().alias("high"),
        pl.col("resolved_ts").max().alias("resolved_high"),
        pl.len().alias("rows"),
    ).collect().row(0)
    if not event_rows:
        raise ValueError(
            "the football tape produced no wallet events; register the dataset "
            "before building factor artifacts (see docs/DATA_REGISTER.md)"
        )

    data_version = factor_data_version()

    moments = _moments_from_bounds(low, high, resolved_high, snapshots)

    snapshot_rows: list[dict[str, Any]] = []
    observation_frames: list[pl.DataFrame] = []
    for moment in moments:
        cutoff = int(moment.timestamp())
        ranking = rank_top_traders_as_of(
            moment,
            _scan_events(events_path, _RANK_EVENT_COLUMNS, cutoff=cutoff),
            metric="shrunk_roi",
            top_k=top_k,
            min_resolved_markets=min_resolved_markets,
            min_notional_usd=min_notional_usd,
            shrinkage_lambda=shrinkage_lambda,
            assume_sorted=True,
        )
        wallets = [row["wallet"] for row in ranking] or None
        factors = compute_trader_factors_as_of(
            moment,
            _scan_events(events_path, _FACTOR_EVENT_COLUMNS, cutoff=cutoff),
            wallets=wallets,
            shrinkage_lambda=shrinkage_lambda,
            assume_sorted=True,
        )
        volume_rows = _market_volume_rows(
            _scan_events(
                events_path,
                ("timestamp", "condition_id", "usd_amount", "role"),
                cutoff=cutoff,
            )
        )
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
        if factors.height:
            later = _scan_events(
                events_path,
                _OBSERVATION_COLUMNS,
                after=cutoff,
                wallets=factors["wallet"].to_list(),
            )
            frame = _observation_frame(
                later, factors, _market_volume_as_of(volume_rows, moment), moment
            )
            if frame.height:
                observation_frames.append(frame)
            del later
        del factors, volume_rows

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
        metadata={"data_version": data_version, "builder": "trader_factors_v1"},
    )

    observations = (
        pl.concat(observation_frames, how="vertical_relaxed")
        if observation_frames
        else pl.DataFrame()
    )
    fit = _fit_panel(
        observations, target=target, l2_alpha=l2_alpha, l1_ratio=l1_ratio
    )
    payload = _jsonable({"data_version": data_version, **fit})
    fit_path = write_metadata_file(Path(config.TRADER_MODEL_FIT_PATH), payload)

    return {
        "data_version": data_version,
        "events_path": str(events_path),
        "panel_path": str(panel_path),
        "model_fit_path": str(fit_path),
        "snapshot_count": len(moments),
        "trader_count": int(panel.get_column("wallet").n_unique())
        if "wallet" in panel.columns
        else 0,
        "observation_count": int(observations.height),
        "train_metrics": fit["train_metrics"],
        "holdout_metrics": fit["holdout_metrics"],
    }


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
