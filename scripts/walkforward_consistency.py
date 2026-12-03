#!/usr/bin/env python
"""Consistency-first expanding-window walk-forward runner.

The frozen protocol is
``docs/EXPERIMENT_C_CONSISTENT_WALLET_PREREGISTRATION_2026-12-03.md`` with the
machine-readable copy ``docs/experiment_c_consistency_preregistration.json``.
This runner reads the point-in-time panel, derives the monthly return series
from its cumulative fields, selects the consistency cohort at every decision
month, scores the frozen forward window, and writes one artifact plus a result
note rendered from that artifact.

It reports; it does not judge.  A pass of the pre-declared scoping gate is not
a profitability, significance, effectiveness or tradeability claim.

Outputs (both disposable / generated):

* ``var/factors/walkforward_consistency.json`` — the artifact;
* ``docs/EXPERIMENT_C_CONSISTENT_WALLET_RESULTS_2026-12-03.md`` — the note
  rendered from the artifact on the same run.

Nothing here writes to the sibling data repository, and nothing here re-runs an
A2/A3 or adaptive-q variant.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.factors.consistency import (  # noqa: E402
    BASELINE_COHORT,
    DECISION_DELAY_DAYS,
    DEFAULT_COHORT_SIZE,
    DEFAULT_DOWNSIDE_FLOOR,
    DEFAULT_MIN_ACTIVE_MONTHS,
    DEFAULT_MIN_POSITIVE_SHARE,
    DEFAULT_PLACEBO_DRAWS,
    DEFAULT_RANDOM_SEED,
    EVALUATION_MONTHS,
    EXCLUDED_MONTHS,
    FORWARD_HORIZON_MONTHS,
    GAP_OVERRIDES,
    HISTORY_START,
    HOLDS_GATE_ALPHA,
    MEAN_MINUS_HALF_SD_SCORE,
    MEDIAN_SCORE,
    PRIMARY_SCORE,
    SENSITIVITY_MIN_ACTIVE_MONTHS,
    STARTUP_MONTHS,
    add_membership_column,
    build_consistency_table,
    concentration,
    drop_largest_month,
    forward_returns_with_gaps,
    holds_gate,
    monthly_metrics,
    placebo_summary,
    select_consistency_members,
    summarise_differences,
)
from backend.data.factors.walkforward import build_wallet_month_panel  # noqa: E402

SCHEMA = "walkforward_consistency_v1"
DEFAULT_PANEL = Path(config.VAR_DIR) / "cache" / "walkforward" / "panel.parquet"
DEFAULT_PREREG = Path("docs/experiment_c_consistency_preregistration.json")
DEFAULT_OUTPUT = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_NOTE = Path(
    "docs/EXPERIMENT_C_CONSISTENT_WALLET_RESULTS_2026-12-03.md"
)

PRIMARY_COLUMN = "consistency_primary"

#: The frozen variant set.  The first entry is the primary; the rest are
#: descriptive only and never replace it after the output is seen.
VARIANTS: tuple[dict[str, Any], ...] = (
    {
        "column": PRIMARY_COLUMN,
        "min_active_months": DEFAULT_MIN_ACTIVE_MONTHS,
        "cohort_size": DEFAULT_COHORT_SIZE,
        "score": PRIMARY_SCORE,
        "role": "primary",
    },
    {
        "column": "consistency_k10",
        "min_active_months": DEFAULT_MIN_ACTIVE_MONTHS,
        "cohort_size": 10,
        "score": PRIMARY_SCORE,
        "role": "secondary",
    },
    {
        "column": "consistency_k50",
        "min_active_months": DEFAULT_MIN_ACTIVE_MONTHS,
        "cohort_size": 50,
        "score": PRIMARY_SCORE,
        "role": "secondary",
    },
    {
        "column": "consistency_min6",
        "min_active_months": SENSITIVITY_MIN_ACTIVE_MONTHS,
        "cohort_size": DEFAULT_COHORT_SIZE,
        "score": PRIMARY_SCORE,
        "role": "secondary",
    },
    {
        "column": "consistency_median",
        "min_active_months": DEFAULT_MIN_ACTIVE_MONTHS,
        "cohort_size": DEFAULT_COHORT_SIZE,
        "score": MEDIAN_SCORE,
        "role": "secondary",
    },
    {
        "column": "consistency_mean_minus_half_sd",
        "min_active_months": DEFAULT_MIN_ACTIVE_MONTHS,
        "cohort_size": DEFAULT_COHORT_SIZE,
        "score": MEAN_MINUS_HALF_SD_SCORE,
        "role": "secondary",
    },
)

#: Keys the artifact must never carry: this runner reports, it does not judge.
FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {"verdict", "p_value", "pvalue", "reject", "significant"}
)

RESULT_NOTE_LIMITATIONS = (
    "2026 is already-seen data; this is a quasi-out-of-sample, "
    "pre-committed walk-forward, not a clean holdout. The user accepted that "
    "limitation before the run.",
    "The result is a historical simulation over stored fills. It is not a "
    "live strategy, a profitability claim, a significance claim or a "
    "tradeability claim.",
    "A pass of the scoping gate would only justify a later copy-trade "
    "feasibility test with delay, fees, slippage, position caps and capacity.",
)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--panel-cache",
        type=Path,
        default=DEFAULT_PANEL,
        help=f"point-in-time panel (default: {DEFAULT_PANEL})",
    )
    parser.add_argument(
        "--preregistration",
        type=Path,
        default=DEFAULT_PREREG,
        help=f"frozen registration JSON (default: {DEFAULT_PREREG})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"artifact JSON (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--note",
        type=Path,
        default=DEFAULT_NOTE,
        help=f"result note rendered from the artifact (default: {DEFAULT_NOTE})",
    )
    parser.add_argument(
        "--draws",
        type=int,
        default=DEFAULT_PLACEBO_DRAWS,
        help=f"matched-random draws (frozen: {DEFAULT_PLACEBO_DRAWS})",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_RANDOM_SEED)
    parser.add_argument("--tape", default=None, help="tape override (panel rebuild only)")
    parser.add_argument(
        "--settlement", default=None, help="settlement override (panel rebuild only)"
    )
    parser.add_argument(
        "--lifecycle", default=None, help="lifecycle override (panel rebuild only)"
    )
    parser.add_argument(
        "--markets",
        default=None,
        help="markets override (panel rebuild only; default: config)",
    )
    return parser


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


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


def _atomic_write_text(text: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _assert_no_verdict_keys(node: Any) -> None:
    """Raise when ``node`` carries any forbidden key at any depth."""
    if isinstance(node, Mapping):
        found = FORBIDDEN_KEYS & {str(key) for key in node}
        if found:
            raise ValueError(f"artifact must not carry verdict keys: {sorted(found)}")
        for value in node.values():
            _assert_no_verdict_keys(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _assert_no_verdict_keys(value)


# ---------------------------------------------------------------------------
# Frozen registration
# ---------------------------------------------------------------------------


def _canonical_hash(spec: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        spec,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"preregistration: {message}")


def load_preregistration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen JSON and prove it matches the code's constants."""

    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    _expect(isinstance(spec, dict), "expected a JSON object")
    _expect(
        spec.get("schema") == "experiment_c_consistency_preregistration_v1",
        f"unexpected schema {spec.get('schema')!r}",
    )
    _expect(
        spec["monthly_return"]["history_start"] == HISTORY_START,
        "history_start disagrees with the module",
    )
    _expect(
        spec["eligibility"]["min_active_months"] == DEFAULT_MIN_ACTIVE_MONTHS,
        "min_active_months disagrees with the module",
    )
    _expect(
        math.isclose(
            float(spec["eligibility"]["min_positive_share"]),
            DEFAULT_MIN_POSITIVE_SHARE,
        ),
        "min_positive_share disagrees with the module",
    )
    _expect(
        spec["primary"]["cohort_size"] == DEFAULT_COHORT_SIZE,
        "cohort_size disagrees with the module",
    )
    _expect(
        math.isclose(
            float(spec["statistics"]["downside_floor"]), DEFAULT_DOWNSIDE_FLOOR
        ),
        "downside_floor disagrees with the module",
    )
    _expect(
        spec["secondary"]["min_active_months"]
        == SENSITIVITY_MIN_ACTIVE_MONTHS,
        "sensitivity min_active_months disagrees with the module",
    )
    _expect(
        tuple(spec["evaluation"]["startup_months"]) == STARTUP_MONTHS,
        "startup_months disagrees with the module",
    )
    _expect(
        tuple(spec["evaluation"]["decision_months"]) == EVALUATION_MONTHS,
        "decision_months disagrees with the module",
    )
    _expect(
        tuple(spec["evaluation"]["excluded_months"]) == EXCLUDED_MONTHS,
        "excluded_months disagrees with the module",
    )
    _expect(
        spec["forward"]["horizon_months"] == FORWARD_HORIZON_MONTHS,
        "horizon_months disagrees with the module",
    )
    _expect(
        spec["forward"]["decision_delay_days"] == DECISION_DELAY_DAYS,
        "decision_delay_days disagrees with the module",
    )
    _expect(
        {key: list(value) for key, value in spec["forward"]["gap_overrides"].items()}
        == {key: list(value) for key, value in GAP_OVERRIDES.items()},
        "gap_overrides disagree with the module",
    )
    _expect(
        spec["control"]["seed"] == DEFAULT_RANDOM_SEED,
        "control seed disagrees with the module",
    )
    _expect(
        spec["control"]["draws"] == DEFAULT_PLACEBO_DRAWS,
        "control draws disagree with the module",
    )
    _expect(
        spec["holds_gate"]["result_values"]
        == ["meets_scoping_gate", "inconclusive"],
        "holds_gate result_values disagree with the module",
    )
    return spec, _canonical_hash(spec)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _atomic_write_parquet(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        frame.write_parquet(temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def load_panel(
    path: Path,
    *,
    tape: str | None,
    settlement: str | None,
    lifecycle: str | None,
    markets: str | None,
) -> pl.DataFrame:
    if path.exists():
        return pl.read_parquet(path)
    panel = build_wallet_month_panel(
        tape_path=tape,
        settlement_path=settlement,
        lifecycle_path=lifecycle,
        markets_path=markets,
    )
    _atomic_write_parquet(panel, path)
    return panel


def _validated_data_version(panel: pl.DataFrame) -> str:
    required = {
        "wallet",
        "month",
        "month_index",
        "cum_pnl_usd",
        "cum_notional_usd",
        "active_10k",
    }
    missing = sorted(required.difference(panel.columns))
    if missing:
        raise ValueError(f"panel is missing required columns: {missing}")
    versions = sorted(
        {
            str(value)
            for value in panel["data_version"].drop_nulls().unique().to_list()
        }
    )
    if len(versions) != 1:
        raise ValueError(
            f"panel carries {len(versions)} distinct non-null data_version "
            "value(s); exactly one is required"
        )
    return versions[0]


def panel_monthly_returns(panel: pl.DataFrame) -> pl.DataFrame:
    """Monthly ROI from consecutive cumulative panel months.

    A month's return is the change in cumulative PnL over the change in
    cumulative notional between it and the immediately preceding observed
    month.  The first observed month and the first month after a gap cannot be
    isolated and are absent; a zero notional delta is absent.  Nothing is
    zero-filled.
    """

    required = (
        "wallet",
        "month",
        "month_index",
        "cum_pnl_usd",
        "cum_notional_usd",
    )
    missing = [column for column in required if column not in panel.columns]
    if missing:
        raise ValueError(f"panel is missing required columns: {sorted(missing)}")
    if panel.height == 0:
        return pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "month": pl.Utf8,
                "roi": pl.Float64,
                "notional_usd": pl.Float64,
                "pnl_usd": pl.Float64,
            }
        )
    if panel.select(pl.struct("wallet", "month").n_unique()).item() != panel.height:
        raise ValueError("panel must hold one row per (wallet, month)")

    ordered = panel.select(
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("month").cast(pl.Utf8).alias("month"),
        pl.col("month_index").cast(pl.Int64).alias("month_index"),
        pl.col("cum_pnl_usd").cast(pl.Float64, strict=False).alias("cum_pnl_usd"),
        pl.col("cum_notional_usd")
        .cast(pl.Float64, strict=False)
        .alias("cum_notional_usd"),
    ).sort(["wallet", "month_index"])

    deltas = (
        ordered.with_columns(
            pl.col("cum_pnl_usd").shift(1).over("wallet").alias("_prev_pnl"),
            pl.col("cum_notional_usd")
            .shift(1)
            .over("wallet")
            .alias("_prev_notional"),
            pl.col("month_index").shift(1).over("wallet").alias("_prev_index"),
        )
        .filter(
            pl.col("_prev_index").is_not_null()
            & (pl.col("month_index") == pl.col("_prev_index") + 1)
        )
        .with_columns(
            (pl.col("cum_pnl_usd") - pl.col("_prev_pnl")).alias("pnl_usd"),
            (pl.col("cum_notional_usd") - pl.col("_prev_notional")).alias(
                "notional_usd"
            ),
        )
        .filter(
            pl.col("notional_usd").is_not_null()
            & pl.col("notional_usd").is_finite()
            & (pl.col("notional_usd") > 0.0)
            & pl.col("pnl_usd").is_not_null()
            & pl.col("pnl_usd").is_finite()
        )
        .with_columns((pl.col("pnl_usd") / pl.col("notional_usd")).alias("roi"))
    )
    return deltas.select(
        "wallet", "month", "roi", "notional_usd", "pnl_usd"
    ).sort(["wallet", "month"])


