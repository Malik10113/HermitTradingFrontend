#!/usr/bin/env python3
"""Event-level hedge state for the frozen copy-trade study (v3).

Measures, per panel signal, whether the followed wallet already held YES in at
least two mutually exclusive legs of the same match when the signal fired, then
scores that state against the pre-registered ``markout_bp_30s`` outcome and a
descriptive settlement PnL.  The computation is causal and pure in
``backend.data.copy_trade.event_hedging``; this script only loads, filters,
aggregates, bootstraps and writes.

Every knob that shapes the estimate -- ``n_boot``, ``seed``, ``alpha``, the
cluster key, ``min_n`` and ``min_clusters`` -- is read from the frozen
registration.  There is no CLI override: changing one is a new registration,
not a flag.

Research only: no orders, no venue credentials, no profitability claim.

Usage:
    uv run python scripts/copy_trade_event_hedging.py
    uv run python scripts/copy_trade_event_hedging.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade.event_hedging import (
    normalize_events,
    roll_up,
)
from backend.data.copy_trade.model import COHORT_B_WALLETS
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import cached_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_event_hedging_preregistration_v3_2026-12-10.json"
)
DEFAULT_PANEL = ROOT / "var" / "research" / "copy_trade_panel.parquet"
DEFAULT_EVENTS = ROOT / "var" / "factors" / "trader_tape_events.parquet"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_event_hedging_v3.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_event_hedging_v3_trades.parquet"
)
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_event_hedging_v3_note.md"

REGISTRATION_SCHEMA = "copy_trade_event_hedging_preregistration_v3"
ARTIFACT_SCHEMA = "copy_trade_event_hedging_v3"
DATA_VERSION_KEY = "event_hedging_v3"
DATA_VERSION_BUILDER = "event_hedging.v3"
#: Pinned canonical hash of the checked-in v3 registration document.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:2ba12c8febc957504d083f5bb7d6479d4acf271b769853a82c092de79f8c3822"
)
PRIMARY_COLUMN = "markout_bp_30s"
SETTLEMENT_COLUMN = "settlement_pnl_usd"
HEDGE_YES_LEGS_THRESHOLD = 2
HEDGE_EPSILON = 1e-9
CLUSTER_KEY = "match_key"
INTERVAL = "percentile"
INTERVAL_ROLE = "descriptive"
LEGS_BUCKETS = (0, 1, 2, 3)
EXPECTED_TABLES = (
    "event_hedge_mix",
    "markout_by_event_hedge",
    "markout_difference",
    "settlement_by_event_hedge",
    "missing_counts",
    "data_quality",
)

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "timestamp",
    "markout_bp_5s",
    "markout_bp_15s",
    "markout_bp_30s",
    "markout_bp_60s",
    "markout_bp_300s",
    "token_settlement",
    "settlement_known",
    "shares",
    "cost_usd",
    "token_symbol",
    "exec_price",
    "league",
    "role",
)
MARKOUT_COLUMNS: tuple[str, ...] = (
    "markout_bp_5s",
    "markout_bp_15s",
    "markout_bp_30s",
    "markout_bp_60s",
    "markout_bp_300s",
)
TAPE_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "match_key",
    "leg",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "token_symbol",
    "side",
    "signed_tokens",
    "exec_price",
    "cost_usd",
)
TRADE_COLUMNS: tuple[str, ...] = (
    "signal_row",
    "wallet",
    "condition_id",
    "timestamp",
    "match_key",
    "leg",
    "event_hedged",
    "legs_held",
    "yes_legs",
    "no_legs",
    "yes_share_total",
    "no_share_total",
    "pre_signal_events",
    "tied_events",
    *MARKOUT_COLUMNS,
    "token_settlement",
    "settlement_known",
    "shares",
    "cost_usd",
    "settlement_pnl_usd",
    "exclusion_reason",
    "book_eligible",
    "included_primary",
    "included_settlement",
    "league",
    "role",
)
#: Book-level exclusions, applied in this order and counted once per row.
EXCLUSION_REASONS: tuple[str, ...] = (
    "unmapped_condition",
    "invalid_signal_row",
    "same_second_tie",
    "no_pre_signal_events",
)


def _fail(message: str) -> None:
    raise ValueError(message)


def _number(spec: Mapping[str, Any], path: str) -> int | float:
    value: Any = spec
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            _fail(f"registration is missing {path}")
        value = value[part]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(f"registration {path} must be a number, got {value!r}")
    return value


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def _expect(spec: Mapping[str, Any], path: str, expected: Any) -> None:
    value: Any = spec
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            _fail(f"registration is missing {path}")
        value = value[part]
    if value != expected:
        _fail(f"registration {path} changed: {value!r} != {expected!r}")


def validate_registration(spec: Mapping[str, Any]) -> None:
    """Reject any registration that is not the frozen v3 event-hedging study."""

    _expect(spec, "schema", REGISTRATION_SCHEMA)
    _expect(spec, "status", "frozen")
    _expect(spec, "hedge_definition.epsilon", HEDGE_EPSILON)
    _expect(
        spec, "hedge_definition.yes_legs_threshold", HEDGE_YES_LEGS_THRESHOLD
    )
    _expect(spec, "hedge_definition.comparator_label", "not event-hedged")
    _expect(spec, "hedge_definition.zero_evidence.reason_key", "no_pre_signal_events")
    _expect(spec, "event_definition.one_condition_per_leg", True)
    _expect(spec, "event_definition.violation_policy", "reject_run")
    _expect(
        spec,
        "event_definition.legs",
        ["home", "away", "draw"],
    )
    _expect(
        spec,
        "book.ordering",
        ["timestamp", "log_index", "tx_fingerprint"],
    )
    _expect(spec, "book.tx_fingerprint_order", "numeric_uint64")
    _expect(spec, "book.strict_before_signal", True)
    _expect(spec, "book.own_fill.side", "BUY")
    for field, rel_tol in (
        ("price", 1e-9),
        ("shares", 1e-6),
        ("cost_usd", 1e-6),
    ):
        _expect(spec, f"book.own_fill.tolerance.{field}.rel_tol", rel_tol)
        _expect(spec, f"book.own_fill.tolerance.{field}.abs_tol", 1e-12)
    _expect(spec, "outcomes.primary.column", PRIMARY_COLUMN)
    _expect(spec, "outcomes.primary.cluster", CLUSTER_KEY)
    _expect(spec, "outcomes.primary.interval", INTERVAL)
    _expect(spec, "outcomes.secondary.column", SETTLEMENT_COLUMN)

    for key in ("book_eligible", "primary", "settlement", "mix"):
        if key not in spec.get("eligibility", {}):
            _fail(f"registration is missing eligibility.{key}")

    cohort_b = spec.get("universe", {}).get("cohort_b_exclusion", {})
    if not isinstance(cohort_b, Mapping):
        _fail("registration universe.cohort_b_exclusion must be an object")
    registered_wallets = cohort_b.get("wallets")
    if list(registered_wallets or []) != list(COHORT_B_WALLETS):
        _fail(
            "registration universe.cohort_b_exclusion.wallets disagrees with "
            f"backend/data/copy_trade/model.py COHORT_B_WALLETS: "
            f"{registered_wallets!r}"
        )

    _expect(spec, "estimation.cluster", CLUSTER_KEY)
    _expect(spec, "estimation.interval", INTERVAL)
    _expect(spec, "estimation.interval_role", INTERVAL_ROLE)
    _expect(spec, "estimation.min_clusters", 2)
    _expect(spec, "estimation.multiplicity", "none_single_primary_contrast")
    if _number(spec, "estimation.n_boot") < 1:
        _fail("registration estimation.n_boot must be positive")
    if int(_number(spec, "estimation.n_boot")) != _number(spec, "estimation.n_boot"):
        _fail("registration estimation.n_boot must be an integer")
    if int(_number(spec, "estimation.seed")) != _number(spec, "estimation.seed"):
        _fail("registration estimation.seed must be an integer")
    if int(_number(spec, "estimation.min_n")) != _number(spec, "estimation.min_n"):
        _fail("registration estimation.min_n must be an integer")
    if _number(spec, "estimation.min_n") < 1:
        _fail("registration estimation.min_n must be positive")
    alpha = float(_number(spec, "estimation.alpha"))
    if not 0.0 < alpha < 1.0:
        _fail(f"registration estimation.alpha must be inside (0, 1), got {alpha!r}")

    registered_tables = spec.get("tables")
    if sorted(registered_tables or []) != sorted(EXPECTED_TABLES):
        _fail(
            "registration tables changed: "
            f"{registered_tables!r} != {list(EXPECTED_TABLES)!r}"
        )

    _expect(spec, "artifact.schema", ARTIFACT_SCHEMA)


def estimation_settings(spec: Mapping[str, Any]) -> dict[str, Any]:
    """The registered estimation knobs, echoed into the artifact as used."""

    estimation = spec["estimation"]
    return {
        "n_boot": int(estimation["n_boot"]),
        "seed": int(estimation["seed"]),
        "alpha": float(estimation["alpha"]),
        "cluster": CLUSTER_KEY,
        "interval": INTERVAL,
        "interval_role": INTERVAL_ROLE,
        "min_n": int(estimation["min_n"]),
        "min_clusters": int(estimation["min_clusters"]),
    }


def load_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load, validate and pin the frozen registration by canonical hash."""

    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read registration {path}: {error}") from error
    if not isinstance(spec, dict):
        _fail("registration must be a JSON object")
    validate_registration(spec)
    digest = "sha256:" + preregistration_hash(spec)
    if digest != FROZEN_REGISTRATION_SHA256:
        _fail(
            "registration hash mismatch: "
            f"{digest} != {FROZEN_REGISTRATION_SHA256}"
        )
    return spec, digest


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def load_panel(path: Path) -> pl.DataFrame:
    """Read the panel projection and add the stable row identity."""

    frame = pl.read_parquet(path, columns=list(PANEL_COLUMNS))
    return frame.with_columns(
        pl.int_range(0, pl.len(), dtype=pl.Int64).alias("signal_row"),
    )


