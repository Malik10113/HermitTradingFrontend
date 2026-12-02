#!/usr/bin/env python
"""Walk-forward validation of the A2/A3 trader-selection rules.

The monthly leaderboards say who *looked* sharp at a month end.  This runner
asks the falsification question: did those cohorts go on to earn a better
forward month than an ordinary active wallet?  It builds the full point-in-time
cohort panel, computes one-month-ahead realised returns per cohort member and
runs the clustered statistics from
:mod:`backend.data.factors.walkforward_stats`:

* a wallet-clustered bootstrap percentile interval for each cohort's mean
  forward ROI (and its forward CLV);
* the paired monthly uplift of A2 and A3 over ``active_10k`` (the t-statistic
  and the positive-month hit rate across shared months);
* the whale ablation — the same numbers after dropping the ``n`` wallets with
  the largest cumulative forward PnL (``n`` in ``0, 5, 10``);
* concentration — the top-5 forward-PnL share, the Gini and the share of
  profitable wallets per cohort;
* the per-month cohort table, so an empty cohort month is visible instead of
  averaged away.

Every value is computed from the stored tape; nothing is read from the clock,
the network, or a prior report.  A metric that cannot be computed (too few
clusters, too few shared months, a zero-PnL cohort) is written as
``{"status": "not_available", "reason": ...}`` — never as a placeholder zero.

Two optional readings ride alongside the descriptive blocks.  Passing
``--preregistration docs/p0b_preregistration.json`` pins the run to a
specification frozen before it was executed: the horizon and decision delay
must equal the registered ones, the registered holdout months must be the
trailing months of the panel, and the ``verdict`` block tests each registered
hypothesis on those months only, with a Newey-West paired t-statistic and a
Holm/BH correction across the family.  The ``seasonal_windows`` block is always
written: it lists the June/July month ends and, per cohort, the summer months
with no member row and with members but no realised fill, because a summer hole
averaged into an annual mean is exactly the kind of artefact that makes a rule
look stable when it is not.

Output: ``var/factors/trader_walkforward.json`` (disposable, gitignored) with
the data version and the exact source paths the run read.

The run is split into two processes on purpose: building the full panel peaks
the resident set while DuckDB aggregates the 15.5M-row tape, and computing the
forward windows then loads the whole event cache again.  Running them in one
process added the two peaks together, so the runner exposes ``--panel-only``
(it writes ``var/cache/walkforward/panel.parquet``) and ``--from-panel`` (it
reads that panel and does the forward phase).  Measured peaks: 3,803 MiB for
``--panel-only`` and 5,069 MiB for ``--from-panel`` — the second phase carries
the clamped position ledger — so ``--max-rss-mb`` defaults to 6,144 MiB.  The
default ``--duckdb-memory-limit 1GB`` lets DuckDB spill into the same local
cache directory instead of growing the process.
"""

from __future__ import annotations

import argparse
import calendar
import json
import math
import os
import resource
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.config import ensure_dirs  # noqa: E402
from backend.data.factors.preregistration import (  # noqa: E402
    PreregistrationError,
    holdout_month_ends,
    hypotheses_for_family,
    load_preregistration,
    preregistration_hash,
    validate_preregistration,
)
from backend.data.factors.walkforward import (  # noqa: E402
    BUILDER_VERSION,
    COHORT_NAMES,
    build_wallet_month_panel,
    exclude_top_wallets,
    forward_returns,
)
from backend.data.factors.walkforward_stats import (  # noqa: E402
    WalkforwardStatsError,
    adjust_p_values,
    clustered_bootstrap_ci,
    concentration_stats,
    newey_west_paired_t,
    paired_mde_pp,
    paired_month_uplift,
    paired_power,
    student_t_two_sided_p,
)

#: The cohort every selection rule is measured against: an active wallet that
#: has traded at least the A2 notional floor, with no skill requirement.
BASELINE_COHORT = "active_10k"

#: The two rules under test, in the order the report presents them.
TESTED_COHORTS: tuple[str, ...] = ("a2_scalable_sharp", "a3_whale_sharp")

#: Whale-ablation sizes.  ``0`` is the unablated control.
ABLATION_SIZES: tuple[int, ...] = (0, 5, 10)

#: Minimum shared months for a paired month estimate (the module default).
MIN_PAIRED_MONTHS = 6

#: Calendar months the seasonal block reports as summer (``MM`` labels).  June
#: and July are the two month ends whose forward window is entirely inside the
#: football close season, so a rule that only trades in the other ten months
#: must not be summarised as if all twelve were equally populated.
SUMMER_MONTHS: tuple[str, ...] = ("06", "07")

#: In-memory ceiling for the shared DuckDB aggregation, enforced on the
#: ``backend.data.factors.leaderboards`` helper before any work starts.  The
#: helper's own default (4 GB) peaked above the run's 4 GB RSS budget once the
#: Polars panel sat alongside it, so this runner lowers the ceiling and lets
#: DuckDB spill into ``var/cache/walkforward`` instead.  Spill files are local
#: and disposable; the sibling data tree is only ever read.
DEFAULT_DUCKDB_MEMORY_LIMIT = "1GB"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def rss_mb() -> float:
    """Resident set size of this process so far, in MiB."""

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def progress(phase: str, *, last: str, next_: str) -> None:
    """One machine-readable progress line on stdout, flushed immediately."""

    print(
        f"PROGRESS {int(time.time())} phase={phase} rss_mb={rss_mb():.0f} "
        f"last={last} next={next_}",
        flush=True,
    )


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _not_available(reason: str) -> dict[str, Any]:
    return {"status": "not_available", "reason": reason}


def _pooled_roi(rows: pl.DataFrame) -> float | None:
    """Notional-weighted forward ROI over the rows that produced a fill."""

    realised = rows.filter(pl.col("forward_notional_usd") > 0.0)
    if realised.height == 0:
        return None
    notional = float(realised["forward_notional_usd"].sum())
    if notional <= 0.0:
        return None
    return _finite(float(realised["forward_pnl_usd"].sum()) / notional)


def _mean(values: pl.Series) -> float | None:
    return _finite(values.mean()) if values.len() else None


def _median(values: pl.Series) -> float | None:
    return _finite(values.median()) if values.len() else None


def _share(values: pl.Series, *, above: float) -> float | None:
    if not values.len():
        return None
    return _finite(float(values.gt(above).sum()) / float(values.len()))


def _p_from_t(t_stat: float | None) -> float | None:
    """Two-sided normal-approximation p-value for a t-statistic.

    Reported next to the t-statistic as a rough scale only: the paired sample
    has one observation per shared month, so the normal approximation is the
    honest-but-coarse reading, not an exact Student-t tail.
    """

    if t_stat is None:
        return None
    return _finite(math.erfc(abs(float(t_stat)) / math.sqrt(2.0)))