# ---------------------------------------------------------------------------
# Selection and metrics
# ---------------------------------------------------------------------------


def build_memberships(
    table: pl.DataFrame, *, decision_months: Sequence[str]
) -> dict[str, dict[str, list[str]]]:
    return {
        variant["column"]: {
            label: select_consistency_members(
                table,
                month=label,
                min_active_months=variant["min_active_months"],
                min_positive_share=DEFAULT_MIN_POSITIVE_SHARE,
                cohort_size=variant["cohort_size"],
                score_column=variant["score"],
            )
            for label in decision_months
        }
        for variant in VARIANTS
    }


def turnover_from_members(
    members_by_month: Mapping[str, Sequence[str]],
    decision_months: Sequence[str],
) -> list[dict[str, Any]]:
    """Month-over-month membership turnover over the evaluated months."""

    rows: list[dict[str, Any]] = []
    previous: set[str] | None = None
    for label in decision_months:
        current = {str(wallet) for wallet in members_by_month.get(label, ())}
        if previous is None or not previous:
            turnover = None
        else:
            turnover = 1.0 - len(previous & current) / len(previous)
        rows.append(
            {
                "month": label,
                "members": len(current),
                "turnover": turnover,
            }
        )
        previous = current
    return rows


def _variant_block(
    forward: pl.DataFrame, *, cohort: str, months: Sequence[str]
) -> dict[str, Any]:
    rows = monthly_metrics(forward, cohort=cohort, months=months)
    summary = summarise_differences(
        [row["paired_difference_pp"] for row in rows]
    )
    return {
        "cohort": cohort,
        "summary": summary,
        "monthly_differences_pp": {
            row["month"]: row["paired_difference_pp"] for row in rows
        },
    }


