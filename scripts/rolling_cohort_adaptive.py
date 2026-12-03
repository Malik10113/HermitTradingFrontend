#!/usr/bin/env python
"""Adaptive-``q`` rolling cohort runner.

The fixed-``q`` pilot asks what one quantile earned forward, month by month.
This runner lets the quantile itself adapt: at every decision month the
:func:`backend.data.factors.adaptive.choose_q_path` rule picks the ``q`` with
the best mean paired forward difference over the history that has already
closed, and the cohort for the next window is selected at that ``q``.

The artifact describes the resulting path: which ``q`` was chosen per month,
how many closed months the choice rested on, the adaptive cohort's mean forward
ROI next to the ``active_10k`` baseline, its membership turnover, and the
paired summary of the realised monthly differences.  A month whose forward
window has not closed (or whose cohort or baseline admitted no fill) keeps a
null money field — a gap, never a zero — and is excluded from the summary.

Nothing here is a verdict.  The artifact carries no ``p_value``, ``verdict``,
``reject`` or ``significant`` key; the writer refuses to emit one.

Output: ``var/factors/rolling_cohort_adaptive_q.json`` (disposable, gitignored).
The panel is cached at ``var/factors/rolling_cohort_panel.parquet`` so a later
run can reuse it; both paths are overridable.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.factors.adaptive import (  # noqa: E402
    DEFAULT_Q_GRID,
    choose_q_path,
    summarise_adaptive,
)
from backend.data.factors.rolling import (  # noqa: E402
    ADAPTIVE_MEMBER_COLUMN,
    monthly_turnover,
    select_rolling_cohort,
    select_rolling_cohort_by_month,
)
from backend.data.factors.walkforward import (  # noqa: E402
    build_wallet_month_panel,
    forward_returns,
)

ADAPTIVE_SCHEMA = "rolling_cohort_adaptive_q_v1"
ALPHA = 0.05

#: Description of the frozen forward window written into ``settings``.
WINDOW = "next_trading_2"

#: Columns the runner needs on a panel before it can score anything.
REQUIRED_PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "month_index",
    "month",
    "month_end",
    "shrunk_roi",
    "resolved_markets_count",
    "cum_notional_usd",
    "active_within_31d",
    "active_10k",
    "data_version",
)

#: The baseline every series is differenced against.
BASELINE_COHORT = "active_10k"

#: Decision months whose label ends in this suffix take the gap-aware window.
GAP_SUFFIX = "-05"

#: Keys the artifact must never carry: this runner reports, it does not judge.
FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {"verdict", "p_value", "pvalue", "reject", "significant"}
)


def _q_cents(q: float) -> int:
    """One rounding for both the cohort label and the ``q_counts`` key.

    Rounding the raw fraction and the label separately let two off-grid values
    land on the same ``rolling_qNN`` column while keeping distinct count keys;
    both are now derived from this integer, so a label collision is always a
    key collision and the duplicate-label guard rejects it.
    """
    return int(round(float(q) * 100))


def _q_label(q: float) -> str:
    """The frozen column label of one ``q``: ``rolling_q05`` for ``0.05``."""
    return f"rolling_q{_q_cents(q):02d}"


def _q_key(q: float) -> str:
    """The ``q_counts`` key of one ``q``: ``0.05`` for ``0.05``."""
    return f"{_q_cents(q) / 100:.2f}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--q",
        type=float,
        nargs="+",
        default=list(DEFAULT_Q_GRID),
        help="candidate top-q fractions (default: 0.05 0.10 0.20)",
    )
    parser.add_argument(
        "--metric",
        choices=("shrunk_roi", "notional_shrunk_roi"),
        default="shrunk_roi",
        help="backward-looking metric the cohort is ranked by",
    )
    parser.add_argument(
        "--min-notional-usd",
        type=float,
        default=10_000.0,
        help="eligibility floor on cumulative resolved notional (USD)",
    )
    parser.add_argument(
        "--min-resolved-markets",
        type=int,
        default=20,
        help="eligibility floor on resolved markets",
    )
    parser.add_argument(
        "--horizon-months",
        type=int,
        default=2,
        help="forward horizon in trading months (fixed at 2)",
    )
    parser.add_argument(
        "--decision-delay-days",
        type=int,
        default=7,
        help="days after the month end the forward window starts",
    )
    parser.add_argument(
        "--warmup-months",
        type=int,
        default=12,
        help="leading panel months that are history only",
    )
    parser.add_argument(
        "--min-closed-months",
        type=int,
        default=6,
        help="minimum closed history months before a q is chosen",
    )
    parser.add_argument(
        "--panel-cache",
        type=Path,
        default=config.FACTORS_DIR / "rolling_cohort_panel.parquet",
        help="cached wallet-month panel (built when absent)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=config.FACTORS_DIR / "rolling_cohort_adaptive_q.json",
        help="artifact path",
    )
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
        default=config.MARKETS,
        help="Polymarket SII markets table (default: config)",
    )
    return parser


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_args(args: argparse.Namespace) -> list[float] | None:
    """Validate the CLI contract; return the ``q`` list or ``None`` on error.

    Runs before any frame is read or built, so an invalid invocation never
    touches the filesystem and never creates an output file.
    """
    qs: list[float] = []
    raw_qs = args.q if isinstance(args.q, (list, tuple)) else [args.q]
    for raw in raw_qs:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            _fail(f"--q must be a real number in (0, 1]; got {raw!r}")
            return None
        value = float(raw)
        if not math.isfinite(value) or not 0.0 < value <= 1.0:
            _fail(f"--q must lie in (0, 1]; got {raw!r}")
            return None
        qs.append(value)
    labels = [_q_label(value) for value in qs]
    if len(set(labels)) != len(labels):
        _fail("--q values collide on the same cohort column label")
        return None
    if not _is_int(args.horizon_months) or args.horizon_months != 2:
        _fail("--horizon-months must be 2 (the gap mapping is two trading months)")
        return None
    if not _is_int(args.decision_delay_days) or args.decision_delay_days < 0:
        _fail("--decision-delay-days must be a non-negative integer")
        return None
    if not _is_int(args.warmup_months) or args.warmup_months < 0:
        _fail("--warmup-months must be a non-negative integer")
        return None
    if not _is_int(args.min_closed_months) or args.min_closed_months < 0:
        _fail("--min-closed-months must be a non-negative integer")
        return None
    if not _is_int(args.min_resolved_markets) or args.min_resolved_markets < 0:
        _fail("--min-resolved-markets must be a non-negative integer")
        return None
    if (
        isinstance(args.min_notional_usd, bool)
        or not isinstance(args.min_notional_usd, (int, float))
        or not math.isfinite(float(args.min_notional_usd))
        or float(args.min_notional_usd) < 0.0
    ):
        _fail("--min-notional-usd must be a non-negative real")
        return None
    return qs


def _assert_no_verdict_keys(node: Any) -> None:
    """Raise when ``node`` carries any forbidden key at any depth."""
    if isinstance(node, Mapping):
        found = FORBIDDEN_KEYS & {str(key) for key in node}
        if found:
            raise ValueError(
                "artifact must not carry verdict keys: "
                f"{sorted(found)}"
            )
        for value in node.values():
            _assert_no_verdict_keys(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _assert_no_verdict_keys(value)


def _atomic_write_parquet(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        frame.write_parquet(temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _atomic_write_json(payload: Mapping[str, Any], path: Path) -> None:
    _assert_no_verdict_keys(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _load_panel(args: argparse.Namespace) -> pl.DataFrame:
    """Read the cached panel, or build it once and cache it atomically."""
    cache = Path(args.panel_cache)
    if cache.exists():
        return pl.read_parquet(cache)
    panel = build_wallet_month_panel(
        tape_path=args.tape,
        lifecycle_path=args.lifecycle,
        settlement_path=args.settlement,
        markets_path=args.markets,
    )
    _atomic_write_parquet(panel, cache)
    return panel


def _month_maps(panel: pl.DataFrame) -> tuple[list[int], dict[int, str]]:
    """Ascending decision month indexes and their ``YYYY-MM`` labels."""
    months = (
        panel.select("month_index", "month")
        .unique(subset=["month_index"], keep="first")
        .sort("month_index")
    )
    indexes = [int(value) for value in months["month_index"].to_list()]
    labels = {
        int(index): str(label)
        for index, label in zip(
            months["month_index"].to_list(), months["month"].to_list()
        )
    }
    return indexes, labels


def _gap_mapping(labels: Mapping[int, str]) -> dict[str, list[str]]:
    """Decision months ending ``-05`` mapped to the next two trading months."""
    present = set(labels.values())
    mapping: dict[str, list[str]] = {}
    for index in sorted(labels):
        label = labels[index]
        if not label.endswith(GAP_SUFFIX):
            continue
        outcomes = [f"{label[:4]}-08", f"{label[:4]}-09"]
        if all(outcome in present for outcome in outcomes):
            mapping[label] = outcomes
    return mapping


def _window_ends(
    indexes: Sequence[int],
    labels: Mapping[int, str],
    gap_mapping: Mapping[str, Sequence[str]],
    horizon_months: int,
) -> dict[str, str]:
    """The month in which each decision month's forward window nominally closes.

    Closure is nominal, not realised.  A gap month closes at the last outcome
    month of its mapped pair, and a decision month with no full horizon left in
    the panel is omitted entirely.  Data coverage is a documented caveat in the
    results note, not a closure rule: a window whose nominal end lies past the
    last tape event is reported as realised for its covered part, never
    silently dropped or shortened here.
    """
    ends: dict[str, str] = {}
    for index in indexes:
        label = labels[index]
        if label in gap_mapping:
            ends[label] = str(gap_mapping[label][-1])
            continue
        target = labels.get(index + horizon_months)
        if target is not None:
            ends[label] = target
    return ends


def _assert_unique_forward_rows(frame: pl.DataFrame) -> None:
    """Refuse a forward frame with duplicate ``(wallet, month, cohort)`` rows."""
    duplicates = frame.select("wallet", "month_index", "cohort").is_duplicated()
    if bool(duplicates.any()):
        raise RuntimeError(
            "forward frame has duplicate (wallet, month_index, cohort) rows"
        )


def _monthly_means(
    forward: pl.DataFrame, cohort: str
) -> dict[int, float | None]:
    """Mean ``forward_roi`` per month for one cohort; nulls skipped."""
    if forward.height == 0 or "forward_roi" not in forward.columns:
        return {}
    grouped = (
        forward.filter(pl.col("cohort") == cohort)
        .group_by("month_index")
        .agg(pl.col("forward_roi").mean().alias("mean"))
    )
    return {
        int(row["month_index"]): (
            None if row["mean"] is None else float(row["mean"])
        )
        for row in grouped.iter_rows(named=True)
    }


def _resolved_sources(args: argparse.Namespace) -> dict[str, Path]:
    """The four source paths with the config defaults resolved (never ``None``).

    The same resolved paths are handed to :func:`forward_returns` and written
    to ``provenance``, so the artifact names the files actually read even when
    the CLI left a source at its default.
    """
    return {
        "tape": (
            Path(args.tape)
            if args.tape is not None
            else Path(config.FOOTBALL_TAPE)
        ),
        "settlement": (
            Path(args.settlement)
            if args.settlement is not None
            else Path(config.SETTLEMENT_PATH)
        ),
        "lifecycle": (
            Path(args.lifecycle)
            if args.lifecycle is not None
            else Path(config.LIFECYCLE_PATH)
        ),
        "markets": Path(args.markets),
    }


def _forward_with_gaps(
    panel: pl.DataFrame,
    args: argparse.Namespace,
    labels: Mapping[int, str],
    gap_mapping: Mapping[str, Sequence[str]],
    cohort_names: Sequence[str],
    sources: Mapping[str, Path],
) -> pl.DataFrame:
    """Contiguous forward call, with the ``-05`` months swapped for the gap."""
    common = dict(
        horizon_months=args.horizon_months,
        decision_delay_days=args.decision_delay_days,
        settlement_path=sources["settlement"],
        lifecycle_path=sources["lifecycle"],
        markets_path=sources["markets"],
        cohort_names=tuple(cohort_names),
    )
    contiguous = forward_returns(
        panel,
        tape_path=sources["tape"],
        window_mode="contiguous",
        **common,
    )
    if not gap_mapping:
        return contiguous
    mapped_indexes = [
        index for index in sorted(labels) if labels[index] in gap_mapping
    ]
    next_trading = forward_returns(
        panel,
        tape_path=sources["tape"],
        window_mode="next_trading",
        outcome_months=gap_mapping,
        **common,
    )
    return pl.concat(
        [
            contiguous.filter(~pl.col("month_index").is_in(mapped_indexes)),
            next_trading.filter(pl.col("month_index").is_in(mapped_indexes)),
        ],
        how="vertical",
    )


def _validated_data_version(panel: pl.DataFrame) -> str:
    missing = [
        column for column in REQUIRED_PANEL_COLUMNS if column not in panel.columns
    ]
    if missing:
        raise ValueError(f"panel is missing required columns: {missing}")
    versions = sorted(
        {
            str(value)
            for value in panel["data_version"].to_list()
            if value is not None
        }
    )
    if len(versions) != 1:
        raise ValueError(
            "panel carries "
            f"{len(versions)} distinct non-null data_version value(s); "
            "exactly one is required"
        )
    return versions[0]


def build_artifact(args: argparse.Namespace) -> dict[str, Any]:
    """Build the adaptive-``q`` artifact payload for a validated namespace."""
    qs = [float(value) for value in args.q]
    panel = _load_panel(args)
    data_version = _validated_data_version(panel)

    labels = [_q_label(q) for q in qs]
    if len(set(labels)) != len(labels):
        raise ValueError("--q values collide on the same cohort column label")
    reserved = {BASELINE_COHORT, ADAPTIVE_MEMBER_COLUMN}
    clashes = sorted(set(labels) & reserved)
    if clashes:
        raise ValueError(
            f"cohort labels collide with reserved columns: {clashes}"
        )

    month_indexes, month_labels = _month_maps(panel)
    gap_mapping = _gap_mapping(month_labels)
    sources = _resolved_sources(args)

    flagged = panel
    for q, label in zip(qs, labels):
        flagged = select_rolling_cohort(
            flagged,
            q=q,
            metric=args.metric,
            min_notional_usd=args.min_notional_usd,
            min_resolved_markets=args.min_resolved_markets,
            out_column=label,
        )

    fixed_forward = _forward_with_gaps(
        flagged,
        args,
        month_labels,
        gap_mapping,
        (BASELINE_COHORT, *labels),
        sources,
    )
    _assert_unique_forward_rows(fixed_forward)

    baseline_means = _monthly_means(fixed_forward, BASELINE_COHORT)
    monthly_by_q: dict[float, dict[str, float | None]] = {}
    for q, label in zip(qs, labels):
        cohort_means = _monthly_means(fixed_forward, label)
        per_month: dict[str, float | None] = {}
        for index in month_indexes:
            mean_cohort = cohort_means.get(index)
            mean_baseline = baseline_means.get(index)
            if mean_cohort is None or mean_baseline is None:
                per_month[month_labels[index]] = None
            else:
                per_month[month_labels[index]] = 100.0 * (
                    mean_cohort - mean_baseline
                )
        monthly_by_q[q] = per_month

    panel_months = [month_labels[index] for index in month_indexes]
    window_end_by_month = _window_ends(
        month_indexes, month_labels, gap_mapping, args.horizon_months
    )
    q_path = choose_q_path(
        monthly_by_q,
        panel_months,
        qs,
        warmup_months=args.warmup_months,
        min_closed_months=args.min_closed_months,
        window_end_by_month=window_end_by_month,
    )
    if not q_path:
        raise ValueError(
            "no adaptive q could be chosen: no decision month has "
            f"{args.min_closed_months} closed, measurable history months"
        )

    label_to_index = {label: index for index, label in month_labels.items()}
    q_by_month = {
        label_to_index[entry["month"]]: float(entry["q"]) for entry in q_path
    }
    adaptive = select_rolling_cohort_by_month(
        flagged,
        q_by_month=q_by_month,
        metric=args.metric,
        min_notional_usd=args.min_notional_usd,
        min_resolved_markets=args.min_resolved_markets,
        out_column=ADAPTIVE_MEMBER_COLUMN,
    )
    adaptive_forward = _forward_with_gaps(
        adaptive,
        args,
        month_labels,
        gap_mapping,
        (BASELINE_COHORT, ADAPTIVE_MEMBER_COLUMN),
        sources,
    )
    _assert_unique_forward_rows(adaptive_forward)

    adaptive_means = _monthly_means(adaptive_forward, ADAPTIVE_MEMBER_COLUMN)
    sizes = {
        int(row["month_index"]): int(row["members"])
        for row in adaptive.group_by("month_index")
        .agg(pl.col(ADAPTIVE_MEMBER_COLUMN).sum().alias("members"))
        .iter_rows(named=True)
    }
    turnover = {
        str(item["month"]): item["turnover"]
        for item in monthly_turnover(
            adaptive, member_column=ADAPTIVE_MEMBER_COLUMN
        )
    }

    rows: list[dict[str, Any]] = []
    for entry in q_path:
        label = str(entry["month"])
        index = label_to_index[label]
        mean_cohort = adaptive_means.get(index)
        mean_baseline = baseline_means.get(index)
        diff: float | None
        if mean_cohort is None or mean_baseline is None:
            diff = None
        else:
            diff = 100.0 * (mean_cohort - mean_baseline)
        rows.append(
            {
                "month": label,
                "q": float(entry["q"]),
                "cohort_size": int(sizes.get(index, 0)),
                "mean_forward_roi": mean_cohort,
                "mean_diff_vs_baseline_pp": diff,
                "turnover": turnover.get(label),
            }
        )

    diffs = [
        row["mean_diff_vs_baseline_pp"]
        for row in rows
        if row["mean_diff_vs_baseline_pp"] is not None
    ]
    summary = summarise_adaptive(
        [value / 100.0 for value in diffs], alpha=ALPHA
    )
    q_counts: dict[str, int] = {_q_key(q): 0 for q in qs}
    for entry in q_path:
        q_counts[_q_key(float(entry["q"]))] += 1
    summary["q_counts"] = q_counts

    artifact: dict[str, Any] = {
        "schema": ADAPTIVE_SCHEMA,
        "data_version": data_version,
        "settings": {
            "q_grid": qs,
            "metric": args.metric,
            "min_notional_usd": float(args.min_notional_usd),
            "min_resolved_markets": int(args.min_resolved_markets),
            "warmup_months": int(args.warmup_months),
            "min_closed_months": int(args.min_closed_months),
            "window": WINDOW,
            "delay_days": int(args.decision_delay_days),
            "alpha": ALPHA,
        },
        "q_path": [
            {
                "month": str(entry["month"]),
                "q": float(entry["q"]),
                "n_closed": int(entry["n_closed"]),
                "history": [str(month) for month in entry["history"]],
            }
            for entry in q_path
        ],
        "months": rows,
        "summary": summary,
        "provenance": {
            "tape": str(sources["tape"]),
            "settlement": str(sources["settlement"]),
            "lifecycle": str(sources["lifecycle"]),
            "markets": str(sources["markets"]),
            "code_version": config.code_version(),
            "panel_cache": str(args.panel_cache),
        },
    }
    return artifact


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if _validate_args(args) is None:
        return 2

    try:
        artifact = build_artifact(args)
    except Exception as error:  # noqa: BLE001 - one clean line, exit 2
        return _fail(f"adaptive-q rolling cohort failed: {error}")

    try:
        _atomic_write_json(artifact, Path(args.output))
    except Exception as error:  # noqa: BLE001 - one clean line, exit 2
        return _fail(
            f"adaptive-q rolling cohort could not write the artifact: {error}"
        )

    print(
        f"wrote {args.output} schema={ADAPTIVE_SCHEMA} "
        f"months={len(artifact['months'])} "
        f"q_counts={artifact['summary']['q_counts']} "
        f"data_version={artifact['data_version']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
