"""Anticipation model: is a cohort taker fill predictable before it happens?

Holds the shared rules of the anticipation pre-registrations V2 (2026-12-10),
V3 (2026-12-11) and V4 (2026-12-13).  Which registration governs a run, and its
positives floor, schema and default outputs, is decided by the pinned registry
in ``scripts/copy_trade_anticipate.py``; this module takes the floor as an
argument and never reads a registration file.

The question is narrow: given only public state that existed *before* the
prediction instant, can a model rank a cohort A taker fill above a
same-token bucket where no cohort fill occurred?  A positive answer is a
ranking result, **not** a profitability claim: case-control sampling makes the
absolute probabilities meaningless, and no cost is modelled here.

The module is pure: no I/O, no clock, no randomness beyond the seeded sampler.
The caller reads the frozen event panel and the tape's print series, and the
runner records the pre-registration's SHA-256.

Feature contract (all computable at the prediction instant):

``trail_flow_60s`` / ``trail_flow_300s``
    Cohort signed notional on the token, USD.  The panel holds BUY fills only,
    so every priced cohort fill contributes ``+cost_usd``.  A null ``cost_usd``
    is excluded from the sum; a window with no priced fill is ``null``.
``secs_since_cohort_fill``
    Seconds since the last cohort fill on the token, ``null`` before the first.
``fills_60s``
    Cohort fill count on the token in the trailing 60 s.
``price``
    Last print at or before the instant.
``price_delta_60s``
    Last print minus the last print at least 60 s earlier, ``null`` if none.
``phase_code``
    Stable mapping of the observed lifecycle phase at the instant.
``time_to_kickoff_s``
    Kickoff wallclock minus the instant, ``null`` when kickoff is unknown.
``spread_proxy``
    Absolute difference of the token's last two distinct print prices divided
    by the last print, ``null`` with fewer than two distinct prices.
``maker_share_token_30m``
    Cohort maker notional over cohort notional on the token, trailing 30 min.

"Strictly before the instant" is enforced at whole-second resolution: a print
or fill counts only when its timestamp is ``<= instant - 1``.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

import numpy as np
import polars as pl

from backend.data.copy_trade.months import epoch_to_month_expr

FEATURES: tuple[str, ...] = (
    "trail_flow_60s",
    "trail_flow_300s",
    "secs_since_cohort_fill",
    "fills_60s",
    "price",
    "price_delta_60s",
    "phase_code",
    "time_to_kickoff_s",
    "spread_proxy",
    "maker_share_token_30m",
)

#: Stable ``phase`` -> integer mapping.  ``settled`` is reserved for a future
#: panel version; the current event panel emits ``unknown`` / ``pre_match`` /
#: ``in_play`` / ``post_match``.
PHASE_CODES: Final[dict[str, int]] = {
    "unknown": 0,
    "pre_match": 1,
    "in_play": 2,
    "post_match": 3,
    "settled": 4,
}

#: Columns the sampler needs from the panel subset it is given.
FILL_COLUMNS: Final[tuple[str, ...]] = (
    "token_id",
    "timestamp",
    "role",
    "cost_usd",
    "phase",
    "time_to_kickoff_s",
)

#: Columns the sampler needs from the print series.  ``kickoff_ts`` and
#: ``end_ts`` are optional; without them the kickoff anchor is derived from the
#: fills' own ``time_to_kickoff_s`` and the phase is ``in_play`` after kickoff.
PRICE_COLUMNS: Final[tuple[str, ...]] = ("token_id", "timestamp", "price")

HORIZON_COLUMNS: Final[tuple[int, ...]] = (60, 300, 1_800)

MONTHS_DEFAULT: Final[int] = 6
#: Positives floor of V2 and V3.  V4 sets 200 through its registry entry, and
#: the runner always passes ``min_positives`` explicitly.
MIN_POSITIVES_DEFAULT: Final[int] = 2_000
SEED_DEFAULT: Final[int] = 20261209
NEGATIVES_DEFAULT: Final[int] = 4
LEAD_SECONDS_DEFAULT: Final[int] = 5
EXCLUSION_SECONDS: Final[int] = 60

#: Acceptance thresholds fixed by the pre-registration.
AUC_ACCEPT: Final[float] = 0.60
AUC_MONTH: Final[float] = 0.55
AUC_MONTHS_REQUIRED: Final[int] = 4


# ---------------------------------------------------------------------------
# Small numerical helpers
# ---------------------------------------------------------------------------


def _sigmoid(z: np.ndarray) -> np.ndarray:
    out = np.empty_like(z, dtype=float)
    positive = z >= 0
    out[positive] = 1.0 / (1.0 + np.exp(-z[positive]))
    exp_z = np.exp(z[~positive])
    out[~positive] = exp_z / (1.0 + exp_z)
    return out


def _auc(y: np.ndarray, score: np.ndarray) -> float | None:
    """Rank-based AUC (Mann-Whitney) with average ranks for ties."""

    y = np.asarray(y).astype(bool)
    score = np.asarray(score, dtype=float)
    n = score.size
    positives = int(y.sum())
    negatives = n - positives
    if positives == 0 or negatives == 0:
        return None

    order = np.argsort(score, kind="mergesort")
    sorted_score = score[order]
    sorted_y = y[order]
    _, inverse, counts = np.unique(
        sorted_score, return_inverse=True, return_counts=True
    )
    ends = np.cumsum(counts)
    starts = ends - counts
    average_rank = (starts + 1 + ends) / 2.0
    ranks = average_rank[inverse]
    rank_sum = float(ranks[sorted_y].sum())
    return (rank_sum - positives * (positives + 1) / 2.0) / (
        positives * negatives
    )


# ---------------------------------------------------------------------------
# Sampler
# ---------------------------------------------------------------------------


def _empty_dataset() -> pl.DataFrame:
    schema: dict[str, pl.DataType] = {
        "label": pl.Int8,
        "month": pl.String,
        "token_id": pl.Int64,
        "timestamp": pl.Int64,
    }
    schema.update({feature: pl.Float64 for feature in FEATURES})
    return pl.DataFrame(schema=schema)


def _month_expr(column: str = "timestamp") -> pl.Expr:
    return epoch_to_month_expr(pl.col(column))


def _normalise_fills(fills: pl.DataFrame, *, keep_wallet: bool = False) -> pl.DataFrame:
    missing = [
        name
        for name in ("token_id", "timestamp", "role")
        if name not in fills.columns
    ]
    if keep_wallet and "wallet" not in fills.columns:
        missing.append("wallet")
    if missing:
        raise ValueError(f"fills is missing required column(s): {', '.join(missing)}")

    # A null ``cost_usd`` stays null: it is excluded from the flow sums and is
    # never summed as zero.  A missing column is likewise null, not zero.
    frame = fills.select(
        *([pl.col("wallet").cast(pl.String)] if keep_wallet else []),
        pl.col("token_id").cast(pl.Int64),
        pl.col("timestamp").cast(pl.Int64),
        pl.col("role").cast(pl.String).alias("role"),
        (
            pl.col("cost_usd").cast(pl.Float64)
            if "cost_usd" in fills.columns
            else pl.lit(None, dtype=pl.Float64)
        ).alias("cost_usd"),
        (
            pl.col("phase").cast(pl.String)
            if "phase" in fills.columns
            else pl.lit(None, dtype=pl.String)
        ).alias("phase"),
        (
            pl.col("time_to_kickoff_s").cast(pl.Int64)
            if "time_to_kickoff_s" in fills.columns
            else pl.lit(None, dtype=pl.Int64)
        ).alias("time_to_kickoff_s"),
    )
    # A deterministic order makes the cumulative sums and the as-of tie break
    # reproducible when several fills share a whole second.  The wallet is a
    # final key only when it is kept (v5), so the v2-v4 order is unchanged.
    keys = ["token_id", "timestamp", "role", "cost_usd"]
    if keep_wallet:
        keys.append("wallet")
    return frame.sort(keys)


def _normalise_prices(prices: pl.DataFrame) -> pl.DataFrame:
    missing = [name for name in PRICE_COLUMNS if name not in prices.columns]
    if missing:
        raise ValueError(
            f"prices is missing required column(s): {', '.join(missing)}"
        )
    frame = prices.select(
        pl.col("token_id").cast(pl.Int64),
        pl.col("timestamp").cast(pl.Int64),
        pl.col("price").cast(pl.Float64),
        (
            pl.col("kickoff_ts").cast(pl.Int64)
            if "kickoff_ts" in prices.columns
            else pl.lit(None, dtype=pl.Int64)
        ).alias("kickoff_ts"),
        (
            pl.col("end_ts").cast(pl.Int64)
            if "end_ts" in prices.columns
            else pl.lit(None, dtype=pl.Int64)
        ).alias("end_ts"),
    )
    # Sorted by price as the final key so several prints in the same whole
    # second have a fixed order and the as-of join always picks the same one.
    return (
        frame.filter(pl.col("price").is_not_null())
        .unique(subset=["token_id", "timestamp", "price"], keep="first")
        .sort(["token_id", "timestamp", "price"])
    )


def _negative_buckets(
    positives: pl.DataFrame,
    span: pl.DataFrame,
    cohort: pl.DataFrame,
    *,
    seed: int,
    negatives_per_positive: int,
    lead_s: int,
) -> pl.DataFrame:
    """Draw same-token buckets and drop the contaminated ones.

    Candidates are uniform over each token's print span, shifted so the
    prediction instant still has a price available.  A candidate is dropped,
    never replaced, when any cohort fill is within 60 s of the bucket or inside
    the bucket's own ``lead_s``-second prediction window.  ``positives`` are the
    matched positives from :func:`_matched_positives` (pre-registration v2).
    """

    if positives.height == 0 or negatives_per_positive <= 0:
        return pl.DataFrame(
            {"token_id": pl.Series([], dtype=pl.Int64), "timestamp": pl.Series([], dtype=pl.Int64)}
        )

    ordered = positives.sort(["token_id", "timestamp"])
    joined = ordered.join(span, on="token_id", how="left").filter(
        pl.col("min_ts").is_not_null() & pl.col("max_ts").is_not_null()
    )
    # ``instant - 1`` must be at or after the first print, so ``price`` is
    # available: instant >= min_ts  =>  bucket >= min_ts + lead_s + 1.
    low = joined["min_ts"].to_numpy().astype(np.int64) + lead_s + 1
    high = joined["max_ts"].to_numpy().astype(np.int64)
    valid = high >= low
    low = np.where(valid, low, 0)
    high = np.where(valid, high, -1)

    rng = np.random.default_rng(seed)
    uniforms = rng.random((joined.height, negatives_per_positive))
    span_sizes = (high - low + 1).astype(np.float64)
    offsets = np.floor(uniforms * span_sizes[:, None]).astype(np.int64)
    buckets = low[:, None] + offsets

    tokens = np.repeat(joined["token_id"].to_numpy().astype(np.int64), negatives_per_positive)
    times = buckets.reshape(-1)
    keep = np.repeat(valid, negatives_per_positive)
    candidates = pl.DataFrame(
        {"token_id": tokens[keep], "timestamp": times[keep]}
    )
    if candidates.height == 0:
        return candidates

    return _exclude_contaminated(candidates, cohort, lead_s=lead_s).select(
        ["token_id", "timestamp"]
    )


def _exclude_contaminated(
    candidates: pl.DataFrame, cohort: pl.DataFrame, *, lead_s: int
) -> pl.DataFrame:
    """Keep the candidate buckets that no cohort fill contaminates (v2-v5 rule).

    A bucket survives only if it is at least :data:`EXCLUSION_SECONDS` from the
    nearest cohort fill on its token before *and* after it, and no cohort fill
    lies inside its own ``lead_s`` window.  Returns the surviving rows with all
    of the candidate columns (the sort is by ``token_id, timestamp``).
    """

    candidates = candidates.sort(["token_id", "timestamp"])

    previous = _asof(
        candidates,
        cohort,
        key=pl.col("timestamp"),
        values=[pl.col("timestamp").alias("prev_ts")],
    )
    following = _asof(
        previous,
        cohort,
        key=pl.col("timestamp"),
        values=[pl.col("timestamp").alias("next_ts")],
        strategy="forward",
    )
    following = following.with_columns(
        pl.col("prev_ts").fill_null(-(1 << 62)).alias("prev_ts"),
        pl.col("next_ts").fill_null(1 << 62).alias("next_ts"),
    )
    distance_back = pl.col("timestamp") - pl.col("prev_ts")
    distance_forward = pl.col("next_ts") - pl.col("timestamp")
    clean = (
        (distance_back >= EXCLUSION_SECONDS)
        & (distance_forward >= EXCLUSION_SECONDS)
        # No cohort fill inside the negative's own lead_s window (redundant
        # while lead_s < 60, but kept explicit as the pre-registration states).
        & (distance_back > lead_s)
    )
    return following.filter(clean)


def _asof(
    frame: pl.DataFrame,
    right: pl.DataFrame,
    *,
    key: pl.Expr,
    values: Sequence[pl.Expr],
    strategy: str = "backward",
    suffix: str = "_r",
) -> pl.DataFrame:
    """One ``join_asof`` on ``(token_id, key)`` with explicit value columns.

    ``key`` is evaluated on ``frame``; the right frame must carry
    ``(token_id, timestamp)``.  Both sides are sorted by ``(token_id, key)`` and
    the join emits the left row's columns plus one renamed column per value.
    """

    left = frame.with_columns(key.cast(pl.Int64).alias("_asof_key"))
    right_frame = right.select(
        ["token_id", pl.col("timestamp").alias("_asof_key"), *values]
    )
    with warnings.catch_warnings():
        # Polars cannot verify sortedness inside ``by`` groups; the frames are
        # sorted explicitly just below and the warning is not actionable.
        warnings.filterwarnings(
            "ignore",
            message="Sortedness of columns cannot be checked",
            category=UserWarning,
        )
        joined = left.sort(["token_id", "_asof_key"]).join_asof(
            right_frame.sort(["token_id", "_asof_key"]),
            on="_asof_key",
            by="token_id",
            strategy=strategy,
            suffix=suffix,
        )
    return joined.drop("_asof_key")


def _cumulative(cohort: pl.DataFrame) -> pl.DataFrame:
    maker_cost = (
        pl.when(pl.col("role") == "maker")
        .then(pl.col("cost_usd"))
        .otherwise(0.0)
        .alias("maker_cost")
    )
    # Null costs add nothing to the running sum and are counted separately, so
    # a window holding only unpriced fills has no flow rather than a flow of 0.
    priced = pl.col("cost_usd").is_not_null().cast(pl.Int64)
    return (
        cohort.with_columns(maker_cost)
        .with_columns(
            pl.col("cost_usd").fill_null(0.0).cum_sum().over("token_id").alias("cum_cost"),
            pl.col("maker_cost").cum_sum().over("token_id").alias("cum_maker"),
            pl.col("timestamp").cum_count().over("token_id").alias("cum_fills"),
            priced.cum_sum().over("token_id").alias("cum_priced"),
        )
        .select(
            [
                "token_id",
                "timestamp",
                "cum_cost",
                "cum_maker",
                "cum_fills",
                "cum_priced",
            ]
        )
    )


def _attach_features(
    rows: pl.DataFrame,
    cohort: pl.DataFrame,
    prices: pl.DataFrame,
    schedule: pl.DataFrame,
    *,
    lead_s: int,
) -> pl.DataFrame:
    """Add the frozen feature columns to ``rows`` (one row per bucket)."""

    rows = rows.with_columns(
        (pl.col("timestamp") - lead_s).alias("instant"),
    ).with_columns((pl.col("instant") - 1).alias("_last_key"))

    cumulative = _cumulative(cohort)
    last = _asof(
        rows,
        cumulative,
        key=pl.col("_last_key"),
        values=[
            pl.col("timestamp").alias("last_fill_ts"),
            pl.col("cum_cost").alias("cum_cost_last"),
            pl.col("cum_maker").alias("cum_maker_last"),
            pl.col("cum_fills").alias("cum_fills_last"),
            pl.col("cum_priced").alias("cum_priced_last"),
        ],
    )
    for horizon in HORIZON_COLUMNS:
        last = _asof(
            last,
            cumulative,
            key=(pl.col("instant") - horizon),
            values=[
                pl.col("cum_cost").alias(f"cum_cost_{horizon}"),
                pl.col("cum_maker").alias(f"cum_maker_{horizon}"),
                pl.col("cum_fills").alias(f"cum_fills_{horizon}"),
                pl.col("cum_priced").alias(f"cum_priced_{horizon}"),
            ],
        )

    cumulative_columns = [
        "cum_cost_last",
        "cum_maker_last",
        "cum_fills_last",
        "cum_priced_last",
        *[f"cum_cost_{horizon}" for horizon in HORIZON_COLUMNS],
        *[f"cum_maker_{horizon}" for horizon in HORIZON_COLUMNS],
        *[f"cum_fills_{horizon}" for horizon in HORIZON_COLUMNS],
        *[f"cum_priced_{horizon}" for horizon in HORIZON_COLUMNS],
    ]
    last = last.with_columns(
        [pl.col(name).fill_null(0.0) for name in cumulative_columns]
    )

    # A flow is 0 when the window holds no cohort fill, and null when it holds
    # fills but none has a price: an unpriced fill is unknown, not zero.
    def _flow(horizon: int) -> pl.Expr:
        fills_in_window = pl.col("cum_fills_last") - pl.col(f"cum_fills_{horizon}")
        priced_in_window = pl.col("cum_priced_last") - pl.col(f"cum_priced_{horizon}")
        return (
            pl.when((fills_in_window == 0) | (priced_in_window > 0))
            .then(pl.col("cum_cost_last") - pl.col(f"cum_cost_{horizon}"))
            .otherwise(None)
        )

    last = last.with_columns(
        _flow(60).alias("trail_flow_60s"),
        _flow(300).alias("trail_flow_300s"),
        (pl.col("cum_fills_last") - pl.col("cum_fills_60"))
        .cast(pl.Float64)
        .alias("fills_60s"),
    ).with_columns(
        pl.when(pl.col("last_fill_ts").is_not_null())
        .then((pl.col("instant") - pl.col("last_fill_ts")).cast(pl.Float64))
        .otherwise(None)
        .alias("secs_since_cohort_fill")
    )

    maker_flow = pl.col("cum_maker_last") - pl.col("cum_maker_1800")
    total_flow = pl.col("cum_cost_last") - pl.col("cum_cost_1800")
    last = last.with_columns(
        pl.when(total_flow > 0)
        .then(maker_flow / total_flow)
        .otherwise(None)
        .alias("maker_share_token_30m")
    )

    # Price at the instant and 60 s earlier.
    last = _asof(
        last,
        prices,
        key=pl.col("_last_key"),
        values=[pl.col("price").alias("price")],
    )
    last = _asof(
        last,
        prices,
        key=(pl.col("instant") - 60),
        values=[pl.col("price").alias("price_60")],
    )
    last = last.with_columns(
        (pl.col("price") - pl.col("price_60")).alias("price_delta_60s")
    )

    # Last two distinct print prices: keep only the first print of each run.
    distinct = (
        prices.with_columns(
            pl.col("price").shift(1).over("token_id").alias("prev_price")
        )
        .filter(
            pl.col("prev_price").is_null() | (pl.col("price") != pl.col("prev_price"))
        )
        .select(["token_id", "timestamp", "price", "prev_price"])
    )
    last = _asof(
        last,
        distinct,
        key=pl.col("_last_key"),
        values=[
            pl.col("price").alias("_distinct_price"),
            pl.col("prev_price").alias("_prev_distinct"),
        ],
        suffix="_d",
    )
    last = last.with_columns(
        pl.when(
            pl.col("_prev_distinct").is_not_null()
            & (pl.col("_distinct_price") != 0)
        )
        .then(
            (pl.col("_distinct_price") - pl.col("_prev_distinct")).abs()
            / pl.col("_distinct_price")
        )
        .otherwise(None)
        .alias("spread_proxy")
    )

    # Lifecycle from the observed schedule, exactly as the tape defines it.
    last = last.join(schedule, on="token_id", how="left")
    kickoff = pl.col("kickoff_ts")
    last = last.with_columns(
        (kickoff - pl.col("instant")).cast(pl.Float64).alias("time_to_kickoff_s"),
        pl.when(kickoff.is_null())
        .then(pl.lit(PHASE_CODES["unknown"], dtype=pl.Int64))
        .when(pl.col("instant") < kickoff)
        .then(pl.lit(PHASE_CODES["pre_match"], dtype=pl.Int64))
        .when(
            pl.col("end_ts").is_not_null()
            & (pl.col("instant") > pl.col("end_ts"))
        )
        .then(pl.lit(PHASE_CODES["post_match"], dtype=pl.Int64))
        .otherwise(pl.lit(PHASE_CODES["in_play"], dtype=pl.Int64))
        .cast(pl.Float64)
        .alias("phase_code"),
    )

    for feature in FEATURES:
        last = last.with_columns(pl.col(feature).cast(pl.Float64))
    return last


def _matched_positives(cohort: pl.DataFrame) -> pl.DataFrame:
    """Taker fills with no other cohort fill on the token in [t - EXCLUSION_SECONDS, t).

    ``cohort`` is the output of :func:`_normalise_fills`.  Other fills in the
    same whole second never disqualify a taker fill, because they are not
    visible before the prediction instant.  Returns the taker rows with the
    same columns and row order as ``cohort.filter(role == "taker")``.
    """

    takers = cohort.filter(pl.col("role") == "taker")
    distinct = (
        cohort.select(["token_id", "timestamp"])
        .unique()
        .sort(["token_id", "timestamp"])
        .with_columns(pl.col("timestamp").shift(1).over("token_id").alias("prev_ts"))
    )
    joined = takers.join(
        distinct, on=["token_id", "timestamp"], how="left", maintain_order="left"
    )
    kept = joined.filter(
        pl.col("prev_ts").is_null()
        | (pl.col("timestamp") - pl.col("prev_ts") >= EXCLUSION_SECONDS)
    )
    return kept.select(takers.columns)


def positive_counts(fills: pl.DataFrame) -> dict[str, int]:
    """Taker fills before matching, kept, and dropped by the v2 matching rule."""

    cohort = _normalise_fills(fills)
    taker_fills = int(cohort.filter(pl.col("role") == "taker").height)
    matched = int(_matched_positives(cohort).height)
    return {
        "taker_fills": taker_fills,
        "matched_positives": matched,
        "dropped_by_matching": taker_fills - matched,
    }


def _schedule(prints: pl.DataFrame, cohort: pl.DataFrame) -> pl.DataFrame:
    """Per-token ``kickoff_ts`` and ``end_ts`` from the print series.

    The kickoff falls back to the fills' own ``time_to_kickoff_s`` when the print
    series carries none.  Shared by the v2-v4 and the v5 samplers.
    """

    schedule = prints.group_by("token_id").agg(
        pl.col("kickoff_ts").max().alias("kickoff_ts"),
        pl.col("end_ts").max().alias("end_ts"),
    )

    derived = (
        cohort.filter(pl.col("time_to_kickoff_s").is_not_null())
        .select(
            "token_id",
            (pl.col("timestamp") + pl.col("time_to_kickoff_s")).alias("kickoff_ts"),
        )
        .group_by("token_id")
        .agg(pl.col("kickoff_ts").min().alias("kickoff_ts"))
    )
    return (
        schedule.join(derived, on="token_id", how="full", suffix="_derived")
        .with_columns(
            pl.coalesce(["kickoff_ts", "kickoff_ts_derived"]).alias("kickoff_ts")
        )
        .select(["token_id", "kickoff_ts", "end_ts"])
    )


def sample_buckets(
    fills: pl.DataFrame,
    prices: pl.DataFrame,
    *,
    seed: int = SEED_DEFAULT,
    negatives_per_positive: int = NEGATIVES_DEFAULT,
    lead_s: int = LEAD_SECONDS_DEFAULT,
) -> pl.DataFrame:
    """Emit one row per matched positive plus its same-token negatives.

    ``fills`` is the cohort A panel subset (any role).  A positive is a taker
    fill with no other cohort fill on its token in the preceding 60 s
    (pre-registration v2; see :func:`_matched_positives`).  Every positive gets
    ``negatives_per_positive`` uniform buckets on the same token; a bucket within 60 s of any cohort fill,
    or inside its own ``lead_s``-second prediction window, is dropped rather
    than replaced.  The sampler is seeded and deterministic: the same inputs
    and seed produce the same rows in the same order.

    Returns the frozen columns ``label``, ``month``, ``token_id``,
    ``timestamp``, then :data:`FEATURES`.  Null features are preserved; the
    walk-forward drops incomplete rows rather than imputing a number.
    """

    if lead_s < 1:
        raise ValueError("lead_s must be at least one second")
    if negatives_per_positive < 0:
        raise ValueError("negatives_per_positive must not be negative")

    cohort = _normalise_fills(fills)
    prints = _normalise_prices(prices)
    if prints.height == 0:
        return _empty_dataset()

    positives = _matched_positives(cohort)
    if positives.height == 0:
        return _empty_dataset()

    span = prints.group_by("token_id").agg(
        pl.col("timestamp").min().alias("min_ts"),
        pl.col("timestamp").max().alias("max_ts"),
    )

    negatives = _negative_buckets(
        positives,
        span,
        cohort,
        seed=seed,
        negatives_per_positive=negatives_per_positive,
        lead_s=lead_s,
    )

    rows = pl.concat(
        [
            positives.select(["token_id", "timestamp"]).with_columns(
                pl.lit(1, dtype=pl.Int8).alias("label")
            ),
            negatives.with_columns(pl.lit(0, dtype=pl.Int8).alias("label")),
        ],
        how="vertical",
    ).sort(["token_id", "timestamp", "label"])

    schedule = _schedule(prints, cohort)

    last = _attach_features(rows, cohort, prints, schedule, lead_s=lead_s)
    dataset = last.with_columns(_month_expr("timestamp").alias("month")).select(
        ["label", "month", "token_id", "timestamp", *FEATURES]
    )
    return dataset.sort(["token_id", "timestamp", "label"])


# ---------------------------------------------------------------------------
# Phase-matched sampler (pre-registration V5, 2026-12-13)
# ---------------------------------------------------------------------------

#: Phase names by code, for the v5 phase counts.
PHASE_NAMES: Final[dict[int, str]] = {
    code: name for name, code in PHASE_CODES.items() if name != "settled"
}

_OPEN_LOW: Final[int] = -(1 << 62)
_OPEN_HIGH: Final[int] = 1 << 62


def _phase_at(instant: int, kickoff: int | None, end: int | None) -> int:
    """Phase code at ``instant``, by the rule :func:`_attach_features` applies."""

    if kickoff is None:
        return PHASE_CODES["unknown"]
    if instant < kickoff:
        return PHASE_CODES["pre_match"]
    if end is not None and instant > end:
        return PHASE_CODES["post_match"]
    return PHASE_CODES["in_play"]


def _phase_window(
    code: int,
    kickoff: int | None,
    end: int | None,
    *,
    lead_s: int,
    low: int,
    high: int,
) -> tuple[int, int]:
    """Whole-second bucket window ``[a, b]`` inside ``[low, high]`` with phase ``code``.

    A bucket ``t`` has instant ``t - lead_s``.  The instants of one phase form a
    single interval (see :func:`_phase_at`), so the candidate seconds are one
    interval.  An empty window is returned as ``(1, 0)``.
    """

    empty = (1, 0)
    if kickoff is None:
        if code != PHASE_CODES["unknown"]:
            return empty
        lo, hi = _OPEN_LOW, _OPEN_HIGH
    else:
        if code == PHASE_CODES["unknown"]:
            return empty
        if code == PHASE_CODES["pre_match"]:
            lo, hi = _OPEN_LOW, kickoff - 1
        elif code == PHASE_CODES["post_match"]:
            if end is None:
                return empty
            lo, hi = max(kickoff, end + 1), _OPEN_HIGH
        else:  # in_play: kickoff <= instant, not after the end
            lo = kickoff
            hi = _OPEN_HIGH if end is None else end
    first = max(low, lo + lead_s)
    last = min(high, hi + lead_s)
    return (first, last) if first <= last else empty


def _empty_dataset_v5() -> pl.DataFrame:
    frame = _empty_dataset()
    return frame.with_columns(
        pl.lit(None, dtype=pl.Int64).alias("pair_id"),
        pl.lit(None, dtype=pl.String).alias("pair_wallet"),
        pl.lit(None, dtype=pl.Int64).alias("phase_code"),
    ).head(0)


def sample_buckets_phase_matched(
    fills: pl.DataFrame,
    prices: pl.DataFrame,
    *,
    seed: int = SEED_DEFAULT,
    negatives_per_positive: int = NEGATIVES_DEFAULT,
    lead_s: int = LEAD_SECONDS_DEFAULT,
    allow_fewer_negatives: bool = True,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Pre-registration V5 sampler: each negative takes its positive's phase.

    Positives are exactly those of :func:`sample_buckets` (v2 matching).  For a
    positive on token ``τ`` with phase ``p`` (computed at ``fill_ts - lead_s`` from
    the observed kickoff and end), each draw is uniform over the whole seconds on
    ``τ`` whose instant has phase ``p``; that set is one interval
    (:func:`_phase_window`).  Draws are then screened by the unchanged v2-v4 rules
    (:func:`_exclude_contaminated`) and dropped, never replaced.  The seeded
    ``numpy`` generator draws a ``(positives × k)`` array in the order of the
    positives sorted by ``(token_id, timestamp, wallet)``.

    Phase is used only to choose where negatives are drawn.  The returned rows
    carry ``pair_id`` (the positive a row belongs to), ``pair_wallet`` (that
    positive's wallet, on its negatives too) and the realised ``phase_code``, which
    is audit data and is not a model feature unless a caller lists it.

    With ``allow_fewer_negatives=False`` a positive that keeps fewer than
    ``negatives_per_positive`` negatives is removed with its negatives.  The
    default keeps it with as many as survive, possibly none.

    Returns ``(dataset, stats)``; ``stats`` holds the counts the artifact reports.
    """

    if lead_s < 1:
        raise ValueError("lead_s must be at least one second")
    if negatives_per_positive < 0:
        raise ValueError("negatives_per_positive must not be negative")

    cohort = _normalise_fills(fills, keep_wallet=True)
    prints = _normalise_prices(prices)
    if prints.height == 0:
        raise ValueError("no print series: no phase-matched dataset can be built")
    positives = _matched_positives(cohort).sort(["token_id", "timestamp", "wallet"])
    if positives.height == 0:
        return _empty_dataset_v5(), _v5_stats(
            positives_total=0,
            positives_kept=0,
            k=negatives_per_positive,
            kept_counts=np.zeros(0, dtype=np.int64),
            draws=0,
            no_window=0,
            excluded=0,
            negatives=0,
            phase_counts={},
            mismatch=0,
        )

    k = negatives_per_positive
    count = positives.height
    positives = positives.with_columns(
        pl.Series("pair_id", np.arange(count, dtype=np.int64))
    )

    schedule = _schedule(prints, cohort)
    schedule_map = {
        int(row["token_id"]): (row["kickoff_ts"], row["end_ts"])
        for row in schedule.iter_rows(named=True)
    }
    span_map = {
        int(row["token_id"]): (int(row["min_ts"]), int(row["max_ts"]))
        for row in prints.group_by("token_id")
        .agg(
            pl.col("timestamp").min().alias("min_ts"),
            pl.col("timestamp").max().alias("max_ts"),
        )
        .iter_rows(named=True)
    }

    tokens = positives["token_id"].to_numpy().astype(np.int64)
    windows_first = np.ones(count, dtype=np.int64)
    windows_last = np.zeros(count, dtype=np.int64)
    for index, (token, stamp) in enumerate(
        zip(tokens.tolist(), positives["timestamp"].to_list())
    ):
        kickoff, end = schedule_map.get(token, (None, None))
        code = _phase_at(int(stamp) - lead_s, kickoff, end)
        if token not in span_map:
            continue
        low_span, high_span = span_map[token]
        first, last = _phase_window(
            code,
            kickoff,
            end,
            lead_s=lead_s,
            low=low_span + lead_s + 1,
            high=high_span,
        )
        windows_first[index] = first
        windows_last[index] = last

    sizes = np.maximum(windows_last - windows_first + 1, 0)
    valid = sizes > 0

    rng = np.random.default_rng(seed)
    uniforms = rng.random((count, k))
    offsets = np.floor(uniforms * sizes[:, None].astype(np.float64)).astype(np.int64)
    buckets = windows_first[:, None] + offsets

    pair_ids = np.repeat(np.arange(count, dtype=np.int64), k)
    keep_draw = np.repeat(valid, k)
    candidates = pl.DataFrame(
        {
            "token_id": np.repeat(tokens, k)[keep_draw],
            "timestamp": buckets.reshape(-1)[keep_draw],
            "pair_id": pair_ids[keep_draw],
        }
    )
    if candidates.height:
        kept = _exclude_contaminated(candidates, cohort, lead_s=lead_s).select(
            ["token_id", "timestamp", "pair_id"]
        )
    else:
        kept = candidates
    survived_exclusion = int(kept.height)

    kept_counts = np.bincount(
        kept["pair_id"].to_numpy().astype(np.int64), minlength=count
    ).astype(np.int64)
    if allow_fewer_negatives or k == 0:
        positive_keep = np.ones(count, dtype=bool)
    else:
        positive_keep = kept_counts == k
    kept_positives = positives.filter(pl.Series(positive_keep))
    kept = kept.filter(pl.Series(positive_keep[kept["pair_id"].to_numpy()]))

    pair_frame = kept_positives.select(
        pl.col("pair_id"), pl.col("wallet").alias("pair_wallet")
    )
    positive_rows = kept_positives.select(
        ["token_id", "timestamp", "pair_id", pl.col("wallet").alias("pair_wallet")]
    ).with_columns(pl.lit(1, dtype=pl.Int8).alias("label"))
    negative_rows = (
        kept.join(pair_frame, on="pair_id", how="left")
        .select(["token_id", "timestamp", "pair_id", "pair_wallet"])
        .with_columns(pl.lit(0, dtype=pl.Int8).alias("label"))
    )
    rows = pl.concat([positive_rows, negative_rows], how="vertical")

    last = _attach_features(rows, cohort, prints, schedule, lead_s=lead_s)
    dataset = (
        last.with_columns(_month_expr("timestamp").alias("month"))
        .select(
            [
                "label",
                "month",
                "token_id",
                "timestamp",
                "pair_id",
                "pair_wallet",
                *FEATURES,
            ]
        )
        .sort(["token_id", "timestamp", "label", "pair_id"])
    )

    # The phase-matching invariant: every negative's realised phase equals its
    # positive's.  A violation is a bug, so it stops the run.
    positive_phase = dataset.filter(pl.col("label") == 1).select(
        ["pair_id", pl.col("phase_code").alias("positive_phase")]
    )
    negative_phase = dataset.filter(pl.col("label") == 0).join(
        positive_phase, on="pair_id", how="left"
    )
    mismatch = int(
        negative_phase.filter(
            pl.col("positive_phase").is_null()
            | (pl.col("phase_code") != pl.col("positive_phase"))
        ).height
    )
    if mismatch:
        raise ValueError(f"phase matching violated for {mismatch} negative(s)")

    phase_counts = {
        "positive": _phase_histogram(dataset, label=1),
        "negative": _phase_histogram(dataset, label=0),
    }
    stats = _v5_stats(
        positives_total=count,
        positives_kept=kept_positives.height,
        k=k,
        kept_counts=kept_counts[positive_keep],
        draws=int(count * k),
        no_window=int((~valid).sum()) * k,
        excluded=int(candidates.height - survived_exclusion),
        negatives=int(dataset.filter(pl.col("label") == 0).height),
        phase_counts=phase_counts,
        mismatch=mismatch,
    )
    stats["allow_fewer_negatives"] = bool(allow_fewer_negatives)
    return dataset, stats