def _bootstrap(
    rows: pl.DataFrame, value_col: str, *, n_boot: int, seed: int
) -> dict[str, Any]:
    try:
        result = clustered_bootstrap_ci(
            rows, value_col, "wallet", n_boot=n_boot, seed=seed
        )
    except WalkforwardStatsError as exc:
        return _not_available(str(exc))
    return {
        "mean": result["mean"],
        "ci_low": result["ci_low"],
        "ci_high": result["ci_high"],
        "n_clusters": result["n_clusters"],
        "n_boot": n_boot,
        "seed": seed,
        "alpha": 0.05,
    }


# ---------------------------------------------------------------------------
# per-cohort description
# ---------------------------------------------------------------------------


def cohort_block(
    forward: pl.DataFrame, cohort: str, *, n_boot: int, seed: int
) -> dict[str, Any]:
    """One cohort's forward-return distribution and clustered interval."""

    rows = forward.filter(pl.col("cohort") == cohort)
    members = rows.height
    if members == 0:
        return _not_available(f"cohort {cohort!r} has no member row")
    dormant = rows.filter(pl.col("forward_fills") == 0).height
    realised = rows.filter(pl.col("forward_notional_usd") > 0.0)
    roi = rows["forward_roi"].drop_nulls()
    clv = rows["forward_clv"].drop_nulls()
    return {
        "members": members,
        "wallets": int(rows["wallet"].n_unique()),
        "months": int(rows["month_end"].n_unique()),
        "with_realised_fills": realised.height,
        "dormant_share": _finite(dormant / members),
        "naked_sells": int(rows["forward_naked_sells"].sum()),
        "forward_notional_usd": _finite(
            float(realised["forward_notional_usd"].sum())
        ),
        "forward_pnl_usd": _finite(float(realised["forward_pnl_usd"].sum())),
        "pooled_forward_roi": _pooled_roi(rows),
        "mean_forward_roi": _mean(roi),
        "median_forward_roi": _median(roi),
        "positive_transition_rate": _share(roi, above=0.0),
        "mean_forward_clv": _mean(clv),
        "bootstrap_mean_roi": _bootstrap(rows, "forward_roi", n_boot=n_boot, seed=seed),
        "bootstrap_mean_clv": _bootstrap(rows, "forward_clv", n_boot=n_boot, seed=seed),
    }


# ---------------------------------------------------------------------------
# paired uplift
# ---------------------------------------------------------------------------


def paired_input(forward: pl.DataFrame) -> pl.DataFrame:
    """One row per member wallet-month with every cohort flag as a boolean.

    ``paired_month_uplift`` expects the two cohorts as boolean columns on the
    same frame, because a wallet may belong to both; the forward frame is long
    over cohorts, so the flags are derived from its ``cohort`` label.  A wallet
    in A3 is also flagged in A2 and ``active_10k`` by the panel itself, and its
    rows for those cohorts carry the same forward ROI.
    """

    return forward.select(
        pl.col("month_end").dt.strftime("%Y-%m").alias("month"),
        pl.col("forward_roi"),
        *[
            (pl.col("cohort") == name).alias(name)
            for name in COHORT_NAMES
        ],
    )


def paired(
    wide: pl.DataFrame,
    cohort_a: str,
    cohort_b: str,
    *,
    min_months: int = MIN_PAIRED_MONTHS,
) -> dict[str, Any]:
    try:
        result = paired_month_uplift(
            wide,
            "month",
            cohort_a,
            cohort_b,
            "forward_roi",
            min_months=min_months,
        )
    except WalkforwardStatsError as exc:
        return _not_available(str(exc))
    result["p_normal_two_sided"] = _p_from_t(result["t_stat"])
    return result


# ---------------------------------------------------------------------------
# concentration and per-month coverage
# ---------------------------------------------------------------------------


def concentration_block(forward: pl.DataFrame, cohort: str) -> dict[str, Any]:
    rows = forward.filter(pl.col("cohort") == cohort)
    if rows.height == 0:
        return _not_available(f"cohort {cohort!r} has no member row")
    try:
        return concentration_stats(
            rows, "wallet", "forward_pnl_usd", top_n=5
        )
    except WalkforwardStatsError as exc:
        return _not_available(str(exc))


def per_month_table(forward: pl.DataFrame) -> list[dict[str, Any]]:
    """Members, realised transitions and pooled/mean ROI per cohort-month."""

    members = (
        forward.group_by(["cohort", "month_end"])
        .agg(
            pl.len().alias("members"),
            (pl.col("forward_fills") > 0).sum().alias("with_realised_fills"),
        )
        .sort(["cohort", "month_end"])
    )
    realised = forward.filter(pl.col("forward_notional_usd") > 0.0)
    results = (
        realised.group_by(["cohort", "month_end"])
        .agg(
            pl.col("forward_notional_usd").sum().alias("notional"),
            pl.col("forward_pnl_usd").sum().alias("pnl"),
            pl.col("forward_roi").mean().alias("mean_roi"),
            pl.col("forward_roi").median().alias("median_roi"),
            (pl.col("forward_roi") > 0.0).sum().alias("positive"),
            pl.col("forward_roi").count().alias("n"),
        )
        .sort(["cohort", "month_end"])
    )
    joined = members.join(results, on=["cohort", "month_end"], how="left")
    table: list[dict[str, Any]] = []
    for row in joined.iter_rows(named=True):
        notional = row["notional"]
        pooled = (
            _finite(float(row["pnl"]) / float(notional))
            if notional is not None and float(notional) > 0.0
            else None
        )
        count = row["n"]
        table.append(
            {
                "cohort": row["cohort"],
                "month": row["month_end"].strftime("%Y-%m"),
                "members": int(row["members"]),
                "with_realised_fills": int(row["with_realised_fills"]),
                "pooled_forward_roi": pooled,
                "mean_forward_roi": _finite(row["mean_roi"]),
                "median_forward_roi": _finite(row["median_roi"]),
                "positive_transition_rate": (
                    _finite(float(row["positive"]) / float(count))
                    if count
                    else None
                ),
            }
        )
    return table


def month_coverage(
    table: list[dict[str, Any]], months: list[str], cohort: str
) -> dict[str, Any]:
    present = {
        row["month"]: row["members"] for row in table if row["cohort"] == cohort
    }
    missing = [month for month in months if month not in present]
    return {
        "months_present": len(present),
        "months_total": len(months),
        "empty_months": missing,
    }


# ---------------------------------------------------------------------------
# ablation
# ---------------------------------------------------------------------------


