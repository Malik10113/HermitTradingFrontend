"""Walk-forward cohort panel and forward-return engine.

The monthly leaderboards answer "who ranked where at each month end".  A
statistical test of trader selection needs two further things, both kept
strictly point-in-time:

* a **cohort panel** — every eligible wallet at every month end with its
  cumulative characteristics (notional, fills, activity, shrunk ROI, shrunk
  CLV) and one boolean column per selection rule.  This is the *full* panel,
  never the top-k slice the dashboard renders, so a cohort member that the
  leaderboard happens to rank 51st is still observed here.
* **forward returns** — what the wallets actually earned in the calendar
  month(s) *after* each month end, per cohort, using only fills placed after
  the cutoff whose outcome became knowable inside the forward window.

Conventions are inherited, never re-derived:

* the closing price, settlement, resolution time, CLV and the clamped
  per-market PnL come from :mod:`backend.data.factors.leaderboards` and
  :mod:`backend.data.factors.tape`, imported here directly;
* the cohort predicates come from
  :func:`backend.data.factors.classify_sharp_cohorts`, the shrinkage from
  :func:`backend.data.factors.compute_notional_shrunk_roi`;
* no wall-clock ``now()`` is consulted: every month end derives from the
  first and last observed fill.

A missing value is reported as null, never as zero: an empty forward window
yields a null ROI and a null CLV, and a wallet without a shrunk CLV can never
be classified A2/A3.

Both frames carry provenance — the resolved ``settlement_path`` and
``lifecycle_path`` they were built from plus the ``data_version`` of those
sources — so a panel and a forward frame built from different inputs can never
be silently joined.  ``forward_returns`` refuses a panel whose provenance
disagrees with the sources it is about to read.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend import config
from backend.data.versions import compute_version

from . import (
    ACTIVE_WINDOW_DAYS,
    DEFAULT_MIN_NOTIONAL_USD,
    DEFAULT_MIN_RESOLVED_MARKETS,
    DEFAULT_SHRINKAGE_LAMBDA,
    SCALABLE_SHARP_MIN_NOTIONAL_USD,
    SHARP_MIN_SHRUNK_ROI,
    classify_sharp_cohorts,
    compute_notional_shrunk_roi,
)
from .leaderboards import (
    _aggregate,
    _cache_timestamp_bounds,
    _compact_events,
    _event_cache_path,
    _month_index,
    month_ends_between,
)

BUILDER_VERSION = "walk_forward_cohorts_v1"

#: The selection rules the panel and the forward-return frame are split by.
COHORT_NAMES: tuple[str, ...] = (
    "a2_scalable_sharp",
    "a3_whale_sharp",
    "active_10k",
    "roi_only",
    "clv_only",
    "random_active",
)

#: Frozen seed for the ``random_active`` control cohort: the same panel must
#: reproduce the same control members on every machine.
RANDOM_SEED: int = 20261201

#: ``random_active`` takes this fraction of the ``active_10k`` pool each month
#: (at least one wallet when the pool is not empty).  A control group only has
#: to be a deterministic random subset of the active population; the size is
#: fixed here so two builds cannot disagree.
RANDOM_COHORT_FRACTION: float = 0.2

#: Provenance recorded on every panel and forward row: the resolved sources the
#: numbers were derived from and the content version of those sources.
PROVENANCE_COLUMNS: tuple[str, ...] = (
    "settlement_path",
    "lifecycle_path",
    "data_version",
)

#: Fixed column order of the panel, also used for the empty frame so a caller
#: never has to branch on "no eligible wallet in this window".
PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "month_index",
    "month",
    "month_end",
    "resolved_markets_count",
    "cum_notional_usd",
    "cum_pnl_usd",
    "fills",
    "first_fill_ts",
    "last_fill_ts",
    "days_since_last_fill",
    "active_within_31d",
    "raw_roi",
    "shrunk_roi",
    "raw_clv",
    "shrunk_clv",
    "notional_shrunk_roi",
    "population_mean_roi",
    "population_mean_clv",
    *PROVENANCE_COLUMNS,
    *COHORT_NAMES,
)

#: Fixed column order of the forward-return frame.
FORWARD_COLUMNS: tuple[str, ...] = (
    "wallet",
    "month_index",
    "month_end",
    "cohort",
    "forward_window_end",
    "forward_fills",
    "forward_notional_usd",
    "forward_pnl_usd",
    "forward_roi",
    "forward_clv",
    *PROVENANCE_COLUMNS,
)

_PANEL_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "month_index": pl.Int32,
    "month": pl.Utf8,
    "month_end": pl.Datetime("us", "UTC"),
    "resolved_markets_count": pl.Int64,
    "cum_notional_usd": pl.Float64,
    "cum_pnl_usd": pl.Float64,
    "fills": pl.Int64,
    "first_fill_ts": pl.Int64,
    "last_fill_ts": pl.Int64,
    "days_since_last_fill": pl.Float64,
    "active_within_31d": pl.Boolean,
    "raw_roi": pl.Float64,
    "shrunk_roi": pl.Float64,
    "raw_clv": pl.Float64,
    "shrunk_clv": pl.Float64,
    "notional_shrunk_roi": pl.Float64,
    "population_mean_roi": pl.Float64,
    "population_mean_clv": pl.Float64,
    **{name: pl.Utf8 for name in PROVENANCE_COLUMNS},
    **{name: pl.Boolean for name in COHORT_NAMES},
}

_FORWARD_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "month_index": pl.Int32,
    "month_end": pl.Datetime("us", "UTC"),
    "cohort": pl.Utf8,
    "forward_window_end": pl.Datetime("us", "UTC"),
    "forward_fills": pl.Int64,
    "forward_notional_usd": pl.Float64,
    "forward_pnl_usd": pl.Float64,
    "forward_roi": pl.Float64,
    "forward_clv": pl.Float64,
    **{name: pl.Utf8 for name in PROVENANCE_COLUMNS},
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _empty_panel() -> pl.DataFrame:
    return pl.DataFrame(schema=_PANEL_SCHEMA)


def _empty_forward() -> pl.DataFrame:
    return pl.DataFrame(schema=_FORWARD_SCHEMA)


def _empty_forward_aggregates() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "wallet": pl.Utf8,
            "month_index": pl.Int32,
            "forward_fills": pl.Int64,
            "forward_notional_usd": pl.Float64,
            "forward_pnl_usd": pl.Float64,
            "forward_clv_weighted": pl.Float64,
            "forward_clv_notional": pl.Float64,
        }
    )


def _finite(value: Any) -> float | None:
    """A finite float, or ``None`` — the panel never carries NaN or inf."""
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _resolved_path(
    value: Path | str | pl.DataFrame | None, default: Path
) -> Path | None:
    """The path a source actually resolves to, or ``None`` for a frame.

    An in-memory frame has no path: the caller handed over the rows themselves,
    so there is nothing to name and nothing to version.
    """
    if isinstance(value, pl.DataFrame):
        return None
    return Path(value) if value is not None else Path(default)


def _provenance(
    *,
    tape_path: Path | str | pl.DataFrame | None,
    settlement_path: Path | str | pl.DataFrame | None,
    lifecycle_path: Path | str | pl.DataFrame | None,
) -> dict[str, str | None]:
    """Resolved source paths plus the content version of those sources.

    ``data_version`` is the shared :func:`backend.data.versions.compute_version`
    fingerprint over the resolved paths — the same function
    :func:`backend.data.versions.factor_data_version` hashes with, applied to
    the paths this call actually reads instead of the ``config`` defaults, so a
    custom-source panel is never labelled with the default data version.
    """
    tape = _resolved_path(tape_path, config.FOOTBALL_TAPE)
    lifecycle = _resolved_path(lifecycle_path, config.LIFECYCLE_PATH)
    settlement = _resolved_path(settlement_path, config.SETTLEMENT_PATH)
    datasets: list[tuple[Path, str | None]] = []
    if tape is not None:
        datasets.append((tape, "timestamp"))
    if lifecycle is not None:
        datasets.append((lifecycle, None))
    if settlement is not None:
        datasets.append((settlement, None))
    return {
        "settlement_path": str(settlement) if settlement is not None else None,
        "lifecycle_path": str(lifecycle) if lifecycle is not None else None,
        "data_version": compute_version(datasets, BUILDER_VERSION),
    }


def _provenance_exprs(
    provenance: dict[str, str | None],
) -> list[pl.Expr]:
    """One null-typed literal per provenance column, for the row builders."""
    return [
        pl.lit(provenance.get(name), dtype=pl.Utf8).alias(name)
        for name in PROVENANCE_COLUMNS
    ]


def _stamp_provenance(
    frame: pl.DataFrame, provenance: dict[str, str | None]
) -> pl.DataFrame:
    """Attach (or overwrite) the provenance columns on an output frame."""
    return frame.with_columns(_provenance_exprs(provenance))


def _check_panel_provenance(
    panel: pl.DataFrame, provenance: dict[str, str | None]
) -> None:
    """Refuse to compute forward numbers from a panel built on other sources.

    A panel without the provenance columns (or with only nulls, i.e. built
    entirely from in-memory frames) cannot prove agreement and is accepted;
    a panel that names a source must name the one ``forward_returns`` reads.
    """
    for column in ("settlement_path", "lifecycle_path"):
        if column not in panel.columns:
            continue
        observed = {
            str(value)
            for value in panel.get_column(column).to_list()
            if value is not None
        }
        expected = provenance.get(column)
        for value in sorted(observed):
            if value != expected:
                raise ValueError(
                    f"panel was built from {column}={value!r} but "
                    f"forward_returns resolved {expected!r}: refusing to mix "
                    "sources in one forward frame"
                )


def _month_index_expr(column: str) -> pl.Expr:
    """Calendar month index of an integer unix-seconds column (UTC)."""
    stamp = pl.from_epoch(
        pl.col(column).cast(pl.Int64), time_unit="s"
    ).dt.replace_time_zone("UTC")
    return (stamp.dt.year() * 12 + stamp.dt.month() - 1).cast(pl.Int32)


def _month_start_from_index(index: pl.Expr) -> pl.Expr:
    """First instant of the month with the given index, as a UTC datetime."""
    first = pl.date(
        (index // 12).cast(pl.Int32),
        (index % 12 + 1).cast(pl.Int32),
        pl.lit(1, dtype=pl.Int32),
    )
    return first.cast(pl.Datetime("us")).dt.replace_time_zone("UTC")


def _month_end_from_index(index: pl.Expr) -> pl.Expr:
    """Last instant of the month with the given index, as a UTC datetime."""
    return (
        _month_start_from_index(index + 1) - pl.duration(microseconds=1)
    ).dt.replace_time_zone("UTC")


def _month_frame(months: Sequence[datetime]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "month_index": pl.Series(
                [_month_index(moment) for moment in months], dtype=pl.Int32
            ),
            "month": pl.Series([moment.strftime("%Y-%m") for moment in months]),
            "month_end": pl.Series(list(months), dtype=pl.Datetime("us", "UTC")),
            "month_end_epoch": pl.Series(
                [int(moment.timestamp()) for moment in months], dtype=pl.Int64
            ),
        }
    )


def _random_members(pool: Sequence[str], *, month_index: int) -> set[str]:
    """Deterministic subset of ``pool`` for one month end.

    The rank of a wallet is a hash of ``(RANDOM_SEED, month_index, wallet)``,
    so the choice depends on the seed and the month only — never on the input
    row order, the process' hash randomisation or the wallet's rank.
    """
    if not pool:
        return set()
    size = max(1, int(round(RANDOM_COHORT_FRACTION * len(pool))))
    ranked = sorted(
        pool,
        key=lambda wallet: (
            hashlib.blake2b(
                f"{RANDOM_SEED}:{month_index}:{wallet}".encode("utf-8"),
                digest_size=8,
            ).digest(),
            wallet,
        ),
    )
    return set(ranked[:size])


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------


def _panel_from_aggregates(
    conditions: pl.DataFrame,
    fills: pl.DataFrame,
    *,
    first_ts: int,
    last_ts: int,
    shrinkage_lambda: float,
) -> pl.DataFrame:
    """Turn the per-condition and per-wallet-month aggregates into the panel.

    The cumulative columns and the shrinkage follow ``leaderboards._rank_payload``
    step for step, at full wallet resolution instead of the top-k payload.
    """
    months = month_ends_between(first_ts, last_ts)
    if not months:
        return _empty_panel()
    month_frame = _month_frame(months)

    resolved = conditions.filter(
        pl.col("yes_settlement").is_not_null() & pl.col("resolved_ts").is_not_null()
    )
    if resolved.height:
        resolved = resolved.with_columns(
            _month_index_expr("resolved_ts").alias("month_index")
        )
        condition_m = resolved.group_by(["wallet", "month_index"]).agg(
            pl.col("pnl").sum().alias("c_pnl_usd"),
            pl.len().cast(pl.Int64).alias("c_markets"),
            pl.col("notional").sum().alias("c_notional_usd"),
        )
    else:
        condition_m = pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "month_index": pl.Int32,
                "c_pnl_usd": pl.Float64,
                "c_markets": pl.Int64,
                "c_notional_usd": pl.Float64,
            }
        )

    fill_m = fills.rename({"month_idx": "month_index"}).group_by(
        ["wallet", "month_index"]
    ).agg(
        pl.col("fills").sum().cast(pl.Int64).alias("f_fills"),
        pl.col("notional").sum().alias("f_notional_usd"),
        pl.col("clv_weighted").sum().alias("f_clv_weighted"),
        pl.col("clv_notional").sum().alias("f_clv_notional"),
        pl.col("clv_count").sum().cast(pl.Int64).alias("f_clv_count"),
        pl.col("first_ts").min().alias("f_first_ts"),
        pl.col("last_ts").max().alias("f_last_ts"),
    )

    wallets = pl.concat(
        [condition_m.select("wallet"), fill_m.select("wallet")]
    ).unique()
    if wallets.height == 0:
        return _empty_panel()

    grid = wallets.join(month_frame.select("month_index"), how="cross")
    grid = grid.join(fill_m, on=["wallet", "month_index"], how="left")
    grid = grid.join(condition_m, on=["wallet", "month_index"], how="left")
    grid = grid.join(
        month_frame.select("month_index", "month", "month_end", "month_end_epoch"),
        on="month_index",
        how="left",
    )

    max_ts = 2**62
    grid = (
        grid.with_columns(
            pl.col("f_fills").fill_null(0),
            pl.col("f_notional_usd").fill_null(0.0),
            pl.col("f_clv_weighted").fill_null(0.0),
            pl.col("f_clv_notional").fill_null(0.0),
            pl.col("f_clv_count").fill_null(0),
            pl.col("f_first_ts").fill_null(max_ts),
            pl.col("f_last_ts").fill_null(-max_ts),
            pl.col("c_pnl_usd").fill_null(0.0),
            pl.col("c_markets").fill_null(0),
            pl.col("c_notional_usd").fill_null(0.0),
        )
        .sort(["wallet", "month_index"])
        .with_columns(
            [
                pl.col(column).cum_sum().over("wallet").alias(column)
                for column in (
                    "f_fills",
                    "f_notional_usd",
                    "f_clv_weighted",
                    "f_clv_notional",
                    "f_clv_count",
                    "c_pnl_usd",
                    "c_markets",
                    "c_notional_usd",
                )
            ]
            + [
                pl.col("f_first_ts").cum_min().over("wallet").alias("f_first_ts"),
                pl.col("f_last_ts").cum_max().over("wallet").alias("f_last_ts"),
            ]
        )
        .with_columns(
            pl.when(pl.col("f_first_ts") == max_ts)
            .then(None)
            .otherwise(pl.col("f_first_ts"))
            .alias("f_first_ts"),
            pl.when(pl.col("f_last_ts") == -max_ts)
            .then(None)
            .otherwise(pl.col("f_last_ts"))
            .alias("f_last_ts"),
        )
        .with_columns(
            pl.when(pl.col("c_notional_usd") > 0.0)
            .then(pl.col("c_pnl_usd") / pl.col("c_notional_usd"))
            .otherwise(0.0)
            .alias("raw_roi"),
            pl.when((pl.col("f_clv_notional") > 0.0) & (pl.col("f_clv_count") > 0))
            .then(pl.col("f_clv_weighted") / pl.col("f_clv_notional"))
            .otherwise(None)
            .alias("raw_clv"),
            pl.when(pl.col("f_last_ts").is_not_null())
            .then(
                (
                    (pl.col("month_end_epoch") - pl.col("f_last_ts")).cast(pl.Float64)
                    / 86_400.0
                ).clip(lower_bound=0.0)
            )
            .otherwise(None)
            .alias("days_since_last_fill"),
        )
    )
    grid = grid.with_columns(
        (
            pl.col("days_since_last_fill").is_not_null()
            & (pl.col("days_since_last_fill") <= float(ACTIVE_WINDOW_DAYS))
        ).alias("active_within_31d")
    )

    frames: list[pl.DataFrame] = []
    for index, moment in enumerate(months):
        month_index = _month_index(moment)
        current = grid.filter(pl.col("month_index") == month_index)
        eligible = current.filter(
            (pl.col("c_markets") > 0)
            & (pl.col("c_markets") >= DEFAULT_MIN_RESOLVED_MARKETS)
            & (pl.col("c_notional_usd") >= DEFAULT_MIN_NOTIONAL_USD)
        ).sort("wallet")
        if eligible.height == 0:
            continue

        weight = eligible.get_column("c_notional_usd")
        weight_sum = float(weight.sum())
        if weight_sum > 0.0:
            population_mean_roi = float(
                (eligible.get_column("raw_roi") * weight).sum() / weight_sum
            )
        else:
            mean = eligible.get_column("raw_roi").mean()
            population_mean_roi = float(0.0 if mean is None else mean)

        clv_rows = eligible.filter(pl.col("raw_clv").is_not_null())
        clv_weight = clv_rows.get_column("f_clv_notional")
        clv_weight_sum = float(clv_weight.sum()) if clv_rows.height else 0.0
        if clv_weight_sum > 0.0:
            population_mean_clv = float(
                (clv_rows.get_column("raw_clv") * clv_weight).sum() / clv_weight_sum
            )
        elif clv_rows.height:
            mean = clv_rows.get_column("raw_clv").mean()
            population_mean_clv = float(0.0 if mean is None else mean)
        else:
            population_mean_clv = 0.0

        lambda_ = float(shrinkage_lambda)
        market_count = pl.col("c_markets").cast(pl.Float64)
        clv_count = pl.col("f_clv_count").cast(pl.Float64)
        notional_shrunk = [
            compute_notional_shrunk_roi(
                float(row["raw_roi"]),
                population_mean_roi,
                int(row["c_markets"]),
                float(row["c_notional_usd"]),
                lambda_markets=lambda_,
            )
            for row in eligible.iter_rows(named=True)
        ]
        scored = eligible.with_columns(
            pl.lit(population_mean_roi).alias("population_mean_roi"),
            pl.lit(population_mean_clv).alias("population_mean_clv"),
            (
                (market_count / (market_count + lambda_)) * pl.col("raw_roi")
                + (lambda_ / (market_count + lambda_)) * population_mean_roi
            ).alias("shrunk_roi"),
            pl.when(pl.col("raw_clv").is_not_null())
            .then(
                (clv_count / (clv_count + lambda_)) * pl.col("raw_clv")
                + (lambda_ / (clv_count + lambda_)) * population_mean_clv
            )
            .otherwise(None)
            .alias("shrunk_clv"),
            pl.Series("notional_shrunk_roi", notional_shrunk, dtype=pl.Float64),
        )

        rows = list(scored.iter_rows(named=True))
        flags: dict[str, list[bool]] = {name: [] for name in COHORT_NAMES}
        active_pool: list[str] = []
        for row in rows:
            active = bool(row["active_within_31d"])
            total_notional = float(row["c_notional_usd"] or 0.0)
            shrunk_roi = _finite(row["shrunk_roi"])
            shrunk_clv = _finite(row["shrunk_clv"])
            is_a2, is_a3 = classify_sharp_cohorts(
                active, total_notional, shrunk_roi, shrunk_clv
            )
            active_10k = bool(
                active and total_notional >= SCALABLE_SHARP_MIN_NOTIONAL_USD
            )
            flags["a2_scalable_sharp"].append(is_a2)
            flags["a3_whale_sharp"].append(is_a3)
            flags["active_10k"].append(active_10k)
            flags["roi_only"].append(
                bool(
                    active_10k
                    and shrunk_roi is not None
                    and shrunk_roi > SHARP_MIN_SHRUNK_ROI
                )
            )
            flags["clv_only"].append(
                bool(active_10k and shrunk_clv is not None and shrunk_clv > 0.0)
            )
            if active_10k:
                active_pool.append(str(row["wallet"]))
        sampled = _random_members(active_pool, month_index=month_index)
        flags["random_active"] = [str(row["wallet"]) in sampled for row in rows]

        scored = scored.with_columns(
            [
                pl.Series(name, flags[name], dtype=pl.Boolean)
                for name in COHORT_NAMES
            ]
        )
        frames.append(
            scored.select(
                pl.col("wallet"),
                pl.col("month_index"),
                pl.col("month"),
                pl.col("month_end"),
                pl.col("c_markets").alias("resolved_markets_count"),
                pl.col("c_notional_usd").alias("cum_notional_usd"),
                pl.col("c_pnl_usd").alias("cum_pnl_usd"),
                pl.col("f_fills").alias("fills"),
                pl.col("f_first_ts").alias("first_fill_ts"),
                pl.col("f_last_ts").alias("last_fill_ts"),
                pl.col("days_since_last_fill"),
                pl.col("active_within_31d"),
                pl.col("raw_roi"),
                pl.col("shrunk_roi"),
                pl.col("raw_clv"),
                pl.col("shrunk_clv"),
                pl.col("notional_shrunk_roi"),
                pl.col("population_mean_roi"),
                pl.col("population_mean_clv"),
                *[
                    pl.lit(None, dtype=pl.Utf8).alias(name)
                    for name in PROVENANCE_COLUMNS
                ],
                *[pl.col(name) for name in COHORT_NAMES],
            ).cast(_PANEL_SCHEMA)
        )

    if not frames:
        return _empty_panel()
    return pl.concat(frames).sort(["wallet", "month_index"])


def build_wallet_month_panel(
    *,
    tape_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
    settlement_path: Path | str | pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Every eligible wallet at every month end with its cohort flags.

    This is the full panel: no top-k slice, no rendered ranking.  A wallet is
    eligible at a month end exactly when the monthly leaderboards would list
    it — at least ``DEFAULT_MIN_RESOLVED_MARKETS`` markets resolved by then and
    at least ``DEFAULT_MIN_NOTIONAL_USD`` of resolved notional — so the panel
    and the leaderboard always describe the same population.

    Only fills at or before the month end and markets resolved by it enter a
    month, which makes every column a point-in-time fact.  ``shrunk_roi`` and
    ``shrunk_clv`` are the same shrinkage the leaderboard applies (the
    population mean is recomputed per month over the eligible wallets), and
    ``notional_shrunk_roi`` is the notional-aware v2 variant.
    """
    if DEFAULT_MIN_RESOLVED_MARKETS < 0 or DEFAULT_MIN_NOTIONAL_USD < 0:
        raise ValueError("eligibility floors must be non-negative")

    provenance = _provenance(
        tape_path=tape_path,
        settlement_path=settlement_path,
        lifecycle_path=lifecycle_path,
    )
    cache = _event_cache_path(
        tape_path=tape_path,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
        results_path=None,
    )
    cache_dir = Path(config.VAR_DIR) / "cache" / "walkforward"
    bounds = _cache_timestamp_bounds(cache) if cache is not None else None
    if bounds is not None:
        first_ts, last_ts = bounds
        conditions, fills = _aggregate(cache, cache_dir=cache_dir)
    else:
        events, first_ts, last_ts = _compact_events(
            tape_path=tape_path,
            lifecycle_path=lifecycle_path,
            settlement_path=settlement_path,
        )
        conditions, fills = _aggregate(events, cache_dir=cache_dir)
    panel = _panel_from_aggregates(
        conditions,
        fills,
        first_ts=first_ts,
        last_ts=last_ts,
        shrinkage_lambda=DEFAULT_SHRINKAGE_LAMBDA,
    )
    return _stamp_provenance(panel, provenance)


