"""Markout direction model: is the sign of the 30 s markout predictable?

Implements
``docs/COPY_TRADE_MARKOUT_DIRECTION_PREREGISTRATION_V3_2026-12-09.md``
exactly.  The question is narrow: among cohort A taker fills, can the **sign**
of the 30 s markout be predicted from pre-fill public state, where ``+1`` is a
markout above ``+1 bp`` and ``0`` a markout below ``-1 bp``?  A positive answer
is a ranking result, **not** a profitability claim: no fee, slippage or impact
is modelled here.

The module is pure: no I/O, no clock, no randomness beyond the seeded
stationary block bootstrap.  The caller reads the frozen panel and the cohort
membership artifact, and the runner records the pre-registration's SHA-256.

v3 changes exactly two things from v2.  ``m0_price`` — the first print after
the fill, which is the markout's own anchor — is **removed** from the features,
so every remaining feature is strictly pre-fill.  The decile statistic is the
**median**, because the per-row markout is fat-tailed; the mean stays in the
table for compatibility.  The top-decile test uses a mean winsorised at the
1st/99th percentile, with the bounds computed on the training fold and applied
to the test fold, so an outlier cannot set the sign and no test value leaks
into its own clip.  Everything else (label boundaries, L2 logistic, split,
acceptance thresholds, bootstrap) is unchanged from v2.

Feature contract (v3, the panel's columns, unit stated):

``flow_60s_usd`` / ``flow_300s_usd``
    That wallet's own signed BUY notional in the trailing 60 s / 300 s, USD.
``fills_60s``
    That wallet's own fill count in the trailing 60 s.
``secs_since_prev_fill``
    Seconds since that wallet's previous fill, ``null`` before the first.
``maker_share_trailing``
    Fraction of that wallet's fills in the prior 30 days that were maker,
    ``null`` under 10 prior fills.
``exec_price``
    Fill price, probability; observed before the fill completes.
``phase_code``
    Stable mapping of the observed lifecycle phase at the fill
    (:data:`backend.data.copy_trade.anticipate.PHASE_CODES`).
``time_to_kickoff_s``
    Kickoff wallclock minus the fill, seconds, ``null`` when kickoff is unknown.
``league``
    Categorical; the walk-forward turns it into the eight most frequent
    training-fold leagues one-hot plus ``other``.  A league unseen in training
    maps to ``other``.

``m0_price`` is excluded in v3: it sits at the start of the 30 s window and is
part of the label's own definition, so including it leaked the outcome.  The
three v1-only features (``price_delta_60s``, ``spread_proxy``,
``maker_share_token_30m``) do not exist in the panel and are **not** replaced
by a proxy; their absence is recorded as a limitation, per v2.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

import numpy as np
import polars as pl

from backend.data.copy_trade.anticipate import PHASE_CODES, _auc, fit_logistic

#: Numeric pre-fill features, in the frozen order of the v3 registration.
#: ``m0_price`` is deliberately absent: it is the markout's own anchor.
NUMERIC_FEATURES: Final[tuple[str, ...]] = (
    "flow_60s_usd",
    "flow_300s_usd",
    "fills_60s",
    "secs_since_prev_fill",
    "maker_share_trailing",
    "exec_price",
    "phase_code",
    "time_to_kickoff_s",
)

#: Categorical feature, expanded fold-locally by :func:`league_levels`.
CATEGORICAL_FEATURES: Final[tuple[str, ...]] = ("league",)

#: Every feature column the dataset carries (numeric first, categorical last).
FEATURES: Final[tuple[str, ...]] = NUMERIC_FEATURES + CATEGORICAL_FEATURES

#: Columns the panel must provide; ``phase`` is mapped to ``phase_code``.
PANEL_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "timestamp",
    "role",
    "markout_bp_30s",
    "phase",
    *[feature for feature in NUMERIC_FEATURES if feature != "phase_code"],
    *CATEGORICAL_FEATURES,
)

LABEL_COLUMN: Final[str] = "markout_bp_30s"
DATASET_COLUMNS: Final[tuple[str, ...]] = (
    "label",
    "month",
    "markout_bp_30s",
    *FEATURES,
)

MONTHS_DEFAULT: Final[int] = 6
MIN_POSITIVES_DEFAULT: Final[int] = 2_000
LEAGUE_TOP_DEFAULT: Final[int] = 8

#: Registration this module implements.  The runner copies both values into the
#: artifact; v2's AUC is a documented reference, never recomputed here.
REGISTRATION: Final[str] = "v3"
V2_REFERENCE_AUC: Final[float] = 0.5646

#: Acceptance thresholds fixed by the v3 pre-registration; no search follows.
AUC_ACCEPT: Final[float] = 0.55
SPEARMAN_ACCEPT: Final[float] = 0.8

#: Per-month winsorisation of the markout, computed on the training fold only.
WINSOR_LOWER: Final[float] = 0.01
WINSOR_UPPER: Final[float] = 0.99

#: Stationary block bootstrap for the top-decile mean markout interval.
BOOTSTRAP_BLOCK: Final[int] = 20
BOOTSTRAP_RESAMPLES: Final[int] = 2_000
BOOTSTRAP_SEED: Final[int] = 20261209
BOOTSTRAP_ALPHA: Final[float] = 0.05


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


def _empty_dataset() -> pl.DataFrame:
    schema: dict[str, pl.DataType] = {
        "label": pl.Int8,
        "month": pl.String,
        "markout_bp_30s": pl.Float64,
    }
    schema.update(
        {
            feature: pl.String if feature in CATEGORICAL_FEATURES else pl.Float64
            for feature in FEATURES
        }
    )
    return pl.DataFrame(schema=schema)


def build_dataset(
    panel: pl.DataFrame, *, cohort_wallets: set[str]
) -> pl.DataFrame:
    """Cohort A taker fills with a determinate 30 s markout sign.

    Filters to wallets in ``cohort_wallets`` with ``role == "taker"`` and a
    non-null ``markout_bp_30s``; drops ``|markout_bp_30s| <= 1.0`` as
    indeterminate; labels ``1`` for ``> +1`` and ``0`` for ``< -1``; derives
    ``month`` from ``timestamp``; maps ``phase`` to the stable code; keeps the
    nine numeric features plus the raw ``league`` string.  Null features are
    preserved here and imputed with the **training-fold** median inside the
    walk-forward, never in this function.

    Rows are returned in deterministic chronological order, so the pooled
    out-of-fold row order is also chronological even though ``timestamp`` is
    not part of the returned schema.
    """

    missing = [name for name in PANEL_COLUMNS if name not in panel.columns]
    if missing:
        raise ValueError(
            f"panel is missing required column(s): {', '.join(missing)}"
        )
    if not cohort_wallets:
        return _empty_dataset()

    cohort = sorted(str(wallet).lower() for wallet in cohort_wallets)
    frame = (
        panel.select(
            pl.col("wallet").cast(pl.String).str.to_lowercase().alias("wallet"),
            pl.col("token_id").cast(pl.Int64),
            pl.col("timestamp").cast(pl.Int64),
            pl.col("role").cast(pl.String),
            pl.col("markout_bp_30s").cast(pl.Float64),
            pl.col("phase").cast(pl.String),
            *[
                pl.col(feature).cast(pl.Float64)
                for feature in NUMERIC_FEATURES
                if feature != "phase_code"
            ],
            *[
                pl.col(feature).cast(pl.String)
                for feature in CATEGORICAL_FEATURES
            ],
        )
        .filter(
            pl.col("wallet").is_in(cohort)
            & (pl.col("role") == "taker")
            & pl.col("markout_bp_30s").is_not_null()
            & (pl.col("markout_bp_30s").abs() > 1.0)
        )
        .with_columns(
            pl.when(pl.col("markout_bp_30s") > 1.0)
            .then(pl.lit(1, dtype=pl.Int8))
            .otherwise(pl.lit(0, dtype=pl.Int8))
            .alias("label"),
            pl.from_epoch(pl.col("timestamp"), time_unit="s")
            .dt.strftime("%Y-%m")
            .alias("month"),
            pl.col("phase")
            .replace_strict(
                PHASE_CODES,
                default=PHASE_CODES["unknown"],
                return_dtype=pl.Int64,
            )
            .cast(pl.Float64)
            .alias("phase_code"),
        )
        .sort(["timestamp", "wallet", "token_id"])
        .select(list(DATASET_COLUMNS))
    )
    return frame


# ---------------------------------------------------------------------------
# League encoding (fitted on the training fold only)
# ---------------------------------------------------------------------------


def league_levels(
    leagues: pl.Series | Sequence[str | None], *, top: int = LEAGUE_TOP_DEFAULT
) -> tuple[str, ...]:
    """Eight most frequent training-fold leagues, in frequency order, plus ``other``.

    Ties are broken by league name so the encoding is deterministic.  The
    trailing ``other`` column is always present: it absorbs a league unseen in
    training even when the training fold has eight or fewer leagues.
    """

    if top < 0:
        raise ValueError("top must not be negative")
    series = (
        leagues
        if isinstance(leagues, pl.Series)
        else pl.Series("league", list(leagues), dtype=pl.String)
    )
    counts = (
        series.cast(pl.String)
        .rename("league")
        .drop_nulls()
        .value_counts(name="n")
        .sort(["n", "league"], descending=[True, False])
    )
    leaders = tuple(str(value) for value in counts["league"].head(top).to_list())
    return (*leaders, "other")


def design_matrix(
    frame: pl.DataFrame, levels: Sequence[str], *, impute: np.ndarray | None = None
) -> np.ndarray:
    """Numeric features (nulls kept as ``nan``) plus the league one-hot.

    ``levels`` is the training fold's :func:`league_levels`; its last entry is
    ``other``.  A league not in ``levels[:-1]`` — including a null — puts all
    of its mass on ``other``, so no test-fold league can introduce a column.
    """

    ordered = tuple(levels)
    if not ordered or ordered[-1] != "other":
        raise ValueError("levels must end with 'other'")
    numeric = (
        frame.select(
            [pl.col(feature).cast(pl.Float64) for feature in NUMERIC_FEATURES]
        )
        .to_numpy()
        .astype(float)
    )
    if impute is not None:
        numeric = np.where(np.isnan(numeric), impute, numeric)

    league = frame["league"].cast(pl.String).to_list()
    named = ordered[:-1]
    encoded = np.zeros((frame.height, len(ordered)), dtype=float)
    index = {name: position for position, name in enumerate(named)}
    other = len(ordered) - 1
    for row, value in enumerate(league):
        encoded[row, index.get(value, other)] = 1.0
    return np.column_stack([numeric, encoded])


# ---------------------------------------------------------------------------
# Walk-forward evaluation
# ---------------------------------------------------------------------------


def _fold_specs(
    dataset: pl.DataFrame,
    *,
    months: int,
    min_positives: int,
) -> list[tuple[str, list[str]]]:
    """Last ``months`` calendar months that clear ``min_positives``.

    Each test month trains on every month strictly before it, never on the test
    month or a later one.  A month below the floor is skipped, not trained on
    and not tested — the same split as the anticipation model.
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
        month for month in present if int(counts.get(month, 0)) >= min_positives
    ]
    candidates = qualifying[-months:] if months > 0 else []
    return [
        (month, [value for value in present if value < month])
        for month in candidates
    ]