def ablation_block(
    forward: pl.DataFrame, n: int, *, n_boot: int, seed: int
) -> dict[str, Any]:
    filtered = exclude_top_wallets(forward, n=n)
    removed = int(forward["wallet"].n_unique() - filtered["wallet"].n_unique())
    wide = paired_input(filtered)
    entry: dict[str, Any] = {
        "exclude_top_n": n,
        "wallets_removed": removed,
        "forward_rows": filtered.height,
        "cohorts": {},
        "paired": {},
    }
    for cohort in COHORT_NAMES:
        rows = filtered.filter(pl.col("cohort") == cohort)
        if rows.height == 0:
            entry["cohorts"][cohort] = _not_available(
                f"cohort {cohort!r} has no member row after ablation"
            )
            continue
        roi = rows["forward_roi"].drop_nulls()
        entry["cohorts"][cohort] = {
            "members": rows.height,
            "pooled_forward_roi": _pooled_roi(rows),
            "mean_forward_roi": _mean(roi),
            "positive_transition_rate": _share(roi, above=0.0),
            "bootstrap_mean_roi": _bootstrap(
                rows, "forward_roi", n_boot=n_boot, seed=seed
            ),
        }
    for cohort in TESTED_COHORTS:
        entry["paired"][f"{cohort}_vs_{BASELINE_COHORT}"] = paired(
            wide, cohort, BASELINE_COHORT
        )
    return entry


# ---------------------------------------------------------------------------
# pre-registration and seasonal windows
# ---------------------------------------------------------------------------


class PreregistrationGuardError(RuntimeError):
    """A registered run whose panel cannot honour the registration as written.

    The holdout months can only be checked against the months the tape actually
    produced, so this is raised after the panel exists.  :func:`main` catches
    it, prints the message on stderr and exits ``2`` without writing an
    artifact: a run that cannot reproduce its registration is not the
    pre-registered experiment.
    """


def repo_relative_path(value: str) -> str:
    """``value`` as a repo-relative POSIX path when it resolves under the root.

    A manifest that records an absolute home-directory path is not portable, and
    one that records a made-up relative path is misleading; so the path is
    reported relative only when it genuinely lies inside the repository, and is
    otherwise copied exactly as the operator typed it.
    """

    root = Path(__file__).resolve().parent.parent
    try:
        return Path(value).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return value


def _month_labels(frame: pl.DataFrame) -> list[str]:
    """The frame's ``month_end`` column as sorted ``YYYY-MM`` labels."""

    if frame.height == 0 or "month_end" not in frame.columns:
        return []
    return (
        frame.select(pl.col("month_end").dt.strftime("%Y-%m").alias("month"))[
            "month"
        ]
        .drop_nulls()
        .unique()
        .sort()
        .to_list()
    )


def spec_run_mismatch(
    spec: dict, *, horizon_months: int, decision_delay_days: int
) -> str | None:
    """The first registered field this run does not reproduce, or ``None``.

    Returns ``"<hypothesis-id>.<field> <registered> != <cli>"``.  Both the
    horizon and the decision delay change what the forward window measures, so
    a run whose knobs drifted from the registration must not be written out
    under the registered name.
    """

    family = spec["multiplicity"]["family"]
    for hypothesis in hypotheses_for_family(spec, family):
        for field, cli_value in (
            ("horizon_months", int(horizon_months)),
            ("decision_delay_days", int(decision_delay_days)),
        ):
            registered = int(hypothesis[field])
            if registered != cli_value:
                return f"{hypothesis['id']}.{field} {registered} != {cli_value}"
    return None


def _registered_outcome_labels(spec: dict) -> list[str]:
    """Every ``YYYY-MM`` label the registration names as a window's outcome."""

    evaluation = spec.get("evaluation") or {}
    mapping = evaluation.get("outcome_months") or {}
    labels: list[str] = []
    for months in mapping.values():
        labels.extend(str(label) for label in months)
    return labels


def holdout_suffix_problem(spec: dict, months: Sequence[str]) -> str | None:
    """Why the registered holdout months are not a suffix of the panel months.

    The holdout has to be the *tail* of the panel: a registered block that
    skipped a month in the middle would let a later month be summarised as if
    it were part of a contiguous out-of-sample window, and a registered month
    the panel never produced cannot be evaluated at all.

    A ``window_mode`` of ``"next_trading"`` makes the tail gap-aware: the
    registered decision months end at the last registered label, but a decision
    month's forward window can reach a later *outcome* month, so the panel is
    allowed to walk from ``registered[0]`` through the latest label the
    registration names — registered, outcome or ``excluded_months``.  Past that
    point every panel month must be an explicitly excluded one; anything else
    is a month the registration never accounted for, and the reason names it.
    ``"contiguous"`` (and any document without the field) keeps the plain
    suffix rule.
    """

    registered = holdout_month_ends(spec)
    panel_months = list(months)
    missing = [label for label in registered if label not in panel_months]
    if missing:
        return (
            "preregistration holdout month(s) absent from the panel months: "
            + ", ".join(missing)
        )
    evaluation = spec.get("evaluation") or {}
    window_mode = str(evaluation.get("window_mode", "contiguous"))
    if window_mode != "next_trading":
        tail = panel_months[-len(registered) :]
        if tail != registered:
            return (
                "preregistration holdout is not a suffix of the panel months: "
                f"registered {registered[0]}..{registered[-1]} but the panel ends "
                f"{panel_months[-1] if panel_months else 'never'}"
            )
        return None

    excluded = [str(label) for label in evaluation.get("excluded_months") or []]
    outcomes = _registered_outcome_labels(spec)
    span_start = min([*registered, *outcomes], key=str)
    span_end = max([*registered, *outcomes], key=str)
    accounted = set(registered) | set(outcomes) | set(excluded)
    span_problem = [
        label
        for label in panel_months
        if span_start <= label <= span_end and label not in accounted
    ]
    if span_problem:
        return (
            "preregistration next_trading window covers a panel month that is "
            "neither registered, an outcome month, nor excluded: "
            + ", ".join(span_problem)
        )
    beyond = [
        label for label in panel_months if label > span_end and label not in set(excluded)
    ]
    if beyond:
        return (
            "preregistration next_trading holdout ends at "
            f"{span_end} but later panel month(s) are not excluded: "
            + ", ".join(beyond)
        )
    return None