def _panel_wallets(panel: pl.DataFrame) -> list[str]:
    values = {
        str(wallet).lower()
        for wallet in panel["wallet"].to_list()
        if wallet is not None and str(wallet) != ""
    }
    return sorted(values)


def split_cohort_b(panel: pl.DataFrame) -> tuple[pl.DataFrame, int]:
    """Remove the registered Cohort B wallets before any roll-up or filter.

    The panel builder unions those wallets; the registration removes them from
    every table and arm and counts them as ``cohort_b``.
    """

    banned = {wallet.lower() for wallet in COHORT_B_WALLETS}
    wallet_key = pl.col("wallet").cast(pl.String).str.to_lowercase()
    is_banned = wallet_key.is_in(list(banned)).fill_null(False)
    excluded = panel.filter(is_banned)
    return panel.filter(~is_banned), int(excluded.height)


def load_events(path: Path, wallets: Sequence[str]) -> pl.DataFrame:
    """Read the tape projection once, bound to the panel's wallets.

    The wallet filter is pushed into the scan so the 15M-row tape is never
    materialised whole.  Share and price are mapped without imputation: a row
    with neither ``signed_tokens`` nor a usable ``exec_price`` keeps a null and
    is dropped (and counted) by ``normalize_events``.
    """

    lazy = (
        pl.scan_parquet(path)
        .select(list(TAPE_COLUMNS))
        .filter(
            pl.col("wallet")
            .cast(pl.String)
            .str.to_lowercase()
            .is_in(list(wallets))
        )
    )
    tape = lazy.collect()
    shares = (
        pl.when(pl.col("signed_tokens").is_not_null())
        .then(pl.col("signed_tokens").cast(pl.Float64).abs())
        .otherwise(
            pl.col("cost_usd").cast(pl.Float64) / pl.col("exec_price").cast(pl.Float64)
        )
    )
    return tape.select(
        pl.col("wallet").cast(pl.String).alias("wallet"),
        pl.col("condition_id").cast(pl.String).alias("condition_id"),
        pl.col("match_key").cast(pl.String).alias("match_key"),
        pl.col("leg").cast(pl.String).alias("leg"),
        pl.col("timestamp").cast(pl.Int64, strict=False).alias("timestamp"),
        pl.col("log_index").cast(pl.Int64, strict=False).alias("log_index"),
        pl.col("tx_fingerprint").alias("tx_fingerprint"),
        pl.col("token_symbol").cast(pl.String).alias("token_symbol"),
        pl.col("side").cast(pl.String).alias("side"),
        shares.alias("shares"),
        pl.col("exec_price").cast(pl.Float64).alias("price"),
        pl.col("cost_usd").cast(pl.Float64).alias("cost_usd"),
    )


