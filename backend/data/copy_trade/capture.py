"""Capture curve: how much of a signal's move survives an execution delay.

Pure functions only: no I/O, no clock, no network.  The definition is frozen in
``docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md`` and the runner
records that document's SHA-256 next to the numbers.

Definitions (pre-registration §"Definition (frozen)"), all in basis points of
the zero-delay entry ``vwap_0s``:

* ``raw(t, h)     = m(t + h) - fill(t + 0)``
* ``capture(t, d) = m(t + h) - fill(t + d)``
* ``ratio(d, h)   = sum(capture) / sum(raw)`` — a ratio of means (the row count
  is identical in numerator and denominator), reported only when the mean raw
  move is strictly positive and the cell holds at least
  :data:`MIN_CELL_SIGNALS` signals;

with ``fill(t + d)`` the panel's ``vwap_<d>s`` print walk and ``m`` the panel's
``mark_<h>s`` last-traded price.  A row is usable only when ``vwap_0s``,
``vwap_<d>s`` and ``mark_<h>s`` are all present and strictly positive.  A ratio
above one is a legitimate measurement (a delay that enters at a better price
than the zero-delay walk) and is never clipped.

Cohort is not a panel column: the caller tags every row with the cohort it
belongs to (the runner joins the wallet sets in) and this module only groups by
that tag.  Intervals are a seeded stationary block bootstrap over the signal
pairs, 2,000 resamples and mean block length 20 signals, exactly as the
pre-registration fixes them.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Final

import numpy as np
import polars as pl

#: Frozen delay ladder, in seconds.  ``d = 1`` is excluded by the
#: pre-registration because the tape is whole-second and equals ``d = 0``.
DELAYS: Final[tuple[int, ...]] = (0, 5, 15, 30)

#: Frozen horizon ladder, in seconds.  Only ``h > d`` pairs are measured.
HORIZONS: Final[tuple[int, ...]] = (5, 15, 30, 60, 300)

#: A cell below this signal count is ``null``, never estimated.
MIN_CELL_SIGNALS: Final[int] = 200

#: Label for the chosen delay's interval: computed on the sample that chose it
#: (max lower bound), so it is selection-biased upwards (audit A9).
CI_SELECTION: Final[str] = "in_sample_selected_max_ci_lo"

#: Bootstrap parameters fixed by the pre-registration.
BOOTSTRAP_BLOCK: Final[int] = 20
BOOTSTRAP_RESAMPLES: Final[int] = 2_000
BOOTSTRAP_SEED: Final[int] = 20261209
BOOTSTRAP_LEVEL: Final[float] = 0.95

#: ``price_band`` boundaries on the signal's ``exec_price``.
PRICE_BANDS: Final[tuple[str, ...]] = ("<0.2", "0.2-0.8", ">0.8")

#: Label used for the pooled row of a segmentation dimension.
ALL: Final[str] = "all"

CELL_SCHEMA: Final[dict[str, pl.DataType]] = {
    "cohort": pl.String,
    "role": pl.String,
    "month": pl.String,
    "league": pl.String,
    "price_band": pl.String,
    "delay": pl.Int64,
    "horizon": pl.Int64,
    "n": pl.Int64,
    "mean_raw_bp": pl.Float64,
    "mean_capture_bp": pl.Float64,
    "ratio": pl.Float64,
    "ci_lo": pl.Float64,
    "ci_hi": pl.Float64,
}

SEGMENT_COLUMNS: Final[tuple[str, ...]] = ("month", "league", "price_band")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_columns(frame: pl.DataFrame, columns: Sequence[str]) -> None:
    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise ValueError(f"missing columns: {', '.join(sorted(missing))}")


def _prepare(panel: pl.DataFrame, role: str | None) -> pl.DataFrame:
    """Validate the panel, derive ``month``/``price_band``, apply the role filter."""

    required = ["cohort", "role", "timestamp", "exec_price", "league", "wallet"]
    required += [f"vwap_{delay}s" for delay in DELAYS]
    required += [f"mark_{horizon}s" for horizon in HORIZONS]
    _require_columns(panel, required)

    timestamp = panel.schema["timestamp"]
    if timestamp.is_float() or timestamp == pl.Boolean:
        raise ValueError("timestamp must be an integer epoch in seconds, not a float")

    frame = panel.with_columns(
        pl.col("timestamp").cast(pl.Int64),
        pl.from_epoch(pl.col("timestamp").cast(pl.Int64), time_unit="s")
        .dt.strftime("%Y-%m")
        .alias("month"),
        pl.when(pl.col("exec_price") < 0.2)
        .then(pl.lit("<0.2"))
        .when(pl.col("exec_price") <= 0.8)
        .then(pl.lit("0.2-0.8"))
        .when(pl.col("exec_price") > 0.8)
        .then(pl.lit(">0.8"))
        .otherwise(None)
        .alias("price_band"),
    )
    if role is not None:
        if role not in ("maker", "taker"):
            raise ValueError("role must be 'maker', 'taker' or None")
        frame = frame.filter(pl.col("role") == role)
    return frame


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return round(number, 6)


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def bootstrap_ratio_interval(
    numerators: Sequence[float],
    denominators: Sequence[float],
    *,
    block: int = BOOTSTRAP_BLOCK,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    level: float = BOOTSTRAP_LEVEL,
) -> tuple[float, float]:
    """Seeded stationary-block-bootstrap percentile interval of ``sum/ sum``.

    ``numerators`` and ``denominators`` are the aligned per-signal capture and
    raw moves of one cell, in the pre-registration's basis points.  Every
    resample recomputes ``sum(capture) / sum(raw)`` over the resampled pairs;
    the returned bounds are the percentile interval.

    Block sums come from prefix sums over the doubled sequence, so the cost is
    ``resamples * n / block`` rather than ``resamples * n``: a million-signal
    cell stays seconds, not minutes.
    """

    if not 0.0 < level < 1.0:
        raise ValueError("level must be in (0, 1)")
    if block < 1:
        raise ValueError("block must be >= 1")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")

    capture = np.asarray(list(numerators), dtype=float)
    raw = np.asarray(list(denominators), dtype=float)
    if capture.shape != raw.shape:
        raise ValueError("numerators and denominators must have the same length")
    if capture.size and not (
        np.all(np.isfinite(capture)) and np.all(np.isfinite(raw))
    ):
        raise ValueError("bootstrap pairs must be finite")

    n = int(capture.size)
    if n < block:
        raise ValueError("need at least block pairs to bootstrap")

    rng = np.random.default_rng(seed)
    probability = 1.0 / float(block)
    prefix_capture = np.concatenate(
        ([0.0], np.cumsum(np.concatenate((capture, capture))))
    )
    prefix_raw = np.concatenate(([0.0], np.cumsum(np.concatenate((raw, raw)))))
    max_blocks = int(math.ceil(n / float(block) * 1.5)) + 52

    ratios = np.empty(resamples, dtype=float)
    chunk = 64
    with np.errstate(divide="ignore", invalid="ignore"):
        for start in range(0, resamples, chunk):
            size = min(chunk, resamples - start)
            starts = rng.integers(0, n, size=(size, max_blocks))
            lengths = rng.geometric(probability, size=(size, max_blocks))
            offsets = np.cumsum(lengths, axis=1) - lengths
            inside = offsets < n
            taken = np.where(inside, np.minimum(lengths, n - offsets), 0)
            ends = starts + taken
            total_capture = np.sum(
                np.where(
                    inside,
                    prefix_capture[ends] - prefix_capture[starts],
                    0.0,
                ),
                axis=1,
            )
            total_raw = np.sum(
                np.where(inside, prefix_raw[ends] - prefix_raw[starts], 0.0),
                axis=1,
            )
            ratios[start : start + size] = total_capture / total_raw

    finite = ratios[np.isfinite(ratios)]
    if finite.size == 0:
        return (float("nan"), float("nan"))
    alpha = 0.5 * (1.0 - level)
    low, high = np.quantile(finite, [alpha, 1.0 - alpha])
    return float(low), float(high)


# ---------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------


def _pair_frame(panel: pl.DataFrame, delay: int, horizon: int) -> pl.DataFrame:
    """Usable signals for one ``(delay, horizon)`` pair with both moves in bp."""

    entry = pl.col(f"vwap_{delay}s")
    mark = pl.col(f"mark_{horizon}s")
    base = pl.col("vwap_0s")
    usable = (
        (base > 0.0)
        & (entry > 0.0)
        & (mark > 0.0)
        & base.is_not_null()
        & entry.is_not_null()
        & mark.is_not_null()
    )
    return (
        panel.with_columns(
            (10_000.0 * (mark - base) / base).alias("raw_bp"),
            (10_000.0 * (mark - entry) / base).alias("capture_bp"),
        )
        .filter(usable)
        # Chronological within cohort/role, so bootstrap blocks stay time-local
        # for the pooled rows as well as for every segmented subgroup.
        .sort(["cohort", "role", "timestamp", *SEGMENT_COLUMNS])
    )


def _cell_rows(
    frame: pl.DataFrame,
    dimensions: Sequence[str],
    *,
    delay: int,
    horizon: int,
) -> list[dict[str, Any]]:
    """Compute one row per group of ``dimensions`` for one delay/horizon pair."""

    rows: list[dict[str, Any]] = []
    if frame.height == 0:
        return rows

    grouped = frame.group_by(list(dimensions), maintain_order=True).agg(
        pl.len().alias("n"),
        pl.col("raw_bp").alias("_raw"),
        pl.col("capture_bp").alias("_capture"),
    )
    for record in grouped.iter_rows(named=True):
        raw = np.asarray(record["_raw"], dtype=float)
        capture = np.asarray(record["_capture"], dtype=float)
        n = int(raw.size)
        mean_raw = float(raw.sum() / n) if n else None
        mean_capture = float(capture.sum() / n) if n else None

        reportable = (
            n >= MIN_CELL_SIGNALS
            and mean_raw is not None
            and math.isfinite(mean_raw)
            and mean_raw > 0.0
        )
        ratio: float | None = None
        ci_lo: float | None = None
        ci_hi: float | None = None
        if reportable:
            ratio = _round(float(capture.sum() / raw.sum()))
            low, high = bootstrap_ratio_interval(capture, raw)
            ci_lo, ci_hi = _round(low), _round(high)

        row: dict[str, Any] = {
            "cohort": record.get("cohort"),
            "role": record.get("role"),
            "month": record.get("month", ALL),
            "league": record.get("league", ALL),
            "price_band": record.get("price_band", ALL),
            "delay": int(delay),
            "horizon": int(horizon),
            "n": n,
            "mean_raw_bp": _round(mean_raw) if reportable else None,
            "mean_capture_bp": _round(mean_capture) if reportable else None,
            "ratio": ratio,
            "ci_lo": ci_lo,
            "ci_hi": ci_hi,
        }
        for dimension in SEGMENT_COLUMNS:
            if dimension not in dimensions:
                row[dimension] = ALL
        rows.append(row)
    return rows


def ratio_table(
    panel: pl.DataFrame,
    *,
    role: str | None = None,
) -> pl.DataFrame:
    """One row per ``(cohort, role, month, league, price_band, delay, horizon)``.

    ``panel`` must already carry the caller's ``cohort`` tag: this module never
    hard-codes a wallet set.  Segmented rows sit next to the pooled row of each
    segmentation dimension (``month == league == price_band == "all"``), which
    is the row :func:`choose_delay` reads.

    ``n`` is always the number of usable signals; the statistics are ``null``
    when ``n < 200``, when the mean raw move is not strictly positive, or when
    either mean is undefined.  Only ``h > d`` pairs appear.
    """

    frame = _prepare(panel, role)

    rows: list[dict[str, Any]] = []
    segmented = ("cohort", "role", *SEGMENT_COLUMNS)
    pooled = ("cohort", "role")
    for delay in DELAYS:
        for horizon in HORIZONS:
            if horizon <= delay:
                continue
            pairs = _pair_frame(frame, delay, horizon)
            rows.extend(
                _cell_rows(
                    pairs, segmented, delay=delay, horizon=horizon
                )
            )
            rows.extend(_cell_rows(pairs, pooled, delay=delay, horizon=horizon))

    table = pl.DataFrame(rows, schema=CELL_SCHEMA)
    if table.height == 0:
        return table
    return table.sort(
        ["cohort", "role", "month", "league", "price_band", "delay", "horizon"]
    )


# ---------------------------------------------------------------------------
# Choice
# ---------------------------------------------------------------------------


def choose_delay(
    table: pl.DataFrame,
    *,
    cohort: str,
    horizon: int = 30,
) -> dict[str, Any]:
    """The pre-registered execution delay for one cohort at one horizon.

    Reads the pooled rows (``month == league == price_band == "all"``) when the
    segmentation columns are present, so pass the table for a single role: the
    primary line is taker, the maker table is secondary.  The chosen delay is
    the one with the highest lower bootstrap bound; ties resolve to the smaller
    delay.  ``usable`` is true only when that bound is strictly above 0.5.

    The chosen row's interval is computed on the same sample that chose it, so
    it is selection-biased upwards (winner's curse); ``ci_selection`` labels it
    :data:`CI_SELECTION`.  The per-delay table carries no selection.
    """

    required = ["cohort", "delay", "horizon", "ratio", "ci_lo", "ci_hi"]
    _require_columns(table, required)

    subset = table.filter(
        (pl.col("cohort") == cohort) & (pl.col("horizon") == horizon)
    )
    for column in SEGMENT_COLUMNS:
        if column in subset.columns:
            subset = subset.filter(pl.col(column) == ALL)

    empty = {
        "cohort": cohort,
        "horizon_s": int(horizon),
        "chosen_delay_s": None,
        "ratio": None,
        "ci_lo": None,
        "ci_hi": None,
        "usable": False,
        "ci_selection": CI_SELECTION,
    }
    candidates = subset.filter(
        pl.col("ci_lo").is_not_null() & pl.col("ratio").is_not_null()
    )
    if candidates.height == 0:
        return empty
    if candidates["delay"].n_unique() != candidates.height:
        raise ValueError(
            "choose_delay needs one pooled row per delay; pass a single-role table"
        )

    ranked = candidates.sort(["ci_lo", "delay"], descending=[True, False])
    best = ranked.row(0, named=True)
    return {
        "cohort": cohort,
        "horizon_s": int(horizon),
        "chosen_delay_s": int(best["delay"]),
        "ratio": _round(best["ratio"]),
        "ci_lo": _round(best["ci_lo"]),
        "ci_hi": _round(best["ci_hi"]),
        "usable": bool(float(best["ci_lo"]) > 0.5),
        "ci_selection": CI_SELECTION,
    }