def _phase_histogram(dataset: pl.DataFrame, *, label: int) -> dict[str, int]:
    counted = dataset.filter(pl.col("label") == label).group_by("phase_code").agg(
        pl.len().alias("rows")
    )
    histogram = {name: 0 for name in PHASE_NAMES.values()}
    for row in counted.iter_rows(named=True):
        code = int(row["phase_code"])
        if code in PHASE_NAMES:
            histogram[PHASE_NAMES[code]] += int(row["rows"])
    return histogram


def _v5_stats(
    *,
    positives_total: int,
    positives_kept: int,
    k: int,
    kept_counts: np.ndarray,
    draws: int,
    no_window: int,
    excluded: int,
    negatives: int,
    phase_counts: dict[str, dict[str, int]],
    mismatch: int,
) -> dict[str, Any]:
    distribution = {
        str(value): int(np.sum(kept_counts == value)) for value in range(k, -1, -1)
    }
    return {
        "negatives_target_per_positive": int(k),
        "positives_matched": int(positives_total),
        "positives_kept": int(positives_kept),
        "positives_dropped_fewer_negatives": int(positives_total - positives_kept),
        "negatives_per_positive": distribution,
        "positives_with_zero_negatives": int(distribution.get("0", 0)),
        "draws": int(draws),
        "draws_without_phase_window": int(no_window),
        "draws_removed_by_exclusion": int(excluded),
        "negatives_kept": int(negatives),
        "phase_counts": phase_counts,
        "phase_mismatch_negatives": int(mismatch),
    }