def holdout_frame(
    forward: pl.DataFrame, holdout_month_ends: Sequence[str]
) -> pl.DataFrame:
    """The forward rows whose month-end label is one of the registered months.

    The pre-registered verdict may read *only* these months; every descriptive
    block keeps the full panel.  The label is derived from the frame's own
    ``month_end`` column, so no column is added and no month is inferred from a
    file name or the clock.  A label passed here that has no row in the frame
    raises: the caller decides which registered months exist in the forward
    frame and reports the rest as ``missing_forward_month_ends``, so a month is
    never dropped silently.
    """

    labels = [str(month) for month in holdout_month_ends]
    if "month_end" not in forward.columns:
        raise ValueError("forward frame has no 'month_end' column")
    present = set(_month_labels(forward))
    missing = [label for label in labels if label not in present]
    if missing:
        raise ValueError(
            "holdout month(s) absent from the forward frame: " + ", ".join(missing)
        )
    label = pl.col("month_end").dt.strftime("%Y-%m")
    return forward.filter(label.is_in(labels))


def _paired_differences(
    forward: pl.DataFrame, cohort: str, baseline: str
) -> tuple[list[float], list[str], str | None]:
    """Within-month mean-ROI differences (cohort minus baseline), one per month.

    The mean is formed per cohort inside each month and only months where both
    sides have a non-null realised mean enter, so a month where one cohort is
    dormant is not a transition.  Returns the differences in month order, the
    ``YYYY-MM`` labels of exactly the months that produced them (ascending, the
    per-hypothesis paired sample), and a short reason when they cannot be
    formed.
    """

    if forward.height == 0 or "month_end" not in forward.columns:
        return [], [], "the holdout frame has no row"
    if "forward_roi" not in forward.columns:
        return [], [], "the forward frame has no forward_roi column"
    wide = paired_input(forward)
    for name in (cohort, baseline):
        if name not in wide.columns:
            return [], [], f"cohort {name!r} is not a forward-frame cohort"
    per_month = (
        wide.group_by("month")
        .agg(
            pl.col("forward_roi").filter(pl.col(cohort)).mean().alias("mean_cohort"),
            pl.col("forward_roi")
            .filter(pl.col(baseline))
            .mean()
            .alias("mean_baseline"),
        )
        .drop_nulls(["mean_cohort", "mean_baseline"])
        .sort("month")
    )
    rows = list(per_month.iter_rows(named=True))
    differences = [
        float(row["mean_cohort"]) - float(row["mean_baseline"]) for row in rows
    ]
    months = [str(row["month"]) for row in rows]
    if not all(math.isfinite(value) for value in differences):
        return [], [], "a paired month difference was not finite"
    if not differences:
        return [], [], (
            f"no holdout month carries rows for both {cohort!r} and {baseline!r}"
        )
    return differences, months, None


def _power_fields(
    differences: Sequence[float],
    *,
    alpha: float,
    se: float | None = None,
) -> dict[str, float | None]:
    """Power and minimum detectable effect of one paired month sample.

    ``alpha`` is the *per-test* threshold (the registered family alpha divided
    by the registered family size, i.e. the first Holm step), and the
    differences are the ROI-fraction month differences the verdict tests.  When
    ``se`` is given it is the same Newey-West HAC standard error of the mean
    that the verdict's t-statistic uses; the power and MDE then describe the
    registered test rather than an iid approximation of it.  The MDE comes back
    in percentage points.  A sample that cannot support the statement — fewer
    than two months, zero spread — reports ``None`` for both, never a
    placeholder number.
    """

    count = len(differences)
    if count < 2:
        return {"power": None, "mde_pp": None}
    mean = math.fsum(differences) / count
    if se is not None:
        return {
            "power": _finite(paired_power(mean, 0.0, count, alpha=alpha, se=se)),
            "mde_pp": _finite(paired_mde_pp(mean, 0.0, count, alpha=alpha, se=se)),
        }
    variance = math.fsum((value - mean) ** 2 for value in differences) / (count - 1)
    sd = math.sqrt(variance) if variance > 0.0 else 0.0
    return {
        "power": _finite(paired_power(mean, sd, count, alpha=alpha)),
        "mde_pp": _finite(paired_mde_pp(mean, sd, count, alpha=alpha)),
    }


def _month_end_datetime(label: str) -> datetime:
    year, month = (int(part) for part in label.split("-"))
    last = calendar.monthrange(year, month)[1]
    return datetime(year, month, last, 23, 59, 59, 999999, tzinfo=timezone.utc)


def _shift_month(label: str, count: int) -> str:
    year, month = (int(part) for part in label.split("-"))
    index = year * 12 + month - 1 + count
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def partial_window_months(
    spec: dict, coverage_end: datetime | None
) -> list[str]:
    """Registered decision months whose forward window outruns the tape.

    A month is partial when the last month of its outcome window ends after the
    last observed fill.  The window itself is never shortened and no month is
    dropped: the label is reported so a reader knows the last month mixes a few
    days of the next month into its ROI.
    """

    if coverage_end is None:
        return []
    if coverage_end.tzinfo is None:
        coverage_end = coverage_end.replace(tzinfo=timezone.utc)
    evaluation = spec.get("evaluation") or {}
    mode = str(evaluation.get("window_mode", "contiguous"))
    outcome_map = evaluation.get("outcome_months") or {}
    horizons = {
        int(hypothesis["horizon_months"])
        for hypothesis in hypotheses_for_family(
            spec, spec["multiplicity"]["family"]
        )
    }
    horizon = horizons.pop() if len(horizons) == 1 else None
    partial: list[str] = []
    for label in holdout_month_ends(spec):
        if mode == "next_trading" and label in outcome_map:
            end_label = str(outcome_map[label][-1])
        elif horizon is not None:
            end_label = _shift_month(label, horizon)
        else:
            continue
        if _month_end_datetime(end_label) > coverage_end:
            partial.append(label)
    return partial


def _coverage_end_utc(tape_path: str | Path) -> datetime | None:
    """Last fill timestamp in the tape, in UTC; ``None`` when unreadable."""

    try:
        value = (
            pl.scan_parquet(tape_path)
            .select(pl.col("timestamp").max())
            .collect()
            .item()
        )
    except Exception:
        return None
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