def tape_leg_map(events: pl.DataFrame) -> pl.DataFrame:
    """Distinct ``condition_id -> (match_key, leg)`` from the normalised frame.

    The map is built after normalisation, so an invalid tape row that cannot be
    placed can never abort it.  A condition claiming two different pairs raises.
    """

    pairs = (
        events.select("condition_id", "match_key", "leg")
        .filter(
            pl.col("condition_id").is_not_null()
            & pl.col("match_key").is_not_null()
            & pl.col("leg").is_not_null()
        )
        .unique()
    )
    conflicting = (
        pairs.group_by("condition_id")
        .len()
        .filter(pl.col("len") > 1)
        .sort("condition_id")
    )
    if conflicting.height:
        example = conflicting["condition_id"][0]
        raise ValueError(
            "condition maps to more than one (match_key, leg) pair: "
            f"{example!r} ({conflicting.height} condition(s))"
        )
    duplicate_leg = (
        pairs.group_by("match_key", "leg")
        .agg(pl.col("condition_id").n_unique().alias("conditions"))
        .filter(pl.col("conditions") > 1)
        .sort("match_key", "leg")
    )
    if duplicate_leg.height:
        row = duplicate_leg.row(0)
        raise ValueError(
            "duplicate_condition_per_leg: (match_key, leg) "
            f"{(row[0], row[1])!r} is claimed by {int(row[2])} distinct "
            "condition(s); the registered policy is reject_run"
        )
    return pairs


def signal_match_keys(panel: pl.DataFrame, leg_map: pl.DataFrame) -> list[str]:
    """Match keys reachable from the panel's conditions."""

    conditions = panel.select("condition_id").unique()
    joined = conditions.join(leg_map, on="condition_id", how="left")
    return sorted(
        {key for key in joined["match_key"].to_list() if key is not None}
    )


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _percentile(ordered: Sequence[float], quantile: float) -> float:
    """Linear-interpolated percentile of an ascending sequence."""

    if len(ordered) == 1:
        return float(ordered[0])
    position = quantile * (len(ordered) - 1)
    low = int(math.floor(position))
    high = min(low + 1, len(ordered) - 1)
    fraction = position - low
    return float(ordered[low]) * (1.0 - fraction) + float(ordered[high]) * fraction