def top_positive_wallets(
    dataset: pl.DataFrame, month: str, count: int
) -> list[tuple[str, int]]:
    """The ``count`` wallets with the most positives in ``month``.

    Ranked by positive count, then by ascending wallet address, so ties resolve
    the same way on every run.  Returns ``(wallet, positives)`` pairs.
    """

    if count <= 0:
        return []
    ranked = (
        dataset.filter(
            (pl.col("label") == 1)
            & (pl.col("month") == month)
            & pl.col("pair_wallet").is_not_null()
        )
        .group_by("pair_wallet")
        .agg(pl.len().alias("positives"))
        .sort(["positives", "pair_wallet"], descending=[True, False])
        .head(count)
    )
    return [(str(row["pair_wallet"]), int(row["positives"])) for row in ranked.iter_rows(named=True)]


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


def fit_logistic(
    x: np.ndarray,
    y: np.ndarray,
    *,
    c: float = 1.0,
    iterations: int = 200,
) -> np.ndarray:
    """L2-regularised logistic regression by damped Newton (IRLS).

    ``x`` is the raw design matrix; standardising inside this function is
    explicitly not done, so the caller owns fold-local standardisation.  The
    returned vector is ``[intercept, beta_1, ...]``; the intercept is not
    penalised.  The start is deterministic (zeros) and the step is
    backtracked, so repeated calls on the same input return identical bytes.
    """

    design = np.asarray(x, dtype=float)
    target = np.asarray(y, dtype=float).reshape(-1)
    if design.ndim != 2:
        raise ValueError("x must be a two-dimensional array")
    if design.shape[0] != target.size:
        raise ValueError("x and y disagree on the number of rows")
    if design.shape[0] == 0:
        raise ValueError("cannot fit a model on zero rows")
    if not np.isfinite(design).all() or not np.isfinite(target).all():
        raise ValueError("x and y must be finite")
    if c <= 0:
        raise ValueError("c must be positive")

    augmented = np.column_stack([np.ones(design.shape[0]), design])
    weights = np.zeros(augmented.shape[1], dtype=float)
    penalty = 1.0 / float(c)

    def loss(vector: np.ndarray) -> float:
        score = augmented @ vector
        log_loss = np.mean(np.logaddexp(0.0, score) - target * score)
        return float(log_loss + 0.5 * penalty * np.dot(vector[1:], vector[1:]))

    current = loss(weights)
    eye = np.eye(augmented.shape[1])
    for _ in range(int(iterations)):
        score = augmented @ weights
        probability = _sigmoid(score)
        curvature = np.clip(probability * (1.0 - probability), 1e-12, None)
        gradient = augmented.T @ (probability - target)
        gradient[1:] += penalty * weights[1:]
        hessian = (augmented * curvature[:, None]).T @ augmented
        hessian[1:, 1:] += penalty * np.eye(augmented.shape[1] - 1)
        hessian += 1e-10 * eye
        try:
            step = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError:  # pragma: no cover - defensive
            step = np.linalg.lstsq(hessian, gradient, rcond=None)[0]

        scale = 1.0
        candidate = weights
        for _ in range(40):
            candidate = weights - scale * step
            if loss(candidate) <= current:
                break
            scale *= 0.5
        updated = loss(candidate)
        weights = candidate
        if abs(current - updated) < 1e-12:
            break
        current = updated
    return weights


