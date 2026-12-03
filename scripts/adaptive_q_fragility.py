#!/usr/bin/env python
"""Post-hoc 1/3/5 adaptive-``q`` fragility check.

Arithmetic on already stored data only: the same panel, the same frozen
adaptive membership and the same realised forward windows that produced
``var/factors/rolling_cohort_adaptive_q_135.json`` are re-expressed under
cohort-size cuts, pooled 1st/99th percentile winsorization and a drop of the
single largest-absolute paired month.  No verdict, p-value, significance or
profitability claim; nothing here is out of sample.  Output:
``var/factors/adaptive_q_fragility_135.json`` (gitignored).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import statistics
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.factors.adaptive import summarise_adaptive  # noqa: E402
from backend.data.factors.rolling import (  # noqa: E402
    ADAPTIVE_MEMBER_COLUMN,
    select_rolling_cohort_by_month,
)
from backend.data.factors.walkforward import forward_returns  # noqa: E402,F401

SCHEMA = "adaptive_q_fragility_v1"
DEFAULT_ARTIFACT = "var/factors/rolling_cohort_adaptive_q_135.json"
DEFAULT_PANEL = "var/factors/rolling_cohort_panel.parquet"
DEFAULT_OUT = "var/factors/adaptive_q_fragility_135.json"

METRIC = "shrunk_roi"
MIN_NOTIONAL_USD = 10000.0
MIN_RESOLVED_MARKETS = 20
HORIZON_MONTHS = 2
DECISION_DELAY_DAYS = 7
ALPHA = 0.05
WINSOR_PERCENTILES: tuple[float, float] = (0.01, 0.99)
SIZE_CUTS: tuple[int, int] = (10, 20)

#: The only two decision months whose 2-month window skips a pool; every other
#: ``-05`` label (if one ever appears in the panel) is left contiguous.
FROZEN_GAP_MONTHS: dict[str, tuple[str, str]] = {
    "2025-05": ("2025-08", "2025-09"),
    "2026-05": ("2026-08", "2026-09"),
}

#: The artifact ``settings`` block this script is allowed to consume (spec §2).
FROZEN_SETTINGS: dict[str, Any] = {
    "metric": METRIC,
    "min_notional_usd": MIN_NOTIONAL_USD,
    "min_resolved_markets": MIN_RESOLVED_MARKETS,
    "delay_days": DECISION_DELAY_DAYS,
    "window": "next_trading_2",
    "q_grid": [0.01, 0.03, 0.05],
    "warmup_months": 6,
    "min_closed_months": 6,
    "alpha": ALPHA,
}

#: Reproduction-gate tolerances (frozen; never widened).
MEAN_TOLERANCE_PP = 0.10
SD_TOLERANCE_PP = 0.10
T_TOLERANCE = 0.05

#: Keys the document must never carry: this script reports, it does not judge.
FORBIDDEN_KEYS = frozenset(
    {"verdict", "p_value", "pvalue", "reject", "significant", "profitable", "works"}
)
SOURCE_KEYS = ("tape", "settlement", "lifecycle", "markets")


def _load_runner():
    """Load the frozen adaptive-``q`` runner by path (never as a package)."""
    path = Path(__file__).resolve().parent / "rolling_cohort_adaptive.py"
    spec = importlib.util.spec_from_file_location(
        "htf_adaptive_q_135_runner_for_fragility", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


_RUNNER = _load_runner()

#: The baseline every series is differenced against (same constant as the runner).
BASELINE_COHORT: str = _RUNNER.BASELINE_COHORT


def month_labels(panel: pl.DataFrame) -> dict[int, str]:
    """Ascending decision month indexes mapped to their ``YYYY-MM`` labels."""
    months = (
        panel.select("month_index", "month")
        .unique(subset=["month_index"], keep="first")
        .sort("month_index")
    )
    return {
        int(index): str(label)
        for index, label in zip(months["month_index"].to_list(), months["month"].to_list())
    }


def gap_mapping(labels: Mapping[int, str]) -> dict[str, list[str]]:
    """The two frozen gap months, when both outcomes are in the panel.

    Only ``2025-05`` and ``2026-05`` are mapped; a different ``-05`` label is
    never treated as a gap.
    """
    present = set(labels.values())
    mapping: dict[str, list[str]] = {}
    for label, outcomes in FROZEN_GAP_MONTHS.items():
        if label in present and all(outcome in present for outcome in outcomes):
            mapping[label] = list(outcomes)
    return mapping


def reproduce_membership(panel: pl.DataFrame, artifact: Mapping[str, Any]) -> pl.DataFrame:
    """Rebuild the frozen adaptive membership and demand exact cohort sizes."""
    labels = month_labels(panel)
    label_to_index = {label: index for index, label in labels.items()}
    q_path = list(artifact.get("q_path") or [])
    if not q_path:
        raise ValueError("artifact has no q_path")
    q_by_month: dict[int, float] = {}
    for entry in q_path:
        label = str(entry["month"])
        if label not in label_to_index:
            raise ValueError(f"q_path month {label!r} is absent from the panel")
        q_by_month[label_to_index[label]] = float(entry["q"])

    flagged = select_rolling_cohort_by_month(
        panel,
        q_by_month=q_by_month,
        metric=METRIC,
        min_notional_usd=MIN_NOTIONAL_USD,
        min_resolved_markets=MIN_RESOLVED_MARKETS,
        out_column=ADAPTIVE_MEMBER_COLUMN,
    )
    sizes = {
        int(row["month_index"]): int(row["members"])
        for row in flagged.group_by("month_index")
        .agg(pl.col(ADAPTIVE_MEMBER_COLUMN).sum().alias("members"))
        .iter_rows(named=True)
    }
    expected = {str(row["month"]): int(row["cohort_size"]) for row in artifact.get("months") or []}
    for entry in q_path:
        label = str(entry["month"])
        if label not in expected:
            raise ValueError(f"artifact months[] has no cohort_size for {label!r}")
        observed = sizes.get(label_to_index[label], 0)
        if observed != expected[label]:
            raise ValueError(
                f"cohort_size mismatch for {label}: reproduced {observed}, artifact {expected[label]}"
            )
    return flagged


def _identical(left: Path, right: Path) -> bool:
    """Whether two files carry the same fingerprint inputs (size and mtime).

    This is only a cheap mirror check: the content check is the panel's own
    single ``data_version`` gate against the artifact, performed in ``main``.
    """
    if not left.exists() or not right.exists():
        return False
    one, two = left.stat(), right.stat()
    return one.st_size == two.st_size and one.st_mtime_ns == two.st_mtime_ns


def _resolve_sources(
    recorded: Mapping[str, Any], defaults: Mapping[str, Path]
) -> tuple[dict[str, Path], list[str]]:
    """Map recorded source paths onto this checkout's mirrors where identical.

    ``versions.compute_version`` hashes a checkout-relative path component, so
    a recorded absolute path from another checkout (a worktree bootstrap
    mirror) changes the version even when the bytes are the same.  A mirror is
    used only when size and ``mtime_ns`` match; the panel's own data-version
    check still has to agree afterwards or ``forward_returns`` refuses.
    """
    resolved: dict[str, Path] = {}
    rebased: list[str] = []
    for key in SOURCE_KEYS:
        if not recorded.get(key):
            raise ValueError(f"artifact provenance is missing source {key!r}")
        candidate = Path(recorded[key])
        local = Path(defaults[key])
        if candidate.resolve() == local.resolve():
            resolved[key] = candidate
        elif _identical(candidate, local):
            resolved[key] = local
            rebased.append(key)
        else:
            resolved[key] = candidate
    return resolved, rebased


def _rebase_panel_paths(
    panel: pl.DataFrame,
    recorded: Mapping[str, Any],
    resolved: Mapping[str, Path],
    rebased: Sequence[str],
) -> pl.DataFrame:
    """Point the recorded path columns at the mirrored sources actually read."""
    for key in rebased:
        column = f"{key}_path"
        if column in panel.columns:
            panel = panel.with_columns(
                pl.when(pl.col(column) == str(recorded[key]))
                .then(pl.lit(str(resolved[key])))
                .otherwise(pl.col(column))
                .alias(column)
            )
    return panel


def forward_frame(
    panel: pl.DataFrame, artifact: Mapping[str, Any], sources: Mapping[str, Path]
) -> pl.DataFrame:
    """The runner's own gap-aware forward frame for the two cohorts.

    ``panel`` must already carry the reproduced ``adaptive_member`` column;
    reusing ``_forward_with_gaps`` keeps the gap semantics, horizon, delay and
    column contract exactly as frozen.
    """
    labels = month_labels(panel)
    args = SimpleNamespace(horizon_months=HORIZON_MONTHS, decision_delay_days=DECISION_DELAY_DAYS)
    paths = {key: Path(sources[key]) for key in SOURCE_KEYS}
    frame = _RUNNER._forward_with_gaps(
        panel, args, labels, gap_mapping(labels),
        (BASELINE_COHORT, ADAPTIVE_MEMBER_COLUMN), paths,
    )
    duplicates = frame.select("wallet", "month_index", "cohort").is_duplicated()
    if bool(duplicates.any()):
        raise ValueError("forward frame has duplicate (wallet, month_index, cohort) rows")
    return frame


def _nearest_rank(sorted_values: Sequence[float], percentile: float) -> float | None:
    """Nearest-rank percentile: the ``ceil(p * n)``-th smallest value."""
    count = len(sorted_values)
    if count == 0:
        return None
    rank = max(1, math.ceil(percentile * count))
    return float(sorted_values[min(rank, count) - 1])


def _month_values(
    forward: pl.DataFrame, cohort: str, month_indexes: Sequence[int]
) -> dict[int, list[float | None]]:
    """Per-month ``forward_roi`` values (nulls retained) for one cohort."""
    allowed = {int(index) for index in month_indexes}
    values: dict[int, list[float | None]] = {}
    subset = forward.filter(pl.col("cohort") == cohort).select("month_index", "forward_roi")
    for index, roi in subset.iter_rows():
        month = int(index)
        if month in allowed:
            values.setdefault(month, []).append(None if roi is None else float(roi))
    return values


def _clipped_mean(values: Sequence[float | None], lower, upper) -> float | None:
    """Mean of non-null values clipped to ``[lower, upper]``."""
    if lower is None or upper is None:
        return None
    clipped = [min(max(value, lower), upper) for value in values if value is not None]
    return math.fsum(clipped) / len(clipped) if clipped else None


def winsor_bounds(forward: pl.DataFrame, month_indexes: Sequence[int]) -> dict[str, dict[str, Any]]:
    """Pooled nearest-rank 1st/99th percentile ``forward_roi`` per cohort."""
    result: dict[str, dict[str, Any]] = {}
    for cohort in (ADAPTIVE_MEMBER_COLUMN, BASELINE_COHORT):
        pooled = sorted(
            value
            for values in _month_values(forward, cohort, month_indexes).values()
            for value in values
            if value is not None
        )
        result[cohort] = {
            "lower": _nearest_rank(pooled, WINSOR_PERCENTILES[0]),
            "upper": _nearest_rank(pooled, WINSOR_PERCENTILES[1]),
            "n": len(pooled),
            "percentiles": list(WINSOR_PERCENTILES),
            "rule": "nearest_rank_ceil",
        }
    return result


def _panel_data_version(panel: pl.DataFrame) -> str | None:
    if "data_version" not in panel.columns:
        return None
    versions = sorted({str(v) for v in panel["data_version"].to_list() if v is not None})
    return versions[0] if len(versions) == 1 else None


def _summary(diffs: Sequence[float]) -> dict[str, Any]:
    return summarise_adaptive([value / 100.0 for value in diffs], alpha=ALPHA)


def _distribution(sizes: Sequence[int]) -> dict[str, Any]:
    ordered = sorted(int(size) for size in sizes)
    return {
        "count": len(ordered),
        "min": ordered[0] if ordered else None,
        "median": statistics.median(ordered) if ordered else None,
        "max": ordered[-1] if ordered else None,
        "n_below_10": sum(1 for size in ordered if size < 10),
        "n_below_20": sum(1 for size in ordered if size < 20),
        "n_above_0": sum(1 for size in ordered if size > 0),
    }


def _months(
    forward, q_path, evaluation_months, label_to_index, sizes, bounds
) -> list[dict[str, Any]]:
    """One row per ``q_path`` month: raw and winsorized means and difference."""
    adaptive_values = _month_values(
        forward, ADAPTIVE_MEMBER_COLUMN, [label_to_index[m] for m in evaluation_months]
    )
    baseline_values = _month_values(
        forward, BASELINE_COHORT, [label_to_index[m] for m in evaluation_months]
    )
    rows: list[dict[str, Any]] = []
    for entry, label in zip(q_path, evaluation_months):
        index = label_to_index[label]
        adaptive = adaptive_values.get(index, [])
        baseline = baseline_values.get(index, [])
        measured_adaptive = [value for value in adaptive if value is not None]
        measured_baseline = [value for value in baseline if value is not None]
        mean_adaptive = math.fsum(measured_adaptive) / len(measured_adaptive) if measured_adaptive else None
        mean_baseline = math.fsum(measured_baseline) / len(measured_baseline) if measured_baseline else None
        diff = (
            None
            if mean_adaptive is None or mean_baseline is None
            else 100.0 * (mean_adaptive - mean_baseline)
        )
        winsor_adaptive = _clipped_mean(
            adaptive, bounds[ADAPTIVE_MEMBER_COLUMN]["lower"], bounds[ADAPTIVE_MEMBER_COLUMN]["upper"]
        )
        winsor_baseline = _clipped_mean(
            baseline, bounds[BASELINE_COHORT]["lower"], bounds[BASELINE_COHORT]["upper"]
        )
        winsor_diff = (
            None
            if winsor_adaptive is None or winsor_baseline is None
            else 100.0 * (winsor_adaptive - winsor_baseline)
        )
        rows.append(
            {
                "month": label,
                "q": float(entry["q"]),
                "cohort_size": sizes[label],
                "n_measured_adaptive": len(measured_adaptive),
                "n_measured_baseline": len(measured_baseline),
                "mean_forward_roi_adaptive": mean_adaptive,
                "mean_forward_roi_baseline": mean_baseline,
                "mean_diff_vs_baseline_pp": diff,
                "winsorized_mean_forward_roi_adaptive": winsor_adaptive,
                "winsorized_mean_forward_roi_baseline": winsor_baseline,
                "winsorized_mean_diff_vs_baseline_pp": winsor_diff,
            }
        )
    return rows


def build_fragility(
    panel: pl.DataFrame,
    artifact: Mapping[str, Any],
    forward: pl.DataFrame,
    *,
    artifact_path: str | Path = DEFAULT_ARTIFACT,
    panel_path: str | Path = DEFAULT_PANEL,
    sources: Mapping[str, Path] | None = None,
    recorded_sources: Mapping[str, Any] | None = None,
    sources_rebased: Sequence[str] = (),
) -> dict[str, Any]:
    """Pure analysis of the frozen membership against the forward frame."""
    label_to_index = {label: index for index, label in month_labels(panel).items()}
    q_path = list(artifact.get("q_path") or [])
    artifact_months = {str(row["month"]): row for row in artifact.get("months") or []}
    evaluation_months = [str(entry["month"]) for entry in q_path]
    missing = [label for label in evaluation_months if label not in label_to_index]
    if missing:
        raise ValueError(f"q_path months absent from the panel: {missing}")
    sizes = {label: int(artifact_months[label]["cohort_size"]) for label in evaluation_months}

    bounds = winsor_bounds(forward, [label_to_index[m] for m in evaluation_months])
    months = _months(forward, q_path, evaluation_months, label_to_index, sizes, bounds)

    primary = [row for row in months if row["mean_diff_vs_baseline_pp"] is not None]
    if not primary:
        raise ValueError("no primary paired months; nothing to summarise")
    summary = _summary([float(row["mean_diff_vs_baseline_pp"]) for row in primary])
    summary["winsorized_summary"] = _summary(
        [
            float(row["winsorized_mean_diff_vs_baseline_pp"])
            for row in primary
            if row["winsorized_mean_diff_vs_baseline_pp"] is not None
        ]
    )
    cuts = {
        f"gte_{cut}": {
            "raw": _summary(
                [
                    float(row["mean_diff_vs_baseline_pp"])
                    for row in primary
                    if int(row["cohort_size"]) >= cut
                ]
            ),
            "winsorized": _summary(
                [
                    float(row["winsorized_mean_diff_vs_baseline_pp"])
                    for row in primary
                    if int(row["cohort_size"]) >= cut
                    and row["winsorized_mean_diff_vs_baseline_pp"] is not None
                ]
            ),
        }
        for cut in SIZE_CUTS
    }
    largest = sorted(primary, key=lambda row: (-abs(row["mean_diff_vs_baseline_pp"]), row["month"]))[0]
    remaining = [
        float(row["mean_diff_vs_baseline_pp"])
        for row in primary
        if row["month"] != largest["month"]
    ]

    settings = dict(artifact.get("settings") or {})
    settings.update(
        {
            "winsor_percentiles": list(WINSOR_PERCENTILES),
            "size_cuts": list(SIZE_CUTS),
            "evaluation_months": list(evaluation_months),
            "primary_months": [row["month"] for row in primary],
            "note": "post-hoc; no verdict",
        }
    )
    return {
        "data_version": artifact.get("data_version"),
        "settings": settings,
        "cohort_size_distribution": _distribution(
            [sizes[label] for label in evaluation_months]
        ),
        "bounds": bounds,
        "months": months,
        "cuts": cuts,
        "dropped_month": {
            "month": largest["month"],
            "mean_diff_pp": float(largest["mean_diff_vs_baseline_pp"]),
            "summary": _summary(remaining),
        },
        "summary": summary,
        "provenance": {
            "artifact": str(artifact_path),
            "panel": str(panel_path),
            "panel_data_version": _panel_data_version(panel),
            "code_version": config.code_version(),
            "helper_names": [
                "select_rolling_cohort_by_month",
                "summarise_adaptive",
                "_forward_with_gaps",
                "forward_returns",
            ],
            "recorded_sources": {
                key: str(recorded_sources[key])
                for key in SOURCE_KEYS
                if recorded_sources is not None and recorded_sources.get(key) is not None
            } or {
                key: (artifact.get("provenance") or {}).get(key) for key in SOURCE_KEYS
            },
            "resolved_sources": (
                {key: str(sources[key]) for key in SOURCE_KEYS}
                if sources is not None
                else {
                    key: (artifact.get("provenance") or {}).get(key)
                    for key in SOURCE_KEYS
                }
            ),
            "sources_rebased": list(sources_rebased),
        },
    }


def assert_no_forbidden_keys(node: Any) -> None:
    """Recursively refuse any forbidden key anywhere in the document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key) in FORBIDDEN_KEYS:
                raise ValueError(f"forbidden key {key!r} in fragility document")
            assert_no_forbidden_keys(value)
    elif isinstance(node, list):
        for value in node:
            assert_no_forbidden_keys(value)