def assemble_artifact(
    *,
    spec: Mapping[str, Any],
    prereg_hash: str,
    prereg_path: Path,
    panel_path: Path,
    panel: pl.DataFrame,
    returns: pl.DataFrame,
    forward: pl.DataFrame,
    memberships: Mapping[str, Mapping[str, Sequence[str]]],
    data_version: str,
    seed: int,
    draws: int,
) -> dict[str, Any]:
    """Assemble the artifact from already-computed frames."""

    months = list(EVALUATION_MONTHS)
    primary_rows = monthly_metrics(
        forward, cohort=PRIMARY_COLUMN, months=months
    )
    placebo = placebo_summary(
        forward,
        cohort=PRIMARY_COLUMN,
        months=primary_rows,
        seed=seed,
        draws=draws,
    )

    for row in primary_rows:
        month_stats = placebo["per_month"].get(row["month"], {})
        row["random_control_mean_pp"] = month_stats.get("placebo_mean_pp")
        row["random_control_q025_pp"] = month_stats.get("placebo_q025_pp")
        row["random_control_q975_pp"] = month_stats.get("placebo_q975_pp")
        row["observed_percentile"] = month_stats.get("observed_percentile")

    differences = [row["paired_difference_pp"] for row in primary_rows]
    summary = summarise_differences(differences)
    drop_summary = drop_largest_month(differences)
    exclude_2026_08 = summarise_differences(
        [
            row["paired_difference_pp"]
            for row in primary_rows
            if row["month"] != "2026-08"
        ]
    )
    notional_summary = summarise_differences(
        [row["notional_weighted_difference_pp"] for row in primary_rows]
    )
    concentration_result = concentration(forward, cohort=PRIMARY_COLUMN)
    gate = holds_gate(
        summary=summary,
        drop_largest_summary=drop_summary,
        placebo=placebo,
        concentration_result=concentration_result,
        n_months=summary["n_months"],
    )

    variants = {
        variant["column"]: {
            **_variant_block(
                forward, cohort=variant["column"], months=months
            ),
            "role": variant["role"],
            "min_active_months": variant["min_active_months"],
            "cohort_size": variant["cohort_size"],
            "score": variant["score"],
        }
        for variant in VARIANTS
        if variant["column"] != PRIMARY_COLUMN
    }

    return {
        "schema": SCHEMA,
        "preregistration": {
            "id": spec["id"],
            "path": str(prereg_path),
            "hash": prereg_hash,
        },
        "data_version": data_version,
        "settings": {
            "universe": BASELINE_COHORT,
            "history_start": HISTORY_START,
            "min_active_months": DEFAULT_MIN_ACTIVE_MONTHS,
            "min_positive_share": DEFAULT_MIN_POSITIVE_SHARE,
            "cohort_size": DEFAULT_COHORT_SIZE,
            "downside_floor": DEFAULT_DOWNSIDE_FLOOR,
            "primary_score": spec["primary"]["score"],
            "horizon_months": FORWARD_HORIZON_MONTHS,
            "decision_delay_days": DECISION_DELAY_DAYS,
            "gap_overrides": {
                key: list(value) for key, value in GAP_OVERRIDES.items()
            },
            "seed": int(seed),
            "draws": int(draws),
            "alpha": HOLDS_GATE_ALPHA,
            "startup_months": list(STARTUP_MONTHS),
            "excluded_months": list(EXCLUDED_MONTHS),
        },
        "months": primary_rows,
        "summary": summary,
        "placebo": placebo,
        "robustness": {
            "drop_largest_month": drop_summary,
            "exclude_2026_08": exclude_2026_08,
            "notional_weighted": notional_summary,
            "concentration": concentration_result,
            "turnover": turnover_from_members(
                memberships[PRIMARY_COLUMN], months
            ),
            "variants": variants,
        },
        "gate": gate,
        "memberships": {
            column: {
                month: [
                    str(wallet)
                    for wallet in memberships[column].get(month, ())
                ]
                for month in months
            }
            for column in memberships
        },
        "provenance": {
            "panel_cache": str(panel_path),
            "code_version": config.code_version(),
        },
    }