# ---------------------------------------------------------------------------
# Walk-forward evaluation
# ---------------------------------------------------------------------------


def _fold_specs(
    dataset: pl.DataFrame,
    *,
    months: int,
    min_positives: int,
) -> list[tuple[str, list[str]]]:
    """Test months: the last ``months`` calendar months that clear ``min_positives``.

    Training rule (as coded, and as registered in V4): each test month trains on
    every month present in the data that is strictly before it, including months
    below the floor.  It never trains on the test month or a later one.  A month
    below the floor is not a test month; it is still a training month for every
    later test month.
    """

    present = sorted(str(value) for value in dataset["month"].unique().to_list())
    positives = (
        dataset.filter(pl.col("label") == 1)
        .group_by("month")
        .agg(pl.len().alias("positives"))
        .to_dict(as_series=False)
    )
    counts = dict(zip(positives["month"], positives["positives"]))
    qualifying = [
        month
        for month in present
        if int(counts.get(month, 0)) >= min_positives
    ]
    # "The last six months with at least min_positives positives": filter first,
    # then take the most recent six qualifying months, so a low-volume month is
    # skipped and does not shorten the test window.
    candidates = qualifying[-months:] if months > 0 else []
    return [
        (month, [value for value in present if value < month])
        for month in candidates
    ]