# ---------------------------------------------------------------------------
# Forward returns
# ---------------------------------------------------------------------------


def _load_events(
    tape_path: Path | str | pl.DataFrame | None,
    *,
    settlement_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Per-fill events with settlement, resolution time and CLV.

    The canonical wallet-event cache is used only when it is provably current
    for the sources this call reads; a custom tape, settlement or lifecycle
    input therefore disables the cache and the same Polars extraction the
    monthly leaderboards use runs on the caller's inputs.  Only the columns the
    forward window needs are kept.
    """
    cache = _event_cache_path(
        tape_path=tape_path,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
        results_path=None,
    )
    columns = (
        "wallet",
        "timestamp",
        "usd_amount",
        "clv",
        "token_settlement",
        "exec_price",
        "signed_tokens",
        "resolved_ts",
    )
    if cache is not None:
        return pl.read_parquet(cache, columns=list(columns))
    events, _, _ = _compact_events(
        tape_path=tape_path,
        lifecycle_path=lifecycle_path,
        settlement_path=settlement_path,
    )
    return events.select([pl.col(column) for column in columns])


def _forward_aggregates(
    events: pl.DataFrame, *, horizon_months: int
) -> pl.DataFrame:
    """Per ``(wallet, month_index)`` realised forward PnL, notional and CLV.

    A fill enters month end ``m`` only when it was placed after ``m`` and its
    outcome became knowable inside the forward window
    ``(month_end(m), month_end(m + horizon_months)]``.  In month-index terms
    that is ``m`` in ``[resolved_month - h, fill_month - 1]``: never a fill
    from before the cutoff, never a resolution from after the window.
    """
    resolved = events.filter(
        pl.col("resolved_ts").is_not_null()
        & pl.col("token_settlement").is_not_null()
        & pl.col("exec_price").is_not_null()
        & pl.col("signed_tokens").is_not_null()
    )
    if resolved.height == 0:
        return _empty_forward_aggregates()
    fills = resolved.with_columns(
        # Per-fill realised PnL exactly as ``leaderboards.fill_months`` scores a
        # resolved fill: (settlement - price) * signed tokens.
        (
            (pl.col("token_settlement") - pl.col("exec_price"))
            * pl.col("signed_tokens")
        ).alias("pnl_usd"),
        _month_index_expr("timestamp").alias("fill_month"),
        _month_index_expr("resolved_ts").alias("resolved_month"),
    ).select(
        pl.col("wallet"),
        pl.col("usd_amount"),
        pl.col("pnl_usd"),
        pl.col("clv"),
        pl.col("fill_month"),
        pl.col("resolved_month"),
    )
    exploded = (
        fills.with_columns(
            pl.int_ranges(
                pl.col("resolved_month") - horizon_months,
                pl.col("fill_month"),
            ).alias("month_index")
        )
        .explode("month_index")
        .drop_nulls("month_index")
        .with_columns(pl.col("month_index").cast(pl.Int32))
    )
    if exploded.height == 0:
        return _empty_forward_aggregates()
    return exploded.group_by(["wallet", "month_index"]).agg(
        pl.len().cast(pl.Int64).alias("forward_fills"),
        pl.col("usd_amount").sum().alias("forward_notional_usd"),
        pl.col("pnl_usd").sum().alias("forward_pnl_usd"),
        pl.when(pl.col("clv").is_not_null())
        .then(pl.col("clv") * pl.col("usd_amount"))
        .otherwise(0.0)
        .sum()
        .alias("forward_clv_weighted"),
        pl.when(pl.col("clv").is_not_null())
        .then(pl.col("usd_amount"))
        .otherwise(0.0)
        .sum()
        .alias("forward_clv_notional"),
    )


def forward_returns(
    panel: pl.DataFrame,
    tape_path: Path | str | pl.DataFrame | None = None,
    *,
    horizon_months: int = 1,
    settlement_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Realised forward PnL, ROI and CLV for every cohort member per month end.

    One row per ``(wallet, month_end, cohort)`` for the cohorts the wallet is
    in that month.  The forward window is the next ``horizon_months`` calendar
    months after the month end; a fill counts only when it was placed after the
    cutoff and resolved inside the window.  A member whose window holds no such
    fill keeps ``forward_fills`` = 0 and null ROI/CLV — never a fabricated 0.

    ``settlement_path`` and ``lifecycle_path`` are the sources the settlement
    and resolution time come from; they default to the configured datasets, so
    a custom-source panel must name the same custom sources here.  When the
    panel records provenance that disagrees with these resolved paths the call
    raises instead of mixing two sources into one forward frame.
    """
    if horizon_months < 1:
        raise ValueError("horizon_months must be at least 1")
    required = {"wallet", "month_end", "month_index", *COHORT_NAMES}
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"panel is missing required columns: {missing}")
    provenance = _provenance(
        tape_path=tape_path,
        settlement_path=settlement_path,
        lifecycle_path=lifecycle_path,
    )
    _check_panel_provenance(panel, provenance)
    if panel.height == 0:
        return _stamp_provenance(_empty_forward(), provenance)

    aggregates = _forward_aggregates(
        _load_events(
            tape_path,
            settlement_path=settlement_path,
            lifecycle_path=lifecycle_path,
        ),
        horizon_months=horizon_months,
    )
    members = (
        panel.select(
            pl.col("wallet"),
            pl.col("month_index").cast(pl.Int32),
            pl.col("month_end"),
            *[pl.col(name) for name in COHORT_NAMES],
        )
        .unpivot(
            index=["wallet", "month_index", "month_end"],
            on=list(COHORT_NAMES),
            variable_name="cohort",
            value_name="is_member",
        )
        .filter(pl.col("is_member"))
        .drop("is_member")
    )
    joined = members.join(aggregates, on=["wallet", "month_index"], how="left")
    joined = joined.with_columns(
        _month_end_from_index(
            pl.col("month_index") + horizon_months
        ).alias("forward_window_end"),
        pl.when(pl.col("forward_notional_usd") > 0.0)
        .then(pl.col("forward_pnl_usd") / pl.col("forward_notional_usd"))
        .otherwise(None)
        .alias("forward_roi"),
        pl.when(pl.col("forward_clv_notional") > 0.0)
        .then(pl.col("forward_clv_weighted") / pl.col("forward_clv_notional"))
        .otherwise(None)
        .alias("forward_clv"),
        pl.col("forward_fills").fill_null(0).cast(pl.Int64),
        *[pl.lit(None, dtype=pl.Utf8).alias(name) for name in PROVENANCE_COLUMNS],
    )
    frame = (
        joined.select(*[pl.col(column) for column in FORWARD_COLUMNS])
        .cast(_FORWARD_SCHEMA)
        .sort(["wallet", "month_index", "cohort"])
    )
    return _stamp_provenance(frame, provenance)