def _winsor_bounds(
    frame: pl.DataFrame,
    *,
    lower: float = WINSOR_LOWER,
    upper: float = WINSOR_UPPER,
) -> tuple[float, float]:
    """1%/99% markout percentiles of one training fold, in bp.

    The bounds are read from the training frame only.  The walk-forward clips a
    test month's markout with them, so a test outlier cannot widen or narrow its
    own clip; ``lower`` and ``upper`` are fixed by the registration.
    """

    values = frame["markout_bp_30s"].drop_nulls().to_numpy().astype(float)
    if values.size == 0:  # pragma: no cover - _fit_fold rejects empty folds
        return (0.0, 0.0)
    low, high = np.percentile(values, [100.0 * lower, 100.0 * upper])
    return (float(low), float(high))


def _fit_fold(
    train: pl.DataFrame, test: pl.DataFrame
) -> tuple[np.ndarray, float, tuple[float, float]] | None:
    """Fit on ``train``, score ``test`` with training-fold statistics only.

    The league levels, the per-feature median used for missing values, the
    standardisation mean and standard deviation and the winsorisation bounds
    all come from ``train``.  The test fold's labels are never read; only its
    features are scored.
    """

    if train.height == 0 or test.height == 0:
        return None
    y_train = train["label"].to_numpy().astype(float)
    if y_train.min() == y_train.max():
        return None

    levels = league_levels(train["league"])
    x_train = design_matrix(train, levels)
    numeric_width = len(NUMERIC_FEATURES)
    medians = np.nanmedian(x_train[:, :numeric_width], axis=0)
    medians = np.where(np.isnan(medians), 0.0, medians)
    x_train[:, :numeric_width] = np.where(
        np.isnan(x_train[:, :numeric_width]), medians, x_train[:, :numeric_width]
    )
    mean = x_train.mean(axis=0)
    std = x_train.std(axis=0)
    std = np.where(std > 0, std, 1.0)
    bounds = _winsor_bounds(train)

    weights = fit_logistic(
        (x_train - mean) / std, y_train, c=1.0, iterations=200
    )
    x_test = design_matrix(test, levels, impute=medians)
    x_test = (x_test - mean) / std
    score = np.column_stack([np.ones(x_test.shape[0]), x_test]) @ weights
    return score, float(y_train.mean()), bounds