def _atomic_write_json(payload: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def validate_artifact_settings(artifact: Mapping[str, Any]) -> None:
    """Refuse an artifact whose stored settings are not the frozen constants."""
    settings = artifact.get("settings")
    if not isinstance(settings, Mapping):
        raise ValueError("artifact has no settings block")
    for key, expected in FROZEN_SETTINGS.items():
        if key not in settings:
            raise ValueError(f"artifact settings are missing {key!r}")
        observed = settings[key]
        if isinstance(expected, float):
            matches = isinstance(observed, (int, float)) and float(observed) == expected
        elif isinstance(expected, list):
            matches = isinstance(observed, list) and [
                float(value) for value in observed
            ] == [float(value) for value in expected]
        else:
            matches = observed == expected
        if not matches:
            raise ValueError(
                f"artifact setting {key!r} is {observed!r}, this script uses {expected!r}"
            )


def _months_reproduce(
    months: Sequence[Mapping[str, Any]], artifact: Mapping[str, Any]
) -> bool:
    """Every per-month raw paired diff matches the artifact within ``0.10`` pp."""
    stored = {str(row["month"]): row for row in artifact.get("months") or []}
    for row in months:
        reference = stored.get(str(row["month"]))
        if reference is None:
            return False
        expected = reference.get("mean_diff_vs_baseline_pp")
        observed = row.get("mean_diff_vs_baseline_pp")
        if (expected is None) != (observed is None):
            return False
        if expected is not None and (
            abs(float(observed) - float(expected)) > MEAN_TOLERANCE_PP
        ):
            return False
    return True


def _reproduces(document: Mapping[str, Any], artifact: Mapping[str, Any]) -> bool:
    """Per-month equality plus the frozen n/mean/sd/t gate against the artifact."""
    if not _months_reproduce(document.get("months") or [], artifact):
        return False
    summary = document.get("summary") or {}
    target = artifact.get("summary") or {}
    if int(summary.get("n_months") or 0) != 12 or int(target.get("n_months") or 0) != 12:
        return False
    for key, tolerance in (
        ("mean_diff_pp", MEAN_TOLERANCE_PP),
        ("sd_diff_pp", SD_TOLERANCE_PP),
        ("t_stat", T_TOLERANCE),
    ):
        observed = summary.get(key)
        expected = target.get(key)
        if observed is None or expected is None:
            return False
        if abs(float(observed) - float(expected)) > tolerance:
            return False
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", default=DEFAULT_ARTIFACT)
    parser.add_argument("--panel", default=DEFAULT_PANEL)
    parser.add_argument("--out", default=DEFAULT_OUT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    artifact_path = Path(args.artifact)
    panel_path = Path(args.panel)
    for label, path in (("artifact", artifact_path), ("panel", panel_path)):
        if not path.exists():
            print(f"adaptive-q fragility: missing {label} {path}", file=sys.stderr)
            return 1
    try:
        artifact = json.loads(artifact_path.read_text())
        validate_artifact_settings(artifact)
        panel = pl.read_parquet(panel_path)
        panel_version = _panel_data_version(panel)
        if panel_version is None or panel_version != artifact.get("data_version"):
            raise ValueError(
                "panel data_version does not match the artifact: "
                f"panel {panel_version!r}, artifact {artifact.get('data_version')!r}"
            )
        provenance = artifact.get("provenance") or {}
        resolved, rebased = _resolve_sources(
            provenance,
            {
                "tape": config.FOOTBALL_TAPE,
                "settlement": config.SETTLEMENT_PATH,
                "lifecycle": config.LIFECYCLE_PATH,
                "markets": config.MARKETS,
            },
        )
        panel = _rebase_panel_paths(panel, provenance, resolved, rebased)
        flagged = reproduce_membership(panel, artifact)
        forward = forward_frame(flagged, artifact, resolved)
        document = build_fragility(
            panel, artifact, forward,
            artifact_path=args.artifact, panel_path=args.panel, sources=resolved,
            recorded_sources=provenance, sources_rebased=rebased,
        )
        assert_no_forbidden_keys(document)
        if not _reproduces(document, artifact):
            raise ValueError(
                "reproduction gate failed: a per-month raw paired difference or "
                "the primary summary does not match the artifact within the "
                "frozen tolerances"
            )
        _atomic_write_json({"schema": SCHEMA, **document}, Path(args.out))
    except Exception as error:  # noqa: BLE001 - one clean line, non-zero exit
        print(f"adaptive-q fragility failed: {error}", file=sys.stderr)
        return 1

    summary = document["summary"]
    print(
        f"wrote {args.out} schema={SCHEMA} months={len(document['months'])} "
        f"primary_n={summary['n_months']} "
        f"mean_diff_pp={summary['mean_diff_pp']} t={summary['t_stat']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