def cluster_totals(
    values: Sequence[float], clusters: Sequence[str]
) -> dict[str, tuple[float, int]]:
    """Per-cluster ``(sum, count)``; the pair is checked, never zipped short."""

    if len(values) != len(clusters):
        raise ValueError(
            "clustered bootstrap needs one cluster per value: "
            f"{len(values)} values, {len(clusters)} clusters"
        )
    totals: dict[str, tuple[float, int]] = {}
    for value, cluster in zip(values, clusters):
        total, count = totals.get(str(cluster), (0.0, 0))
        totals[str(cluster)] = (total + float(value), count + 1)
    return totals


def _arm_mean(
    totals: Mapping[str, tuple[float, int]]
) -> tuple[int, float | None]:
    n = sum(count for _total, count in totals.values())
    if n == 0:
        return 0, None
    return n, math.fsum(total for total, _count in totals.values()) / n


def clustered_bootstrap(
    values: Sequence[float],
    clusters: Sequence[str],
    *,
    n_boot: int,
    seed: int,
    alpha: float,
    min_n: int,
    min_clusters: int,
) -> dict[str, Any]:
    """Percentile CI resampling whole clusters from precomputed totals."""

    totals = cluster_totals(values, clusters)
    cluster_ids = sorted(totals)
    n, _mean = _arm_mean(totals)
    result: dict[str, Any] = {
        "n_boot": int(n_boot),
        "seed": int(seed),
        "alpha": float(alpha),
        "cluster": CLUSTER_KEY,
        "interval": INTERVAL,
        "min_n": int(min_n),
        "min_clusters": int(min_clusters),
        "n": n,
        "clusters": len(cluster_ids),
        "ci_low_bp": None,
        "ci_high_bp": None,
        "insufficient_reason": None,
    }
    if n < min_n or len(cluster_ids) < min_clusters:
        result["insufficient_reason"] = "below_min_n_or_min_clusters"
        return result

    rng = random.Random(int(seed))
    width = len(cluster_ids)
    means: list[float] = []
    for _ in range(int(n_boot)):
        total = 0.0
        count = 0
        for _ in range(width):
            chosen = cluster_ids[rng.randrange(width)]
            member_total, member_count = totals[chosen]
            total += member_total
            count += member_count
        means.append(total / count)
    means.sort()
    result["ci_low_bp"] = _percentile(means, alpha / 2.0)
    result["ci_high_bp"] = _percentile(means, 1.0 - alpha / 2.0)
    return result


def clustered_difference(
    hedged_values: Sequence[float],
    hedged_clusters: Sequence[str],
    control_values: Sequence[float],
    control_clusters: Sequence[str],
    *,
    n_boot: int,
    seed: int,
    alpha: float,
    min_n: int,
    min_clusters: int,
) -> dict[str, Any]:
    """Event-hedged minus not, in bp, resampling each arm's clusters.

    Both arms are resampled with one seeded generator, so the same inputs and
    the same registration produce the same interval.  The interval is null
    unless each arm clears ``min_n`` rows and ``min_clusters`` clusters.
    """

    hedged = cluster_totals(hedged_values, hedged_clusters)
    control = cluster_totals(control_values, control_clusters)
    hedged_n, hedged_mean = _arm_mean(hedged)
    control_n, control_mean = _arm_mean(control)
    difference = (
        None
        if hedged_mean is None or control_mean is None
        else hedged_mean - control_mean
    )
    result: dict[str, Any] = {
        "event_hedged": True,
        "comparator": "not event-hedged",
        "estimand": "difference in means, event_hedged minus not event-hedged",
        "column": PRIMARY_COLUMN,
        "unit": "bp",
        "cluster": CLUSTER_KEY,
        "interval": INTERVAL,
        "sign_order_note": (
            "positive means the event-hedged arm has the higher mean markout"
        ),
        "n_boot": int(n_boot),
        "seed": int(seed),
        "alpha": float(alpha),
        "min_n": int(min_n),
        "min_clusters": int(min_clusters),
        "hedged_n": hedged_n,
        "not_hedged_n": control_n,
        "hedged_mean_bp": hedged_mean,
        "not_hedged_mean_bp": control_mean,
        "difference_bp": difference,
        "clusters_hedged": len(hedged),
        "clusters_not_hedged": len(control),
        "ci_low_bp": None,
        "ci_high_bp": None,
        "insufficient_reason": None,
    }
    if (
        hedged_n < min_n
        or control_n < min_n
        or len(hedged) < min_clusters
        or len(control) < min_clusters
    ):
        result["insufficient_reason"] = "below_min_n_or_min_clusters"
        return result

    hedged_ids = sorted(hedged)
    control_ids = sorted(control)
    rng = random.Random(int(seed))
    differences: list[float] = []
    for _ in range(int(n_boot)):
        hedged_total = 0.0
        hedged_count = 0
        for _ in range(len(hedged_ids)):
            member_total, member_count = hedged[
                hedged_ids[rng.randrange(len(hedged_ids))]
            ]
            hedged_total += member_total
            hedged_count += member_count
        control_total = 0.0
        control_count = 0
        for _ in range(len(control_ids)):
            member_total, member_count = control[
                control_ids[rng.randrange(len(control_ids))]
            ]
            control_total += member_total
            control_count += member_count
        differences.append(
            hedged_total / hedged_count - control_total / control_count
        )
    differences.sort()
    result["ci_low_bp"] = _percentile(differences, alpha / 2.0)
    result["ci_high_bp"] = _percentile(differences, 1.0 - alpha / 2.0)
    return result