def verdict_block(
    spec: dict,
    forward: pl.DataFrame,
    missing_forward_month_ends: Sequence[str] = (),
    coverage_end: datetime | None = None,
) -> dict:
    """The registered inference over an already holdout-filtered frame.

    Each hypothesis compares its cohort with its baseline month by month inside
    the registered months, tests the paired mean difference with a Newey-West
    HAC standard error at the registered lag, and reads the two-sided p-value
    from the registered reference distribution — Student-t with
    ``df = n_months - 1``, not the normal approximation.  The registered family
    is corrected as a whole: every registered hypothesis enters
    :func:`adjust_p_values`, an unevaluable one at the neutral placeholder
    ``1.0``, so the surviving p-values are multiplied by the full number of
    registered looks.  ``reject`` follows the adjusted p-value.

    ``evaluated_month_ends`` is the verdict-level view: the sorted labels the
    holdout-filtered forward frame carries.  Which of those months actually
    enters a hypothesis's paired sample is reported per hypothesis in
    ``paired_month_ends``, because a month where one side has no realised mean
    is present in the frame but not in the difference.  A registered month with
    no forward row at all is named in ``missing_forward_month_ends`` (registered
    order), stays in ``holdout_month_ends`` and is excluded from both evaluated
    views: it is reported as missing, never imputed or filled with a zero.

    A hypothesis with fewer than :data:`MIN_PAIRED_MONTHS` shared months, or one
    whose paired sample has no finite standard error, is ``not_evaluable`` with
    a reason and null inference fields — never a zero, and never a number read
    as a result.  ``family_size`` stays the registered count; ``n_evaluable``
    says how many of them produced a p-value.

    An evaluable hypothesis also carries ``power`` (the two-sided paired t-test
    power at the first Holm threshold, ``alpha / family_size``) and ``mde_pp``
    (the smallest paired difference, in percentage points, that sample would
    have detected with 80% power).  Both use the same Newey-West HAC standard
    error as the t-statistic, so they describe the registered test rather than
    an iid approximation of it.  They are ``None`` when the sample cannot
    support the statement, and they describe the *test*, never a return: an
    underpowered null is an absence of evidence, not evidence of absence.

    ``window_mode`` is copied from the registration (``"contiguous"`` when the
    document predates the gap-aware window), ``excluded_months`` is the
    registered exclusion list (``[]`` when absent) and ``trading_months`` is
    every ``YYYY-MM`` label the holdout-filtered forward frame carries, so a
    reader can see which months were actually traded and which were ruled out
    by rule rather than missing.
    """

    family = spec["multiplicity"]["family"]
    hypotheses = hypotheses_for_family(spec, family)
    method = spec["multiplicity"]["method"]
    alpha = float(spec["multiplicity"]["alpha"])
    lag = int(spec["overlap"]["lag"])
    evaluation = spec.get("evaluation") or {}
    window_mode = str(evaluation.get("window_mode", "contiguous"))
    excluded_months = [str(label) for label in evaluation.get("excluded_months") or []]
    registered = holdout_month_ends(spec)
    registered_set = set(registered)
    trading_months = _month_labels(forward)
    present_labels = set(trading_months)
    evaluated = sorted(
        label for label in present_labels if label in registered_set
    )
    absent = set(str(label) for label in missing_forward_month_ends)
    missing = [
        label
        for label in registered
        if label in absent and label not in present_labels
    ]
    # The first Holm step compares against alpha / m; a power statement made at
    # the unadjusted 0.05 would describe a test the verdict never runs.
    per_test_alpha = alpha / len(hypotheses)

    entries: list[dict[str, Any]] = []
    correction_input: list[float] = []
    n_evaluable = 0
    for hypothesis in hypotheses:
        cohort = hypothesis["cohort"]
        baseline = hypothesis["baseline"]
        differences, paired_months, reason = _paired_differences(
            forward, cohort, baseline
        )
        entry: dict[str, Any] = {
            "id": hypothesis["id"],
            "cohort": cohort,
            "baseline": baseline,
            "horizon_months": int(hypothesis["horizon_months"]),
            "decision_delay_days": int(hypothesis["decision_delay_days"]),
            "n_months": len(differences),
            "paired_month_ends": paired_months,
            "mean_diff_pp": None,
            "t_stat": None,
            "p_raw": None,
            "p_adjusted": None,
            "reject": None,
            "power": None,
            "mde_pp": None,
            "outcome": "not_evaluable",
            "reason": reason,
        }
        if reason is None:
            if len(differences) < MIN_PAIRED_MONTHS:
                entry["reason"] = (
                    f"fewer than {MIN_PAIRED_MONTHS} shared holdout months"
                )
            else:
                try:
                    test = newey_west_paired_t(differences, lag=lag)
                except WalkforwardStatsError as exc:
                    entry["reason"] = f"paired test not computable ({exc})"
                else:
                    t_stat = _finite(test["t_stat"])
                    if t_stat is None:
                        entry["reason"] = (
                            "paired differences have no finite standard error"
                        )
                    else:
                        # The registered reference: Student-t with one
                        # observation per shared month, so df = n_months - 1.
                        p_raw = _finite(
                            student_t_two_sided_p(t_stat, len(differences) - 1)
                        )
                        if p_raw is None:
                            entry["reason"] = (
                                "the registered Student-t tail returned no "
                                "finite p-value"
                            )
                        else:
                            entry["mean_diff_pp"] = _finite(
                                100.0 * float(test["mean"])
                            )
                            entry["t_stat"] = t_stat
                            entry["p_raw"] = p_raw
                            entry.update(
                                _power_fields(
                                    differences,
                                    alpha=per_test_alpha,
                                    se=_finite(test["se"]),
                                )
                            )
        if entry["p_raw"] is None:
            # Not evaluable still occupies its slot in the registered family:
            # the neutral placeholder keeps the other p-values multiplied by
            # the registered number of looks instead of silently shrinking m.
            correction_input.append(1.0)
        else:
            n_evaluable += 1
            correction_input.append(float(entry["p_raw"]))
        entries.append(entry)

    adjusted = adjust_p_values(correction_input, method=method, alpha=alpha)
    for entry, test in zip(entries, adjusted["tests"]):
        if entry["p_raw"] is None:
            # The placeholder was a correction input only; a hypothesis with no
            # p-value reports no inference at all.
            continue
        entry["p_adjusted"] = test["p_adjusted"]
        entry["reject"] = test["reject"]
        if entry["reject"] is True:
            entry["outcome"] = "reject_null"
        elif entry["reject"] is False:
            entry["outcome"] = "fail_to_reject"

    return {
        "mode": "preregistered",
        "method": method,
        "alpha": alpha,
        "p_method": "student_t_df_n_minus_1",
        "overlap": {"method": spec["overlap"]["method"], "lag": lag},
        "family": family,
        "family_size": len(hypotheses),
        "n_evaluable": n_evaluable,
        "window_mode": window_mode,
        "trading_months": trading_months,
        "excluded_months": excluded_months,
        "partial_window_months": partial_window_months(spec, coverage_end),
        "power_se": "newey_west",
        "power_alpha": per_test_alpha,
        "holdout_month_ends": registered,
        "evaluated_month_ends": evaluated,
        "missing_forward_month_ends": missing,
        "hypotheses": entries,
        "summary": {
            "rejected": sum(
                1 for entry in entries if entry["outcome"] == "reject_null"
            ),
            "failed": sum(
                1 for entry in entries if entry["outcome"] == "fail_to_reject"
            ),
            "not_evaluable": sum(
                1 for entry in entries if entry["outcome"] == "not_evaluable"
            ),
        },
    }