def _design(frame: pl.DataFrame, features: Sequence[str] = FEATURES) -> np.ndarray:
    """Feature matrix with nulls as ``nan`` (never as a fabricated zero)."""

    return frame.select(
        [pl.col(feature).fill_null(float("nan")) for feature in features]
    ).to_numpy().astype(float)


def _fit_fold(
    train: pl.DataFrame,
    test: pl.DataFrame,
    features: Sequence[str] = FEATURES,
) -> tuple[np.ndarray, float] | None:
    """Fit on ``train`` and score ``test`` with training-fold statistics only.

    A missing feature is set to the **training-fold median** before
    standardisation; the median is a computed training statistic applied
    unchanged to the test fold, so no test-fold information enters the model.
    """

    if train.height == 0 or test.height == 0:
        return None
    x_train = _design(train, features)
    y_train = train["label"].to_numpy().astype(float)
    if y_train.min() == y_train.max():
        return None

    medians = np.nanmedian(x_train, axis=0)
    medians = np.where(np.isnan(medians), 0.0, medians)
    x_train = np.where(np.isnan(x_train), medians, x_train)
    mean = x_train.mean(axis=0)
    std = x_train.std(axis=0)
    std = np.where(std > 0, std, 1.0)

    weights = fit_logistic((x_train - mean) / std, y_train, c=1.0, iterations=200)
    x_test = _design(test, features)
    x_test = np.where(np.isnan(x_test), medians, x_test)
    x_test = (x_test - mean) / std
    score = _sigmoid(np.column_stack([np.ones(x_test.shape[0]), x_test]) @ weights)
    return score, float(y_train.mean())