def markout_table(
    frame: pl.DataFrame,
    *,
    column: str,
    settings: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Mean markout with a clustered CI, split by ``event_hedged``.

    Only the primary rows (book-eligible with a reachable mark) enter.
    """

    included = frame.filter(pl.col("included_primary"))
    rows: list[dict[str, Any]] = []
    for flag in (False, True):
        subset = included.filter(pl.col("event_hedged") == flag)
        values = [
            number
            for number in (_finite(value) for value in subset[column].to_list())
            if number is not None
        ]
        clusters = [str(value) for value in subset[CLUSTER_KEY].to_list()]
        stats = clustered_bootstrap(
            values,
            clusters,
            n_boot=settings["n_boot"],
            seed=settings["seed"],
            alpha=settings["alpha"],
            min_n=settings["min_n"],
            min_clusters=settings["min_clusters"],
        )
        rows.append(
            {
                "event_hedged": bool(flag),
                "n": len(values),
                "mean_bp": (math.fsum(values) / len(values)) if values else None,
                **stats,
            }
        )
    return rows


def markout_difference_table(
    frame: pl.DataFrame,
    *,
    column: str,
    settings: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """The single registered contrast, on the primary rows only."""

    included = frame.filter(pl.col("included_primary"))

    def arm(flag: bool) -> tuple[list[float], list[str]]:
        subset = included.filter(pl.col("event_hedged") == flag)
        values = [
            number
            for number in (_finite(value) for value in subset[column].to_list())
            if number is not None
        ]
        clusters = [str(value) for value in subset[CLUSTER_KEY].to_list()]
        return values, clusters

    hedged_values, hedged_clusters = arm(True)
    control_values, control_clusters = arm(False)
    return [
        clustered_difference(
            hedged_values,
            hedged_clusters,
            control_values,
            control_clusters,
            n_boot=settings["n_boot"],
            seed=settings["seed"],
            alpha=settings["alpha"],
            min_n=settings["min_n"],
            min_clusters=settings["min_clusters"],
        )
    ]


def settlement_table(frame: pl.DataFrame) -> list[dict[str, Any]]:
    """Descriptive settlement PnL by ``event_hedged``; unresolved counted.

    The population is every book-eligible signal.  A row with an unreachable
    markout still settles, and an unresolved settlement is counted, never
    zeroed.
    """

    eligible = frame.filter(pl.col("book_eligible"))
    rows: list[dict[str, Any]] = []
    for flag in (False, True):
        subset = eligible.filter(pl.col("event_hedged") == flag)
        resolved = subset.filter(pl.col("included_settlement"))
        values = [
            number
            for number in (
                _finite(value) for value in resolved[SETTLEMENT_COLUMN].to_list()
            )
            if number is not None
        ]
        rows.append(
            {
                "event_hedged": bool(flag),
                "n": int(subset.height),
                "n_resolved": int(resolved.height),
                "n_unresolved": int(subset.height - resolved.height),
                "total_pnl_usd": math.fsum(values) if values else None,
                "mean_pnl_usd": (math.fsum(values) / len(values))
                if values
                else None,
            }
        )
    return rows


def hedge_mix(frame: pl.DataFrame) -> dict[str, Any]:
    """Book-eligible signal counts by ``event_hedged`` and by ``legs_held``."""

    eligible = frame.filter(pl.col("book_eligible"))
    by_flag = [
        {
            "event_hedged": bool(flag),
            "n": int(eligible.filter(pl.col("event_hedged") == flag).height),
        }
        for flag in (False, True)
    ]
    by_legs = [
        {
            "legs_held": bucket,
            "n": int(eligible.filter(pl.col("legs_held") == bucket).height),
        }
        for bucket in LEGS_BUCKETS
    ]
    return {
        "n_signals": int(eligible.height),
        "population": "book_eligible",
        "by_event_hedged": by_flag,
        "by_legs_held": by_legs,
    }


def _missing_counts(
    frame: pl.DataFrame,
    drops: Mapping[str, int],
    cohort_b: int,
) -> dict[str, int]:
    counts: dict[str, int] = {reason: 0 for reason in EXCLUSION_REASONS}
    for reason, count in frame.group_by("exclusion_reason").len().iter_rows():
        if reason in counts:
            counts[reason] = int(count)
    markout = pl.col(PRIMARY_COLUMN)
    counts["unreachable_mark"] = int(
        frame.filter(
            pl.col("book_eligible")
            & (
                markout.is_null()
                | ~markout.is_finite().fill_null(False)
            )
        ).height
    )
    counts["unresolved_settlement"] = int(
        frame.filter(
            pl.col("book_eligible") & ~pl.col("included_settlement")
        ).height
    )
    counts["cohort_b"] = int(cohort_b)
    for key, value in drops.items():
        counts[str(key)] = int(value)
    counts["event_rows_dropped"] = int(sum(int(v) for v in drops.values()))
    return counts


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _clean(value: Any) -> Any:
    """Make a value canonical-JSON safe: finite, rounded, recursively."""

    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if hasattr(value, "item") and not isinstance(value, (int, float)):
        return _clean(value.item())
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded
    return value


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(
            _clean(payload),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n",
    )


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


def _display_path(path: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if not math.isfinite(number):
        return "n/a"
    return f"{number:.6g}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(value) for value in row) + " |")
    return lines


def render_note(artifact: Mapping[str, Any]) -> str:
    """Deterministic research note rendered from the artifact only."""

    inputs = artifact["inputs"]
    tables = artifact["tables"]
    missing = artifact["missing_counts"]
    difference = tables["markout_difference"][0]
    estimation = artifact["estimation"]
    lines: list[str] = [
        "# Copy-trade event-level hedge state (v3, 2026-12-10)",
        "",
        "> Historical descriptive measurement only. This is **not evidence of",
        "> profitability** and not a trading recommendation. No order was placed,",
        "> no venue credential was used and no fund moved.",
        "",
        f"- Registration: `{inputs['registration']}`",
        f"- Registration SHA-256 (canonical identity): `{artifact['registration_digest']}`",
        f"- Data version: `{artifact['data_version']}` (SHA-256)",
        f"- Code: `{artifact['git_sha']}`",
        f"- Panel: `{inputs['panel']}`",
        f"- Tape: `{inputs['events']}`",
        "",
        "## Method",
        "",
        "- Event hedged means the followed wallet held YES in at least two",
        "  distinct, mutually exclusive legs of the same match at the signal.",
        "  YES and NO are tracked separately; a complement purchase is a hedge",
        "  and never an exit.",
        "- Only the wallet's own fills strictly before the signal timestamp",
        "  count. The signal's own decision fill is carved out; signals with",
        "  another same-second fill are excluded and counted, never applied.",
        "- Signals with no pre-signal fill are excluded and counted; they carry",
        "  no evidence about the book and are never scored as unhedged.",
        "- Cohort B wallets are excluded from every table and counted.",
        "- The primary contrast is the difference in mean `markout_bp_30s`",
        "  (event-hedged minus not event-hedged) with a percentile bootstrap",
        "  interval resampling whole `match_key` clusters. The comparator cell",
        "  is 'not event-hedged'.",
        f"- Registered knobs: `n_boot={estimation['n_boot']}`, "
        f"`seed={estimation['seed']}`, `alpha={estimation['alpha']}`, "
        f"`min_n={estimation['min_n']}` per arm, "
        f"`min_clusters={estimation['min_clusters']}` per arm.",
        "- Settlement PnL is `shares * token_settlement - cost_usd` where the",
        "  settlement is known. Unresolved positions are counted and excluded,",
        "  never zeroed.",
        "- A signal whose condition the tape cannot place has `match_key = null`",
        "  and is excluded and counted.",
        "",
        "## Event-hedge mix (book-eligible)",
        "",
        *_table(
            ["event_hedged", "signals"],
            [
                [row["event_hedged"], row["n"]]
                for row in tables["event_hedge_mix"]["by_event_hedged"]
            ],
        ),
        "",
        *_table(
            ["legs_held", "signals"],
            [
                [row["legs_held"], row["n"]]
                for row in tables["event_hedge_mix"]["by_legs_held"]
            ],
        ),
        "",
        "## Markout by hedge state",
        "",
        *_table(
            [
                "event_hedged",
                "n",
                "mean_bp",
                "ci_low_bp",
                "ci_high_bp",
                "clusters",
                "insufficient",
            ],
            [
                [
                    row["event_hedged"],
                    row["n"],
                    row["mean_bp"],
                    row["ci_low_bp"],
                    row["ci_high_bp"],
                    row["clusters"],
                    row["insufficient_reason"],
                ]
                for row in tables["markout_by_event_hedge"]
            ],
        ),
        "",
        "## Markout difference (event-hedged minus not event-hedged)",
        "",
        f"- Estimate: `{_fmt(difference['difference_bp'])}` bp",
        f"- Interval: `[{_fmt(difference['ci_low_bp'])}, "
        f"{_fmt(difference['ci_high_bp'])}]` bp "
        f"(`{difference['interval']}`, `{difference['cluster']}` clusters)",
        f"- Rows: hedged `{difference['hedged_n']}`, not hedged "
        f"`{difference['not_hedged_n']}`",
        f"- Insufficient: `{_fmt(difference['insufficient_reason'])}`",
        "",
        "## Settlement by hedge state",
        "",
        *_table(
            [
                "event_hedged",
                "n",
                "resolved",
                "unresolved",
                "total_pnl_usd",
                "mean_pnl_usd",
            ],
            [
                [
                    row["event_hedged"],
                    row["n"],
                    row["n_resolved"],
                    row["n_unresolved"],
                    row["total_pnl_usd"],
                    row["mean_pnl_usd"],
                ]
                for row in tables["settlement_by_event_hedge"]
            ],
        ),
        "",
        "## Missing counts",
        "",
        *_table(
            ["key", "rows"],
            [[key, missing[key]] for key in sorted(missing)],
        ),
        "",
        "- No significance is claimed; the interval is descriptive.",
        "- A non-result is reported as a non-result.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


def _planned_counts(
    frame: pl.DataFrame,
    drops: Mapping[str, int],
    *,
    panel_rows: int,
    cohort_b: int,
) -> dict[str, Any]:
    eligible = frame.filter(pl.col("book_eligible"))
    return {
        "panel_rows": int(panel_rows),
        "cohort_b_excluded": int(cohort_b),
        "invalid_signals": int(
            frame.filter(pl.col("exclusion_reason") == "invalid_signal_row").height
        ),
        "mapped_signals": int(
            frame.filter(pl.col("match_key").is_not_null()).height
        ),
        "book_eligible": int(eligible.height),
        "included_primary": int(frame.filter(pl.col("included_primary")).height),
        "included_settlement": int(
            frame.filter(pl.col("included_settlement")).height
        ),
        "event_hedged": int(eligible.filter(pl.col("event_hedged")).height),
        "exclusion": {
            reason: int(
                frame.filter(pl.col("exclusion_reason") == reason).height
            )
            for reason in EXCLUSION_REASONS
        },
        "unreachable_mark": int(
            eligible.filter(~pl.col("included_primary")).height
        ),
        "unresolved_settlement": int(
            eligible.filter(~pl.col("included_settlement")).height
        ),
        "event_rows_dropped": int(sum(int(v) for v in drops.values())),
    }


def build_frame(
    panel: pl.DataFrame,
    events: pl.DataFrame,
    *,
    match_keys: Sequence[str],
) -> pl.DataFrame:
    """Roll the hedge state onto every panel row and classify eligibility.

    ``events`` is the normalised frame; ``match_keys`` are the matches reachable
    from the panel's conditions.  Eligibility follows the registration exactly:
    ``book_eligible = mapped & no tie & pre_signal_events > 0``; primary adds a
    finite markout; settlement adds a known settlement and ignores markout
    reachability.  A signal whose own share amount is null or non-finite cannot
    be scored or settled and is excluded as ``invalid_signal_row``.
    """

    relevant = events.filter(
        pl.col("match_key").cast(pl.String).is_in(list(match_keys))
    ).sort(["wallet", "match_key", "timestamp", "log_index", "tx_fingerprint"])

    signals = panel.select(
        pl.col("signal_row").cast(pl.Int64).alias("signal_row"),
        pl.col("wallet").cast(pl.String).alias("wallet"),
        pl.col("condition_id").cast(pl.String).alias("condition_id"),
        pl.col("timestamp").cast(pl.Int64, strict=False).alias("timestamp"),
        pl.col("token_symbol").cast(pl.String).alias("token_symbol"),
        pl.col("exec_price").cast(pl.Float64, strict=False).alias("price"),
        pl.col("shares").cast(pl.Float64, strict=False).alias("shares"),
        pl.col("cost_usd").cast(pl.Float64, strict=False).alias("cost_usd"),
    )
    rolled = roll_up(signals, relevant).rename(
        {
            "match_key": "hedge_match_key",
            "leg": "hedge_leg",
        }
    )
    joined = panel.join(rolled, on="signal_row", how="left")
    if joined.height != panel.height:
        _fail(
            "hedge roll-up did not return exactly one row per signal: "
            f"{joined.height} != {panel.height}"
        )

    markout = pl.col(PRIMARY_COLUMN)
    unmapped = pl.col("hedge_match_key").is_null()
    wallet_key = pl.col("wallet").cast(pl.String).str.to_lowercase()
    own_shares_usable = (
        pl.col("shares").is_not_null() & pl.col("shares").is_finite()
    ).fill_null(False)
    invalid_signal = (
        pl.col("wallet").is_null()
        | (wallet_key.fill_null("") == "")
        | pl.col("timestamp").is_null()
        | ~own_shares_usable
    )
    tie = ~unmapped & (pl.col("tied_events").fill_null(0) > 0)
    no_pre = (
        ~unmapped
        & ~tie
        & (pl.col("pre_signal_events").fill_null(0) == 0)
    )
    exclusion = (
        pl.when(unmapped)
        .then(pl.lit("unmapped_condition"))
        .when(invalid_signal)
        .then(pl.lit("invalid_signal_row"))
        .when(tie)
        .then(pl.lit("same_second_tie"))
        .when(no_pre)
        .then(pl.lit("no_pre_signal_events"))
        .otherwise(pl.lit(None, dtype=pl.String))
    )
    known = pl.col("settlement_known").fill_null(False) & pl.col(
        "token_settlement"
    ).is_not_null()
    markout_finite = markout.is_finite().fill_null(False)
    frame = joined.with_columns(
        exclusion.alias("exclusion_reason"),
        (pl.col("shares") * pl.col("token_settlement") - pl.col("cost_usd"))
        .alias(SETTLEMENT_COLUMN),
        pl.col("hedge_match_key").alias("match_key"),
        pl.col("hedge_leg").alias("leg"),
    ).with_columns(
        pl.col("exclusion_reason").is_null().alias("book_eligible"),
    ).with_columns(
        (pl.col("book_eligible") & markout_finite).alias("included_primary"),
        (
            pl.col("book_eligible")
            & known
            & pl.col("shares").is_not_null()
            & pl.col("shares").is_finite()
            & pl.col("cost_usd").is_not_null()
            & pl.col("cost_usd").is_finite()
        ).alias("included_settlement"),
    ).with_columns(
        pl.when(pl.col("included_settlement"))
        .then(pl.col(SETTLEMENT_COLUMN))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias(SETTLEMENT_COLUMN),
    )
    frame = frame.with_columns(
        pl.col("event_hedged").fill_null(False),
        pl.col("legs_held").fill_null(0),
        pl.col("tied_events").fill_null(0),
        pl.col("pre_signal_events").fill_null(0),
    )
    return frame


def data_quality(
    frame: pl.DataFrame,
    *,
    panel_rows: int,
    cohort_b: int,
    tape_rows: int,
    event_rows_kept: int,
) -> dict[str, int]:
    eligible = frame.filter(pl.col("book_eligible"))
    return {
        "panel_rows": int(panel_rows),
        "cohort_b_excluded": int(cohort_b),
        "invalid_signals": int(
            frame.filter(pl.col("exclusion_reason") == "invalid_signal_row").height
        ),
        "mapped_signals": int(
            frame.filter(pl.col("match_key").is_not_null()).height
        ),
        "match_groups": int(
            frame.filter(pl.col("match_key").is_not_null())
            .select("wallet", "match_key")
            .unique()
            .height
        ),
        "tape_rows": int(tape_rows),
        "event_rows_kept": int(event_rows_kept),
        "book_eligible": int(eligible.height),
        "primary_n": int(frame.filter(pl.col("included_primary")).height),
        "settlement_n": int(frame.filter(pl.col("included_settlement")).height),
    }


def run(
    args: argparse.Namespace,
    spec: Mapping[str, Any],
    digest: str,
) -> int:
    settings = estimation_settings(spec)
    raw_panel = load_panel(args.panel)
    panel_rows = int(raw_panel.height)
    panel, cohort_b = split_cohort_b(raw_panel)
    del raw_panel

    events = load_events(args.events, _panel_wallets(panel))
    tape_rows = int(events.height)
    normalised, drops = normalize_events(events)
    del events

    leg_map = tape_leg_map(normalised)
    match_keys = signal_match_keys(panel, leg_map)
    frame = build_frame(panel, normalised, match_keys=match_keys)
    frame = frame.sort("signal_row")
    quality = data_quality(
        frame,
        panel_rows=panel_rows,
        cohort_b=cohort_b,
        tape_rows=tape_rows,
        event_rows_kept=int(normalised.height),
    )
    tables = {
        "event_hedge_mix": hedge_mix(frame),
        "markout_by_event_hedge": markout_table(
            frame, column=PRIMARY_COLUMN, settings=settings
        ),
        "markout_difference": markout_difference_table(
            frame, column=PRIMARY_COLUMN, settings=settings
        ),
        "settlement_by_event_hedge": settlement_table(frame),
    }

    if args.dry_run:
        planned = _planned_counts(
            frame, drops, panel_rows=panel_rows, cohort_b=cohort_b
        )
        print("copy_trade_event_hedging dry-run: nothing written")
        print(json.dumps(_clean(planned), sort_keys=True, separators=(",", ":")))
        return 0

    data_version = cached_version(
        DATA_VERSION_KEY,
        [(Path(args.panel), "timestamp"), (Path(args.events), "timestamp")],
        DATA_VERSION_BUILDER,
    )
    artifact = {
        "schema": ARTIFACT_SCHEMA,
        "registration_digest": digest,
        "data_version": data_version,
        "git_sha": config.code_version(),
        "inputs": {
            "registration": _display_path(args.registration),
            "panel": _display_path(args.panel),
            "events": _display_path(args.events),
        },
        "estimation": dict(settings),
        "tables": tables,
        "missing_counts": _missing_counts(frame, drops, cohort_b),
        "data_quality": quality,
        "claims": dict(spec.get("claims", {})),
    }

    trades = frame.select(list(TRADE_COLUMNS))
    _atomic_write_json(args.out, artifact)
    _atomic_write_parquet(args.trades, trades)
    _atomic_write_text(args.note, render_note(_clean(artifact)))
    print(
        "copy_trade_event_hedging: "
        f"artifact={args.out} trades={args.trades} note={args.note}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec, digest = load_registration(args.registration)
        return run(args, spec, digest)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_event_hedging: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