def _is_summer(label: str) -> bool:
    """Whether a ``YYYY-MM`` label names a summer month (June or July)."""

    return len(label) >= 7 and label[5:7] in SUMMER_MONTHS


def seasonal_windows_block(
    per_month: list[dict], months: Sequence[str], cohorts: Sequence[str]
) -> dict:
    """Per-cohort summer coverage, derived from the per-month table.

    ``empty_month_ends`` is every panel month in which the cohort has no member
    row at all; ``summer_thin_months`` is every summer month where members
    exist but none produced a realised fill.  The two are different failures —
    a cohort that is absent in July and a cohort that is present but never
    fills in July — and both are invisible in an annual mean.  Nothing here
    hardcodes a year: the summer labels come from the panel's own months.
    """

    ordered = [str(label) for label in months]
    summer = [label for label in ordered if _is_summer(label)]
    per_cohort: dict[str, Any] = {}
    missing_summer: list[str] = []
    for cohort in cohorts:
        rows = {
            row["month"]: row
            for row in per_month
            if row.get("cohort") == cohort and "month" in row
        }
        empty = [
            label
            for label in ordered
            if label not in rows or int(rows[label].get("members") or 0) == 0
        ]
        empty_set = set(empty)
        summer_empty = [label for label in summer if label in empty_set]
        summer_thin = [
            label
            for label in summer
            if label in rows
            and int(rows[label].get("members") or 0) > 0
            and int(rows[label].get("with_realised_fills") or 0) == 0
        ]
        per_cohort[cohort] = {
            "empty_month_ends": empty,
            "summer_empty_months": summer_empty,
            "summer_thin_months": summer_thin,
        }
        if summer_empty:
            missing_summer.append(cohort)
    return {
        "summer_month_ends": summer,
        "per_cohort": per_cohort,
        "cohorts_missing_summer": missing_summer,
    }


# ---------------------------------------------------------------------------
# substrate
# ---------------------------------------------------------------------------


def resolve_sources(args: argparse.Namespace) -> dict[str, str]:
    events = Path(config.TRADER_TAPE_EVENTS_PATH)
    return {
        "tape": str(Path(args.tape) if args.tape else config.FOOTBALL_TAPE),
        "events_cache": str(events) if events.exists() else "absent",
        "settlement": str(
            Path(args.settlement) if args.settlement else config.SETTLEMENT_PATH
        ),
        "lifecycle": str(
            Path(args.lifecycle) if args.lifecycle else config.LIFECYCLE_PATH
        ),
        "results": str(config.MARKETS_RESULTS),
        "panel_cache": str(Path(args.panel_cache)),
        "output": str(Path(args.output)),
    }


def panel_meta(panel: pl.DataFrame) -> dict[str, Any]:
    months = sorted(panel["month"].unique().to_list())
    return {
        "rows": panel.height,
        "wallets": int(panel["wallet"].n_unique()),
        "months": len(months),
        "first_month": months[0] if months else None,
        "last_month": months[-1] if months else None,
        "data_version": panel["data_version"].drop_nulls().unique().to_list(),
    }