def _average_ranks(values: np.ndarray) -> np.ndarray:
    """Ranks with ties averaged (no scipy dependency)."""

    values = np.asarray(values, dtype=float)
    order = np.argsort(values, kind="mergesort")
    ranks = np.empty(values.size, dtype=float)
    index = 0
    while index < values.size:
        stop = index
        while (
            stop + 1 < values.size
            and values[order[stop + 1]] == values[order[index]]
        ):
            stop += 1
        ranks[order[index : stop + 1]] = (index + stop) / 2.0 + 1.0
        index = stop + 1
    return ranks


def _spearman(left: Sequence[float], right: Sequence[float]) -> float | None:
    """Spearman correlation with average ranks; ``None`` if either side is flat."""

    a = _average_ranks(np.asarray(left, dtype=float))
    b = _average_ranks(np.asarray(right, dtype=float))
    if a.size < 2 or np.std(a) == 0.0 or np.std(b) == 0.0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _stationary_bootstrap_ci(
    values: Sequence[float],
    *,
    block: int = BOOTSTRAP_BLOCK,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    alpha: float = BOOTSTRAP_ALPHA,
) -> list[float | None]:
    """Percentile interval for the mean under a stationary block bootstrap.

    Blocks have a geometric length with mean ``block`` and wrap circularly
    (Politis–Romano).  The resampled series is the caller's row order; the
    walk-forward passes pooled rows in chronological order so serial
    dependence is preserved.  Seeded, so repeated calls return identical bytes.
    """

    values = np.asarray(values, dtype=float).reshape(-1)
    count = values.size
    if count == 0:
        return [None, None]
    if count == 1:
        return [float(values[0]), float(values[0])]
    if block < 1 or resamples < 1:
        raise ValueError("block and resamples must be positive")

    rng = np.random.default_rng(seed)
    probability = 1.0 / float(block)
    positions = np.arange(count)
    means = np.empty(int(resamples), dtype=float)
    for draw in range(int(resamples)):
        starts_block = rng.random(count) < probability
        starts_block[0] = True
        starts = rng.integers(0, count, size=count)
        block_start = np.maximum.accumulate(
            np.where(starts_block, starts, 0)
        )
        block_position = np.maximum.accumulate(
            np.where(starts_block, positions, 0)
        )
        sample = (block_start + (positions - block_position)) % count
        means[draw] = float(values[sample].mean())
    lower, upper = np.percentile(
        means, [100.0 * alpha / 2.0, 100.0 * (1.0 - alpha / 2.0)]
    )
    return [float(lower), float(upper)]


