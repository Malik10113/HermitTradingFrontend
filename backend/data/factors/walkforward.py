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

* the closing price, settlement, resolution time, CLV and the per-market PnL
  come from :mod:`backend.data.factors.leaderboards` and
  :mod:`backend.data.factors.tape`, imported here directly;
* the position accounting mirrors the clamped ledger of
  :func:`backend.data.factors.targets._with_position_ledger`, step for step, so
  the forward frame and the fixed-horizon targets can never disagree: a sell
  only reduces tokens already held, an unmatched sell books no profit and no
  notional, and a position still open at the window end is marked at
  settlement;
* the cohort predicates come from
  :func:`backend.data.factors.classify_sharp_cohorts`, the shrinkage from
  :func:`backend.data.factors.compute_notional_shrunk_roi`;
* no wall-clock ``now()`` is consulted: every month end derives from the
  first and last observed fill.

A missing value is reported as null, never as zero: an empty forward window
yields a null ROI and a null CLV, and a wallet without a shrunk CLV can never
be classified A2/A3.

Both frames carry provenance — the resolved ``tape_path``, ``settlement_path``,
``lifecycle_path``, ``results_path`` and ``markets_path`` they were built from
plus the ``data_version`` of exactly those files — so a panel and a forward
frame built from different inputs can never be silently joined.
``forward_returns`` refuses a panel whose provenance disagrees with the sources
it is about to read, including when the two frames name the same paths but the
recorded version no longer matches the current version inputs — the content
behind them changed, or the version definition did (the ``data_version``
comparison).
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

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
    _markets_frame,
    _month_index,
    month_ends_between,
)
from .tape import _as_frame, _resolution_times