def write_panel(panel: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        panel.write_parquet(temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def build_artifact(args: argparse.Namespace) -> dict[str, Any] | None:
    sources = resolve_sources(args)
    panel_path = Path(args.panel_cache)
    spec = getattr(args, "preregistration_spec", None)

    if args.from_panel:
        progress("panel-load", last="sources resolved", next_="load cached panel")
        if not panel_path.exists():
            raise SystemExit(
                f"--from-panel given but {panel_path} does not exist; build it "
                "first with --panel-only"
            )
        panel = pl.read_parquet(panel_path)
        panel_meta_block = panel_meta(panel)
    else:
        progress("panel", last="sources resolved", next_="build wallet-month panel")
        panel = build_wallet_month_panel(
            tape_path=args.tape,
            lifecycle_path=args.lifecycle,
            settlement_path=args.settlement,
            markets_path=args.markets,
        )
        if panel.height == 0:
            raise SystemExit("panel is empty: no eligible wallet-month in the tape")
        panel_meta_block = panel_meta(panel)

    months = sorted(panel["month"].unique().to_list())
    evaluation = (spec or {}).get("evaluation") or {}
    window_mode = str(evaluation.get("window_mode", "contiguous"))
    outcome_months = evaluation.get("outcome_months")

    # The registered holdout months can only be checked against the months the
    # tape produced, so the guard runs here — before either phase writes
    # anything — and refuses the run rather than building an artifact whose
    # holdout is not the registered block.
    if spec is not None:
        problem = holdout_suffix_problem(spec, months)
        if problem is not None:
            raise PreregistrationGuardError(problem)

    if args.panel_only and not args.from_panel:
        write_panel(panel, panel_path)
        print(
            f"panel rows={panel_meta_block['rows']} "
            f"wallets={panel_meta_block['wallets']} "
            f"months={panel_meta_block['months']} "
            f"{panel_meta_block['first_month']}..{panel_meta_block['last_month']}",
            flush=True,
        )
        print(f"panel_cache={panel_path}")
        print(f"peak_rss_mb={rss_mb():.1f}")
        progress("panel-only", last="panel written", next_="forward phase")
        return None

    print(
        f"panel rows={panel_meta_block['rows']} "
        f"wallets={panel_meta_block['wallets']} "
        f"months={panel_meta_block['months']} "
        f"{panel_meta_block['first_month']}..{panel_meta_block['last_month']}",
        flush=True,
    )

    progress("forward", last="panel built", next_="forward returns")
    forward = forward_returns(
        panel,
        args.tape,
        horizon_months=args.horizon_months,
        decision_delay_days=args.decision_delay_days,
        window_mode=window_mode,
        outcome_months=outcome_months,
        settlement_path=args.settlement,
        lifecycle_path=args.lifecycle,
        markets_path=args.markets,
    )
    if forward.height == 0:
        raise SystemExit("forward frame is empty: no cohort member month")
    forward_versions = forward["data_version"].drop_nulls().unique().to_list()
    if panel_meta_block["data_version"] != forward_versions:
        raise SystemExit(
            "panel and forward frame record different data versions: "
            f"{panel_meta_block['data_version']} vs {forward_versions}"
        )
    del panel

    progress("cohorts", last="forward returns", next_="cohort statistics")
    cohorts = {
        name: cohort_block(forward, name, n_boot=args.n_boot, seed=args.seed)
        for name in COHORT_NAMES
    }

    progress("paired", last="cohort statistics", next_="paired monthly uplift")
    wide = paired_input(forward)
    paired_blocks = {
        f"{cohort}_vs_{BASELINE_COHORT}": paired(wide, cohort, BASELINE_COHORT)
        for cohort in TESTED_COHORTS
    }

    progress("ablation", last="paired uplift", next_="whale ablations")
    ablations = [
        ablation_block(forward, n, n_boot=args.n_boot, seed=args.seed)
        for n in ABLATION_SIZES
    ]

    progress("concentration", last="ablations", next_="concentration and months")
    concentration = {name: concentration_block(forward, name) for name in COHORT_NAMES}
    table = per_month_table(forward)
    coverage = {name: month_coverage(table, months, name) for name in COHORT_NAMES}

    progress("seasonal", last="per-month table", next_="summer coverage")
    seasonal = seasonal_windows_block(table, months, COHORT_NAMES)

    registered: dict[str, Any] = {}
    if spec is not None:
        progress("verdict", last="seasonal coverage", next_="registered verdict")
        holdout = holdout_month_ends(spec)
        # A registered month with no forward row (an empty summer month-end is
        # the known case) is reported, not imputed and not a refusal: the
        # suffix guard above already proved every label is a panel month.
        forward_labels = set(_month_labels(forward))
        observed = [label for label in holdout if label in forward_labels]
        missing = [label for label in holdout if label not in forward_labels]
        try:
            verdict = verdict_block(
                spec,
                holdout_frame(forward, observed),
                missing_forward_month_ends=missing,
                coverage_end=_coverage_end_utc(sources["tape"]),
            )
        except ValueError as exc:
            # The guard above keeps a non-suffix registration out; a frame that
            # still cannot be filtered is a registration failure, not a crash.
            raise PreregistrationGuardError(
                f"preregistration holdout: {exc}"
            ) from exc
        registered = {
            "preregistration": {
                "id": spec["id"],
                "path": repo_relative_path(args.preregistration),
                "sha256": preregistration_hash(spec),
                "spec": spec,
            },
            # The verdict reads the registered holdout months only; every block
            # above keeps the full panel, and the verdict is the only
            # pre-registered inference in the artifact.
            "verdict": verdict,
        }

    artifact: dict[str, Any] = {
        "generated_by": "scripts/build_trader_walkforward.py",
        "builder_version": BUILDER_VERSION,
        "code_version": config.code_version(),
        "data_version": forward_versions[0] if forward_versions else None,
        "horizon_months": args.horizon_months,
        "decision_delay_days": args.decision_delay_days,
        "n_boot": args.n_boot,
        "seed": args.seed,
        "baseline_cohort": BASELINE_COHORT,
        "sources": sources,
        "panel": panel_meta_block,
        "forward": {
            "rows": forward.height,
            "wallets": int(forward["wallet"].n_unique()),
            "months": int(forward["month_end"].n_unique()),
            # Naked sells are excluded from PnL and notional (the clamped
            # position ledger); the count is reported so the exclusion is
            # visible rather than silent.  Counted once per wallet-month, not
            # once per cohort row the wallet appears in.
            "naked_sells": int(
                forward.unique(subset=["wallet", "month_index"])[
                    "forward_naked_sells"
                ].sum()
            ),
        },
        "cohorts": cohorts,
        "paired": paired_blocks,
        "ablations": ablations,
        "concentration": concentration,
        "cohort_month_coverage": coverage,
        "per_month": table,
        "seasonal_windows": seasonal,
        **registered,
    }
    return artifact


def write_artifact(artifact: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(f".{output.name}.{os.getpid()}.tmp")
    try:
        # ``allow_nan=False`` turns a non-finite value into a raise instead of
        # writing ``NaN``/``Infinity``, which are not JSON and which a reader
        # would otherwise have to guess about.
        temp.write_text(
            json.dumps(artifact, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
        os.replace(temp, output)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def print_summary(artifact: dict[str, Any]) -> None:
    print(f"artifact={artifact['sources']['output']}")
    print(f"data_version={artifact['data_version']}")
    print(
        f"panel_rows={artifact['panel']['rows']} "
        f"months={artifact['panel']['months']} "
        f"forward_rows={artifact['forward']['rows']} "
        f"forward_naked_sells={artifact['forward']['naked_sells']}"
    )
    for name, block in artifact["cohorts"].items():
        if block.get("status") == "not_available":
            print(f"{name}: not available ({block['reason']})")
            continue
        ci = block["bootstrap_mean_roi"]
        interval = (
            f"[{ci['ci_low']}, {ci['ci_high']}]"
            if ci.get("status") != "not_available"
            else "not available"
        )
        print(
            f"{name}: members={block['members']} wallets={block['wallets']} "
            f"pooled_roi={block['pooled_forward_roi']} "
            f"mean_roi={block['mean_forward_roi']} "
            f"median_roi={block['median_forward_roi']} "
            f"positive={block['positive_transition_rate']} ci={interval}"
        )
    for name, block in artifact["paired"].items():
        if block.get("status") == "not_available":
            print(f"paired {name}: not available ({block['reason']})")
            continue
        print(
            f"paired {name}: diff_pp={block['mean_diff_pp']} "
            f"t={block['t_stat']} n_months={block['n_months']} "
            f"hit={block['positive_month_rate']} "
            f"p_normal={block['p_normal_two_sided']}"
        )
    for entry in artifact["ablations"]:
        a2 = entry["cohorts"].get("a2_scalable_sharp", {})
        a3 = entry["cohorts"].get("a3_whale_sharp", {})
        print(
            f"ablation n={entry['exclude_top_n']} removed={entry['wallets_removed']} "
            f"a2_pooled={a2.get('pooled_forward_roi')} "
            f"a3_pooled={a3.get('pooled_forward_roi')}"
        )
    for name, block in artifact["concentration"].items():
        if block.get("status") == "not_available":
            print(f"concentration {name}: not available ({block['reason']})")
            continue
        print(
            f"concentration {name}: top5_share={block['top_n_pnl_share']} "
            f"gini={block['gini_pnl']} "
            f"positive_wallets={block['positive_wallet_share']} "
            f"wallets={block['n_wallets']}"
        )
    seasonal = artifact.get("seasonal_windows") or {}
    print(
        "seasonal: summer="
        + (",".join(seasonal.get("summer_month_ends") or []) or "none")
        + " cohorts_missing_summer="
        + (",".join(seasonal.get("cohorts_missing_summer") or []) or "none")
    )
    verdict = artifact.get("verdict")
    if verdict is not None:
        summary = verdict["summary"]
        print(
            f"verdict mode={verdict['mode']} family={verdict['family']} "
            f"method={verdict['method']} alpha={verdict['alpha']} "
            f"window_mode={verdict['window_mode']} "
            f"trading_months={len(verdict['trading_months'])} "
            f"rejected={summary['rejected']} failed={summary['failed']} "
            f"not_evaluable={summary['not_evaluable']}"
        )
        for entry in verdict["hypotheses"]:
            power = (
                entry["power"] if entry["power"] is not None else "not available"
            )
            mde = (
                entry["mde_pp"] if entry["mde_pp"] is not None else "not available"
            )
            print(
                f"verdict {entry['id']}: {entry['outcome']} "
                f"n_months={entry['n_months']} "
                f"diff_pp={entry['mean_diff_pp']} t={entry['t_stat']} "
                f"p_raw={entry['p_raw']} p_adjusted={entry['p_adjusted']} "
                f"power={power} mde_pp={mde}"
                + (f" reason={entry['reason']}" if entry["reason"] else "")
            )
    peak = rss_mb()
    print(f"peak_rss_mb={peak:.1f}")


def build_parser() -> argparse.ArgumentParser:
    """The CLI contract: one flag per source the run reads, plus the knobs."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tape", default=None, help="football moneyline tape (default: config)"
    )
    parser.add_argument(
        "--settlement",
        default=None,
        help="settlement parquet (default: config)",
    )
    parser.add_argument(
        "--lifecycle",
        default=None,
        help="match lifecycle parquet (default: config)",
    )
    parser.add_argument(
        "--markets",
        default=None,
        help=(
            "polymarket markets parquet whose end_date sets the resolution "
            "instant (default: config)"
        ),
    )
    parser.add_argument(
        "--output",
        default=str(Path(config.FACTORS_DIR) / "trader_walkforward.json"),
        help="JSON artifact path (default: var/factors/trader_walkforward.json)",
    )
    parser.add_argument(
        "--horizon-months", type=int, default=1, help="forward window (default 1)"
    )
    parser.add_argument(
        "--decision-delay-days",
        type=int,
        default=0,
        help=(
            "days between the month end and the forward window start; a fill "
            "counts only if it printed after month_end + delay (default 0)"
        ),
    )
    parser.add_argument(
        "--preregistration",
        default=None,
        help=(
            "pre-registration JSON (e.g. docs/p0b_preregistration.json); the "
            "horizon and delay must match the registered hypotheses and the "
            "registered holdout months must be the panel's last months, and "
            "the artifact gains the preregistration and verdict blocks"
        ),
    )
    parser.add_argument(
        "--n-boot", type=int, default=1000, help="bootstrap draws (default 1000)"
    )
    parser.add_argument("--seed", type=int, default=0, help="bootstrap seed (default 0)")
    parser.add_argument(
        "--duckdb-memory-limit",
        default=DEFAULT_DUCKDB_MEMORY_LIMIT,
        help=(
            "DuckDB in-memory ceiling used by the shared aggregation helper "
            f"(default {DEFAULT_DUCKDB_MEMORY_LIMIT}; spill stays under var/)"
        ),
    )
    parser.add_argument(
        "--max-rss-mb",
        type=int,
        default=6144,
        help="peak-RSS budget reported at the end of the run (default 6144)",
    )
    parser.add_argument(
        "--panel-cache",
        default=str(
            Path(config.VAR_DIR) / "cache" / "walkforward" / "panel.parquet"
        ),
        help="panel parquet used to split the build from the forward phase",
    )
    parser.add_argument(
        "--panel-only",
        action="store_true",
        help="build the panel, write --panel-cache and stop (phase 1)",
    )
    parser.add_argument(
        "--from-panel",
        action="store_true",
        help="read --panel-cache instead of rebuilding the panel (phase 2)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.horizon_months < 1:
        parser.error("--horizon-months must be >= 1")
    if not 0 <= args.decision_delay_days <= 90:
        parser.error("--decision-delay-days must be between 0 and 90")
    if args.n_boot < 1:
        parser.error("--n-boot must be >= 1")
    if args.panel_only and args.from_panel:
        parser.error("--panel-only and --from-panel cannot be combined")

    # The registration is checked before anything is built or written: a run
    # that cannot honour it is not the pre-registered experiment, and a partial
    # artifact under the registered name would be worse than none.
    spec: dict[str, Any] | None = None
    if args.preregistration:
        try:
            spec = load_preregistration(args.preregistration)
            validate_preregistration(spec, allowed_cohorts=COHORT_NAMES)
        except PreregistrationError as exc:
            print(f"preregistration invalid: {exc}", file=sys.stderr, flush=True)
            return 2
        except OSError as exc:
            print(f"preregistration invalid: {exc}", file=sys.stderr, flush=True)
            return 2
        mismatch = spec_run_mismatch(
            spec,
            horizon_months=args.horizon_months,
            decision_delay_days=args.decision_delay_days,
        )
        if mismatch is not None:
            print(f"preregistration mismatch: {mismatch}", file=sys.stderr, flush=True)
            return 2
    args.preregistration_spec = spec

    ensure_dirs()
    # Bound the shared DuckDB helper before it opens a connection: this run has
    # a 4 GB peak-RSS budget and the helper's 4 GB default leaves no headroom
    # once the Polars panel is resident alongside it.
    from backend.data.factors import leaderboards as _leaderboards

    _leaderboards.DUCKDB_MEMORY_LIMIT = args.duckdb_memory_limit
    progress("start", last="args parsed", next_="build artifact")
    try:
        artifact = build_artifact(args)
    except PreregistrationGuardError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 2
    except ValueError as exc:
        # The holdout filter raises ``ValueError`` when the forward frame cannot
        # honour the registered months.  That is the same guard failure as the
        # suffix check, so it leaves the same way: message on stderr, exit 2,
        # no artifact.
        print(f"preregistration holdout: {exc}", file=sys.stderr, flush=True)
        return 2
    if artifact is None:
        # --panel-only: the panel is written and the forward phase is a separate
        # process so neither phase's resident set has to carry both.
        print(f"phase_peak_rss_mb={rss_mb():.1f}")
        return 0
    output = Path(args.output)
    progress("write", last="statistics computed", next_="write artifact")
    write_artifact(artifact, output)
    print_summary(artifact)
    peak = rss_mb()
    if peak > float(args.max_rss_mb):
        print(
            f"WARNING peak RSS {peak:.0f} MiB exceeds the "
            f"{args.max_rss_mb} MiB budget",
            file=sys.stderr,
            flush=True,
        )
    progress("done", last="artifact written", next_="none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