def walk_forward(
    dataset: pl.DataFrame,
    *,
    months: int = MONTHS_DEFAULT,
    min_positives: int = MIN_POSITIVES_DEFAULT,
    features: Sequence[str] = FEATURES,
    test_filter: Callable[[str, pl.DataFrame], pl.DataFrame] | None = None,
) -> dict[str, Any]:
    """Rolling-origin evaluation with pooled out-of-fold predictions.

    The test months are the last ``months`` calendar months present; a month
    with fewer than ``min_positives`` positives is skipped.  Training uses only
    months strictly earlier than the test month.  Standardisation uses the
    training fold's mean and standard deviation only, after missing features
    are set to the training-fold median.  Every row is scored; no null is
    turned into a fabricated zero and no test-fold statistic is used.

    ``features`` selects the model's columns (default: all of :data:`FEATURES`).
    ``test_filter``, when given, is applied to each test month's rows before
    scoring (training is never filtered); the V5 secondary result uses it.
    """

    if dataset.height == 0:
        return {
            "pooled_auc": None,
            "monthly": [],
            "brier_skill": None,
            "calibration_slope": None,
            "calibration_intercept": None,
            "top_decile_lift": None,
            "pooled_n": 0,
        }

    specs = _fold_specs(dataset, months=months, min_positives=min_positives)

    pooled_y: list[np.ndarray] = []
    pooled_score: list[np.ndarray] = []
    monthly: list[dict[str, Any]] = []
    brier_model = 0.0
    brier_base = 0.0
    for month, train_months in specs:
        train = dataset.filter(pl.col("month").is_in(train_months))
        test = dataset.filter(pl.col("month") == month)
        if test_filter is not None:
            test = test_filter(month, test)
        fitted = _fit_fold(train, test, features)
        if fitted is None:
            monthly.append(
                {
                    "month": month,
                    "auc": None,
                    "n": int(test.height),
                    "positives": int(test["label"].sum()) if test.height else 0,
                }
            )
            continue
        score, base_rate = fitted
        y_test = test["label"].to_numpy().astype(float)
        pooled_y.append(y_test)
        pooled_score.append(score)
        monthly.append(
            {
                "month": month,
                "auc": _auc(y_test, score),
                "n": int(test.height),
                "positives": int(y_test.sum()),
            }
        )
        brier_model += float(np.sum((score - y_test) ** 2))
        brier_base += float(np.sum((base_rate - y_test) ** 2))

    if not pooled_y:
        return {
            "pooled_auc": None,
            "monthly": monthly,
            "brier_skill": None,
            "calibration_slope": None,
            "calibration_intercept": None,
            "top_decile_lift": None,
            "pooled_n": 0,
        }

    y = np.concatenate(pooled_y)
    probability = np.concatenate(pooled_score)
    pooled_auc = _auc(y, probability)
    skill = (
        1.0 - brier_model / brier_base if brier_base > 0 else None
    )

    clipped = np.clip(probability, 1e-6, 1.0 - 1e-6)
    logit = np.log(clipped / (1.0 - clipped))
    if y.min() != y.max():
        calibration = fit_logistic(
            logit.reshape(-1, 1), y, c=1e6, iterations=200
        )
        slope = float(calibration[1])
        intercept = float(calibration[0])
    else:  # pragma: no cover - a single-class pool cannot be scored
        slope = None
        intercept = None

    count = probability.size
    positives = float(y.sum())
    lift: float | None = None
    if count > 0 and positives > 0:
        top = max(1, int(np.ceil(0.1 * count)))
        order = np.argsort(-probability, kind="mergesort")[:top]
        precision = float(y[order].sum()) / top
        base = positives / count
        lift = precision / base if base > 0 else None

    return {
        "pooled_auc": pooled_auc,
        "monthly": monthly,
        "brier_skill": skill,
        "calibration_slope": slope,
        "calibration_intercept": intercept,
        "top_decile_lift": lift,
        "pooled_n": int(count),
    }