def decile_table(
    dataset: pl.DataFrame, scores: np.ndarray, *, bins: int = 10
) -> list[dict[str, Any]]:
    """Equal-count score bins, lowest score first.

    Rows are sorted by score with a stable sort, so ties keep the dataset's own
    (chronological) order and the split is deterministic.  Bin sizes differ by
    at most one because ``numpy.array_split`` distributes the remainder.  The
    first bin is decile ``1`` and the last is the top decile.

    ``median_markout_bp`` is the v3 headline; ``mean_markout_bp`` stays in the
    row for compatibility and is reported beside it, because the per-row
    markout is fat-tailed and a single fill can set the mean's sign.
    """

    if bins < 1:
        raise ValueError("bins must be positive")
    values = np.asarray(scores, dtype=float).reshape(-1)
    if values.size != dataset.height:
        raise ValueError(
            f"scores has {values.size} rows but dataset has {dataset.height}"
        )
    if values.size == 0:
        return []
    if not np.isfinite(values).all():
        raise ValueError("scores must be finite")

    order = np.argsort(values, kind="mergesort")
    markout = dataset["markout_bp_30s"].to_numpy().astype(float)
    label = dataset["label"].to_numpy().astype(float)
    groups = np.array_split(order, min(int(bins), values.size))

    table: list[dict[str, Any]] = []
    for number, rows in enumerate(groups, start=1):
        if rows.size == 0:  # pragma: no cover - array_split never emits one
            continue
        table.append(
            {
                "decile": number,
                "n": int(rows.size),
                "median_markout_bp": float(np.median(markout[rows])),
                "mean_markout_bp": float(markout[rows].mean()),
                "hit_rate": float(label[rows].mean()),
                "score_lo": float(values[rows].min()),
                "score_hi": float(values[rows].max()),
            }
        )
    return table


