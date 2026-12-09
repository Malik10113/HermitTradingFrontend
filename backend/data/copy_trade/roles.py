"""Maker/taker markout split for the copied wallets' fills.

Pure functions only: no I/O, no clock, no network.  The feedback loop that
produced this module is frozen in
``docs/COPY_TRADE_ROLE_SPLIT_PREREGISTRATION_2026-12-09.md``; every parameter
below is a literal of that document and the runner records the document's
SHA-256 next to the numbers it produces.

Definitions (preregistration §"Frozen parameters"):

* a fill is one BUY leg of the tape, so every market fill appears once and
  carries the buyer's ``role``;
* ``m`` is the last traded price of the fill's token;
* ``m(t)`` is the first print strictly after the fill, ``m(t + h)`` is the last
  print at or before ``t + h``, and a markout is ``null`` when no print exists
  at or before the horizon;
* a markout is signed by the trade direction and expressed in basis points of
  the fill price: ``10_000 * signed_move / fill_price``;
* cells hold notional-weighted means and medians, and a cell below the minimum
  fill count is reported as ``null`` rather than estimated;
* intervals are a stationary block bootstrap (mean block length 20 fills) of
  the weighted mean.

The tape's BUY legs are a complete print series for every token, so the frame
handed to :func:`markout_table` doubles as the source of ``m``.  That keeps the
function pure while still measuring the move against *all* subsequent market
prints, not only the cohort's own fills: a fill's own row is at exactly ``t``
and is excluded by the strictly-after join.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

import numpy as np
import polars as pl

#: Frozen horizon ladder, in seconds.  The preregistration also names a 0 s
#: row; a markout at 0 s is undefined by its own definition (``m(t)`` is the
#: first print *strictly after* the fill, so no print at or before ``t`` can
#: exist), so the ladder starts at 5 s and the limitation is recorded in the
#: artifact.
HORIZONS: Final[tuple[int, ...]] = (5, 15, 30, 60, 300)

#: A cell is reported only with at least this many fills.
MIN_CELL_FILLS: Final[int] = 200

#: Bootstrap defaults, frozen by the preregistration.
BOOTSTRAP_BLOCK: Final[int] = 20
BOOTSTRAP_RESAMPLES: Final[int] = 2_000
BOOTSTRAP_SEED: Final[int] = 20261209
BOOTSTRAP_LEVEL: Final[float] = 0.95

TOKEN_KEYS: Final[tuple[str, str]] = ("condition_id", "token_symbol")
REQUIRED_FILL_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "role",
    "condition_id",
    "token_symbol",
    "timestamp",
    "exec_price",
    "cost_usd",
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _require_columns(frame: pl.DataFrame, columns: Sequence[str]) -> None:
    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise ValueError(f"missing columns: {', '.join(sorted(missing))}")


def _prepare(frame: pl.DataFrame) -> pl.DataFrame:
    """Validate the fill frame and normalise the timestamp to integer seconds."""

    _require_columns(frame, REQUIRED_FILL_COLUMNS)
    timestamp = frame.schema["timestamp"]
    if timestamp.is_float() or timestamp == pl.Boolean:
        raise ValueError("timestamp must be an integer epoch in seconds, not a float")
    return frame.with_columns(pl.col("timestamp").cast(pl.Int64))


def _clean(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return round(number, 6)


def weighted_stats(
    values: Sequence[float], weights: Sequence[float]
) -> tuple[float | None, float | None, int]:
    """Notional-weighted mean and median, plus the number of usable rows.

    ``values`` and ``weights`` must be aligned.  Non-finite values or weights
    and non-positive weights cannot enter a notional-weighted statistic, so
    they are dropped; the returned count is the number of rows that survived.
    """

    x = np.asarray(values, dtype=float)
    w = np.asarray(weights, dtype=float)
    if x.shape != w.shape:
        raise ValueError("values and weights must have the same length")
    keep = np.isfinite(x) & np.isfinite(w) & (w > 0.0)
    x = x[keep]
    w = w[keep]
    if x.size == 0:
        return None, None, 0
    mean = float(np.dot(x, w) / np.sum(w))
    order = np.argsort(x, kind="stable")
    ordered = x[order]
    cumulative = np.cumsum(w[order])
    half = 0.5 * float(cumulative[-1])
    index = int(np.searchsorted(cumulative, half, side="left"))
    index = min(index, ordered.size - 1)
    return _clean(mean), _clean(float(ordered[index])), int(x.size)


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def _bootstrap_means(
    values: np.ndarray,
    weights: np.ndarray,
    *,
    block: int,
    resamples: int,
    seed: int,
) -> np.ndarray:
    """Stationary (Politis-Romano) bootstrap of a weighted mean.

    A resample is built from geometrically long circular blocks of the fill
    sequence; block starts are uniform.  Block sums come from prefix sums over
    the doubled sequence, so the cost is ``resamples * n / block`` rather than
    ``resamples * n``: a million-fill cell stays a few seconds, not minutes.
    """

    n = int(values.size)
    if block < 1:
        raise ValueError("block must be >= 1")
    if n < block:
        raise ValueError("need at least block values to bootstrap")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")

    rng = np.random.default_rng(seed)
    probability = 1.0 / float(block)
    weighted = values * weights
    prefix_value = np.concatenate(([0.0], np.cumsum(np.concatenate((weighted, weighted)))))
    prefix_weight = np.concatenate(([0.0], np.cumsum(np.concatenate((weights, weights)))))

    # A resample needs about n/block blocks; the cap is generous so that the
    # geometric tail cannot silently shorten a resample to nothing.
    max_blocks = int(math.ceil(n / float(block) * 1.5)) + 52
    means = np.empty(resamples, dtype=float)
    chunk = 64
    for start in range(0, resamples, chunk):
        size = min(chunk, resamples - start)
        starts = rng.integers(0, n, size=(size, max_blocks))
        lengths = rng.geometric(probability, size=(size, max_blocks))
        offsets = np.cumsum(lengths, axis=1) - lengths
        inside = offsets < n
        taken = np.where(inside, np.minimum(lengths, n - offsets), 0)
        ends = starts + taken
        numerator = np.sum(
            np.where(inside, prefix_value[ends] - prefix_value[starts], 0.0), axis=1
        )
        denominator = np.sum(
            np.where(inside, prefix_weight[ends] - prefix_weight[starts], 0.0), axis=1
        )
        means[start : start + size] = numerator / denominator
    return means


def bootstrap_interval(
    values: Sequence[float],
    *,
    block: int = BOOTSTRAP_BLOCK,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    level: float = BOOTSTRAP_LEVEL,
) -> tuple[float, float]:
    """Seeded stationary-block-bootstrap percentile interval of the mean."""

    if not 0.0 < level < 1.0:
        raise ValueError("level must be in (0, 1)")
    array = np.asarray(list(values), dtype=float)
    if array.size and not np.all(np.isfinite(array)):
        raise ValueError("bootstrap values must be finite")
    weights = np.ones(array.size, dtype=float)
    means = _bootstrap_means(
        array, weights, block=block, resamples=resamples, seed=seed
    )
    alpha = 0.5 * (1.0 - level)
    low, high = np.quantile(means, [alpha, 1.0 - alpha])
    return float(low), float(high)


# ---------------------------------------------------------------------------
# Markouts
# ---------------------------------------------------------------------------


def _empty_markouts(fills: pl.DataFrame) -> pl.DataFrame:
    return fills.with_columns(
        [pl.lit(None, dtype=pl.Float64).alias(f"mark_{h}") for h in HORIZONS]
        + [pl.lit(None, dtype=pl.Float64).alias(f"markout_bp_{h}") for h in HORIZONS]
    )


def markout_table(fills: pl.DataFrame) -> pl.DataFrame:
    """Add ``mark_{h}`` (price units) and ``markout_bp_{h}`` to every fill.

    ``fills`` is a one-row-per-fill frame whose own rows are the token print
    series (the tape's BUY legs).  Row order is preserved.
    """

    frame = _prepare(fills)
    if frame.height == 0:
        return _empty_markouts(frame)

    keys = list(TOKEN_KEYS)
    prints = (
        frame.select(keys + ["timestamp", "exec_price"])
        .drop_nulls()
        .rename({"timestamp": "print_ts", "exec_price": "print_px"})
        .sort(["print_ts", *keys])
    )
    base = frame.with_row_index("_row")
    direction = (
        pl.when(pl.col("side") == "SELL").then(-1.0).otherwise(1.0)
        if "side" in frame.columns
        else pl.lit(1.0)
    )

    # m(t): the first print strictly after the fill.  ``timestamp`` is an
    # integer second, so probing at ``t + 1`` with a forward join is exactly
    # "ts > t" and keeps the fill's own print (and same-second prints) out.
    forward = (
        base.select("_row", "timestamp", *keys)
        .with_columns((pl.col("timestamp") + 1).alias("_probe"))
        .sort(["_probe", *keys])
        .join_asof(
            prints,
            left_on="_probe",
            right_on="print_ts",
            by=keys,
            strategy="forward",
            check_sortedness=False,
        )
        .select(
            "_row",
            pl.col("print_ts").alias("_m0_ts"),
            pl.col("print_px").alias("_m0_px"),
        )
    )
    table = base.join(forward, on="_row", how="left")

    for horizon in HORIZONS:
        probe = (
            base.select("_row", "timestamp", *keys)
            .with_columns((pl.col("timestamp") + horizon).alias("_probe"))
            .sort(["_probe", *keys])
            .join_asof(
                prints,
                left_on="_probe",
                right_on="print_ts",
                by=keys,
                strategy="backward",
                check_sortedness=False,
            )
            .select(
                "_row",
                pl.col("print_px").alias("_px_h"),
            )
        )
        table = table.join(probe, on="_row", how="left")
        reachable = pl.col("_m0_ts").is_not_null() & (
            pl.col("_m0_ts") <= pl.col("timestamp") + horizon
        )
        table = table.with_columns(
            pl.when(reachable)
            .then((pl.col("_px_h") - pl.col("_m0_px")) * direction)
            .otherwise(None)
            .cast(pl.Float64)
            .alias(f"mark_{horizon}")
        ).with_columns(
            pl.when(pl.col("exec_price") > 0)
            .then(10_000.0 * pl.col(f"mark_{horizon}") / pl.col("exec_price"))
            .otherwise(None)
            .alias(f"markout_bp_{horizon}")
        )
        table = table.drop("_px_h")

    return table.sort("_row").drop("_row", "_m0_ts", "_m0_px")


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------


def _role_block(fills: pl.DataFrame, *, bootstrapped: bool) -> dict[str, Any]:
    block: dict[str, Any] = {}
    for horizon in HORIZONS:
        column = f"markout_bp_{horizon}"
        values: list[float] = []
        weights: list[float] = []
        if column in fills.columns and fills.height:
            aligned = fills.select(
                pl.col(column).cast(pl.Float64), pl.col("cost_usd").cast(pl.Float64)
            )
            for value, weight in zip(aligned[column], aligned["cost_usd"]):
                values.append(float(value) if value is not None else math.nan)
                weights.append(float(weight) if weight is not None else math.nan)
        mean, median, n = weighted_stats(values, weights)
        cell: dict[str, Any] = {
            "n": n,
            "weighted_mean_bp": mean,
            "median_bp": median,
            "ci_lo": None,
            "ci_hi": None,
            "reported": bool(n >= MIN_CELL_FILLS),
        }
        if n < MIN_CELL_FILLS:
            cell["weighted_mean_bp"] = None
            cell["median_bp"] = None
        elif bootstrapped:
            usable = np.array(
                [
                    (v, w)
                    for v, w in zip(values, weights)
                    if math.isfinite(v) and math.isfinite(w) and w > 0.0
                ],
                dtype=float,
            )
            # The point estimate is notional-weighted, so the interval is a
            # bootstrap of that same weighted mean (``bootstrap_interval`` is
            # its unit-weight special case).
            weighted = _bootstrap_means(
                usable[:, 0],
                usable[:, 1],
                block=BOOTSTRAP_BLOCK,
                resamples=BOOTSTRAP_RESAMPLES,
                seed=BOOTSTRAP_SEED,
            )
            cell["ci_lo"] = _clean(float(np.quantile(weighted, 0.025)))
            cell["ci_hi"] = _clean(float(np.quantile(weighted, 0.975)))
        block[str(horizon)] = cell
    return block


def role_summary(fills: pl.DataFrame, *, cohort: str) -> dict[str, Any]:
    """Per-role, per-horizon markout summary for one cohort's fills."""

    frame = _prepare(fills)
    total = int(frame.height)
    if total:
        counts = dict(
            frame.group_by("role").len().iter_rows()
        )
    else:
        counts = {}
    maker = int(counts.get("maker", 0))
    taker = int(counts.get("taker", 0))
    summary: dict[str, Any] = {
        "cohort": cohort,
        "wallets": int(frame["wallet"].n_unique()) if total else 0,
        "fills": total,
        "maker_fills": maker,
        "taker_fills": taker,
        "maker_share": _clean(maker / total) if total else None,
        "markout_by_role": {},
    }
    for role in ("maker", "taker"):
        subset = frame.filter(pl.col("role") == role)
        summary["markout_by_role"][role] = _role_block(
            subset, bootstrapped=True
        )
    return summary


def branch_verdict(summary_a: Mapping[str, Any]) -> str:
    """Preregistered branch rule, read from cohort A's 30 s cells.

    ``taker`` when the taker 30 s markout is positive with an interval
    excluding zero and is at least half the maker's; ``maker`` when the maker
    qualifies and the taker does not, or is less than half; ``neither``
    otherwise.  A tie (both qualify, taker at least half the maker) resolves to
    ``taker``, the branch the existing engine already simulates.
    """

    roles = summary_a.get("markout_by_role", {})
    taker = roles.get("taker", {}).get("30", {})
    maker = roles.get("maker", {}).get("30", {})

    def qualifies(cell: Mapping[str, Any]) -> bool:
        mean = cell.get("weighted_mean_bp")
        low = cell.get("ci_lo")
        return mean is not None and low is not None and mean > 0.0 and low > 0.0

    taker_mean = taker.get("weighted_mean_bp")
    maker_mean = maker.get("weighted_mean_bp")
    taker_qualifies = qualifies(taker)
    maker_qualifies = qualifies(maker)

    if taker_qualifies:
        if maker_mean is not None and taker_mean is not None:
            if taker_mean >= 0.5 * maker_mean:
                return "taker"
            if maker_qualifies:
                return "maker"
        else:
            return "taker"
    if maker_qualifies and taker_mean is not None and maker_mean is not None:
        if not taker_qualifies or taker_mean < 0.5 * maker_mean:
            return "maker"
    return "neither"