def evaluated_test_months(summary: Mapping[str, Any]) -> int:
    """Test months that produced an out-of-fold AUC."""

    return sum(
        1 for cell in (summary.get("monthly") or []) if cell.get("auc") is not None
    )


def verdict_reason(summary: Mapping[str, Any]) -> str | None:
    """Why no predictability verdict can be issued, or ``None`` if one can.

    Fewer than :data:`MONTHS_DEFAULT` evaluated test months (zero included) means
    the "at least four of six months" clause cannot be evaluated as registered.
    """

    evaluated = evaluated_test_months(summary)
    if evaluated < MONTHS_DEFAULT:
        return (
            f"{evaluated} evaluated test months; {MONTHS_DEFAULT} are required "
            "for a predictability verdict"
        )
    return None


def verdict(summary: Mapping[str, Any]) -> str:
    """Apply the frozen acceptance rule, verbatim.

    ``insufficient_data`` when fewer than six test months were evaluated (owner
    decision, 2026-12-13).  Otherwise predictable when the pooled out-of-fold AUC
    is at least 0.60, the Brier skill against the training base rate is positive,
    and at least four of the six test months reach AUC 0.55.  Otherwise the line
    is not predictable.
    """

    if verdict_reason(summary) is not None:
        return "insufficient_data"
    pooled = summary.get("pooled_auc")
    skill = summary.get("brier_skill")
    monthly = list(summary.get("monthly") or [])
    qualifying = sum(
        1
        for cell in monthly
        if cell.get("auc") is not None and float(cell["auc"]) >= AUC_MONTH
    )
    if (
        pooled is not None
        and float(pooled) >= AUC_ACCEPT
        and skill is not None
        and float(skill) > 0.0
        and qualifying >= AUC_MONTHS_REQUIRED
    ):
        return "predictable"
    return "not_predictable"