# ---------------------------------------------------------------------------
# Bookkeeping and note rendering
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "not available"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "not available"
        return f"{value:.{digits}f}"
    return str(value)


def _pct(value: Any, digits: int = 2) -> str:
    if value is None:
        return "not available"
    return f"{float(value):.{digits}f} pp"


def _share(value: Any) -> str:
    if value is None:
        return "not available"
    return f"{100.0 * float(value):.1f}%"


def _mean_pct(value: Any) -> str:
    if value is None:
        return "not available"
    return f"{100.0 * float(value):.2f} pp"


def _turnover(value: Any) -> str:
    if value is None:
        return "not available"
    return f"{100.0 * float(value):.1f}%"


def render_note(artifact: Mapping[str, Any]) -> str:
    """Render the result note from the artifact, never from memory."""

    lines: list[str] = []
    lines.append(
        "# Experiment C — consistent-wallet expanding-window walk-forward "
        "(2026-12-03)"
    )
    lines.append("")
    lines.append(
        "> **Generated from the artifact.** This note is rendered by "
        "`scripts/walkforward_consistency.py` from "
        "`var/factors/walkforward_consistency.json`; every number below comes "
        "from that artifact. Nothing here is a verdict, a significance claim or "
        "a profitability claim."
    )
    lines.append("")
    lines.append("## 1. Frozen registration")
    lines.append("")
    lines.append(
        f"- Registration: `{artifact['preregistration']['path']}`"
    )
    lines.append(
        f"- Canonical hash: `{artifact['preregistration']['hash']}`"
    )
    lines.append(f"- Data version: `{artifact['data_version']}`")
    settings = artifact["settings"]
    lines.append(
        f"- Universe: `{settings['universe']}`; history from "
        f"`{settings['history_start']}`; min {settings['min_active_months']} "
        "active months; positive share "
        f"≥ {settings['min_positive_share']:.2f}; top "
        f"{settings['cohort_size']}; downside floor "
        f"{settings['downside_floor']:.2f}."
    )
    lines.append(
        f"- Forward: next {settings['horizon_months']} trading months, "
        f"{settings['decision_delay_days']}-day delay, gap-aware."
    )
    lines.append(
        f"- Control: {settings['draws']} matched random draws, seed "
        f"{settings['seed']}."
    )
    lines.append("")

    lines.append("## 2. Monthly path")
    lines.append("")
    lines.append(
        "| Month | Cohort | Measured | Cohort mean | Baseline mean | "
        "Paired diff | Placebo mean | Percentile |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for row in artifact["months"]:
        lines.append(
            "| {month} | {cohort_size} | {measured_count} | {cm} | {bm} | "
            "{diff} | {pm} | {pct} |".format(
                month=row["month"],
                cohort_size=row["cohort_size"],
                measured_count=row["measured_count"],
                cm=_mean_pct(row["cohort_mean_forward_roi"]),
                bm=_mean_pct(row["baseline_mean_forward_roi"]),
                diff=_pct(row["paired_difference_pp"]),
                pm=_pct(row["random_control_mean_pp"]),
                pct=(
                    "not available"
                    if row["observed_percentile"] is None
                    else f"{100.0 * row['observed_percentile']:.1f}%"
                ),
            )
        )
    lines.append("")
    lines.append(
        "The selected wallet list for every month and variant is recorded in "
        "the artifact under `memberships`; the primary list is "
        "`memberships.consistency_primary`."
    )
    lines.append("")

    summary = artifact["summary"]
    lines.append("## 3. Aggregate")
    lines.append("")
    lines.append("| Statistic | Value |")
    lines.append("|---|---:|")
    lines.append(f"| Months | {summary['n_months']} |")
    lines.append(f"| Mean paired difference | {_pct(summary['mean_diff_pp'])} |")
    lines.append(f"| Sample sd | {_pct(summary['sd_diff_pp'])} |")
    lines.append(f"| Newey–West lag-1 t | {_fmt(summary['t_stat'], 3)} |")
    lines.append(f"| Power at α = 0.05 | {_fmt(summary['power'], 3)} |")
    lines.append(f"| MDE | {_pct(summary['mde_pp'])} |")
    lines.append("")

    placebo = artifact["placebo"]
    lines.append("## 4. Matched random control")
    lines.append("")
    lines.append(
        f"{placebo['draws']} draws, seed {placebo['seed']}, "
        f"{placebo['months_used']} usable months."
    )
    lines.append("")
    lines.append("| Statistic | Value |")
    lines.append("|---|---:|")
    lines.append(
        f"| Observed aggregate mean | {_pct(placebo['aggregate_observed_pp'])} |"
    )
    lines.append(
        f"| Placebo mean | {_pct(placebo['placebo']['mean_pp'])} |"
    )
    lines.append(f"| Placebo sd | {_pct(placebo['placebo']['sd_pp'])} |")
    lines.append(f"| Placebo q2.5 | {_pct(placebo['placebo']['q025_pp'])} |")
    lines.append(f"| Placebo q97.5 | {_pct(placebo['placebo']['q975_pp'])} |")
    lines.append(
        f"| Two-sided share | {_fmt(placebo['placebo']['p_two_sided'], 4)} |"
    )
    lines.append("")

    robustness = artifact["robustness"]
    lines.append("## 5. Pre-declared robustness cuts")
    lines.append("")
    lines.append("| Cut | Months | Mean paired difference |")
    lines.append("|---|---:|---:|")
    for label, key in (
        ("Drop largest month", "drop_largest_month"),
        ("Exclude 2026-08", "exclude_2026_08"),
        ("Notional-weighted", "notional_weighted"),
    ):
        block = robustness[key]
        lines.append(
            f"| {label} | {block['n_months']} | {_pct(block['mean_diff_pp'])} |"
        )
    for column in sorted(robustness["variants"]):
        block = robustness["variants"][column]
        lines.append(
            f"| `{column}` | {block['summary']['n_months']} | "
            f"{_pct(block['summary']['mean_diff_pp'])} |"
        )
    lines.append("")
    lines.append(
        "| Concentration | Value |"
    )
    lines.append("|---|---:|")
    lines.append(
        f"| Top wallet share | {_share(robustness['concentration']['top_wallet_share'])} |"
    )
    lines.append(
        f"| Top month share | {_share(robustness['concentration']['top_month_share'])} |"
    )
    lines.append("")
    lines.append("### Turnover")
    lines.append("")
    lines.append("| Month | Members | Turnover |")
    lines.append("|---|---:|---:|")
    for row in robustness["turnover"]:
        lines.append(
            f"| {row['month']} | {row['members']} | {_turnover(row['turnover'])} |"
        )
    lines.append("")

    gate = artifact["gate"]
    lines.append("## 6. Pre-declared scoping gate")
    lines.append("")
    lines.append("| Check | Met |")
    lines.append("|---|---|")
    for key in (
        "positive_primary_mean",
        "survives_drop_largest_month",
        "beyond_matched_random_control",
        "not_concentrated",
        "enough_months",
    ):
        lines.append(f"| {key} | {_fmt(gate[key])} |")
    lines.append("")
    lines.append(f"**Result:** `{gate['result']}`")
    lines.append("")
    lines.append(
        "This is the pre-declared scoping gate, not a verdict. "
        "`inconclusive` is an explicit result, not a failure to be re-tuned."
    )
    lines.append("")

    lines.append("## 7. Limitations")
    lines.append("")
    for item in RESULT_NOTE_LIMITATIONS:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## 8. Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append(
        "uv run python scripts/walkforward_consistency.py"
    )
    lines.append("```")
    lines.append("")
    lines.append(
        "The artifact is regenerated at "
        "`var/factors/walkforward_consistency.json`; the note is rewritten "
        "from it."
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build_artifact(args: argparse.Namespace) -> dict[str, Any]:
    if args.draws != DEFAULT_PLACEBO_DRAWS:
        raise ValueError(
            "--draws is frozen at "
            f"{DEFAULT_PLACEBO_DRAWS}; a different count is a new registration"
        )
    if args.seed != DEFAULT_RANDOM_SEED:
        raise ValueError(
            "--seed is frozen at "
            f"{DEFAULT_RANDOM_SEED}; a different seed is a new registration"
        )
    spec, prereg_hash = load_preregistration(args.preregistration)
    panel = load_panel(
        Path(args.panel_cache),
        tape=args.tape,
        settlement=args.settlement,
        lifecycle=args.lifecycle,
        markets=args.markets,
    )
    data_version = _validated_data_version(panel)
    returns = panel_monthly_returns(panel)
    table = build_consistency_table(
        panel,
        returns,
        decision_months=EVALUATION_MONTHS,
        history_start=HISTORY_START,
        downside_floor=DEFAULT_DOWNSIDE_FLOOR,
    )
    memberships = build_memberships(table, decision_months=EVALUATION_MONTHS)

    flagged = panel
    for variant in VARIANTS:
        flagged = add_membership_column(
            flagged,
            members_by_month=memberships[variant["column"]],
            out_column=variant["column"],
        )

    forward = forward_returns_with_gaps(
        flagged,
        decision_months=EVALUATION_MONTHS,
        cohort_names=(BASELINE_COHORT, *[v["column"] for v in VARIANTS]),
        gap_overrides=GAP_OVERRIDES,
        horizon_months=FORWARD_HORIZON_MONTHS,
        decision_delay_days=DECISION_DELAY_DAYS,
        tape_path=args.tape,
        settlement_path=args.settlement,
        lifecycle_path=args.lifecycle,
        markets_path=args.markets,
    )
    return assemble_artifact(
        spec=spec,
        prereg_hash=prereg_hash,
        prereg_path=Path(args.preregistration),
        panel_path=Path(args.panel_cache),
        panel=panel,
        returns=returns,
        forward=forward,
        memberships=memberships,
        data_version=data_version,
        seed=args.seed,
        draws=args.draws,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        artifact = build_artifact(args)
    except Exception as error:  # noqa: BLE001 - one clean line, exit 2
        return _fail(f"consistency walk-forward failed: {error}")

    try:
        _atomic_write_json(artifact, Path(args.output))
    except Exception as error:  # noqa: BLE001
        return _fail(f"consistency artifact could not be written: {error}")

    try:
        _atomic_write_text(render_note(artifact), Path(args.note))
    except Exception as error:  # noqa: BLE001
        return _fail(f"consistency note could not be written: {error}")

    gate = artifact["gate"]
    print(
        f"wrote {args.output} schema={SCHEMA} "
        f"months={len(artifact['months'])} "
        f"mean_pp={_fmt(artifact['summary']['mean_diff_pp'])} "
        f"gate={gate['result']} "
        f"data_version={artifact['data_version']}"
    )
    print(f"wrote {args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