def walk_forward_direction(
    dataset: pl.DataFrame,
    *,
    months: int = MONTHS_DEFAULT,
    min_positives: int = MIN_POSITIVES_DEFAULT,
) -> dict[str, Any]:
    """Rolling-origin direction model with pooled out-of-fold scores.

    Test months are the last ``months`` calendar months with at least
    ``min_positives`` positives; each is trained on every strictly earlier
    month.  The output carries the pooled AUC, per-month AUCs, the decile table
    (median and mean), the Spearman correlation between decile index and decile
    **median** markout, the top-decile winsorised mean with its stationary
    block-bootstrap interval, the overall winsorised mean, the winsorisation
    bounds used for each test month, the raw means and medians, and the pooled
    row count.
    """

    empty = {
        "pooled_auc": None,
        "monthly": [],
        "deciles": [],
        "spearman": None,
        "spearman_median": None,
        "spearman_mean": None,
        "top_decile_mean_bp": None,
        "top_decile_median_bp": None,
        "top_decile_winsor_mean_bp": None,
        "top_decile_ci": [None, None],
        "overall_mean_bp": None,
        "overall_median_bp": None,
        "overall_winsor_mean_bp": None,
        "winsor_bounds": [],
        "n": 0,
    }
    if dataset.height == 0:
        return empty

    specs = _fold_specs(
        dataset, months=months, min_positives=min_positives
    )

    pooled: list[pl.DataFrame] = []
    pooled_scores: list[np.ndarray] = []
    pooled_winsor: list[np.ndarray] = []
    winsor_bounds: list[dict[str, Any]] = []
    monthly: list[dict[str, Any]] = []
    for month, train_months in specs:
        train = dataset.filter(pl.col("month").is_in(train_months))
        test = dataset.filter(pl.col("month") == month)
        fitted = _fit_fold(train, test)
        if fitted is None:
            monthly.append(
                {
                    "month": month,
                    "auc": None,
                    "n": int(test.height),
                    "positives": int(test["label"].sum())
                    if test.height
                    else 0,
                }
            )
            continue
        score, _base_rate, bounds = fitted
        y_test = test["label"].to_numpy().astype(float)
        test_markout = test["markout_bp_30s"].to_numpy().astype(float)
        pooled.append(test)
        pooled_scores.append(score)
        # Training-fold bounds clip the test month; its own values never widen
        # or narrow the clip.
        pooled_winsor.append(np.clip(test_markout, bounds[0], bounds[1]))
        winsor_bounds.append(
            {
                "month": month,
                "lower_bp": float(bounds[0]),
                "upper_bp": float(bounds[1]),
            }
        )
        monthly.append(
            {
                "month": month,
                "auc": _auc(y_test, score),
                "n": int(test.height),
                "positives": int(y_test.sum()),
            }
        )

    if not pooled:
        empty["monthly"] = monthly
        return empty

    rows = pl.concat(pooled, how="vertical")
    scores = np.concatenate(pooled_scores)
    winsorised = np.concatenate(pooled_winsor)

    deciles = decile_table(rows, scores)
    spearman_median = (
        _spearman(
            [cell["decile"] for cell in deciles],
            [cell["median_markout_bp"] for cell in deciles],
        )
        if deciles
        else None
    )
    spearman_mean = (
        _spearman(
            [cell["decile"] for cell in deciles],
            [cell["mean_markout_bp"] for cell in deciles],
        )
        if deciles
        else None
    )
    markout = rows["markout_bp_30s"].to_numpy().astype(float)
    top_count = deciles[-1]["n"] if deciles else max(1, int(np.ceil(0.1 * scores.size)))
    order = np.argsort(scores, kind="mergesort")
    mask = np.zeros(scores.size, dtype=bool)
    mask[order[-top_count:]] = True
    # Selected in pooled row order (chronological), not score order, so the
    # stationary block bootstrap keeps the tape's serial dependence.
    top_raw = markout[mask]
    top_winsor = winsorised[mask]

    return {
        "pooled_auc": _auc(rows["label"].to_numpy().astype(float), scores),
        "monthly": monthly,
        "deciles": deciles,
        "spearman": spearman_median,
        "spearman_median": spearman_median,
        "spearman_mean": spearman_mean,
        "top_decile_mean_bp": float(top_raw.mean()),
        "top_decile_median_bp": float(np.median(top_raw)),
        "top_decile_winsor_mean_bp": float(top_winsor.mean()),
        "top_decile_ci": _stationary_bootstrap_ci(top_winsor),
        "overall_mean_bp": float(markout.mean()),
        "overall_median_bp": float(np.median(markout)),
        "overall_winsor_mean_bp": float(winsorised.mean()),
        "winsor_bounds": winsor_bounds,
        "n": int(scores.size),
    }


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------


def verdict(summary: Mapping[str, Any]) -> str:
    """Apply the frozen v3 acceptance rule, verbatim.

    ``directional`` only when the pooled out-of-fold AUC is at least 0.55, the
    Spearman correlation between decile index and decile **median** markout is
    at least 0.8, the top decile's **winsorised** mean markout is strictly above
    the overall winsorised mean, and its 5% stationary block-bootstrap interval
    excludes zero.  Otherwise ``not_directional``; no threshold search follows.
    """

    pooled = summary.get("pooled_auc")
    spearman = summary.get("spearman")
    top = summary.get("top_decile_winsor_mean_bp")
    overall = summary.get("overall_winsor_mean_bp")
    interval = list(summary.get("top_decile_ci") or [])
    if (
        pooled is None
        or spearman is None
        or top is None
        or overall is None
        or len(interval) != 2
        or interval[0] is None
        or interval[1] is None
    ):
        return "not_directional"

    lower = float(interval[0])
    upper = float(interval[1])
    if (
        float(pooled) >= AUC_ACCEPT
        and float(spearman) >= SPEARMAN_ACCEPT
        and float(top) > float(overall)
        and (lower > 0.0 or upper < 0.0)
    ):
        return "directional"
    return "not_directional"