BUILDER_VERSION = "walk_forward_cohorts_v3"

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
#: numbers were derived from and the content version of those sources.  The
#: tape is named because both frames read it — a panel from tape A and a
#: forward frame from tape B must be refused, not joined.
PROVENANCE_COLUMNS: tuple[str, ...] = (
    "tape_path",
    "settlement_path",
    "lifecycle_path",
    "results_path",
    "markets_path",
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
    "forward_window_start",
    "forward_window_end",
    "forward_fills",
    "forward_naked_sells",
    "forward_n_fully_naked_sells",
    "forward_naked_tokens",
    "forward_naked_notional_usd",
    "forward_naked_share",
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
    "forward_window_start": pl.Datetime("us", "UTC"),
    "forward_window_end": pl.Datetime("us", "UTC"),
    "forward_fills": pl.Int64,
    "forward_naked_sells": pl.Int64,
    "forward_n_fully_naked_sells": pl.Int64,
    "forward_naked_tokens": pl.Float64,
    "forward_naked_notional_usd": pl.Float64,
    "forward_naked_share": pl.Float64,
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


def _empty_forward_fill_part() -> pl.DataFrame:
    """One bucket's empty fill aggregate, including the internal denominator.

    ``_sell_notional_usd`` is the total sell flow of the bucket; it never leaves
    :func:`_forward_aggregates`, where it becomes ``forward_naked_share``.  Every
    column :func:`_bucket_aggregates` produces for a non-empty bucket is
    declared here too, with the same dtype: an empty bucket part is concatenated
    with the others and then joined against the settlement marks, so a missing
    column (or a ``wallet`` that is a name instead of the ledger's integer code)
    would raise instead of contributing no rows.
    """
    return pl.DataFrame(
        schema={
            # ``_prepared_forward`` codes the wallet address as ``UInt32``; the
            # empty part has to carry the same key dtype or it cannot concat
            # with a real bucket or join the names back on.
            "wallet": pl.UInt32,
            "month_index": pl.Int32,
            "forward_fills": pl.Int64,
            "forward_naked_sells": pl.Int64,
            "forward_n_fully_naked_sells": pl.Int64,
            "forward_naked_tokens": pl.Float64,
            "forward_naked_notional_usd": pl.Float64,
            "_sell_notional_usd": pl.Float64,
            "forward_notional_usd": pl.Float64,
            "forward_realised_usd": pl.Float64,
            "forward_clv_weighted": pl.Float64,
            "forward_clv_notional": pl.Float64,
        }
    )


def _empty_forward_aggregates() -> pl.DataFrame:
    """The aggregate frame when no fill is resolvable, in the same shape.

    It mirrors the projection :func:`_forward_aggregates` returns for a real
    bucket, column for column and dtype for dtype, because the two are joined
    and concatenated downstream: ``forward_window_start`` is *not* here — the
    final :func:`forward_returns` frame adds it after the join — and neither are
    the internal ``forward_realised_usd`` / ``forward_mark_usd`` parts, which do
    not survive the aggregate's own projection.
    """
    return pl.DataFrame(
        schema={
            "wallet": pl.Utf8,
            "month_index": pl.Int32,
            "forward_fills": pl.Int64,
            "forward_naked_sells": pl.Int64,
            "forward_n_fully_naked_sells": pl.Int64,
            "forward_naked_tokens": pl.Float64,
            "forward_naked_notional_usd": pl.Float64,
            "forward_naked_share": pl.Float64,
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


def _same_markets_basis(
    markets_path: Path | str | pl.DataFrame | None,
) -> bool:
    """Whether a named markets input is the ambient table the caches carry.

    ``None`` is ``config.MARKETS`` itself, and a path spelling of that same file
    (relative or absolute) resolves to the same basis: the event cache already
    holds the ``resolved_ts`` either would derive, so naming it must not throw
    the cache away.  An in-memory frame has no path and can never be proven
    identical to the configured table, so it always counts as another basis.
    """
    if markets_path is None:
        return True
    if isinstance(markets_path, pl.DataFrame):
        return False
    return Path(markets_path).resolve() == Path(config.MARKETS).resolve()


def _provenance(
    *,
    tape_path: Path | str | pl.DataFrame | None,
    settlement_path: Path | str | pl.DataFrame | None,
    lifecycle_path: Path | str | pl.DataFrame | None,
    results_path: Path | str | pl.DataFrame | None = None,
    markets_path: Path | str | pl.DataFrame | None = None,
) -> dict[str, str | None]:
    """Resolved source paths plus the content version of those sources.

    ``data_version`` is the shared :func:`backend.data.versions.compute_version`
    fingerprint over exactly the files this module reads: the tape, the
    lifecycle artifact, the settlement artifact, the Polymarket results
    table (``config.MARKETS_RESULTS``, the same dataset
    :func:`backend.data.versions.factor_data_version` hashes and
    ``_settlement_map`` reads) and the Polymarket markets table
    (``config.MARKETS``, whose ``end_date`` sets the ``resolved_ts`` the
    forward window is cut on).  It is computed over the paths the call actually
    resolves — the caller's overrides, not the ``config`` defaults — so a
    custom-source panel is never labelled with the default data version.

    The results and markets defaults are read off ``config`` at call time
    rather than captured at import, so a caller (or a test) that overrides the
    default is hashed as read instead of as imported.
    """
    tape = _resolved_path(tape_path, config.FOOTBALL_TAPE)
    lifecycle = _resolved_path(lifecycle_path, config.LIFECYCLE_PATH)
    settlement = _resolved_path(settlement_path, config.SETTLEMENT_PATH)
    results = _resolved_path(results_path, config.POLYMARKET_MARKETS)
    markets = _resolved_path(markets_path, config.MARKETS)
    datasets: list[tuple[Path, str | None]] = []
    if tape is not None:
        datasets.append((tape, "timestamp"))
    if lifecycle is not None:
        datasets.append((lifecycle, None))
    if settlement is not None:
        datasets.append((settlement, None))
    if results is not None:
        datasets.append((results, None))
    if markets is not None:
        datasets.append((markets, None))
    return {
        "tape_path": str(tape) if tape is not None else None,
        "settlement_path": str(settlement) if settlement is not None else None,
        "lifecycle_path": str(lifecycle) if lifecycle is not None else None,
        "results_path": str(results) if results is not None else None,
        "markets_path": str(markets) if markets is not None else None,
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
    After the paths agree, the ``data_version`` must agree too: the recorded
    version is a fingerprint of the version inputs, so a rebuilt source or a
    changed version definition is still a different dataset.
    """
    path_columns = (
        "tape_path",
        "settlement_path",
        "lifecycle_path",
        "results_path",
        "markets_path",
    )
    for column in path_columns:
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
    if "data_version" not in panel.columns:
        return
    expected_version = provenance.get("data_version")
    observed_versions = {
        str(value)
        for value in panel.get_column("data_version").to_list()
        if value is not None
    }
    for value in sorted(observed_versions):
        if value != expected_version:
            raise ValueError(
                f"panel was built from data_version={value!r} but "
                f"forward_returns resolved {expected_version!r}: the recorded "
                "data_version no longer matches the current version inputs (a "
                "changed version definition or changed content behind the same "
                "paths); refusing to mix them in one forward frame"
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
    markets_path: Path | None = None,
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

    ``markets_path`` names the markets table ``resolved_ts`` — and therefore
    which month a market resolves in — is derived from.  It defaults to the
    registered ``config.MARKETS`` and is recorded in the panel's provenance
    together with its content version, so :func:`forward_returns` must be given
    the same path to be allowed to join the panel.
    """
    if DEFAULT_MIN_RESOLVED_MARKETS < 0 or DEFAULT_MIN_NOTIONAL_USD < 0:
        raise ValueError("eligibility floors must be non-negative")

    provenance = _provenance(
        tape_path=tape_path,
        settlement_path=settlement_path,
        lifecycle_path=lifecycle_path,
        markets_path=markets_path,
    )
    # The cache holds the ``resolved_ts`` the ambient markets table produced, so
    # only a named table that resolves to another basis may invalidate it.
    cache = (
        _event_cache_path(
            tape_path=tape_path,
            lifecycle_path=lifecycle_path,
            settlement_path=settlement_path,
            results_path=None,
        )
        if _same_markets_basis(markets_path)
        else None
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
            markets_path=markets_path,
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


def _explicit_resolution(
    *,
    tape_path: Path | str | pl.DataFrame | None,
    lifecycle_path: Path | str | pl.DataFrame | None,
    markets_path: Path | str | pl.DataFrame | None,
) -> pl.DataFrame:
    """``condition_id -> resolved_ts`` from the markets table the caller named.

    :func:`backend.data.factors.leaderboards._compact_events` derives the
    resolution instant from ``config.MARKETS``; a caller that names a different
    markets table must not silently get the ambient one, so the tape's
    resolution columns are re-read and
    :func:`backend.data.factors.tape._resolution_times` is re-run with the
    explicit table.  Only the four columns that rule needs are read, never the
    tape's full 33-column contract, and the frame carries the same
    ``condition_id``/``resolved_ts`` pair ``_compact_events`` joins on.  The
    markets table is read with only ``condition_id,end_date`` projected (the
    same projection the monthly leaderboard applies): the other eighteen
    columns of the 4.05 M-row table are never materialised.
    """
    if isinstance(tape_path, pl.DataFrame):
        tape = tape_path
    else:
        path = Path(config.FOOTBALL_TAPE) if tape_path is None else Path(tape_path)
        if not path.exists():
            raise FileNotFoundError(
                f"football moneyline tape not found at {path}; register the "
                "dataset before the factor model reads it "
                "(see docs/DATA_REGISTER.md)"
            )
        available = set(pl.scan_parquet(path).collect_schema().names())
        columns = [
            column
            for column in ("condition_id", "match_key", "timestamp", "event_date")
            if column in available
        ]
        tape = pl.read_parquet(path, columns=columns)
    missing = sorted(
        {"condition_id", "match_key", "timestamp"}.difference(tape.columns)
    )
    if missing:
        raise ValueError(
            f"football moneyline tape is missing required columns: {missing}"
        )
    if "event_date" not in tape.columns:
        tape = tape.with_columns(pl.lit(None, dtype=pl.Date).alias("event_date"))
    lifecycle = _as_frame(
        lifecycle_path, name="match lifecycle", default=config.LIFECYCLE_PATH
    )
    markets = _markets_frame(markets_path)
    return _resolution_times(
        tape.select("condition_id", "match_key", "timestamp", "event_date"),
        lifecycle if lifecycle.height else None,
        markets,
    )


def _load_events(
    tape_path: Path | str | pl.DataFrame | None,
    *,
    settlement_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
    markets_path: Path | str | pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Per-fill events with settlement, resolution time and CLV.

    The canonical wallet-event cache is used only when it is provably current
    for the sources this call reads; a custom tape, settlement, lifecycle or
    markets input therefore disables the cache and the same Polars extraction
    the monthly leaderboards use runs on the caller's inputs.  Only the columns
    the forward window needs are kept.

    ``markets_path`` names the markets table the resolution instant is derived
    from.  When it names a table other than the ambient ``config.MARKETS``,
    ``resolved_ts`` is recomputed from that table (see
    :func:`_explicit_resolution`) instead of keeping the ``config.MARKETS``
    value ``_compact_events`` already joined.  Naming the ambient table (in any
    spelling of the same file) is not a different basis and keeps the cache.
    """
    explicit_basis = not _same_markets_basis(markets_path)
    cache = (
        _event_cache_path(
            tape_path=tape_path,
            lifecycle_path=lifecycle_path,
            settlement_path=settlement_path,
            results_path=None,
        )
        if not explicit_basis
        else None
    )
    base = (
        "wallet",
        "condition_id",
        "timestamp",
        "usd_amount",
        "clv",
        "token_settlement",
        "exec_price",
        "signed_tokens",
        "resolved_ts",
    )
    if cache is not None:
        available = set(pl.scan_parquet(cache).collect_schema().names())
        # The canonical cache carries the full tape contract (``token_symbol``);
        # the compact frame the leaderboards build carries ``is_yes``.  Accept
        # whichever names the token, and refuse a source that names neither.
        if "token_symbol" in available:
            token_column = "token_symbol"
        elif "is_yes" in available:
            token_column = "is_yes"
        else:  # pragma: no cover - defensive
            raise ValueError(
                f"{cache} names no token column: expected 'token_symbol' or "
                "'is_yes' (see docs/DATA_REGISTER.md)"
            )
        frame = pl.read_parquet(cache, columns=[*base, token_column])
    else:
        events, _, _ = _compact_events(
            tape_path=tape_path,
            lifecycle_path=lifecycle_path,
            settlement_path=settlement_path,
        )
        token_column = "is_yes"
        frame = events.select(*[pl.col(column) for column in base], pl.col(token_column))
    if token_column == "is_yes":
        frame = frame.with_columns(
            pl.when(pl.col("is_yes").cast(pl.Boolean))
            .then(pl.lit("YES"))
            .otherwise(pl.lit("NO"))
            .alias("token_symbol")
        ).drop("is_yes")
    if explicit_basis and frame.height:
        # The caller named another markets table, so its ``end_date`` — not the
        # configured one — sets when each outcome became knowable.
        resolution = _explicit_resolution(
            tape_path=tape_path,
            lifecycle_path=lifecycle_path,
            markets_path=markets_path,
        )
        frame = frame.drop("resolved_ts").join(
            resolution.select("condition_id", "resolved_ts"),
            on="condition_id",
            how="left",
        )
    return frame.select(*[pl.col(column) for column in base], pl.col("token_symbol"))


#: The forward ledger is replayed one hash bucket of tokens at a time.  A
#: position is per ``(wallet, token)``, so bucketing by token keeps every
#: position whole and lets the next bucket reuse the memory of the previous one
#: instead of materialising a 15.5 M-row sort of the full tape at once (that
#: sort alone peaked at 5.5 GiB, over the run's budget).
FORWARD_LEDGER_BUCKETS: int = 8


def _prepared_forward(events: pl.DataFrame) -> pl.DataFrame:
    """The ledger's input contract, plus the bucket each fill belongs to.

    ``_token_key`` and ``_wallet_key`` are integer codes, not strings: they are
    only ever group/sort keys, and a string key makes Polars' grouped window
    functions two orders of magnitude slower (92 s per bucket against 0.6 s).
    The codes are collision-free because they come from one categorical
    dictionary per column, and ``wallet`` keeps the name so the caller can map
    the codes back.
    """
    return events.select(
        pl.col("wallet"),
        pl.col("wallet")
        .cast(pl.Categorical)
        .to_physical()
        .cast(pl.UInt32)
        .alias("_wallet_key"),
        pl.col("timestamp").cast(pl.Int64),
        pl.col("resolved_ts"),
        pl.col("clv"),
        pl.col("exec_price").cast(pl.Float64),
        pl.col("signed_tokens").cast(pl.Float64),
        pl.col("token_settlement").cast(pl.Float64),
        pl.col("usd_amount").cast(pl.Float64).abs().alias("notional"),
        pl.concat_str(
            [
                pl.col("condition_id").cast(pl.Utf8),
                pl.lit("|"),
                pl.col("token_symbol").cast(pl.Utf8),
            ]
        )
        .cast(pl.Categorical)
        .to_physical()
        .cast(pl.UInt32)
        .alias("_token_key"),
        pl.when(pl.col("signed_tokens") > 0.0)
        .then(1.0)
        .when(pl.col("signed_tokens") < 0.0)
        .then(-1.0)
        .otherwise(0.0)
        .alias("_dir"),
        pl.col("signed_tokens").cast(pl.Float64).abs().alias("_tokens"),
    ).with_columns(
        (pl.col("_token_key") % FORWARD_LEDGER_BUCKETS).alias("_bucket")
    )


def _forward_ledger(bucket: pl.DataFrame) -> pl.DataFrame:
    """Replay every ``(wallet, token)`` position inside one token bucket.

    The arithmetic is exactly :func:`backend.data.factors.targets._with_position_ledger`
    — the same reflecting barrier at zero, the same average-cost basis, the same
    ``_realised`` / ``_naked`` / ``_exposure`` columns — replicated here instead
    of imported because that helper evaluates its whole column set in one fused
    ``with_columns``: each output re-derives every grouped window, which cost
    234 s per 1.9 M-row bucket (29 s per grouped op against 0.4 s for a
    materialised one).  Binding each step to the frame keeps the identical
    numbers in ~5 s.  Keep the formulas in lock-step with ``targets``.

    Besides the PnL columns it carries the naked-sell telemetry: ``_naked``
    (tokens a sell could not match), ``_naked_notional`` (those tokens at
    ``exec_price``), ``_sell_notional`` (the sell's whole flow at that price)
    and ``_fully_naked`` (the position was already empty, so the whole sell was
    naked).  None of them feeds PnL, notional or cash.

    Only the input contract is adapted: the walk-forward events already carry
    ``signed_tokens`` (signed by role direction) so the direction and token
    count come from it rather than from ``side``.

    The ledger is replayed over *every* fill, including markets that have not
    resolved yet: inventory is a fact about the wallet, and dropping unresolved
    fills would let a later sell look naked against a position it really held.
    Which fills may enter a forward window is decided afterwards (a fill needs a
    known outcome to be scored).

    The bucket arrives with ``wallet`` already replaced by its integer code; the
    caller maps the code back to the name.
    """
    group = ["wallet", "_token_key"]
    ledger = bucket.with_row_index("_seq").sort(
        group + ["timestamp", "_seq"], maintain_order=False
    )
    ledger = ledger.with_columns(
        pl.when(pl.col("_dir") > 0.0)
        .then(pl.col("_tokens"))
        .otherwise(-pl.col("_tokens"))
        .alias("_signed")
    )
    ledger = ledger.with_columns(
        pl.col("_signed").cum_sum().over(group).alias("_quantity")
    )
    ledger = ledger.with_columns(
        (
            pl.col("_quantity")
            - pl.min_horizontal(
                pl.col("_quantity").cum_min().over(group), pl.lit(0.0)
            )
        ).alias("_position")
    )
    ledger = ledger.with_columns(
        pl.col("_position").shift(1).over(group).fill_null(0.0).alias("_previous")
    )
    ledger = ledger.with_columns(
        (pl.col("_position") - pl.col("_previous")).alias("_delta")
    )
    # A sell can only reduce held tokens: ``_matched`` is the reduction that
    # actually happened, ``_naked`` the part of the order that found no
    # inventory and is therefore ignored.
    ledger = ledger.with_columns(
        pl.when(pl.col("_signed") < 0.0)
        .then(-pl.col("_delta"))
        .otherwise(0.0)
        .alias("_matched"),
        pl.when(pl.col("_signed") < 0.0)
        .then((pl.col("_tokens") + pl.col("_delta")).clip(0.0))
        .otherwise(0.0)
        .alias("_naked"),
        pl.when(pl.col("_signed") < 0.0)
        .then(pl.col("_delta") * pl.col("exec_price"))
        .otherwise(pl.col("_tokens") * pl.col("exec_price"))
        .alias("_cash_flow"),
    )
    ledger = ledger.with_columns(
        pl.col("_cash_flow").cum_sum().over(group).alias("_cash")
    )
    ledger = ledger.with_columns(
        pl.col("_cash").shift(1).over(group).fill_null(0.0).alias("_cash_before")
    )
    ledger = ledger.with_columns(
        pl.when(pl.col("_previous") > 0.0)
        .then(pl.col("_cash_before") / pl.col("_previous"))
        .otherwise(None)
        .alias("_average_cost")
    )
    return ledger.with_columns(
        pl.when(pl.col("_signed") < 0.0)
        .then(
            (-pl.col("_delta"))
            * (pl.col("exec_price") - pl.col("_average_cost"))
        )
        .otherwise(0.0)
        .fill_null(0.0)
        .alias("_realised"),
        pl.when(pl.col("_signed") < 0.0)
        .then(-pl.col("_delta") * pl.col("exec_price"))
        .otherwise(pl.col("notional"))
        .alias("_exposure"),
        # Naked-sell magnitude telemetry: the tokens of a sell that found no
        # inventory (``_naked``) priced at the fill's own ``exec_price``, the
        # sell's full flow at that price (matched + naked), and whether the
        # position was already empty when the sell printed, so its whole
        # quantity was naked.  Nothing here feeds PnL or notional.
        pl.when(pl.col("_signed") < 0.0)
        .then(pl.col("_naked") * pl.col("exec_price"))
        .otherwise(0.0)
        .alias("_naked_notional"),
        pl.when(pl.col("_signed") < 0.0)
        .then(pl.col("_tokens") * pl.col("exec_price"))
        .otherwise(0.0)
        .alias("_sell_notional"),
        (
            (pl.col("_signed") < 0.0) & (pl.col("_previous") <= 0.0)
        ).alias("_fully_naked"),
        (
            (pl.col("_signed") > 0.0)
            | ((pl.col("_signed") < 0.0) & (-pl.col("_delta") > 0.0))
        ).alias("_eligible"),
    )


_MONTH_LABEL = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")


def _month_index_from_label(label: str) -> int:
    """The calendar month index of a validated ``"YYYY-MM"`` label."""
    year, month = label.split("-")
    return int(year) * 12 + int(month) - 1


def _resolve_outcome_months(
    panel: pl.DataFrame,
    *,
    horizon_months: int,
    window_mode: str,
    outcome_months: Mapping[str, Sequence[str]] | None,
) -> dict[int, tuple[int, ...]]:
    """Validate the gap-aware outcome mapping and resolve it to month indexes.

    ``contiguous`` is the calendar rule and accepts no mapping.  ``next_trading``
    requires a mapping from a decision month that the panel actually ends on to
    exactly ``horizon_months`` outcome months, each strictly after the decision
    month and strictly increasing among themselves.  Every label is matched
    against ``^[0-9]{4}-(0[1-9]|1[0-2])$``; the first offending label is named
    in the ``ValueError``.
    """
    if window_mode == "contiguous":
        if outcome_months is not None:
            raise ValueError(
                "outcome_months is only valid with "
                "window_mode='next_trading'"
            )
        return {}
    if window_mode != "next_trading":
        raise ValueError(
            "window_mode must be 'contiguous' or 'next_trading', "
            f"not {window_mode!r}"
        )
    if not outcome_months:
        raise ValueError(
            "window_mode='next_trading' requires a non-empty outcome_months "
            "mapping from decision month to outcome months"
        )
    panel_months = set(
        panel.get_column("month_end").dt.strftime("%Y-%m").to_list()
    )
    resolved: dict[int, tuple[int, ...]] = {}
    for key, labels in outcome_months.items():
        if not isinstance(key, str) or not _MONTH_LABEL.fullmatch(key):
            raise ValueError(
                f"outcome_months has an invalid decision month label {key!r}; "
                "expected 'YYYY-MM'"
            )
        if key not in panel_months:
            raise ValueError(
                f"outcome_months names decision month {key!r}, which is not a "
                "month end present in the panel"
            )
        if isinstance(labels, (str, bytes)) or not isinstance(labels, Sequence):
            raise ValueError(
                f"outcome_months[{key!r}] must be a sequence of 'YYYY-MM' "
                f"labels, not {type(labels).__name__}"
            )
        ordered = list(labels)
        if len(ordered) != horizon_months:
            raise ValueError(
                f"outcome_months[{key!r}] lists {len(ordered)} outcome "
                f"month(s) but horizon_months={horizon_months}"
            )
        decision_index = _month_index_from_label(key)
        indexes: list[int] = []
        for label in ordered:
            if not isinstance(label, str) or not _MONTH_LABEL.fullmatch(label):
                raise ValueError(
                    f"outcome_months[{key!r}] has an invalid outcome month "
                    f"label {label!r}; expected 'YYYY-MM'"
                )
            index = _month_index_from_label(label)
            if index <= decision_index:
                raise ValueError(
                    f"outcome_months[{key!r}] outcome month {label!r} is not "
                    "after the decision month"
                )
            if indexes and index <= indexes[-1]:
                raise ValueError(
                    f"outcome_months[{key!r}] outcome months are not strictly "
                    f"increasing at {label!r}"
                )
            indexes.append(index)
        resolved[decision_index] = tuple(indexes)
    return resolved


def _forward_windows(
    months: Iterable[int],
    *,
    horizon_months: int,
    decision_delay_days: int,
    mapped_outcomes: Mapping[int, Sequence[int]] | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """The decision-month → outcome-month expansion of one call, twice over.

    Returns ``(outcomes, bounds)``.  ``outcomes`` carries one row per
    ``(month_index, outcome_index)``; ``bounds`` one row per decision month with
    its window start (the month end plus ``decision_delay_days``) and its end
    (the month end of the *last* outcome month), as both exact UTC datetimes and
    integer unix seconds for the fill/resolution admission predicates.

    A decision month absent from ``mapped_outcomes`` keeps the contiguous rule
    ``month_index + 1 .. month_index + horizon_months``.  The expansion is a
    pure function of these inputs, so every ledger bucket builds the identical
    window map and the per-bucket totals stay additive.
    """
    mapped = dict(mapped_outcomes or {})
    decisions = sorted({int(index) for index in months} | set(mapped))
    if not decisions:
        return (
            pl.DataFrame(
                schema={
                    "month_index": pl.Int32,
                    "outcome_index": pl.Int32,
                }
            ),
            pl.DataFrame(
                schema={
                    "month_index": pl.Int32,
                    "_window_start": pl.Datetime("us", "UTC"),
                    "_window_end": pl.Datetime("us", "UTC"),
                    "_window_start_epoch": pl.Int64,
                    "_window_end_epoch": pl.Int64,
                }
            ),
        )
    outcome_rows: list[tuple[int, int]] = []
    last_outcomes: list[int] = []
    for decision in decisions:
        listed = mapped.get(decision)
        outcomes = (
            tuple(int(index) for index in listed)
            if listed
            else tuple(
                decision + step for step in range(1, horizon_months + 1)
            )
        )
        outcome_rows.extend((decision, outcome) for outcome in outcomes)
        last_outcomes.append(outcomes[-1])
    bounds = (
        pl.DataFrame(
            {
                "month_index": pl.Series(decisions, dtype=pl.Int32),
                "last_outcome_index": pl.Series(
                    last_outcomes, dtype=pl.Int32
                ),
            }
        )
        .with_columns(
            (
                _month_end_from_index(pl.col("month_index"))
                + pl.duration(seconds=decision_delay_days * 86_400)
            ).alias("_window_start"),
            _month_end_from_index(pl.col("last_outcome_index")).alias(
                "_window_end"
            ),
        )
        .with_columns(
            pl.col("_window_start")
            .dt.epoch("s")
            .cast(pl.Int64)
            .alias("_window_start_epoch"),
            pl.col("_window_end")
            .dt.epoch("s")
            .cast(pl.Int64)
            .alias("_window_end_epoch"),
        )
        .select(
            "month_index",
            "_window_start",
            "_window_end",
            "_window_start_epoch",
            "_window_end_epoch",
        )
    )
    outcomes = pl.DataFrame(
        {
            "month_index": pl.Series(
                [row[0] for row in outcome_rows], dtype=pl.Int32
            ),
            "outcome_index": pl.Series(
                [row[1] for row in outcome_rows], dtype=pl.Int32
            ),
        }
    )
    return outcomes, bounds


def _exact_window_marks(
    ledger: pl.DataFrame,
    *,
    month_index: int,
    window_start: int,
    window_end: int,
) -> pl.DataFrame:
    """Settlement marks for one month end, per wallet, from the position state
    at that window's end.

    Only pairs with a fill *after* their own resolution timestamp use this path
    (see :func:`_bucket_aggregates`); for every other pair the final state is
    the state at the window end and the vectorised path is exact.  The window
    boundary arrives already resolved, so a gap-aware decision month marks at
    the end of its last *listed* outcome month, not at a calendar offset.
    """
    traded = (
        ledger.filter(
            (pl.col("timestamp") > window_start)
            & (pl.col("timestamp") <= window_end)
            & pl.col("_eligible")
        )
        .select("wallet", "_token_key")
        .unique()
    )
    if traded.height == 0:
        return _EMPTY_MARK
    history = (
        ledger.filter(pl.col("timestamp") <= window_end)
        .join(traded, on=["wallet", "_token_key"], how="semi")
        .sort(["wallet", "_token_key", "timestamp"])
    )
    state = history.group_by(["wallet", "_token_key"]).agg(
        pl.col("_position").last().alias("_pos_end"),
        pl.col("_cash").last().alias("_cash_end"),
        pl.col("token_settlement").max().alias("_settlement"),
        pl.col("resolved_ts").max().alias("_resolved_ts"),
    )
    settled = state.filter(
        (pl.col("_pos_end") > 0.0)
        & pl.col("_settlement").is_not_null()
        & pl.col("_resolved_ts").is_not_null()
        & (pl.col("_resolved_ts") > window_start)
        & (pl.col("_resolved_ts") <= window_end)
    )
    if settled.height == 0:
        return _EMPTY_MARK
    return (
        settled.group_by("wallet")
        .agg(
            (
                pl.col("_pos_end") * pl.col("_settlement") - pl.col("_cash_end")
            ).sum().alias("forward_mark_usd")
        )
        .with_columns(pl.lit(month_index, dtype=pl.Int32).alias("month_index"))
    )


_EMPTY_MARK: pl.DataFrame = pl.DataFrame(
    schema={
        "wallet": pl.Utf8,
        "forward_mark_usd": pl.Float64,
        "month_index": pl.Int32,
    }
)


def _bucket_aggregates(
    bucket: pl.DataFrame,
    *,
    horizon_months: int,
    decision_delay_days: int,
    months: range,
    mapped_outcomes: Mapping[int, Sequence[int]] | None = None,
) -> tuple[pl.DataFrame, list[pl.DataFrame]]:
    """One bucket's fill-level aggregates and its settlement marks.

    A token resolves once, so for a pair whose fills all precede its own
    resolution timestamp the position at the window end of any window that
    contains that resolution *is* the pair's final position: the mark is
    ``final_position * settlement - final_cash_basis`` and needs no per-month
    pass.  The visit is vectorised over ``(wallet, token, month_index)``; only
    the pairs with a fill after their resolution timestamp (a venue print that
    post-dates settlement) fall back to the exact per-window state.

    A fill is admitted to a window only when it printed strictly after that
    window's start — the calendar month end plus ``decision_delay_days``.  The
    window expansion (:func:`_forward_windows`) is a superset of the candidates,
    so the delay only ever removes fills; at ``decision_delay_days = 0`` the
    timestamp predicate is exactly the month-index admission it replaces.
    ``mapped_outcomes`` replaces the contiguous outcome months of the decision
    months it names, so a gap-aware window admits only the fills that printed
    inside its listed outcome months.
    """
    ledger = _forward_ledger(bucket)
    del bucket
    outcomes, windows = _forward_windows(
        months,
        horizon_months=horizon_months,
        decision_delay_days=decision_delay_days,
        mapped_outcomes=mapped_outcomes,
    )
    window_fills = ledger.filter(
        pl.col("resolved_ts").is_not_null()
        & pl.col("token_settlement").is_not_null()
        & pl.col("exec_price").is_not_null()
    )
    if window_fills.height == 0:
        return _empty_forward_fill_part(), []
    fills = window_fills.with_columns(
        _month_index_expr("timestamp").alias("fill_month")
    )
    fill_part = (
        fills.join(
            outcomes,
            left_on="fill_month",
            right_on="outcome_index",
            how="inner",
        )
        .join(
            windows.select("month_index", "_window_start_epoch"),
            on="month_index",
            how="inner",
        )
        .filter(pl.col("timestamp") > pl.col("_window_start_epoch"))
        .group_by(["wallet", "month_index"])
        .agg(
            pl.col("_eligible").sum().cast(pl.Int64).alias("forward_fills"),
            (pl.col("_naked") > 0.0)
            .sum()
            .cast(pl.Int64)
            .alias("forward_naked_sells"),
            (pl.col("_fully_naked"))
            .sum()
            .cast(pl.Int64)
            .alias("forward_n_fully_naked_sells"),
            pl.col("_naked").sum().alias("forward_naked_tokens"),
            pl.col("_naked_notional").sum().alias("forward_naked_notional_usd"),
            pl.col("_sell_notional").sum().alias("_sell_notional_usd"),
            pl.when(pl.col("_eligible"))
            .then(pl.col("_exposure"))
            .otherwise(0.0)
            .sum()
            .alias("forward_notional_usd"),
            pl.col("_realised").sum().alias("forward_realised_usd"),
            pl.when(pl.col("_eligible") & pl.col("clv").is_not_null())
            .then(pl.col("clv") * pl.col("_exposure"))
            .otherwise(0.0)
            .sum()
            .alias("forward_clv_weighted"),
            pl.when(pl.col("_eligible") & pl.col("clv").is_not_null())
            .then(pl.col("_exposure"))
            .otherwise(0.0)
            .sum()
            .alias("forward_clv_notional"),
        )
    )
    del fills

    late = (
        ledger.filter(pl.col("timestamp") > pl.col("resolved_ts"))
        .select("wallet", "_token_key")
        .unique()
    )
    fast = ledger.join(late, on=["wallet", "_token_key"], how="anti")
    final = fast.group_by(["wallet", "_token_key"]).agg(
        pl.col("_position").last().alias("_pos_end"),
        pl.col("_cash").last().alias("_cash_end"),
        pl.col("token_settlement").max().alias("_settlement"),
        pl.col("resolved_ts").max().alias("_resolved_ts"),
    )
    traded_months = (
        fast.filter(pl.col("_eligible"))
        .with_columns(_month_index_expr("timestamp").alias("fill_month"))
        .join(
            outcomes,
            left_on="fill_month",
            right_on="outcome_index",
            how="inner",
        )
        .join(
            windows.select("month_index", "_window_start_epoch"),
            on="month_index",
            how="inner",
        )
        .filter(pl.col("timestamp") > pl.col("_window_start_epoch"))
        .select("wallet", "_token_key", "month_index")
        .unique()
    )
    marks: list[pl.DataFrame] = []
    marked = (
        traded_months.join(final, on=["wallet", "_token_key"], how="inner")
        .join(
            windows.select(
                "month_index", "_window_start_epoch", "_window_end_epoch"
            ),
            on="month_index",
            how="inner",
        )
        .filter(
            (pl.col("_pos_end") > 0.0)
            & pl.col("_settlement").is_not_null()
            & pl.col("_resolved_ts").is_not_null()
            & (pl.col("_resolved_ts") > pl.col("_window_start_epoch"))
            & (pl.col("_resolved_ts") <= pl.col("_window_end_epoch"))
        )
        .with_columns(
            (
                pl.col("_pos_end") * pl.col("_settlement") - pl.col("_cash_end")
            ).alias("forward_mark_usd")
        )
        .group_by(["wallet", pl.col("month_index").cast(pl.Int32)])
        .agg(pl.col("forward_mark_usd").sum())
    )
    if marked.height:
        marks.append(
            marked.with_columns(pl.col("month_index").cast(pl.Int32))
        )
    if late.height:
        # A fill printed after its market settled: the final state is not the
        # state at the window end, so those pairs replay the exact windows.
        late_ledger = ledger.join(late, on=["wallet", "_token_key"], how="semi")
        for window in windows.sort("month_index").iter_rows(named=True):
            frame = _exact_window_marks(
                late_ledger,
                month_index=int(window["month_index"]),
                window_start=int(window["_window_start_epoch"]),
                window_end=int(window["_window_end_epoch"]),
            )
            if frame.height:
                marks.append(frame)
    return fill_part, marks


def _forward_aggregates(
    events: pl.DataFrame,
    *,
    horizon_months: int,
    decision_delay_days: int,
    mapped_outcomes: Mapping[int, Sequence[int]] | None = None,
) -> pl.DataFrame:
    """Per ``(wallet, month_index)`` realised forward PnL, notional and CLV.

    A fill enters month end ``m`` only when it was placed after ``m`` —
    ``m`` in ``[fill_month - horizon_months, fill_month - 1]`` in month-index
    terms — and only when its outcome is known.  ``decision_delay_days`` moves
    the admission instant that far past the month end, so a fill in the first
    days of a month belongs to no window rather than to a window a decision
    taken on the month end could not have acted on.  PnL is the clamped ledger's
    realised amount (a sell only books ``matched * (exec_price - average cost)``
    against tokens actually held) plus the settlement mark of positions still
    open at the window end.  An unmatched sell is excluded from PnL and notional
    and counted in ``forward_naked_sells``; a month with no eligible exposure
    and no mark keeps a null notional and a null PnL, never a fabricated zero.

    The naked-sell path also reports magnitude, never a fabricated buy: a
    naked sell contributes ``forward_naked_tokens`` (the tokens that found no
    inventory) and ``forward_naked_notional_usd`` (those tokens at the fill's
    own ``exec_price``), ``forward_n_fully_naked_sells`` counts the sells whose
    position was empty at fill time, and ``forward_naked_share`` is the naked
    notional over the bucket's total sell notional.  A month without sell flow
    reports all three magnitudes as null, never 0.0.

    The ledger runs one :data:`FORWARD_LEDGER_BUCKETS` bucket of tokens at a
    time; the per-bucket outputs are additive, so the buckets are summed back
    into one frame per ``(wallet, month_index)``.  ``mapped_outcomes`` replaces
    the contiguous outcome months of the decision months it names, so a
    gap-aware window is scored on its listed months in every bucket alike.
    """
    resolved = events.filter(
        pl.col("resolved_ts").is_not_null()
        & pl.col("token_settlement").is_not_null()
        & pl.col("exec_price").is_not_null()
        & pl.col("signed_tokens").is_not_null()
    )
    if resolved.height == 0:
        return _empty_forward_aggregates()
    months = resolved.select(
        (_month_index_expr("timestamp").min() - horizon_months).alias("lo"),
        (_month_index_expr("resolved_ts").max() - 1).alias("hi"),
    ).row(0)
    month_range = range(int(months[0]), int(months[1]) + 1)

    prepared = _prepared_forward(events)
    wallet_names = prepared.select(
        pl.col("_wallet_key").alias("wallet"),
        pl.col("wallet").alias("wallet_name"),
    ).unique()
    fill_frames: list[pl.DataFrame] = []
    mark_frames: list[pl.DataFrame] = []
    for index in range(FORWARD_LEDGER_BUCKETS):
        bucket = prepared.filter(pl.col("_bucket") == index)
        if bucket.height == 0:
            continue
        # The ledger groups by ``["wallet", "_token_key"]``; hand it the codes
        # so the grouped window functions stay vectorised.
        bucket = bucket.drop("wallet", "_bucket").rename(
            {"_wallet_key": "wallet"}
        )
        fill_part, marks = _bucket_aggregates(
            bucket,
            horizon_months=horizon_months,
            decision_delay_days=decision_delay_days,
            months=month_range,
            mapped_outcomes=mapped_outcomes,
        )
        if fill_part.height:
            fill_frames.append(fill_part)
        mark_frames.extend(marks)
    del prepared

    empty_fill = _empty_forward_fill_part()
    fill_combined = (
        pl.concat(fill_frames).group_by(["wallet", "month_index"]).agg(
            pl.col("forward_fills").sum(),
            pl.col("forward_naked_sells").sum(),
            pl.col("forward_n_fully_naked_sells").sum(),
            pl.col("forward_naked_tokens").sum(),
            pl.col("forward_naked_notional_usd").sum(),
            pl.col("_sell_notional_usd").sum(),
            pl.col("forward_notional_usd").sum(),
            pl.col("forward_realised_usd").sum(),
            pl.col("forward_clv_weighted").sum(),
            pl.col("forward_clv_notional").sum(),
        )
        if fill_frames
        else empty_fill
    )
    mark_part = (
        pl.concat(mark_frames)
        .group_by(["wallet", "month_index"])
        .agg(pl.col("forward_mark_usd").sum())
        if mark_frames
        else pl.DataFrame(
            schema={
                # The wallet is the ledger's ``UInt32`` code, never a name, so
                # this empty placeholder joins an empty fill part and a real
                # fill part alike.
                "wallet": pl.UInt32,
                "month_index": pl.Int32,
                "forward_mark_usd": pl.Float64,
            }
        )
    )
    del fill_frames, mark_frames

    combined = fill_combined.join(
        mark_part, on=["wallet", "month_index"], how="full", coalesce=True
    ).with_columns(
        pl.col("forward_fills").fill_null(0),
        pl.col("forward_naked_sells").fill_null(0),
        pl.col("forward_n_fully_naked_sells").fill_null(0),
        pl.col("forward_naked_tokens").fill_null(0.0),
        pl.col("forward_naked_notional_usd").fill_null(0.0),
        pl.col("_sell_notional_usd").fill_null(0.0),
        pl.col("forward_notional_usd").fill_null(0.0),
        pl.col("forward_realised_usd").fill_null(0.0),
        pl.col("forward_mark_usd").fill_null(0.0),
        pl.col("forward_clv_weighted").fill_null(0.0),
        pl.col("forward_clv_notional").fill_null(0.0),
    )
    # A month that only produced an unmatched sell has no exposure to report:
    # its notional and PnL stay null so it reads as "no evidence", never as a
    # zero, while the naked-sell count is kept for the data-quality report.
    # The naked magnitude and its share of the bucket's sell flow follow the
    # same rule: a month with no sell flow at all reports null, never 0.0.
    combined = combined.with_columns(
        pl.when(pl.col("_sell_notional_usd") > 0.0)
        .then(pl.col("forward_naked_tokens"))
        .otherwise(None)
        .alias("forward_naked_tokens"),
        pl.when(pl.col("_sell_notional_usd") > 0.0)
        .then(pl.col("forward_naked_notional_usd"))
        .otherwise(None)
        .alias("forward_naked_notional_usd"),
        pl.when(pl.col("_sell_notional_usd") > 0.0)
        .then(
            pl.col("forward_naked_notional_usd")
            / pl.col("_sell_notional_usd")
        )
        .otherwise(None)
        .alias("forward_naked_share"),
        pl.when(pl.col("forward_notional_usd") > 0.0)
        .then(pl.col("forward_notional_usd"))
        .otherwise(None)
        .alias("forward_notional_usd"),
        pl.when(pl.col("forward_notional_usd") > 0.0)
        .then(pl.col("forward_realised_usd") + pl.col("forward_mark_usd"))
        .otherwise(None)
        .alias("forward_pnl_usd"),
    ).filter(
        pl.col("forward_notional_usd").is_not_null()
        | (pl.col("forward_naked_sells") > 0)
    )
    # ``wallet`` still holds the integer code the ledger grouped on; put the
    # address back before the caller ever sees the frame.
    combined = combined.join(wallet_names, on="wallet", how="left")
    return combined.select(
        pl.col("wallet_name").alias("wallet"),
        pl.col("month_index").cast(pl.Int32),
        pl.col("forward_fills").cast(pl.Int64),
        pl.col("forward_naked_sells").cast(pl.Int64),
        pl.col("forward_n_fully_naked_sells").cast(pl.Int64),
        pl.col("forward_naked_tokens").cast(pl.Float64),
        pl.col("forward_naked_notional_usd").cast(pl.Float64),
        pl.col("forward_naked_share").cast(pl.Float64),
        pl.col("forward_notional_usd").cast(pl.Float64),
        pl.col("forward_pnl_usd").cast(pl.Float64),
        pl.col("forward_clv_weighted").cast(pl.Float64),
        pl.col("forward_clv_notional").cast(pl.Float64),
    )


def forward_returns(
    panel: pl.DataFrame,
    tape_path: Path | str | pl.DataFrame | None = None,
    *,
    horizon_months: int = 1,
    decision_delay_days: int = 0,
    window_mode: str = "contiguous",
    outcome_months: Mapping[str, Sequence[str]] | None = None,
    settlement_path: Path | str | pl.DataFrame | None = None,
    lifecycle_path: Path | str | pl.DataFrame | None = None,
    markets_path: Path | str | pl.DataFrame | None = None,
    cohort_names: Sequence[str] | None = None,
) -> pl.DataFrame:
    """Realised forward PnL, ROI and CLV for every cohort member per month end.

    One row per ``(wallet, month_end, cohort)`` for the cohorts the wallet is
    in that month.  The forward window is the next ``horizon_months`` calendar
    months after the month end; a fill counts only when it was placed after the
    cutoff and its outcome is known.  A member whose window holds no such
    fill keeps ``forward_fills`` = 0 and null ROI/CLV — never a fabricated 0.

    ``decision_delay_days`` moves the window start that far past the calendar
    month end: a fill is admitted only when it printed strictly after
    ``month_end + decision_delay_days``, so the window answers "what did a
    decision taken this many days after the month end earn?".  ``0`` keeps the
    calendar-month window.  ``forward_window_start`` records the per-row start
    and ``forward_window_end`` the end.

    ``window_mode`` selects the outcome months.  ``"contiguous"`` is the
    calendar rule — the next ``horizon_months`` months — and accepts no
    mapping.  ``"next_trading"`` scores each decision month named in
    ``outcome_months`` against exactly the outcome months it lists (a
    ``"YYYY-MM"`` decision label to strictly increasing ``"YYYY-MM"`` outcome
    labels, one per horizon month): a gap month is skipped, so fills that
    print while the market is not trading never enter the window, and the
    window ends at the month end of the last listed outcome month.  A decision
    month absent from the mapping keeps the contiguous rule.  Positions still
    open at that end are marked there; unresolved markets stay censored.

    PnL is clamped: a sell only realises against tokens the wallet actually
    held (the ledger mirrors ``targets._with_position_ledger``), an unmatched
    sell is excluded from PnL and notional and counted in
    ``forward_naked_sells``, with its magnitude in ``forward_naked_tokens`` /
    ``forward_naked_notional_usd`` and its share of the window's sell flow in
    ``forward_naked_share``, and a position still open at the window end is
    marked at settlement.

    ``tape_path``, ``settlement_path``, ``lifecycle_path`` and ``markets_path``
    are the sources the fills, settlement and resolution time come from; they
    default to the configured datasets, so a custom-source panel must name the
    same custom sources here.  ``markets_path`` names the markets table whose
    ``end_date`` sets ``resolved_ts`` — the instant the forward window is cut
    on — so a run is never scored against a resolution instant derived from a
    table it did not name; when omitted the configured ``config.MARKETS`` is
    used, exactly as before.  When the panel records provenance that disagrees
    with these resolved sources — including a ``data_version`` that no longer
    matches the content behind the same paths — the call raises instead of
    mixing two sources into one forward frame.

    ``cohort_names`` selects which membership columns the frame is split by:
    ``None`` keeps the module's ``COHORT_NAMES`` exactly as before, and a
    supplied sequence replaces them for the required-column check and the
    unpivot only.  Every supplied name must be a non-empty, unique string that
    names a boolean column of ``panel``; anything else raises ``ValueError``
    naming the offending entry.  The rolling cohort pilot uses this to score
    its own membership column without widening the frozen cohort set.
    """
    if cohort_names is None:
        cohorts: tuple[str, ...] = COHORT_NAMES
    else:
        if isinstance(cohort_names, str):
            raise ValueError(
                "cohort_names must be a non-empty sequence of unique "
                "non-empty strings, not a single string"
            )
        try:
            cohorts = tuple(cohort_names)
        except TypeError:
            raise ValueError(
                "cohort_names must be a non-empty sequence of unique "
                "non-empty strings"
            ) from None
        if not cohorts:
            raise ValueError("cohort_names must not be empty")
        seen: set[str] = set()
        for name in cohorts:
            if not isinstance(name, str) or not name:
                raise ValueError(
                    f"cohort_names entry {name!r} must be a non-empty string"
                )
            if name in seen:
                raise ValueError(f"cohort_names has a duplicate entry: {name!r}")
            seen.add(name)
        for name in cohorts:
            if name not in panel.columns:
                raise ValueError(
                    f"cohort_names entry {name!r} is not a column of the panel"
                )
            if panel.schema[name] != pl.Boolean:
                raise ValueError(
                    f"cohort_names entry {name!r} is not a boolean panel column"
                )
    if horizon_months < 1:
        raise ValueError("horizon_months must be at least 1")
    if (
        isinstance(decision_delay_days, bool)
        or not isinstance(decision_delay_days, int)
        or not 0 <= decision_delay_days <= 90
    ):
        raise ValueError(
            "decision_delay_days must be an integer between 0 and 90"
        )
    required = {"wallet", "month_end", "month_index", *cohorts}
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"panel is missing required columns: {missing}")
    provenance = _provenance(
        tape_path=tape_path,
        settlement_path=settlement_path,
        lifecycle_path=lifecycle_path,
        markets_path=markets_path,
    )
    _check_panel_provenance(panel, provenance)
    mapped_outcomes = _resolve_outcome_months(
        panel,
        horizon_months=horizon_months,
        window_mode=window_mode,
        outcome_months=outcome_months,
    )
    if panel.height == 0:
        return _stamp_provenance(_empty_forward(), provenance)

    aggregates = _forward_aggregates(
        _load_events(
            tape_path,
            settlement_path=settlement_path,
            lifecycle_path=lifecycle_path,
            markets_path=markets_path,
        ),
        horizon_months=horizon_months,
        decision_delay_days=decision_delay_days,
        mapped_outcomes=mapped_outcomes,
    )
    _, windows = _forward_windows(
        panel.get_column("month_index").unique().to_list(),
        horizon_months=horizon_months,
        decision_delay_days=decision_delay_days,
        mapped_outcomes=mapped_outcomes,
    )
    members = (
        panel.select(
            pl.col("wallet"),
            pl.col("month_index").cast(pl.Int32),
            pl.col("month_end"),
            *[pl.col(name) for name in cohorts],
        )
        .unpivot(
            index=["wallet", "month_index", "month_end"],
            on=list(cohorts),
            variable_name="cohort",
            value_name="is_member",
        )
        .filter(pl.col("is_member"))
        .drop("is_member")
    )
    joined = members.join(aggregates, on=["wallet", "month_index"], how="left")
    joined = joined.join(
        windows.select("month_index", "_window_start", "_window_end"),
        on="month_index",
        how="left",
    )
    joined = joined.with_columns(
        pl.col("_window_start").alias("forward_window_start"),
        pl.col("_window_end").alias("forward_window_end"),
        pl.when(pl.col("forward_notional_usd") > 0.0)
        .then(pl.col("forward_pnl_usd") / pl.col("forward_notional_usd"))
        .otherwise(None)
        .alias("forward_roi"),
        pl.when(pl.col("forward_clv_notional") > 0.0)
        .then(pl.col("forward_clv_weighted") / pl.col("forward_clv_notional"))
        .otherwise(None)
        .alias("forward_clv"),
        pl.col("forward_fills").fill_null(0).cast(pl.Int64),
        pl.col("forward_naked_sells").fill_null(0).cast(pl.Int64),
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
