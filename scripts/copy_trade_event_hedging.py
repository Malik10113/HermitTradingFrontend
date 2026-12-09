#!/usr/bin/env python3
"""Event-level hedge state for the frozen copy-trade study.

Measures, per panel signal, whether the followed wallet already held YES in at
least two mutually exclusive legs of the same match when the signal fired, then
scores that state against the pre-registered ``markout_bp_30s`` outcome and a
descriptive settlement PnL.  The computation is causal and pure in
``backend.data.copy_trade.event_hedging``; this script only loads, filters,
aggregates, bootstraps and writes.

Research only: no orders, no venue credentials, no profitability claim.

Usage:
    uv run python scripts/copy_trade_event_hedging.py
    uv run python scripts/copy_trade_event_hedging.py --dry-run
    uv run python scripts/copy_trade_event_hedging.py --bootstrap 2000 --seed 1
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
    EVENT_INPUT_COLUMNS,
    normalize_events,
    roll_up,
)
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import cached_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_event_hedging_preregistration_2026-12-09.json"
)
DEFAULT_PANEL = ROOT / "var" / "research" / "copy_trade_panel.parquet"
DEFAULT_EVENTS = ROOT / "var" / "factors" / "trader_tape_events.parquet"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_event_hedging.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_event_hedging_trades.parquet"
)
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_event_hedging_note.md"

REGISTRATION_SCHEMA = "copy_trade_event_hedging_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_event_hedging_v1"
DATA_VERSION_KEY = "event_hedging"
DATA_VERSION_BUILDER = "event_hedging.v1"
#: Pinned canonical hash of the checked-in registration document.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:323c5964cd9f05ab35c7e926a0487b1231943c5bcb208502ae4a27edc0cdcdcf"
)
PRIMARY_COLUMN = "markout_bp_30s"
HEDGE_YES_LEGS_THRESHOLD = 2
HEDGE_EPSILON = 1e-9
MIN_N = 30
MIN_CLUSTERS = 2
LEGS_BUCKETS = (0, 1, 2, 3)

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
    "included_primary",
    "included_settlement",
    "league",
    "role",
)
EXCLUSION_REASONS: tuple[str, ...] = (
    "unmapped_condition",
    "same_second_tie",
    "unreachable_mark",
)


def _fail(message: str) -> None:
    raise ValueError(message)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def validate_registration(spec: Mapping[str, Any]) -> None:
    """Reject any registration that is not the frozen event-hedging study."""

    if spec.get("schema") != REGISTRATION_SCHEMA:
        _fail(
            f"registration schema must be {REGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )
    if spec.get("status") != "frozen":
        _fail(f"registration status must be 'frozen', got {spec.get('status')!r}")

    hedge = spec.get("hedge_definition", {})
    if hedge.get("epsilon") != HEDGE_EPSILON:
        _fail(
            f"registration hedge_definition.epsilon changed: {hedge.get('epsilon')!r}"
        )
    if hedge.get("yes_legs_threshold") != HEDGE_YES_LEGS_THRESHOLD:
        _fail(
            "registration hedge_definition.yes_legs_threshold changed: "
            f"{hedge.get('yes_legs_threshold')!r}"
        )

    primary = spec.get("outcomes", {}).get("primary", {})
    if primary.get("column") != PRIMARY_COLUMN:
        _fail(
            "registration outcomes.primary.column changed: "
            f"{primary.get('column')!r}"
        )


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
        pl.col("tx_fingerprint").cast(pl.String).alias("tx_fingerprint"),
        pl.col("token_symbol").cast(pl.String).alias("token_symbol"),
        pl.col("side").cast(pl.String).alias("side"),
        shares.alias("shares"),
        pl.col("exec_price").cast(pl.Float64).alias("price"),
        pl.col("cost_usd").cast(pl.Float64).alias("cost_usd"),
    )


def tape_leg_map(events: pl.DataFrame) -> pl.DataFrame:
    """Distinct ``condition_id -> (match_key, leg)``; conflicts raise."""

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


def clustered_bootstrap(
    values: Sequence[float],
    clusters: Sequence[str],
    *,
    n_boot: int,
    seed: int,
    alpha: float,
    min_n: int = MIN_N,
    min_clusters: int = MIN_CLUSTERS,
) -> dict[str, Any]:
    """Percentile CI resampling whole ``condition_id`` clusters.

    Returns the interval and the reason it is null.  A cluster resample keeps
    every row of a sampled condition together, because marks inside one
    condition are not independent.
    """

    grouping: dict[str, list[float]] = {}
    for value, cluster in zip(values, clusters):
        grouping.setdefault(str(cluster), []).append(float(value))
    cluster_ids = sorted(grouping)
    n = len(values)
    result: dict[str, Any] = {
        "n_boot": int(n_boot),
        "seed": int(seed),
        "alpha": float(alpha),
        "min_n": int(min_n),
        "clusters": len(cluster_ids),
        "ci_low_bp": None,
        "ci_high_bp": None,
        "insufficient_n": False,
        "insufficient_reason": None,
    }
    if n < min_n:
        result["insufficient_n"] = True
        result["insufficient_reason"] = "n_below_min_n"
        return result
    if len(cluster_ids) < min_clusters:
        result["insufficient_n"] = True
        result["insufficient_reason"] = "fewer_than_two_clusters"
        return result

    rng = random.Random(seed)
    means: list[float] = []
    width = len(cluster_ids)
    for _ in range(int(n_boot)):
        total = 0.0
        count = 0
        for _ in range(width):
            chosen = cluster_ids[rng.randrange(width)]
            members = grouping[chosen]
            total += math.fsum(members)
            count += len(members)
        means.append(total / count)
    means.sort()
    result["ci_low_bp"] = _percentile(means, alpha / 2.0)
    result["ci_high_bp"] = _percentile(means, 1.0 - alpha / 2.0)
    return result


def markout_table(
    frame: pl.DataFrame,
    *,
    column: str,
    n_boot: int,
    seed: int,
    alpha: float,
) -> list[dict[str, Any]]:
    """Mean markout with a clustered CI, split by ``event_hedged``."""

    included = frame.filter(pl.col("exclusion_reason").is_null())
    rows: list[dict[str, Any]] = []
    for flag in (False, True):
        subset = included.filter(pl.col("event_hedged") == flag)
        values = [
            number
            for number in (_finite(value) for value in subset[column].to_list())
            if number is not None
        ]
        clusters = [str(value) for value in subset["condition_id"].to_list()]
        stats = clustered_bootstrap(
            values, clusters, n_boot=n_boot, seed=seed, alpha=alpha
        )
        rows.append(
            {
                "event_hedged": bool(flag),
                "n": len(values),
                "mean_bp": (math.fsum(values) / len(values)) if values else None,
                "cluster": "condition_id",
                "interval": "percentile",
                **stats,
            }
        )
    return rows


def settlement_table(frame: pl.DataFrame) -> list[dict[str, Any]]:
    """Descriptive settlement PnL by ``event_hedged``; unresolved counted."""

    rows: list[dict[str, Any]] = []
    for flag in (False, True):
        subset = frame.filter(pl.col("event_hedged") == flag)
        resolved = subset.filter(pl.col("included_settlement"))
        values = [
            number
            for number in (
                _finite(value) for value in resolved["settlement_pnl_usd"].to_list()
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
    """Signal counts by ``event_hedged`` and by ``legs_held`` (0..3)."""

    by_flag = [
        {
            "event_hedged": bool(flag),
            "n": int(frame.filter(pl.col("event_hedged") == flag).height),
        }
        for flag in (False, True)
    ]
    by_legs = [
        {
            "legs_held": bucket,
            "n": int(frame.filter(pl.col("legs_held") == bucket).height),
        }
        for bucket in LEGS_BUCKETS
    ]
    return {
        "n_signals": int(frame.height),
        "by_event_hedged": by_flag,
        "by_legs_held": by_legs,
    }


def _missing_counts(frame: pl.DataFrame, drops: Mapping[str, int]) -> dict[str, int]:
    counts: dict[str, int] = {reason: 0 for reason in EXCLUSION_REASONS}
    for reason, count in (
        frame.group_by("exclusion_reason").len().iter_rows()
    ):
        if reason in counts:
            counts[reason] = int(count)
    counts["unresolved_settlement"] = int(
        frame.filter(~pl.col("included_settlement")).height
    )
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
    lines: list[str] = [
        "# Copy-trade event-level hedge state (2026-12-09)",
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
        "  count. A fill in the same second is excluded and counted, never",
        "  applied.",
        "- The primary outcome is the mean `markout_bp_30s` by hedge state, with",
        "  a percentile bootstrap confidence interval resampling whole",
        "  `condition_id` clusters.",
        "- Settlement PnL is `shares * token_settlement - cost_usd` where the",
        "  settlement is known. Unresolved positions are counted and excluded,",
        "  never zeroed.",
        "- A signal whose condition the tape cannot place has `match_key = null`",
        "  and is excluded and counted.",
        "",
        "## Event-hedge mix",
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


def _planned_counts(frame: pl.DataFrame, drops: Mapping[str, int]) -> dict[str, Any]:
    included = frame.filter(pl.col("exclusion_reason").is_null())
    return {
        "panel_rows": int(frame.height),
        "mapped_signals": int(
            frame.filter(pl.col("match_key").is_not_null()).height
        ),
        "included_primary": int(included.height),
        "event_hedged": int(
            frame.filter(pl.col("event_hedged")).height
        ),
        "exclusion": {
            reason: int(
                frame.filter(pl.col("exclusion_reason") == reason).height
            )
            for reason in EXCLUSION_REASONS
        },
        "unresolved_settlement": int(
            frame.filter(~pl.col("included_settlement")).height
        ),
        "event_rows_dropped": int(sum(int(v) for v in drops.values())),
    }


def build_frame(
    panel: pl.DataFrame,
    events: pl.DataFrame,
    *,
    match_keys: Sequence[str],
) -> tuple[pl.DataFrame, dict[str, int], dict[str, int]]:
    """Normalise, roll up and join the hedge state onto every panel row."""

    relevant = events.filter(pl.col("match_key").cast(pl.String).is_in(list(match_keys)))
    normalised, drops = normalize_events(relevant)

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
    rolled = roll_up(signals, normalised).rename(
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
    tie = ~unmapped & (pl.col("tied_events").fill_null(0) > 0)
    unreachable = (
        ~unmapped
        & ~tie
        & (
            markout.is_null()
            | ~markout.is_finite().fill_null(False)
        )
    )
    known = pl.col("settlement_known").fill_null(False) & pl.col(
        "token_settlement"
    ).is_not_null()
    exclusion = (
        pl.when(unmapped)
        .then(pl.lit("unmapped_condition"))
        .when(tie)
        .then(pl.lit("same_second_tie"))
        .when(unreachable)
        .then(pl.lit("unreachable_mark"))
        .otherwise(pl.lit(None, dtype=pl.String))
    )
    frame = joined.with_columns(
        exclusion.alias("exclusion_reason"),
        (
            known
            & pl.col("shares").is_not_null()
            & pl.col("shares").is_finite()
            & pl.col("cost_usd").is_not_null()
            & pl.col("cost_usd").is_finite()
        ).alias("included_settlement"),
        (pl.col("shares") * pl.col("token_settlement") - pl.col("cost_usd"))
        .alias("settlement_pnl_usd"),
        pl.col("hedge_match_key").alias("match_key"),
        pl.col("hedge_leg").alias("leg"),
    ).with_columns(
        pl.col("exclusion_reason").is_null().alias("included_primary"),
        pl.when(pl.col("included_settlement"))
        .then(pl.col("settlement_pnl_usd"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias("settlement_pnl_usd"),
    )
    frame = frame.with_columns(
        pl.col("event_hedged").fill_null(False),
        pl.col("legs_held").fill_null(0),
        pl.col("tied_events").fill_null(0),
        pl.col("pre_signal_events").fill_null(0),
    )

    quality = {
        "panel_rows": int(panel.height),
        "tape_rows": int(events.height),
        "tape_rows_in_matches": int(relevant.height),
        "event_rows_kept": int(normalised.height),
        "mapped_signals": int(frame.filter(pl.col("match_key").is_not_null()).height),
        "match_groups": int(
            frame.filter(pl.col("match_key").is_not_null())
            .select("wallet", "match_key")
            .unique()
            .height
        ),
        "resolved_settlement": int(frame.filter(pl.col("included_settlement")).height),
        "unresolved_settlement": int(
            frame.filter(~pl.col("included_settlement")).height
        ),
    }
    return frame, drops, quality


def run(
    args: argparse.Namespace,
    spec: Mapping[str, Any],
    digest: str,
) -> int:
    panel = load_panel(args.panel)
    events = load_events(args.events, _panel_wallets(panel))
    leg_map = tape_leg_map(events)
    match_keys = signal_match_keys(panel, leg_map)
    frame, drops, quality = build_frame(panel, events, match_keys=match_keys)
    del events

    frame = frame.sort("signal_row")
    tables = {
        "event_hedge_mix": hedge_mix(frame),
        "markout_by_event_hedge": markout_table(
            frame,
            column=PRIMARY_COLUMN,
            n_boot=args.bootstrap,
            seed=args.seed,
            alpha=args.alpha,
        ),
        "settlement_by_event_hedge": settlement_table(frame),
    }

    if args.dry_run:
        planned = _planned_counts(frame, drops)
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
        "tables": tables,
        "missing_counts": _missing_counts(frame, drops),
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


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _alpha(value: str) -> float:
    number = float(value)
    if not (0.0 < number < 1.0):
        raise argparse.ArgumentTypeError("alpha must be inside (0, 1)")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--bootstrap", type=_positive_int, default=1000)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--alpha", type=_alpha, default=0.05)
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
