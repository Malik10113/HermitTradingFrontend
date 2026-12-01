#!/usr/bin/env python
"""Build the workstream-2 microstructure evidence artifact.

Runs the merged research modules (``backend/data/microstructure/``) over the
full trader tape and writes one JSON artifact under ``var/factors/``:

* ``roi_by_regime`` — realised ROI per fill, held to settlement, by execution
  role, entry price band, lifecycle phase and outcome token;
* markout decay — mean forward print per horizon, by regime, with the *signed*
  per-fill edge (``(print - fill) * side``) alongside the raw print;
* adverse selection — fraction of maker fills whose first forward print inside
  60 s is worse than the fill;
* order-flow imbalance — the full ``flow_imbalance`` series (1 h buckets) and
  maker-fill outcomes by the previous bucket's imbalance quartile;
* band reconciliation — 0.30–0.65 vs 0.35–0.65 notional and fill shares;
* book coverage — L2 snapshot months, condition overlap with the tape and gaps.

Memory policy: the tape is never materialised whole.  Two streaming passes read
a projected subset of columns; markouts are computed per *partition of whole
conditions* (the tape is sorted by ``condition_id`` first, so a condition's
prints never straddle a partition), which keeps every ``join_asof`` bounded.
Aggregates are merged across batches, so every group statistic is exact over
all rows — no sampling anywhere.

The tape is opened read-only.  Only ``var/factors/trader_microstructure.json``
under this checkout is written.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import polars as pl
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.config import ensure_dirs  # noqa: E402
from backend.data.microstructure import iter_event_batches, tape_row_count  # noqa: E402
from backend.data.microstructure.imbalance import (  # noqa: E402
    DEFAULT_BUCKET_S,
    attach_imbalance,
    flow_imbalance,
    imbalance_quantiles,
    reconcile_price_bands,
)
from backend.data.microstructure.markouts import (  # noqa: E402
    MARKOUT_WINDOWS_S,
    PRICE_BAND_EDGES,
    SETTLEMENT_LABEL,
    _price_band,
    compute_markouts,
    roi_by_regime,
)

BUILDER_VERSION = "ws2-microstructure-1"

#: Rows buffered before a markout partition is closed on a condition boundary.
PARTITION_ROWS = 1_500_000

#: Alternative core-band edges for the 0.35–0.65 ROI comparison.  The band
#: partition is open on its low side, so this band is ``(0.35, 0.65]``.
ALT_BAND_EDGES: tuple[float, ...] = (0.05, 0.35, 0.65, 0.95)

#: Columns the ROI / imbalance / band pass needs from the tape.
_PASS_A_COLUMNS = [
    "condition_id",
    "timestamp",
    "role",
    "phase",
    "token_symbol",
    "side",
    "exec_price",
    "token_settlement",
    "signed_tokens",
    "cost_usd",
    "price_yes",
    "usd_amount",
    "token_symbol",
]

#: Columns the markout pass needs.
_PASS_B_COLUMNS = [
    "condition_id",
    "timestamp",
    "token_symbol",
    "role",
    "phase",
    "side",
    "exec_price",
    "token_settlement",
]

_ROI_KEYS = ["role", "price_band", "phase", "token_symbol"]
_MARKOUT_KEYS = ["role", "phase", "price_band"]

_STARTED = time.monotonic()


def log(message: str) -> None:
    elapsed = time.monotonic() - _STARTED
    print(f"[{elapsed:7.1f}s] {message}", flush=True)


def rss_mb() -> float:
    status = Path("/proc/self/status")
    if not status.exists():  # pragma: no cover - non-Linux
        return float("nan")
    for line in status.read_text().splitlines():
        if line.startswith("VmHWM:"):
            return round(int(line.split()[1]) / 1024.0, 1)
    return float("nan")


def iso(epoch_s: int | None) -> str | None:
    if epoch_s is None:
        return None
    return datetime.fromtimestamp(int(epoch_s), tz=timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def dedupe(columns: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for name in columns:
        if name not in seen:
            seen.append(name)
    return seen


# ---------------------------------------------------------------------------
# Pass A: regime ROI, band reconciliation and the imbalance series
# ---------------------------------------------------------------------------


def _merge_roi(frames: list[pl.DataFrame]) -> pl.DataFrame:
    merged = (
        pl.concat(frames, how="vertical")
        .group_by(_ROI_KEYS)
        .agg(
            pl.col("notional_usd").sum().alias("notional_usd"),
            pl.col("pnl_usd").sum().alias("_pnl_sum"),
            pl.col("pnl_usd").is_not_null().sum().alias("_n_priced"),
            pl.col("n_fills").sum().alias("n_fills"),
            pl.col("n_resolved").sum().alias("n_resolved"),
            pl.col("n_unresolved").sum().alias("n_unresolved"),
            pl.col("n_unknown_side").sum().alias("n_unknown_side"),
        )
        .with_columns(
            pl.when(pl.col("_n_priced") > 0)
            .then(pl.col("_pnl_sum"))
            .otherwise(None)
            .alias("pnl_usd"),
            pl.when(pl.col("notional_usd") > 0)
            .then(pl.col("notional_usd"))
            .otherwise(None)
            .alias("notional_usd"),
        )
        .with_columns(
            pl.when(pl.col("notional_usd").is_not_null())
            .then(pl.col("pnl_usd") / pl.col("notional_usd"))
            .otherwise(None)
            .alias("roi")
        )
        .sort(_ROI_KEYS)
    )
    return merged.select(
        *_ROI_KEYS,
        "notional_usd",
        "pnl_usd",
        "roi",
        "n_fills",
        "n_resolved",
        "n_unresolved",
        "n_unknown_side",
    )


def _merge_bands(frames: list[pl.DataFrame]) -> pl.DataFrame:
    keys = ["band_definition", "band_low", "band_high", "price_band"]
    merged = (
        pl.concat(frames, how="vertical")
        .group_by(keys)
        .agg(
            pl.col("notional_usd").sum().alias("notional_usd"),
            pl.col("n_fills").sum().alias("n_fills"),
        )
    )
    totals = merged.group_by("band_definition").agg(
        pl.col("notional_usd").sum().alias("_total")
    )
    return (
        merged.join(totals, on="band_definition", how="left")
        .with_columns(
            pl.when(pl.col("_total") > 0)
            .then(pl.col("notional_usd") / pl.col("_total"))
            .otherwise(None)
            .alias("notional_share")
        )
        .drop("_total")
        .sort("band_definition", "price_band")
    )


def _merge_imbalance(frames: list[pl.DataFrame]) -> pl.DataFrame:
    keys = ["condition_id", "bucket_index"]
    return (
        pl.concat(frames, how="vertical")
        .group_by(keys)
        .agg(
            pl.col("v_yes_buy_usd").sum().alias("v_yes_buy_usd"),
            pl.col("v_no_buy_usd").sum().alias("v_no_buy_usd"),
            pl.col("n_buy_fills").sum().cast(pl.UInt32).alias("n_buy_fills"),
        )
        .with_columns(
            pl.when((pl.col("v_yes_buy_usd") + pl.col("v_no_buy_usd")) > 0.0)
            .then(
                (pl.col("v_yes_buy_usd") - pl.col("v_no_buy_usd"))
                / (pl.col("v_yes_buy_usd") + pl.col("v_no_buy_usd"))
            )
            .otherwise(None)
            .alias("imbalance")
        )
        .sort(keys)
    )


def pass_a(
    tape: Path,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame, pl.DataFrame, dict[str, Any]]:
    columns = dedupe(_PASS_A_COLUMNS)
    roi_frames: list[pl.DataFrame] = []
    alt_roi_frames: list[pl.DataFrame] = []
    band_frames: list[pl.DataFrame] = []
    imbalance_frames: list[pl.DataFrame] = []
    boundary_fills = 0
    boundary_notional = 0.0
    rows = 0
    for batch in iter_event_batches(tape, columns=columns):
        rows += batch.height
        roi_frames.append(roi_by_regime(batch, price_band_edges=PRICE_BAND_EDGES))
        alt_roi_frames.append(
            roi_by_regime(batch, price_band_edges=ALT_BAND_EDGES)
        )
        band_frames.append(reconcile_price_bands(batch))
        imbalance_frames.append(flow_imbalance(batch, bucket_s=DEFAULT_BUCKET_S))
        # Fills sitting exactly on the alternative band's lower edge, which the
        # band partition (open on the low side) leaves out of the alt mid band.
        edge = batch.filter(
            (pl.col("role").cast(pl.Utf8) == "taker")
            & (pl.col("price_yes").cast(pl.Float64) == ALT_BAND_EDGES[1])
        )
        boundary_fills += edge.height
        boundary_notional += float(edge["cost_usd"].cast(pl.Float64).abs().sum() or 0.0)
    log(f"pass A read {rows:,} rows")

    roi = _merge_roi(roi_frames)
    alt_roi = _merge_roi(alt_roi_frames)
    bands = _merge_bands(band_frames)
    imbalance = _merge_imbalance(imbalance_frames)
    stats = {
        "rows": rows,
        "regime_groups": roi.height,
        "band_groups": bands.height,
        "imbalance_buckets": imbalance.height,
        "alt_band_lower_edge_fills": boundary_fills,
        "alt_band_lower_edge_notional_usd": round(boundary_notional, 2),
    }
    return roi, alt_roi, bands, imbalance, stats


# ---------------------------------------------------------------------------
# Pass B: markouts per whole-condition partition
# ---------------------------------------------------------------------------


def _partitions(batches: Iterable[pl.DataFrame], limit: int) -> Iterable[pl.DataFrame]:
    """Yield frames of *whole* conditions, at most ``limit`` rows each.

    The tape is sorted by ``condition_id`` first (``tape.py:74-81``), so all
    rows of one condition are contiguous.  A full buffer is closed before its
    last (possibly partial) condition, which is carried into the next frame.
    """
    buffer: list[pl.DataFrame] = []
    buffered = 0
    for batch in batches:
        buffer.append(batch)
        buffered += batch.height
        if buffered < limit:
            continue
        frame = pl.concat(buffer, how="vertical")
        buffer, buffered = [], 0
        last = frame["condition_id"].max()
        if last is None or frame["condition_id"][0] == last:
            yield frame
            continue
        head = frame.filter(pl.col("condition_id") != last)
        tail = frame.filter(pl.col("condition_id") == last)
        if head.height:
            yield head
        if tail.height:
            buffer, buffered = [tail], tail.height
    if buffer:
        yield pl.concat(buffer, how="vertical") if len(buffer) > 1 else buffer[0]


def _signed_edge_expr(window_label: str) -> pl.Expr:
    """Per-fill signed forward edge: ``(print - fill) * side_sign``."""
    sign = (
        pl.when(pl.col("side").cast(pl.Utf8).str.to_uppercase() == "BUY")
        .then(1.0)
        .when(pl.col("side").cast(pl.Utf8).str.to_uppercase() == "SELL")
        .then(-1.0)
        .otherwise(None)
    )
    return (pl.col(window_label) - pl.col("exec_price")) * sign


def _window_aggs(labels: list[str]) -> list[pl.Expr]:
    """Additive sums per horizon: every mean is rebuilt from these totals."""
    aggs: list[pl.Expr] = []
    for label in labels:
        aggs.append(pl.col(label).drop_nulls().len().alias(f"n_{label}"))
        aggs.append(pl.col(label).sum().alias(f"sum_{label}"))
        aggs.append(pl.col(f"_edge_{label}").drop_nulls().len().alias(f"ne_{label}"))
        aggs.append(pl.col(f"_edge_{label}").sum().alias(f"se_{label}"))
    return aggs


def _mean(sum_column: str, count_column: str) -> pl.Expr:
    """Merge-time mean from merged sums, null (not 0) when nothing is priced."""
    total = pl.col(count_column).sum()
    return (
        pl.when(total > 0)
        .then(pl.col(sum_column).sum() / total)
        .otherwise(None)
    )


def pass_b(
    tape: Path,
    imbalance: pl.DataFrame,
    quartile_edges: dict[str, float],
    partition_rows: int,
) -> dict[str, Any]:
    windows = [f"markout_{window}s" for window in MARKOUT_WINDOWS_S]
    labels = windows + [f"markout_{SETTLEMENT_LABEL}"]

    regime_frames: list[pl.DataFrame] = []
    quartile_frames: list[pl.DataFrame] = []
    rows = 0
    partitions = 0
    prev_last: str | None = None
    monotonic = True

    for part in _partitions(
        iter_event_batches(tape, columns=dedupe(_PASS_B_COLUMNS)), partition_rows
    ):
        partitions += 1
        rows += part.height
        first = part["condition_id"].drop_nulls().min()
        if prev_last is not None and first is not None and first < prev_last:
            monotonic = False
        last = part["condition_id"].drop_nulls().max()
        if last is not None:
            prev_last = last

        marked = compute_markouts(part, windows=tuple(MARKOUT_WINDOWS_S))
        marked = (
            marked.with_columns(
                _price_band(PRICE_BAND_EDGES)
                .cast(pl.Utf8)
                .fill_null("unknown")
                .alias("price_band"),
                pl.col("role").cast(pl.Utf8).fill_null("unknown").alias("role"),
                pl.col("phase").cast(pl.Utf8).fill_null("unknown").alias("phase"),
            )
            .with_columns(
                [_signed_edge_expr(label).alias(f"_edge_{label}") for label in labels]
            )
            .with_columns(
                pl.when(pl.col(f"_edge_markout_60s") < 0.0)
                .then(pl.lit(1, dtype=pl.Int64))
                .otherwise(0)
                .alias("_adverse_60s")
            )
        )

        # (1) markout decay per regime, plus the adverse-selection proxy.
        regime_aggs = _window_aggs(labels) + [
            pl.col("_adverse_60s").sum().alias("n_adverse_60s"),
            pl.col(f"_edge_markout_60s").drop_nulls().len().alias("n_adverse_base"),
            pl.col("exec_price").drop_nulls().len().alias("n_fill_px"),
            pl.col("exec_price").sum().alias("sum_fill_px"),
            pl.len().alias("n_rows"),
        ]
        regime_frames.append(marked.group_by(_MARKOUT_KEYS).agg(regime_aggs))

        # (2) maker fill outcome by the previous hour's imbalance quartile.
        filled = attach_imbalance(
            marked.filter(pl.col("role") == "maker"),
            imbalance,
            lag_buckets=1,
            bucket_s=DEFAULT_BUCKET_S,
        ).with_columns(
            pl.when(pl.col("imbalance").is_null())
            .then(pl.lit("unavailable", dtype=pl.Utf8))
            .when(pl.col("imbalance") <= quartile_edges["q0.25"])
            .then(pl.lit("q1_lowest", dtype=pl.Utf8))
            .when(pl.col("imbalance") <= quartile_edges["q0.5"])
            .then(pl.lit("q2", dtype=pl.Utf8))
            .when(pl.col("imbalance") <= quartile_edges["q0.75"])
            .then(pl.lit("q3", dtype=pl.Utf8))
            .otherwise(pl.lit("q4_highest", dtype=pl.Utf8))
            .alias("imbalance_quartile")
        )
        quartile_frames.append(
            filled.group_by(["imbalance_quartile", "token_symbol"]).agg(
                pl.len().alias("n_fills"),
                pl.col("imbalance").drop_nulls().len().alias("n_imbalance"),
                pl.col("imbalance").sum().alias("sum_imbalance"),
                pl.col(f"markout_{SETTLEMENT_LABEL}").drop_nulls().len().alias("n_settled"),
                pl.col(f"_edge_markout_60s").drop_nulls().len().alias("ne_60s"),
                pl.col(f"_edge_markout_60s").sum().alias("se_60s"),
                pl.col(f"_edge_markout_3600s").drop_nulls().len().alias("ne_1h"),
                pl.col(f"_edge_markout_3600s").sum().alias("se_1h"),
                pl.col(f"_edge_markout_{SETTLEMENT_LABEL}")
                .drop_nulls()
                .len()
                .alias("ne_settlement"),
                pl.col(f"_edge_markout_{SETTLEMENT_LABEL}")
                .sum()
                .alias("se_settlement"),
                pl.col("exec_price").drop_nulls().len().alias("n_fill_px"),
                pl.col("exec_price").sum().alias("sum_fill_px"),
            )
        )
        log(f"pass B partition {partitions}: {part.height:,} rows (rss {rss_mb():.0f} MB)")

    regime_merged = pl.concat(regime_frames, how="vertical").group_by(_MARKOUT_KEYS).agg(
        pl.col("n_rows").sum().alias("n_rows"),
        pl.col("n_adverse_60s").sum().alias("n_adverse_60s"),
        pl.col("n_adverse_base").sum().alias("n_adverse_base"),
        pl.col("n_fill_px").sum().alias("n_fill_px"),
        pl.col("sum_fill_px").sum().alias("sum_fill_px"),
        *[
            expression
            for label in labels
            for expression in (
                pl.col(f"n_{label}").sum().alias(f"n_{label}"),
                _mean(f"sum_{label}", f"n_{label}").alias(f"mean_{label}"),
                pl.col(f"ne_{label}").sum().alias(f"ne_{label}"),
                _mean(f"se_{label}", f"ne_{label}").alias(f"mean_edge_{label}"),
            )
        ],
    )
    regime = regime_merged.with_columns(
        pl.when(pl.col("n_adverse_base") > 0)
        .then(pl.col("n_adverse_60s") / pl.col("n_adverse_base"))
        .otherwise(None)
        .alias("adverse_fraction_60s"),
        pl.when(pl.col("n_fill_px") > 0)
        .then(pl.col("sum_fill_px") / pl.col("n_fill_px"))
        .otherwise(None)
        .alias("mean_fill_price"),
    ).sort(_MARKOUT_KEYS)

    quartiles = (
        pl.concat(quartile_frames, how="vertical")
        .group_by(["imbalance_quartile", "token_symbol"])
        .agg(
            pl.col("n_fills").sum().alias("n_fills"),
            pl.col("n_settled").sum().alias("n_settled"),
            _mean("sum_imbalance", "n_imbalance").alias("mean_lagged_imbalance"),
            _mean("se_60s", "ne_60s").alias("mean_edge_60s"),
            _mean("se_1h", "ne_1h").alias("mean_edge_1h"),
            _mean("se_settlement", "ne_settlement").alias("mean_edge_settlement"),
            _mean("sum_fill_px", "n_fill_px").alias("mean_fill_price"),
        )
        .sort("imbalance_quartile", "token_symbol")
    )
    return {
        "regime": regime,
        "quartile": quartiles,
        "stats": {
            "rows": rows,
            "partitions": partitions,
            "condition_order_monotonic": monotonic,
            "mean_rows_per_partition": round(rows / partitions, 1) if partitions else None,
        },
        "labels": labels,
    }


# ---------------------------------------------------------------------------
# Book coverage
# ---------------------------------------------------------------------------


def book_coverage_summary(tape: Path, instrument_index: Path) -> dict[str, Any]:
    import duckdb

    books = config.BOOKS_DIR
    summary: dict[str, Any] = {
        "path": str(books),
        "available": books.exists(),
        "months": [],
        "gaps": [],
        "snapshots": None,
        "distinct_conditions": None,
        "api_check": {},
    }
    if not books.exists():
        return summary

    con = duckdb.connect()
    con.execute("SET memory_limit='2GB'")
    scratch = config.VAR_DIR / "cache" / "duck_microstructure"
    scratch.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{scratch}'")
    try:
        glob = str(books / "year_month=*/league=*/data_*.parquet")
        monthly = con.execute(
            """
            SELECT year_month,
                   count(*) AS snapshots,
                   count(DISTINCT condition_id) AS conditions,
                   count(DISTINCT league) AS leagues,
                   sum(CASE WHEN side = 'token1' THEN 1 ELSE 0 END) AS yes_snapshots,
                   sum(CASE WHEN side = 'token2' THEN 1 ELSE 0 END) AS no_snapshots,
                   sum(CASE WHEN best_bid IS NULL THEN 1 ELSE 0 END) AS missing_best_bid,
                   sum(CASE WHEN best_ask IS NULL THEN 1 ELSE 0 END) AS missing_best_ask,
                   min(timestamp_ms) AS first_ms,
                   max(timestamp_ms) AS last_ms
            FROM read_parquet(?)
            GROUP BY 1 ORDER BY 1
            """,
            [glob],
        ).fetchdf()
        for row in monthly.itertuples(index=False):
            summary["months"].append(
                {
                    "year_month": row.year_month,
                    "snapshots": int(row.snapshots),
                    "conditions": int(row.conditions),
                    "leagues": int(row.leagues),
                    "yes_token_snapshots": int(row.yes_snapshots),
                    "no_token_snapshots": int(row.no_snapshots),
                    "missing_best_bid": int(row.missing_best_bid),
                    "missing_best_ask": int(row.missing_best_ask),
                    "first_utc": iso(int(row.first_ms) // 1000),
                    "last_utc": iso(int(row.last_ms) // 1000),
                }
            )
        summary["snapshots"] = int(monthly["snapshots"].sum())
        book_conditions = con.execute(
            "SELECT DISTINCT condition_id FROM read_parquet(?)", [glob]
        ).fetchdf()
        summary["distinct_conditions"] = int(len(book_conditions))
        covered = set(book_conditions["condition_id"].tolist())

        tape_months = con.execute(
            """
            SELECT strftime(to_timestamp(timestamp), '%Y-%m') AS year_month,
                   count(DISTINCT condition_id) AS conditions,
                   count(*) AS rows
            FROM read_parquet(?)
            GROUP BY 1 ORDER BY 1
            """,
            [str(tape)],
        ).fetchdf()
        tape_conditions = con.execute(
            "SELECT DISTINCT condition_id FROM read_parquet(?)",
            [str(tape)],
        ).fetchdf()["condition_id"].tolist()
        covered_in_tape = [c for c in tape_conditions if c in covered]
        summary["tape_months"] = [
            {
                "year_month": row.year_month,
                "conditions": int(row.conditions),
                "rows": int(row.rows),
            }
            for row in tape_months.itertuples(index=False)
        ]
        summary["tape_distinct_conditions"] = len(tape_conditions)
        summary["tape_conditions_with_book"] = len(covered_in_tape)
        summary["tape_condition_book_share"] = (
            round(len(covered_in_tape) / len(tape_conditions), 6)
            if tape_conditions
            else None
        )
        present = {row["year_month"] for row in summary["months"]}
        covered_rows = sum(
            row["rows"] for row in summary["tape_months"] if row["year_month"] in present
        )
        total_rows = sum(row["rows"] for row in summary["tape_months"])
        summary["tape_rows_in_book_months"] = covered_rows
        summary["tape_row_book_share"] = (
            round(covered_rows / total_rows, 6) if total_rows else None
        )
        summary["gaps"] = [
            row["year_month"]
            for row in summary["tape_months"]
            if row["year_month"] not in present
        ]
    finally:
        con.close()

    summary["api_check"] = _book_coverage_api_check(instrument_index)
    return summary


def _book_coverage_api_check(index: Path, per_stratum: int = 2) -> dict[str, Any]:
    """Call ``books.book_coverage`` on a few instruments (read-only).

    Two instruments are sampled from a month the cache covers (2026-03) and two
    from a month it does not (2026-06), so both branches of the API are
    exercised on real data.
    """
    import duckdb

    from backend.data import books as books_module

    if not index.exists():
        return {"available": False, "reason": f"instrument index absent: {index}"}
    strata = ("2026-03-01", "2026-04-01", "2026-06-01", "2026-07-01")
    con = duckdb.connect()
    try:
        rows: list[tuple[Any, ...]] = []
        for at in (0, 2):
            rows.extend(
                con.execute(
                    """
                    SELECT instrument_id, condition_id, token_symbol, token_index, league,
                           match_key, event_date
                    FROM read_parquet(?)
                    WHERE event_date >= CAST(? AS DATE) AND event_date < CAST(? AS DATE)
                    ORDER BY instrument_id
                    LIMIT ?
                    """,
                    [str(index), strata[at], strata[at + 1], per_stratum],
                ).fetchall()
            )
    finally:
        con.close()
    lookup = {
        row[0]: {
            "instrument_id": row[0],
            "condition_id": row[1],
            "token_symbol": row[2],
            "token_index": int(row[3] or 0),
            "league": row[4],
            "match_key": row[5],
            "event_date": row[6],
        }
        for row in rows
    }
    original = books_module._row_for
    books_module._row_for = lambda instrument_id: lookup.get(instrument_id)
    results: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        for instrument_id in lookup:
            result = books_module.book_coverage(instrument_id)
            results.append(
                {
                    "instrument_id": instrument_id,
                    "has_coverage": result.get("has_coverage"),
                    "reason": result.get("reason"),
                    "window": result.get("window"),
                }
            )
    finally:
        books_module._row_for = original
    return {
        "available": True,
        "sampled": len(results),
        "has_coverage": sum(1 for row in results if row["has_coverage"]),
        "elapsed_s": round(time.monotonic() - started, 2),
        "results": results,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _jsonable(frame: pl.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if limit is not None:
        frame = frame.head(limit)
    return json.loads(frame.write_json())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tape", type=Path, default=config.TRADER_TAPE_EVENTS_PATH)
    parser.add_argument("--out", type=Path, default=config.FACTORS_DIR / "trader_microstructure.json")
    parser.add_argument("--partition-rows", type=int, default=PARTITION_ROWS)
    parser.add_argument(
        "--instrument-index",
        type=Path,
        default=config.VAR_DIR / "instruments" / "instruments.parquet",
        help="read-only instrument index used for the book_coverage() API sample",
    )
    parser.add_argument(
        "--skip-books",
        action="store_true",
        help="skip the L2 book-coverage scan (smoke tests)",
    )
    args = parser.parse_args(argv)

    tape: Path = args.tape
    if not tape.exists():
        parser.error(f"trader tape not found: {tape}")
    meta_path = tape.with_name(tape.name.replace(".parquet", ".meta.json"))
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    ensure_dirs()
    args.out.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "builder_version": BUILDER_VERSION,
        "generated_at_utc": iso(int(time.time())),
        "data_version": meta.get("data_version"),
        "paths": {
            "tape": str(tape),
            "tape_meta": str(meta_path) if meta_path.exists() else None,
            "books_dir": str(config.BOOKS_DIR),
            "artifact": str(args.out),
        },
        "tape_rows": tape_row_count(tape),
        "tape_meta_rows": meta.get("row_count"),
        "price_band_edges": list(PRICE_BAND_EDGES),
        "markout_windows_s": list(MARKOUT_WINDOWS_S),
        "imbalance_bucket_s": DEFAULT_BUCKET_S,
        "partition_rows": args.partition_rows,
    }
    log(f"tape={tape} rows={payload['tape_rows']:,} data_version={payload['data_version']}")

    roi, alt_roi, bands, imbalance, pass_a_stats = pass_a(tape)
    payload["pass_a"] = pass_a_stats
    payload["regime_roi"] = _jsonable(roi)
    payload["regime_roi_alt_band"] = {
        "band_edges": list(ALT_BAND_EDGES),
        "band_label": "(0.35,0.65]",
        "rows": _jsonable(alt_roi),
    }
    payload["price_band_reconciliation"] = _jsonable(bands)

    quantiles = imbalance_quantiles(imbalance, q=(0.25, 0.5, 0.75))
    if len(quantiles) < 3:
        raise SystemExit(f"imbalance series too small for quartiles: {quantiles}")
    payload["imbalance"] = {
        "buckets": imbalance.height,
        "non_null_buckets": imbalance["imbalance"].drop_nulls().len(),
        "quantiles": quantiles,
        "conditions": imbalance["condition_id"].n_unique(),
        "mean": float(imbalance["imbalance"].mean()),
        "share_all_yes_buys": round(
            float((imbalance["imbalance"] >= 0.999999).sum()) / imbalance.height, 6
        ),
        "share_all_no_buys": round(
            float((imbalance["imbalance"] <= -0.999999).sum()) / imbalance.height, 6
        ),
    }

    markouts = pass_b(tape, imbalance, quantiles, args.partition_rows)
    payload["pass_b"] = markouts["stats"]
    payload["markout_regime"] = _jsonable(markouts["regime"])
    payload["maker_outcome_by_imbalance_quartile"] = _jsonable(markouts["quartile"])

    payload["book_coverage"] = (
        book_coverage_summary(tape, args.instrument_index)
        if not args.skip_books
        else {"skipped": True}
    )

    payload["measurements"] = {"peak_rss_mb": rss_mb(), "elapsed_s": round(time.monotonic() - _STARTED, 1)}
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n")
    log(f"wrote {args.out} ({args.out.stat().st_size / 1e6:.2f} MB) peak_rss={rss_mb():.0f} MB")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
