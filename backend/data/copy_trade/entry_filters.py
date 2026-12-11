"""Stage 3 entry-filter library: one pre-signal band at a time.

The study asks one narrow question: given the Stage 1 attribution sample, does
restricting copy entries to one pre-signal band change the per-trade outcome
distribution?  Each filter family is tested one band at a time, never combined,
and the estimate is chronological: an ``expanding`` month selection rule may act
only on months strictly before the month it decides, while ``full_sample`` is
reported as the in-sample upper bound it is.

Everything here is pure and deterministic: callers pass plain rows, nothing
reads the clock, the tape or the database, and no function invents a number.
Unresolved trades are counted, never zeroed into PnL.  Research only: no orders,
no venue credentials and no profitability claim.

Leakage rule
------------
Only ``signal_price`` (known at the decision instant) and
``wallet_settlement_roi`` (point-in-time wallet history) are filter fields.
``entry_price_bucket`` and ``copy_entry_vwap`` are post-delay information and
do not appear in this module.

Cluster unit
------------
Every interval is clustered by ``condition_id``: trades inside one market share
an outcome and are not independent observations.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import polars as pl

from backend.data.copy_trade.attribution import summarise_rows
from backend.data.copy_trade.entry_filter_contracts import (
    BOOTSTRAP,
    CLUSTER_COLUMN,
    COHORT_MODES,
    FILTER_FIELD,
    PRICE_BANDS,
    SELECTION_MODES,
    VALUE_COLUMN,
    WALLET_ROI_BANDS,
)
from backend.data.factors.walkforward_stats import (
    WalkforwardStatsError,
    adjust_p_values,
    clustered_bootstrap_ci,
    newey_west_paired_t,
)

__all__ = [
    "FILTER_FIELD",
    "SKIP_REASONS",
    "FilterSpec",
    "apply_filter",
    "evaluate",
    "holm_adjust",
    "monthly_net",
    "run_matrix",
    "select_specs",
    "specs_for_family",
]

#: Every row that leaves a band is counted under exactly one of these reasons.
SKIP_REASONS: tuple[str, ...] = (
    "unknown_feature",
    "insufficient_history",
    "out_of_band",
)

_BANDS_BY_FAMILY: dict[str, tuple[tuple[str, float | None, float | None], ...]] = {
    "price_band": PRICE_BANDS,
    "wallet_roi": WALLET_ROI_BANDS,
}

#: The last price band is closed on the right so a resolved certainty price is
#: never dropped by the grid (``p090_100`` includes ``x == 1.0``).
_LAST_PRICE_BAND_LABEL = PRICE_BANDS[-1][0]


@dataclass(frozen=True)
class FilterSpec:
    """One band of one filter family."""

    family: str
    label: str
    low: float | None
    high: float | None


def specs_for_family(family: str) -> tuple[FilterSpec, ...]:
    """The frozen band specs of ``family``, in registration order."""

    try:
        bands = _BANDS_BY_FAMILY[family]
    except KeyError:
        raise ValueError(
            f"unknown filter family: {family!r}; expected one of "
            f"{sorted(_BANDS_BY_FAMILY)}"
        ) from None
    return tuple(
        FilterSpec(family=family, label=label, low=low, high=high)
        for label, low, high in bands
    )


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _finite_number(value: Any) -> float | None:
    """``value`` as a finite float, or ``None`` for null/non-numeric/non-finite.

    Booleans are rejected rather than treated as 0/1: a flag is not a price, a
    return or a PnL.
    """

    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _require_finite(value: Any, *, name: str) -> float | None:
    """Return a finite float (or ``None``) or raise: nothing leaks NaN/Inf."""

    number = _finite_number(value)
    if value is not None and number is None:
        raise ValueError(f"{name} must be finite or null; got {value!r}")
    return number


def _row_delay(row: Mapping[str, Any]) -> int | None:
    """The row's delay in whole seconds.

    Artifacts carry ``delay_seconds``; ``delay_s`` is accepted as the same
    quantity so a caller holding either name still filters consistently.
    """

    value = row.get("delay_seconds")
    if value is None:
        value = row.get("delay_s")
    number = _finite_number(value)
    if number is None or number != int(number):
        return None
    return int(number)


def _resolved_nets(rows: Sequence[Mapping[str, Any]]) -> list[float]:
    nets: list[float] = []
    for row in rows:
        net = _finite_number(row.get(VALUE_COLUMN))
        if net is not None:
            nets.append(net)
    return nets


# ---------------------------------------------------------------------------
# coverage
# ---------------------------------------------------------------------------


def apply_filter(
    rows: Sequence[Mapping[str, Any]], spec: FilterSpec
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Split ``rows`` into the kept band and one counter per skip reason.

    A row whose ``wallet_insufficient_history`` flag is true is always
    ``insufficient_history``, whatever its feature value: the missing-data
    policy excludes it from the study.  A missing or non-finite feature value is
    ``unknown_feature``.  Membership is ``low <= x < high`` with a null bound
    open; the final price band also accepts ``x == 1.0``.  Kept rows are shallow
    copies so a caller can annotate them without touching the input.
    """

    field = FILTER_FIELD.get(spec.family)
    if field is None:
        raise ValueError(
            f"unknown filter family: {spec.family!r}; expected one of "
            f"{sorted(FILTER_FIELD)}"
        )

    counters: dict[str, int] = {"kept": 0}
    for reason in SKIP_REASONS:
        counters[reason] = 0

    low = -math.inf if spec.low is None else float(spec.low)
    high = math.inf if spec.high is None else float(spec.high)
    closes_at_one = (
        spec.family == "price_band"
        and spec.label == _LAST_PRICE_BAND_LABEL
        and spec.high == 1.0
    )

    kept: list[dict[str, Any]] = []
    for row in rows:
        if row.get("wallet_insufficient_history") is True:
            counters["insufficient_history"] += 1
            continue
        value = _finite_number(row.get(field))
        if value is None:
            counters["unknown_feature"] += 1
            continue
        if low <= value < high or (closes_at_one and value == high):
            kept.append(dict(row))
            counters["kept"] += 1
        else:
            counters["out_of_band"] += 1

    # A counter partition is the coverage contract: nothing is dropped silently.
    assert sum(counters.values()) == len(rows)
    return kept, counters