# ---------------------------------------------------------------------------
# Ablation
# ---------------------------------------------------------------------------


def exclude_top_wallets(
    forward_frame: pl.DataFrame,
    *,
    by: str = "forward_pnl_usd",
    n: int = 0,
) -> pl.DataFrame:
    """Drop the ``n`` wallets with the largest cumulative forward PnL.

    The cumulative figure is the wallet's own forward PnL summed over its
    distinct ``(wallet, month_end)`` windows — a wallet that is in three
    cohorts is counted once, not three times.  Ties break on the wallet name so
    the ablation is reproducible; null values never rank above a real number.
    ``n = 0`` returns the frame unchanged.
    """
    if n < 0:
        raise ValueError("n must be >= 0")
    if by not in forward_frame.columns:
        raise ValueError(
            f"{by!r} is not a column of the forward frame: {sorted(forward_frame.columns)}"
        )
    if n == 0 or forward_frame.height == 0:
        return forward_frame

    totals = (
        forward_frame.select(
            pl.col("wallet"), pl.col("month_end"), pl.col(by)
        )
        .sort(["wallet", "month_end", by])
        .unique(subset=["wallet", "month_end"], keep="first")
        .drop_nulls(by)
        .group_by("wallet")
        .agg(pl.col(by).sum().alias("_cumulative"))
        .sort(["_cumulative", "wallet"], descending=[True, False])
        .head(n)
        .get_column("wallet")
        .to_list()
    )
    if not totals:
        return forward_frame
    return forward_frame.filter(~pl.col("wallet").is_in(sorted(totals)))


__all__ = [
    "BUILDER_VERSION",
    "COHORT_NAMES",
    "FORWARD_COLUMNS",
    "PANEL_COLUMNS",
    "PROVENANCE_COLUMNS",
    "RANDOM_COHORT_FRACTION",
    "RANDOM_SEED",
    "build_wallet_month_panel",
    "exclude_top_wallets",
    "forward_returns",
]