# ---------------------------------------------------------------------------
# monthly aggregation
# ---------------------------------------------------------------------------


def monthly_net(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per-month trade count and net PnL, ordered by ``decision_month``.

    An unresolved row (null net) is counted in ``n`` but never in
    ``n_resolved`` and contributes 0 to the month's net.  A month with no row is
    not fabricated; a row without a month cannot be placed and is skipped.
    """

    order: list[str] = []
    counts: dict[str, int] = {}
    resolved: dict[str, int] = {}
    nets: dict[str, list[float]] = {}

    for row in rows:
        month = row.get("decision_month")
        if month is None:
            continue
        key = str(month)
        if key not in counts:
            order.append(key)
            counts[key] = 0
            resolved[key] = 0
            nets[key] = []
        counts[key] += 1
        net = _finite_number(row.get(VALUE_COLUMN))
        if net is not None:
            resolved[key] += 1
            nets[key].append(net)

    return [
        {
            "month": month,
            "n": counts[month],
            "n_resolved": resolved[month],
            # A month with no resolved row has no net; report ``None`` rather
            # than a fabricated 0.0.
            "net_pnl_usd": (math.fsum(nets[month]) if resolved[month] else None),
        }
        for month in sorted(order)
    ]


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------


def evaluate(
    rows: Sequence[Mapping[str, Any]],
    *,
    n_boot: int = 1000,
    seed: int = 0,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Aggregate one kept band: totals, win rate, clustered CI and per market.

    The bootstrap interval is clustered by ``condition_id``.  Fewer than two
    usable clusters leave the interval ``None`` rather than raising away every
    other number in the matrix; the clustered function itself refuses the
    degenerate sample.
    """

    n = len(rows)
    nets: list[float] = []
    wins = 0
    per_condition: dict[str, list[Any]] = {}
    ci_values: list[float] = []
    ci_clusters: list[str] = []

    for row in rows:
        condition = row.get(CLUSTER_COLUMN)
        cluster = None if condition is None else str(condition)
        net = _finite_number(row.get(VALUE_COLUMN))

        if cluster is not None:
            bucket = per_condition.setdefault(cluster, [0, []])
            bucket[0] += 1

        if net is None:
            continue

        nets.append(net)
        if net > 0.0:
            wins += 1
        if cluster is not None:
            per_condition[cluster][1].append(net)
            ci_values.append(net)
            ci_clusters.append(cluster)

    n_resolved = len(nets)
    # Zero resolved rows have no total, no mean and no win rate; each stays
    # ``None`` instead of collapsing to 0.0.
    net_total = math.fsum(nets) if n_resolved else None
    mean_pnl = net_total / n_resolved if n_resolved else None
    win_rate = wins / n_resolved if n_resolved else None

    clustered_ci: dict[str, float | None] | None = None
    if len(set(ci_clusters)) >= 2:
        frame = pl.DataFrame(
            {VALUE_COLUMN: ci_values, CLUSTER_COLUMN: ci_clusters}
        )
        try:
            clustered_ci = clustered_bootstrap_ci(
                frame,
                VALUE_COLUMN,
                CLUSTER_COLUMN,
                n_boot=n_boot,
                seed=seed,
                alpha=alpha,
            )
        except WalkforwardStatsError:
            clustered_ci = None

    result: dict[str, Any] = {
        "n": n,
        "n_resolved": n_resolved,
        "net_pnl_usd": _require_finite(net_total, name="net_pnl_usd"),
        "mean_pnl_usd": _require_finite(mean_pnl, name="mean_pnl_usd"),
        "win_rate": _require_finite(win_rate, name="win_rate"),
        "unresolved": n - n_resolved,
        "clustered_ci": clustered_ci,
        "per_condition": [
            {
                "condition_id": condition,
                "n": int(per_condition[condition][0]),
                "n_resolved": len(per_condition[condition][1]),
                "net_pnl_usd": _require_finite(
                    (
                        math.fsum(per_condition[condition][1])
                        if per_condition[condition][1]
                        else None
                    ),
                    name=f"per_condition[{condition!r}].net_pnl_usd",
                ),
            }
            for condition in sorted(per_condition)
        ],
    }
    return result


# ---------------------------------------------------------------------------
# chronological selection
# ---------------------------------------------------------------------------

_REASON_INSUFFICIENT_PRIOR = "insufficient_prior"
_REASON_PRIOR_NET_NONPOSITIVE = "prior_net_nonpositive"
_REASON_IN_SAMPLE = "in_sample"

#: Epoch-seconds column that marks when a trade settled (UTC).
EXIT_TS_COLUMN = "exit_ts"


def _month_start_s(month: str) -> int:
    """UTC epoch seconds of the first instant of ``YYYY-MM``."""

    year_text, _, month_text = str(month).partition("-")
    return int(
        datetime(int(year_text), int(month_text), 1, tzinfo=timezone.utc).timestamp()
    )


def _settled_priors(
    rows: Sequence[Mapping[str, Any]], months: Sequence[str]
) -> list[tuple[int, float]]:
    """Resolved trade count and net from months strictly before each of ``months``.

    ``months`` must be strictly ascending.  For each month ``m`` the result is
    the same as scanning every row: a row counts only when its ``decision_month``
    is strictly before ``m``, its ``exit_ts`` is strictly before the start of
    ``m`` and its net is resolved.  A row with a missing ``exit_ts`` is not
    settled, and a settled row with a null net is not resolved: neither counts
    toward the selection minimum, so their count and net are never invented.

    One pass over the rows: each row is bucketed at the first month it can
    count toward, and the buckets are accumulated in month order.  The net of a
    prior is ``math.fsum`` over the same multiset of nets, which is exact and
    independent of row order, so the values are identical to a per-month scan.
    """

    starts = [_month_start_s(month) for month in months]
    buckets: list[list[float]] = [[] for _ in months]
    for row in rows:
        decided = row.get("decision_month")
        if decided is None:
            continue
        decided_key = str(decided)
        # The first month index strictly after the decision month.
        after_decided = bisect.bisect_right(months, decided_key)
        if after_decided >= len(months):
            continue
        exit_ts = row.get(EXIT_TS_COLUMN)
        if exit_ts is None:
            continue
        # The first month index whose start is strictly after the exit instant.
        after_exit = bisect.bisect_right(starts, int(exit_ts))
        net = _finite_number(row.get(VALUE_COLUMN))
        if net is None:
            continue
        first = max(after_decided, after_exit)
        if first < len(months):
            buckets[first].append(net)

    priors: list[tuple[int, float]] = []
    nets: list[float] = []
    for index in range(len(months)):
        nets.extend(buckets[index])
        priors.append((len(nets), (math.fsum(nets) if nets else 0.0)))
    return priors


def select_specs(
    rows: Sequence[Mapping[str, Any]],
    *,
    mode: str,
    spec: FilterSpec,
    min_selection_trades: int = 10,
) -> dict[str, Any]:
    """Expand a spec's monthly net into a month-by-month selection path.

    ``expanding`` decides month ``m`` on months strictly before ``m`` only: the
    month is selected when those months hold at least ``min_selection_trades``
    rows and a positive cumulative net.  The first month can never be selected
    (it has no prior) and is reported ``insufficient_prior``.  ``full_sample``
    selects every month as an in-sample upper bound, never as a selector.

    A month whose rows are all unresolved has ``net_pnl_usd = None``; it still
    counts towards ``n`` but contributes nothing positive to the cumulative
    net.  An empty selection has no net: ``selected_net_pnl_usd`` is ``None``,
    never a fabricated 0.0.
    """

    if mode not in SELECTION_MODES:
        raise ValueError(
            f"unknown selection mode: {mode!r}; expected one of "
            f"{list(SELECTION_MODES)}"
        )
    if min_selection_trades < 1:
        raise ValueError(
            f"min_selection_trades must be >= 1; got {min_selection_trades!r}"
        )

    monthly = monthly_net(rows)
    months: list[dict[str, Any]] = []
    selected: list[str] = []

    if mode == "full_sample":
        for entry in monthly:
            months.append(
                {
                    "month": entry["month"],
                    "n": entry["n"],
                    "n_resolved": entry["n_resolved"],
                    "net_pnl_usd": entry["net_pnl_usd"],
                    "selected": True,
                    "reason": _REASON_IN_SAMPLE,
                }
            )
            selected.append(entry["month"])
    else:
        # Month m is decided on rows that were decided in an earlier month AND
        # had settled (exit_ts) before m starts.  A trade decided in m-1 that
        # is still open when m starts is not yet known, so it cannot count.
        # A row without the exit_ts key cannot be placed in time; refuse it
        # rather than silently treating every such row as unsettled.
        for row in rows:
            if EXIT_TS_COLUMN not in row:
                raise ValueError(
                    f"expanding selection requires the {EXIT_TS_COLUMN!r} column "
                    "on every row; a row is missing it"
                )
        priors = _settled_priors(rows, [entry["month"] for entry in monthly])
        for entry, (prior_n, prior_net) in zip(monthly, priors):
            if prior_n >= min_selection_trades and prior_net > 0.0:
                is_selected = True
                reason = None
            elif prior_n < min_selection_trades:
                is_selected = False
                reason = _REASON_INSUFFICIENT_PRIOR
            else:
                is_selected = False
                reason = _REASON_PRIOR_NET_NONPOSITIVE
            months.append(
                {
                    "month": entry["month"],
                    "n": entry["n"],
                    "n_resolved": entry["n_resolved"],
                    "net_pnl_usd": entry["net_pnl_usd"],
                    "selected": is_selected,
                    "reason": reason,
                }
            )
            if is_selected:
                selected.append(entry["month"])

    by_month = {entry["month"]: entry for entry in months}
    selected_n = sum(by_month[month]["n"] for month in selected)
    selected_nets = [
        by_month[month]["net_pnl_usd"]
        for month in selected
        if by_month[month]["net_pnl_usd"] is not None
    ]
    return {
        "mode": mode,
        "label": spec.label,
        "months": months,
        "selected_months": selected,
        "selected_n": selected_n,
        # No selected row, or no selected resolved row, has no net.
        "selected_net_pnl_usd": (math.fsum(selected_nets) if selected_nets else None),
    }


# ---------------------------------------------------------------------------
# multiplicity
# ---------------------------------------------------------------------------


def holm_adjust(
    entries: Sequence[Mapping[str, Any]], *, alpha: float = 0.05
) -> list[dict[str, Any]]:
    """Holm-adjust ``p_raw`` across the family, preserving input order."""

    p_values = [entry.get("p_raw") for entry in entries]
    adjusted = adjust_p_values(p_values, method="holm", alpha=alpha)
    return [
        {
            "label": entry.get("label"),
            "p_raw": test["p_raw"],
            "p_adj": test["p_adjusted"],
        }
        for entry, test in zip(entries, adjusted["tests"])
    ]


# ---------------------------------------------------------------------------
# the family x cohort x delay matrix cell
# ---------------------------------------------------------------------------


def run_matrix(
    rows: Sequence[Mapping[str, Any]],
    *,
    family: str,
    cohort: str,
    delay_s: int,
    mode: str,
    min_selection_trades: int = 10,
) -> dict[str, Any]:
    """One matrix cell: every band of ``family`` against the same baseline.

    The baseline is every row of the same cohort and delay, unfiltered.  The
    paired test compares the band's monthly net with the baseline's month by
    month, lag 0; raw p-values are Holm-adjusted across the family.  In
    ``full_sample`` every shared month feeds the test, while in ``expanding``
    only the months the walk-forward path selected do.
    """

    specs = specs_for_family(family)
    if mode not in SELECTION_MODES:
        raise ValueError(
            f"unknown selection mode: {mode!r}; expected one of "
            f"{list(SELECTION_MODES)}"
        )
    if mode not in COHORT_MODES.get(cohort, ()):
        raise ValueError(
            f"mode {mode!r} is not registered for cohort {cohort!r}; "
            f"registered modes are {list(COHORT_MODES.get(cohort, ()))}"
        )

    cohort_rows = [
        row
        for row in rows
        if row.get("cohort") == cohort and _row_delay(row) == delay_s
    ]

    baseline_summary = summarise_rows(cohort_rows)
    baseline_resolved = int(
        baseline_summary["settlement_n"] + baseline_summary["wallet_sell_n"]
    )
    baseline = {
        "n": int(baseline_summary["n"]),
        "n_resolved": baseline_resolved,
        # A baseline with no resolved row has no net; summing an empty set to
        # ``0.0`` would fabricate a number (the same class as the band fix).
        "net_pnl_usd": (
            float(baseline_summary["total_net_usd"])
            if baseline_resolved
            else None
        ),
    }
    baseline_monthly = {
        entry["month"]: entry["net_pnl_usd"] for entry in monthly_net(cohort_rows)
    }

    items: list[dict[str, Any]] = []
    for spec in specs:
        kept, coverage = apply_filter(cohort_rows, spec)
        evaluated = evaluate(
            kept,
            n_boot=BOOTSTRAP["n_boot"],
            seed=BOOTSTRAP["seed"],
            alpha=BOOTSTRAP["alpha"],
        )
        walk_forward = select_specs(
            kept,
            mode=mode,
            spec=spec,
            min_selection_trades=min_selection_trades,
        )
        spec_monthly = {
            entry["month"]: entry["net_pnl_usd"]
            for entry in monthly_net(kept)
        }
        if mode == "expanding":
            # The expanding p-value must read exactly the months the path
            # selected, never an unselected month's out-of-sample net.
            candidates = set(walk_forward["selected_months"])
        else:
            candidates = set(spec_monthly)
        # A month with no resolved row on either side has no paired
        # difference; pairing a ``None`` would invent one.
        paired_months = [
            month
            for month in sorted(candidates & set(baseline_monthly))
            if spec_monthly.get(month) is not None
            and baseline_monthly.get(month) is not None
        ]
        differences = [
            spec_monthly[month] - baseline_monthly[month]
            for month in paired_months
        ]
        paired = newey_west_paired_t(differences, lag=0)
        items.append(
            {
                "label": spec.label,
                "coverage": coverage,
                "evaluated": evaluated,
                "walk_forward": walk_forward,
                "paired": paired,
                "paired_months": paired_months,
                "p_raw": paired["p_two_sided"],
            }
        )

    adjusted = holm_adjust(items)
    specs_out: list[dict[str, Any]] = []
    for item, correction in zip(items, adjusted):
        # The order is fixed by construction; the guard keeps a future edit from
        # silently pairing a label with another band's p-value.
        assert correction["label"] == item["label"]
        specs_out.append(
            {
                "label": item["label"],
                "coverage": item["coverage"],
                "evaluated": item["evaluated"],
                "walk_forward": item["walk_forward"],
                "paired": item["paired"],
                "paired_months": item["paired_months"],
                "p_raw": correction["p_raw"],
                "p_adj": correction["p_adj"],
            }
        )

    return {
        "family": family,
        "cohort": cohort,
        "delay_s": delay_s,
        "mode": mode,
        "n_rows": len(cohort_rows),
        "baseline": baseline,
        "specs": specs_out,
    }
