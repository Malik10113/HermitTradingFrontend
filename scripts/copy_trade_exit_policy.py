#!/usr/bin/env python3
"""Stage 4: registered comparison of copy-trade wallet exit policies.

Applies the five frozen exit policies (first wallet sell, a 50 % reduction
closed in full, a 50 % reduction closed proportionally, a 100 % reduction
closed in full, and holding to settlement) to the same signal universe the
Stage 2 inventory study uses: the two copy cohorts at every pre-registered
delay, under the frozen reference execution (Conservative profile,
``wallet_only`` fill model, fixed-stake sizing, ``permanent`` position policy).
Entries can differ between policies because an exit frees the position slot at
a different time; the artifact reports each policy's entry sample and a
common-entry intersection for the like-for-like comparison.

Writes one deterministic artifact, one per-trade parquet and a research note
rendered from the artifact only.  Research only: no orders, no venue
credentials, no profitability claim.  Fees are unavailable in the tape and
stay ``null``; net is excluding fees.

Usage:
    uv run python scripts/copy_trade_exit_policy.py
    uv run python scripts/copy_trade_exit_policy.py --cohort A --delay 30
    uv run python scripts/copy_trade_exit_policy.py --note-only
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import statistics
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import attribution, inventory, model, sltp
from backend.data.copy_trade.inventory import InventoryEvent, event_from_row
from backend.data.copy_trade.research import io as research_io
from backend.data.copy_trade.research import runner_common
from backend.data.copy_trade.research.io import atomic_write_text as _atomic_write_text
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_exit_policy_preregistration_2026-12-05.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_exit_policy.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_exit_policy_trades.parquet"
)
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_exit_policy_note.md"
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"

REGISTRATION_SCHEMA = "copy_trade_exit_policy_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_exit_policy_v1"
#: Pinned canonical hash of the checked-in registration document.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:e03767e0dc1e413b6423ff29bba54e40686c0fc8f42bebe0a6fc51b4e177ee35"
)
COHORT_B_LABEL = "hindsight set, not a tradeable selector"
DELAYS_SECONDS: tuple[int, ...] = (0, 1, 5, 10, 15, 20, 30)
#: The five frozen policies, in registration order.
EXIT_POLICIES: tuple[dict[str, Any], ...] = (
    {
        "id": "any_sell_full",
        "wallet_exit_policy": "first_sell",
        "wallet_reduction_threshold": None,
    },
    {
        "id": "reduce_50_full",
        "wallet_exit_policy": "reduction_full",
        "wallet_reduction_threshold": 0.5,
    },
    {
        "id": "reduce_50_proportional",
        "wallet_exit_policy": "reduction_proportional",
        "wallet_reduction_threshold": 0.5,
    },
    {
        "id": "reduce_100_full",
        "wallet_exit_policy": "reduction_full",
        "wallet_reduction_threshold": 1.0,
    },
    {
        "id": "hold_to_settlement",
        "wallet_exit_policy": "hold_to_settlement",
        "wallet_reduction_threshold": None,
    },
)
EXECUTION = {
    "profile": "conservative",
    "fill_model": "wallet_only",
    "sizing": "fixed_stake",
    "position_policy": "permanent",
}
ARTIFACT_PATHS = {
    "json": "var/factors/copy_trade_exit_policy.json",
    "trades_parquet": "var/factors/copy_trade_exit_policy_trades.parquet",
    "note": "var/factors/copy_trade_exit_policy_note.md",
}
BUCKETS: tuple[str, ...] = ("not_applicable", "below_50pct", "50_99pct", "100pct")
#: A trigger fraction within this of a bucket edge belongs to the upper bucket.
REDUCTION_EPSILON = 1e-9
#: Engine counters reported as a policy's entry sample.
ENTRY_SAMPLE_KEYS: tuple[str, ...] = (
    "signals",
    "filled",
    "duplicate_position",
    "max_positions",
    "capped",
    "peak_open_positions",
    "missed",
)
EVENT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "side",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "exec_price",
    "cost_usd",
)
TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "policy",
    "wallet",
    "condition_id",
    "token_id",
    "signal_ts",
    "entry_ts",
    "exit_ts",
    "exit_kind",
    "remainder_kind",
    "signal_price",
    "signal_cost_usd",
    "holding_seconds",
    "shares",
    "shares_sold",
    "shares_settled",
    "shares_target",
    "fill_shortfall_shares",
    "liquidity_partial",
    "wallet_exit_policy",
    "wallet_reduction_threshold",
    "wallet_reduction_fraction",
    "wallet_at_signal_shares",
    "policy_partial",
    "gross_pnl_usd",
    "slippage_usd",
    "net_pnl_excl_fees_usd",
    "fees_usd",
)
TRADE_SCHEMA: dict[str, pl.DataType] = {
    "cohort": pl.String,
    "delay_seconds": pl.Int64,
    "policy": pl.String,
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_id": pl.Int64,
    "signal_ts": pl.Int64,
    "entry_ts": pl.Int64,
    "exit_ts": pl.Int64,
    "exit_kind": pl.String,
    "remainder_kind": pl.String,
    "signal_price": pl.Float64,
    "signal_cost_usd": pl.Float64,
    "holding_seconds": pl.Int64,
    "shares": pl.Float64,
    "shares_sold": pl.Float64,
    "shares_settled": pl.Float64,
    "shares_target": pl.Float64,
    "fill_shortfall_shares": pl.Float64,
    "liquidity_partial": pl.Boolean,
    "wallet_exit_policy": pl.String,
    "wallet_reduction_threshold": pl.Float64,
    "wallet_reduction_fraction": pl.Float64,
    "wallet_at_signal_shares": pl.Float64,
    "policy_partial": pl.Boolean,
    "gross_pnl_usd": pl.Float64,
    "slippage_usd": pl.Float64,
    "net_pnl_excl_fees_usd": pl.Float64,
    "fees_usd": pl.Float64,
}

_EXIT_MAP: dict[str, str] = {
    "wallet_sell": "wallet_sell",
    "settlement": "settlement",
    "unresolved": "unresolved",
}


# ---------------------------------------------------------------------------
# Reused runners
# ---------------------------------------------------------------------------


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ``SLTP`` is kept only as the attribute the existing tests and the stop-policy
# runners (``EXIT.SLTP.load_cohorts``) address.
SLTP = SimpleNamespace(
    _Cohort=runner_common.Cohort, load_cohorts=runner_common.load_cohorts
)
ENTRY = _load_module(
    "htf_exit_policy_entry", ROOT / "scripts" / "copy_trade_entry_attribution.py"
)


def _fail(message: str) -> None:
    raise ValueError(message)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def _normalise_threshold(value: Any) -> float | None:
    return None if value is None else float(value)


def validate_registration(spec: Mapping[str, Any]) -> None:
    """Reject any registration that is not the frozen exit-policy study."""

    if spec.get("schema") != REGISTRATION_SCHEMA:
        _fail(
            f"registration schema must be {REGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )
    if tuple(spec.get("delays_seconds", ())) != DELAYS_SECONDS:
        _fail("registration delay ladder changed")

    policies = spec.get("exit_policies")
    if not isinstance(policies, list) or len(policies) != len(EXIT_POLICIES):
        _fail("registration must carry exactly the five frozen exit policies")
    for index, expected in enumerate(EXIT_POLICIES):
        actual = policies[index]
        if not isinstance(actual, Mapping):
            _fail(f"registration exit_policies[{index}] is not an object")
        if actual.get("id") != expected["id"]:
            _fail(
                f"registration exit_policies[{index}].id changed: "
                f"{actual.get('id')!r}"
            )
        if actual.get("wallet_exit_policy") != expected["wallet_exit_policy"]:
            _fail(
                f"registration policy {expected['id']!r} wallet policy changed"
            )
        if _normalise_threshold(
            actual.get("wallet_reduction_threshold")
        ) != expected["wallet_reduction_threshold"]:
            _fail(
                f"registration policy {expected['id']!r} threshold changed"
            )

    cohort_b = spec.get("cohorts", {}).get("B", {})
    if tuple(cohort_b.get("wallets", ())) != tuple(model.COHORT_B_WALLETS):
        _fail("registration Cohort B wallets changed")
    if cohort_b.get("label") != COHORT_B_LABEL:
        _fail("registration Cohort B label changed")

    execution = spec.get("execution", {})
    for key, expected in EXECUTION.items():
        if execution.get(key) != expected:
            _fail(f"registration execution.{key} changed")
    if execution.get("fees") != "null":
        _fail("registration execution.fees must stay null")
    if not str(execution.get("fees_reason", "")).strip():
        _fail("registration execution.fees_reason is required")

    reduction = spec.get("reduction_definition", {})
    if reduction.get("share_source") != (
        "abs(cost_usd) / exec_price for both sides (the engine's canonical "
        "event frame has no signed_tokens; using one source keeps numerator "
        "and denominator consistent)"
    ):
        _fail("registration reduction_definition.share_source changed")
    if reduction.get("cumulative_fraction") != (
        "min(cumulative sold, at_signal) / at_signal, capped at 1.0"
    ):
        _fail("registration cumulative_fraction changed")
    if reduction.get("complement_policy") != (
        "a complement purchase is neither a reduction nor an exit"
    ):
        _fail("registration complement_policy changed")

    artifact = spec.get("artifact", {})
    if artifact.get("schema") != ARTIFACT_SCHEMA:
        _fail("registration artifact schema changed")
    for key, expected in ARTIFACT_PATHS.items():
        if artifact.get(key) != expected:
            _fail(f"registration artifact.{key} changed")

    claims = spec.get("claims", {})
    if claims.get("profitability_claim") is not False:
        _fail("registration must not claim profitability")
    if claims.get("diagnostic_only") is not True:
        _fail("registration must be diagnostic only")
    if claims.get("historical_simulation_only") is not True:
        _fail("registration must be historical simulation only")
    if claims.get("entry_filter") is not False:
        _fail("registration must not use these policies as an entry filter")
    if claims.get("cohort_b_pooling") is not False:
        _fail("registration must not pool Cohort B")

    caveat = spec.get("reported_metrics", {}).get("caveat")
    if not isinstance(caveat, str) or "50-99 %" not in caveat:
        _fail("registration must carry the 50-99 % caveat")

    determinism = spec.get("determinism", {})
    if tuple(determinism.get("row_order", ())) != (
        "cohort",
        "delay_seconds",
        "policy",
        "signal_ts",
        "wallet",
        "token_id",
    ):
        _fail("registration determinism.row_order changed")
    if determinism.get("canonical_json") != (
        "sorted keys, no spaces, allow_nan false"
    ):
        _fail("registration canonical JSON contract changed")
    if int(determinism.get("rounding_decimals", -1)) != 6:
        _fail("registration rounding changed")
    if determinism.get("atomic_write") is not True:
        _fail("registration must write atomically")


def load_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load and validate the frozen registration plus its canonical hash."""

    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read registration {path}: {error}") from error
    if not isinstance(spec, dict):
        _fail("registration must be a JSON object")
    validate_registration(spec)
    digest = "sha256:" + preregistration_hash(spec)
    if path.resolve() == DEFAULT_REGISTRATION.resolve() and digest != (
        FROZEN_REGISTRATION_SHA256
    ):
        _fail(
            "registration hash mismatch: "
            f"{digest} != {FROZEN_REGISTRATION_SHA256}"
        )
    return spec, digest


def policy_spec(policy_id: str) -> dict[str, Any]:
    """The frozen policy definition for ``policy_id``."""

    for policy in EXIT_POLICIES:
        if policy["id"] == policy_id:
            return dict(policy)
    raise ValueError(f"unknown policy id {policy_id!r}")


# ---------------------------------------------------------------------------
# Inventory event frame
# ---------------------------------------------------------------------------


def load_inventory_events(
    *,
    event_frame: Path,
    signals: pl.DataFrame,
    wallets: Sequence[str],
) -> tuple[dict[tuple[str, str], list[InventoryEvent]], dict[str, int]]:
    """Build the sorted inventory event lists, once per cohort.

    The Stage 4 share rule is frozen: ``shares = abs(cost_usd) / exec_price``
    for buys and sells alike, ``price = exec_price``, ``cost_usd =
    abs(cost_usd)``.  The frame is filtered to the cohort's wallets, the
    signals' conditions, real YES/NO fills with a price strictly inside
    ``(0, 1)`` and a positive share count.  Rows dropped for a price or a
    share are counted, never guessed at.
    """

    condition_ids = sorted(
        {str(value) for value in signals["condition_id"].to_list()}
    )
    base = (
        pl.scan_parquet(event_frame)
        .select(list(EVENT_COLUMNS))
        .filter(
            pl.col("wallet").cast(pl.String).is_in(list(wallets))
            & pl.col("condition_id").cast(pl.String).is_in(condition_ids)
            & pl.col("side").cast(pl.String).is_in(["BUY", "SELL"])
            & pl.col("token_symbol").cast(pl.String).is_in(["YES", "NO"])
        )
        .collect()
    )
    dropped_price = int(base.height)
    price = pl.col("exec_price").cast(pl.Float64)
    priced = base.filter((price > 0.0) & (price < 1.0))
    dropped_price -= int(priced.height)

    cost = pl.col("cost_usd").cast(pl.Float64).abs()
    usable = (
        priced.with_columns(
            (cost / price).alias("shares"),
            cost.alias("cost_usd"),
            price.alias("price"),
        )
        .filter(pl.col("shares") > 0.0)
        .sort(
            [
                "timestamp",
                "log_index",
                "tx_fingerprint",
                "token_symbol",
                "side",
                "shares",
                "price",
            ]
        )
    )
    dropped_share = int(priced.height - usable.height)

    events: dict[tuple[str, str], list[InventoryEvent]] = {}
    for row in usable.iter_rows(named=True):
        event = event_from_row(row)
        events.setdefault((event.wallet, event.condition_id), []).append(event)

    diagnostics = {
        "event_rows": int(usable.height),
        "conditions": len(condition_ids),
        "wallets": len(list(wallets)),
        "dropped_price_rows": dropped_price,
        "dropped_share_rows": dropped_share,
    }
    return events, diagnostics


def wallet_position_list(
    signals: pl.DataFrame,
    events: Mapping[tuple[str, str], Sequence[InventoryEvent]],
) -> list[float]:
    """Same-side wallet holding per signal, in signal-frame order."""

    holdings = inventory.signal_side_holdings(
        list(signals.iter_rows(named=True)), events
    )
    return [holdings.get(index, 0.0) for index in range(signals.height)]


# ---------------------------------------------------------------------------
# Row assembly
# ---------------------------------------------------------------------------


def _exit_kind(value: Any) -> str:
    kind = str(value)
    mapped = _EXIT_MAP.get(kind)
    if mapped is None:
        _fail(f"unknown engine exit kind {kind!r}")
    return mapped


def build_trade_row(
    *,
    cohort_id: str,
    delay_seconds: int,
    policy: Mapping[str, Any],
    signal: Mapping[str, Any],
    trade: Mapping[str, Any],
    pnl_row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Assemble one per-trade row from a signal, a fill and its PnL bucket."""

    closed = bool(pnl_row and pnl_row.get("closed"))
    if closed:
        gross: float | None = float(pnl_row["gross"])
        slippage: float | None = float(pnl_row["slip"])
        net: float | None = float(pnl_row["net"])
    else:
        gross = None
        slippage = None
        net = None
    threshold = policy["wallet_reduction_threshold"]
    fraction = trade["wallet_reduction_fraction"]
    at_signal = trade["wallet_at_signal_shares"]
    return {
        "cohort": str(cohort_id),
        "delay_seconds": int(delay_seconds),
        "policy": str(policy["id"]),
        "wallet": str(trade["wallet"]),
        "condition_id": str(signal["condition_id"]),
        "token_id": int(trade["token_id"]),
        "signal_ts": int(trade["signal_ts"]),
        "entry_ts": int(trade["entry_ts"]),
        "exit_ts": int(trade["exit_ts"]),
        "exit_kind": _exit_kind(trade["exit_kind"]),
        "remainder_kind": (
            None
            if trade.get("remainder_kind") is None
            else str(trade["remainder_kind"])
        ),
        "signal_price": float(signal["signal_price"]),
        "signal_cost_usd": float(signal["signal_cost_usd"]),
        "holding_seconds": int(trade["holding_seconds"]),
        "shares": float(trade["shares"]),
        "shares_sold": float(trade["shares_sold"]),
        "shares_settled": float(trade["shares_settled"]),
        "shares_target": float(trade["shares_target"]),
        "fill_shortfall_shares": float(trade["fill_shortfall_shares"]),
        "liquidity_partial": bool(trade["liquidity_partial"]),
        "wallet_exit_policy": str(trade["wallet_exit_policy"]),
        "wallet_reduction_threshold": (
            None if threshold is None else float(threshold)
        ),
        "wallet_reduction_fraction": (
            None if fraction is None else float(fraction)
        ),
        "wallet_at_signal_shares": (
            None if at_signal is None else float(at_signal)
        ),
        "policy_partial": bool(trade["policy_partial"]),
        "gross_pnl_usd": gross,
        "slippage_usd": slippage,
        "net_pnl_excl_fees_usd": net,
        "fees_usd": None,
    }


def run_policy(
    cohort: Any,
    delay: int,
    policy: Mapping[str, Any],
    positions: Sequence[float],
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Run one cohort at one delay under one frozen exit policy."""

    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=SizingSpec(mode=str(EXECUTION["sizing"])),
        exit_spec=ExitSpec(
            stop_bps=None,
            take_bps=None,
            fill_model=str(EXECUTION["fill_model"]),
            wallet_exit_policy=str(policy["wallet_exit_policy"]),
            wallet_reduction_threshold=policy["wallet_reduction_threshold"],
        ),
        delay_s=int(delay),
        profiles=("conservative",),
        collect_trades=True,
        position_policy=str(EXECUTION["position_policy"]),
        wallet_positions=list(positions),
    )
    trades = result["trades"]
    pnl_by_index = result["profiles"]["conservative"]["_trade_rows"]
    pairs, mismatches = ENTRY.join_signal_trades(cohort.signals, trades)

    rows: list[dict[str, Any]] = []
    for _signal_index, trade_index, signal, trade in pairs:
        rows.append(
            build_trade_row(
                cohort_id=str(cohort.cohort_id),
                delay_seconds=int(delay),
                policy=policy,
                signal=signal,
                trade=trade,
                pnl_row=pnl_by_index.get(int(trade_index)),
            )
        )
    return rows, result["counters"], int(mismatches)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _finite(values: Iterable[Any]) -> list[float]:
    result: list[float] = []
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        number = float(value)
        if math.isfinite(number):
            result.append(number)
    return result


def _total(values: Iterable[Any]) -> float:
    return math.fsum(_finite(values))


def reduction_bucket(row: Mapping[str, Any], policy: Mapping[str, Any]) -> str:
    """Bucket one trade's trigger fraction under the frozen definitions.

    The frozen cumulative fraction is capped at 1.0; a value within float
    tolerance of a bucket edge belongs to the upper bucket (a full reduction
    must not land in the 50-99 % bucket on a 1-ulp artefact).
    """

    if policy["wallet_exit_policy"] not in (
        "reduction_full",
        "reduction_proportional",
    ):
        return "not_applicable"
    fraction = row.get("wallet_reduction_fraction")
    if fraction is None:
        return "not_applicable"
    value = float(fraction)
    if value >= 1.0 - REDUCTION_EPSILON:
        return "100pct"
    if value >= 0.5 - REDUCTION_EPSILON:
        return "50_99pct"
    return "below_50pct"


def reduction_table(
    rows: Sequence[Mapping[str, Any]],
    policy: Mapping[str, Any],
    caveat: str,
) -> list[dict[str, Any]]:
    """n and net per trigger bucket, every bucket present."""

    out: list[dict[str, Any]] = []
    for bucket in BUCKETS:
        subset = [row for row in rows if reduction_bucket(row, policy) == bucket]
        summary = attribution.summarise_rows(subset)
        out.append(
            {
                "bucket": bucket,
                "n": summary["n"],
                "net_pnl_excl_fees_usd": summary["total_net_usd"],
                "caveat": caveat if bucket == "50_99pct" else None,
            }
        )
    return out


def summarise_policy(
    rows: Sequence[Mapping[str, Any]],
    policy: Mapping[str, Any],
    caveat: str,
) -> dict[str, Any]:
    """One policy summary for a ``(cohort, delay)`` cell."""

    summary = attribution.summarise_rows(rows)
    holdings = holding_time(rows)
    gross = _total(row["gross_pnl_usd"] for row in rows)
    slippage = _total(row["slippage_usd"] for row in rows)
    net = _total(row["net_pnl_excl_fees_usd"] for row in rows)
    return {
        "policy": str(policy["id"]),
        "wallet_exit_policy": str(policy["wallet_exit_policy"]),
        "wallet_reduction_threshold": policy["wallet_reduction_threshold"],
        "description": str(policy.get("description", "")),
        **summary,
        # Registration metric names, kept alongside the legacy totals.
        "gross_pnl_usd": gross,
        "slippage_usd": slippage,
        "net_pnl_usd_excluding_fees": net,
        "holding_seconds": holdings["mean_seconds"],
        "total_gross_usd": gross,
        "total_slippage_usd": slippage,
        # The runner reports holding time over resolved trades only; the
        # unresolved count stays a count.
        "mean_holding_seconds": holdings["mean_seconds"],
        "median_holding_seconds": holdings["median_seconds"],
        "holding_time": holdings,
        "policy_partial_n": sum(1 for row in rows if row["policy_partial"]),
        "liquidity_partial_n": sum(
            1 for row in rows if row["liquidity_partial"]
        ),
        "exit_mix": {
            "settlement_n": summary["settlement_n"],
            "wallet_sell_n": summary["wallet_sell_n"],
            "unresolved_n": summary["unresolved_n"],
        },
        "reduction_fraction_at_trigger": reduction_table(
            rows, policy, caveat
        ),
        "caveat_50_99pct": caveat,
    }


def holding_time(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Holding seconds over resolved trades; unresolved rows are only counted."""

    resolved: list[float] = []
    unresolved_n = 0
    for row in rows:
        if row.get("exit_kind") == "unresolved":
            unresolved_n += 1
            continue
        value = row.get("holding_seconds")
        if value is None or isinstance(value, bool):
            continue
        number = float(value)
        if math.isfinite(number):
            resolved.append(number)
    return {
        "mean_seconds": (
            math.fsum(resolved) / len(resolved) if resolved else None
        ),
        "median_seconds": statistics.median(resolved) if resolved else None,
        "resolved_n": len(resolved),
        "unresolved_n": unresolved_n,
    }


def entry_sample(counters: Mapping[str, Any]) -> dict[str, int]:
    """The engine counters that describe a policy's entry sample."""

    return {
        key: int(counters.get(key, 0))
        for key in ENTRY_SAMPLE_KEYS
    }


def _entry_key(row: Mapping[str, Any]) -> tuple[int, str, int]:
    return (int(row["signal_ts"]), str(row["wallet"]), int(row["token_id"]))


def common_entry(
    rows_by_policy: Mapping[str, Sequence[Mapping[str, Any]]],
    policies: Sequence[Mapping[str, Any]],
    caveat: str,
) -> dict[str, Any]:
    """Summarise every policy on the intersection of their entry sets.

    Each policy sees the same signal universe, but an exit frees a
    ``(wallet, token)`` slot at a different time, so per-policy entries differ.
    The intersection is the like-for-like comparison.  Entry fills can still
    differ because the shared print pool is consumed in policy-specific order;
    the intersection removes the entry-selection difference, not every
    liquidity interaction.
    """

    entry_sets = [
        {
            _entry_key(row)
            for row in rows_by_policy.get(str(policy["id"]), ())
        }
        for policy in policies
    ]
    common = set.intersection(*entry_sets) if entry_sets else set()
    summaries = []
    for policy in policies:
        policy_id = str(policy["id"])
        subset = [
            row
            for row in rows_by_policy.get(policy_id, ())
            if _entry_key(row) in common
        ]
        summaries.append(summarise_policy(subset, policy, caveat))
    return {"common_n": len(common), "policies": summaries}


def policy_by_delay(
    summaries: Mapping[str, Mapping[int, Mapping[str, Any]]],
    policies: Sequence[Mapping[str, Any]],
    delays: Sequence[int],
) -> list[dict[str, Any]]:
    """Per-policy delay table: n, unresolved, win rate and net per delay."""

    out: list[dict[str, Any]] = []
    for policy in policies:
        policy_id = str(policy["id"])
        rows: list[dict[str, Any]] = []
        for delay in delays:
            summary = summaries[policy_id][int(delay)]
            rows.append(
                {
                    "delay_seconds": int(delay),
                    "n": summary["n"],
                    "unresolved_n": summary["unresolved_n"],
                    "win_rate": summary["win_rate"],
                    "net_pnl_excl_fees_usd": summary["total_net_usd"],
                }
            )
        out.append({"policy": policy_id, "rows": rows})
    return out


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_settings(spec: Mapping[str, Any]) -> dict[str, Any]:
    execution = spec["execution"]
    reduction = spec["reduction_definition"]
    return {
        "delays_seconds": list(spec["delays_seconds"]),
        "execution": {
            "profile": execution["profile"],
            "fill_model": execution["fill_model"],
            "sizing": execution["sizing"],
            "position_policy": execution["position_policy"],
            "fees": None,
            "fees_reason": execution["fees_reason"],
        },
        "exit_policies": [
            {
                "id": policy["id"],
                "wallet_exit_policy": policy["wallet_exit_policy"],
                "wallet_reduction_threshold": policy[
                    "wallet_reduction_threshold"
                ],
                "description": policy.get("description", ""),
            }
            for policy in spec["exit_policies"]
        ],
        "reduction_definition": {
            "denominator": reduction["denominator"],
            "numerator": reduction["numerator"],
            "share_source": reduction["share_source"],
            "cumulative_fraction": reduction["cumulative_fraction"],
            "trigger": reduction["trigger"],
            "missing_holding": reduction["missing_holding"],
            "complement_policy": reduction["complement_policy"],
        },
        "reduction_buckets": list(BUCKETS),
        "caveat_50_99pct": spec["reported_metrics"]["caveat"],
        "missing_data": {
            "fees": "not available: the tape has no fee column; fees_usd is null",
            "unresolved": (
                "unresolved positions are counted and excluded from PnL and "
                "win rate, never zeroed"
            ),
        },
    }


def assemble_artifact(
    *,
    generated_from: Mapping[str, Any],
    settings: Mapping[str, Any],
    cohorts: Mapping[str, Any],
    diagnostics: Mapping[str, Any],
    method_notes: Sequence[str],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "generated_from": dict(generated_from),
        "settings": dict(settings),
        "cohorts": dict(cohorts),
        "diagnostics": dict(diagnostics),
        "method_notes": list(method_notes),
    }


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


def sort_trade_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Frozen row order: cohort, delay, policy, signal ts, wallet, token."""

    ordered = sorted(
        rows,
        key=lambda row: (
            str(row["cohort"]),
            int(row["delay_seconds"]),
            str(row["policy"]),
            int(row["signal_ts"]),
            str(row["wallet"]),
            int(row["token_id"]),
        ),
    )
    return [dict(row) for row in ordered]


def trade_rows_frame(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Typed frame in the frozen column order."""

    if not rows:
        return pl.DataFrame(schema=TRADE_SCHEMA)
    data = {name: [row[name] for row in rows] for name in TRADE_COLUMNS}
    return pl.DataFrame(data, schema=TRADE_SCHEMA)


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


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
    research_io.atomic_write_parquet(frame, path)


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

    generated = artifact["generated_from"]
    settings = artifact["settings"]
    hash_token = str(generated["registration_sha256"])
    data_version = str(generated["factor_data_version"]).removeprefix("sha256:")
    lines: list[str] = [
        "# Copy-trade exit-policy comparison (2026-12-05)",
        "",
        "> Historical simulation output. This is **not evidence of profitability**",
        "> and not a trading recommendation. No order was placed, no venue",
        "> credential was used and no fund moved.",
        "",
        f"- Registration: `{generated['registration_path']}`",
        f"- Registration SHA-256 (canonical identity): `{hash_token}`",
        f"- Data version: `{data_version}` (SHA-256)",
        f"- Data: `{generated['event_frame_path']}`",
        f"- Membership: `{generated['membership_path']}`",
        "",
        "## Method",
        "",
        "- Five frozen exit policies are applied to the same **signal universe**:",
        "  first wallet sell (control), a 50 % reduction closed in full, a 50 %",
        "  reduction closed proportionally, a 100 % reduction closed in full, and",
        "  holding to settlement.",
        "- Each policy's exit timing frees a `(wallet, token)` slot at a different",
        "  moment, so the per-policy **entry samples differ**. The **common-entry",
        "  intersection** is the like-for-like comparison; the all-entry",
        "  operational numbers are shown separately, with each policy's entry-",
        "  sample size named.",
        "- Entry fills can still differ because the shared print pool is consumed",
        "  in policy-specific order: the intersection removes the entry-selection",
        "  difference, not every liquidity interaction.",
        "- Execution is the frozen Conservative profile with the `wallet_only`",
        "  fill model, fixed-stake sizing and the `permanent` position policy.",
        "- Wallet and copy share quantities use the same source:",
        "  `abs(cost_usd) / exec_price` for buys and sells alike.",
        "- A reduction trigger is the first wallet sell whose cumulative",
        "  same-side reduction reaches the policy threshold; with no signal-side",
        "  holding the threshold is never reached.",
        "- A complement purchase is neither a reduction nor an exit.",
        "- Fees are unavailable in the tape, so every net figure excludes fees and",
        "  `fees_usd` stays `null`. Unresolved exits are counted and excluded from",
        "  PnL and win rate, never zeroed.",
        f"- Cohort B is a **{COHORT_B_LABEL}** and is never pooled.",
        "",
        "## Policies",
        "",
    ]
    lines.extend(
        _table(
            ["Policy", "Wallet policy", "Threshold", "Description"],
            [
                [
                    policy["id"],
                    policy["wallet_exit_policy"],
                    policy["wallet_reduction_threshold"],
                    policy["description"],
                ]
                for policy in settings["exit_policies"]
            ],
        )
    )
    lines.append("")
    lines.extend(
        [
            "> 50-99 % caveat: "
            + str(settings["caveat_50_99pct"]),
            "",
        ]
    )

    for cohort_id in sorted(artifact["cohorts"]):
        cohort = artifact["cohorts"][cohort_id]
        suffix = f" — {COHORT_B_LABEL}" if cohort.get("hindsight") else ""
        lines.extend(
            [
                f"## Cohort {cohort_id}{suffix}",
                "",
                f"- {cohort['label']}",
                f"- Signals: {cohort['signals_total']}",
                f"- Hindsight set: {'yes' if cohort['hindsight'] else 'no'}",
                "",
                "### Policy summaries",
                "",
            ]
        )
        for delay_block in cohort["delays"]:
            lines.extend([f"#### Delay {delay_block['delay_seconds']}s", ""])
            common = delay_block["common_entry"]
            lines.extend(
                [
                    f"**Common-entry comparison** (n = {common['common_n']}): "
                    "the like-for-like view.",
                    "",
                ]
            )
            lines.extend(
                _table(
                    [
                        "Policy",
                        "n",
                        "Unresolved",
                        "Win rate",
                        "Gross (USD)",
                        "Slippage (USD)",
                        "Net excl. fees (USD)",
                        "Mean holding (s)",
                        "Median holding (s)",
                    ],
                    [
                        [
                            policy["policy"],
                            policy["n"],
                            policy["unresolved_n"],
                            policy["win_rate"],
                            policy["gross_pnl_usd"],
                            policy["slippage_usd"],
                            policy["net_pnl_usd_excluding_fees"],
                            policy["holding_time"]["mean_seconds"],
                            policy["holding_time"]["median_seconds"],
                        ]
                        for policy in common["policies"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["**Entry samples (all entries)**", ""])
            lines.extend(
                _table(
                    [
                        "Policy",
                        "Signals",
                        "Filled",
                        "Duplicate position",
                        "Max positions",
                        "Peak open",
                        "Missed",
                    ],
                    [
                        [
                            entry["policy"],
                            entry["signals"],
                            entry["filled"],
                            entry["duplicate_position"],
                            entry["max_positions"],
                            entry["peak_open_positions"],
                            entry["missed"],
                        ]
                        for entry in delay_block["entry_sample"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["**All-entry operational totals**", ""])
            lines.extend(
                _table(
                    [
                        "Policy",
                        "n",
                        "Unresolved",
                        "Win rate",
                        "Gross (USD)",
                        "Slippage (USD)",
                        "Net excl. fees (USD)",
                    ],
                    [
                        [
                            policy["policy"],
                            policy["n"],
                            policy["unresolved_n"],
                            policy["win_rate"],
                            policy["total_gross_usd"],
                            policy["total_slippage_usd"],
                            policy["total_net_usd"],
                        ]
                        for policy in delay_block["policies"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["##### Reduction fraction at trigger", ""])
            bucket_rows: list[list[Any]] = []
            for policy in delay_block["policies"]:
                for bucket in policy["reduction_fraction_at_trigger"]:
                    bucket_rows.append(
                        [
                            policy["policy"],
                            bucket["bucket"],
                            bucket["n"],
                            bucket["net_pnl_excl_fees_usd"],
                        ]
                    )
            lines.extend(
                _table(["Policy", "Bucket", "n", "Net (USD)"], bucket_rows)
            )
            lines.append("")

        lines.extend(["### By delay", ""])
        for table in cohort["by_delay"]:
            lines.extend([f"#### {table['policy']}", ""])
            lines.extend(
                _table(
                    ["Delay (s)", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [
                            row["delay_seconds"],
                            row["n"],
                            row["unresolved_n"],
                            row["win_rate"],
                            row["net_pnl_excl_fees_usd"],
                        ]
                        for row in table["rows"]
                    ],
                )
            )
            lines.append("")

    lines.extend(
        [
            "## Diagnostics",
            "",
            f"- Trades written: {artifact['diagnostics']['rows_written']}",
            f"- Join mismatches: {artifact['diagnostics']['join_mismatches_total']}",
            f"- Fees: {artifact['diagnostics']['fees']}",
            f"- Inventory events: {artifact['diagnostics']['inventory_events']}",
            "- Cohort B is a hindsight set, not a tradeable selector.",
            "- No profitability claim: this is a descriptive historical",
            "  simulation, not a recommendation.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_exit_policy.py",
            "uv run python scripts/copy_trade_exit_policy.py --note-only",
            "uv run pytest tests/data/test_copy_trade_exit_policy.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _memberships(path: Path) -> dict[str, list[str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    memberships = payload.get("memberships", {}).get("consistency_primary")
    if not isinstance(memberships, dict):
        _fail(f"membership artifact has no memberships.consistency_primary: {path}")
    return {
        str(month): [str(wallet) for wallet in wallets]
        for month, wallets in memberships.items()
    }


def _selected_delays(
    spec: Mapping[str, Any], requested: Sequence[int] | None
) -> list[int]:
    allowed = [int(value) for value in spec["delays_seconds"]]
    if not requested:
        return allowed
    selected = sorted({int(value) for value in requested})
    unknown = [value for value in selected if value not in allowed]
    if unknown:
        _fail(f"delay(s) {unknown} are not in the frozen ladder {allowed}")
    return selected


def _selected_cohorts(requested: Sequence[str] | None) -> list[str]:
    if not requested:
        return ["A", "B"]
    selected = [cohort for cohort in ("A", "B") if cohort in set(requested)]
    if not selected:
        _fail(f"no known cohort in {sorted(set(requested))}")
    return selected


def _cohort_block(
    *,
    cohort: Any,
    delays: Sequence[int],
    policies: Sequence[Mapping[str, Any]],
    summaries: Mapping[str, Mapping[int, Mapping[str, Any]]],
    counters: Mapping[tuple[int, str], Mapping[str, Any]],
    mismatches: Mapping[int, int],
    common_entries: Mapping[int, Mapping[str, Any]],
) -> dict[str, Any]:
    delay_blocks: list[dict[str, Any]] = []
    for delay in delays:
        policy_entries: list[dict[str, Any]] = []
        for policy in policies:
            policy_id = str(policy["id"])
            run_counters = counters[(int(delay), policy_id)]
            policy_entries.append(
                {
                    **summaries[policy_id][int(delay)],
                    "counters": dict(run_counters),
                    "entry_sample": entry_sample(run_counters),
                }
            )
        delay_blocks.append(
            {
                "delay_seconds": int(delay),
                "filled": int(
                    sum(
                        summaries[str(policy["id"])][int(delay)]["n"]
                        for policy in policies
                    )
                ),
                "join_mismatches": int(mismatches.get(int(delay), 0)),
                "policies": policy_entries,
                "policy_summary": policy_entries,
                "exit_mix": [
                    {"policy": entry["policy"], **entry["exit_mix"]}
                    for entry in policy_entries
                ],
                "reduction_fraction_at_trigger": [
                    {
                        "policy": entry["policy"],
                        "buckets": entry["reduction_fraction_at_trigger"],
                    }
                    for entry in policy_entries
                ],
                "holding_time": [
                    {"policy": entry["policy"], **entry["holding_time"]}
                    for entry in policy_entries
                ],
                "entry_sample": [
                    {"policy": entry["policy"], **entry["entry_sample"]}
                    for entry in policy_entries
                ],
                "common_entry": dict(common_entries[int(delay)]),
            }
        )
    return {
        "id": str(cohort.cohort_id),
        "label": str(cohort.label),
        "hindsight": bool(cohort.hindsight),
        "signals_total": int(cohort.signals.height),
        "by_month": cohort.by_month(),
        "delays": delay_blocks,
        "by_delay": policy_by_delay(summaries, policies, delays),
        "cohort_b_hindsight": {
            "hindsight": bool(cohort.hindsight),
            "label": str(cohort.label),
        },
    }


def run(
    args: argparse.Namespace, spec: Mapping[str, Any], digest: str
) -> int:
    delays = _selected_delays(spec, args.delay)
    cohort_ids = _selected_cohorts(args.cohort)
    policies = [dict(policy) for policy in spec["exit_policies"]]
    caveat = str(spec["reported_metrics"]["caveat"])

    memberships = _memberships(args.membership)
    wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
        | set(model.COHORT_B_WALLETS)
    )
    cohorts, data_counts = runner_common.load_cohorts(
        event_frame=args.event_frame, membership_path=args.membership
    )

    cohort_blocks: dict[str, Any] = {}
    all_rows: list[dict[str, Any]] = []
    total_mismatches = 0
    inventory_totals = {
        "event_rows": 0,
        "conditions": 0,
        "dropped_price_rows": 0,
        "dropped_share_rows": 0,
    }
    for cohort_id in cohort_ids:
        cohort = cohorts[cohort_id]
        events, inventory_diagnostics = load_inventory_events(
            event_frame=args.event_frame,
            signals=cohort.signals,
            wallets=cohort.wallets,
        )
        positions = wallet_position_list(cohort.signals, events)
        summaries: dict[str, dict[int, dict[str, Any]]] = {
            str(policy["id"]): {} for policy in policies
        }
        counters: dict[tuple[int, str], Mapping[str, Any]] = {}
        mismatches: dict[int, int] = {}
        common_entries: dict[int, dict[str, Any]] = {}
        for delay in delays:
            rows_by_policy: dict[str, list[dict[str, Any]]] = {}
            for policy in policies:
                policy_id = str(policy["id"])
                rows, run_counters, join_mismatches = run_policy(
                    cohort, delay, policy, positions
                )
                rows_by_policy[policy_id] = rows
                all_rows.extend(rows)
                summaries[policy_id][int(delay)] = summarise_policy(
                    rows, policy, caveat
                )
                counters[(int(delay), policy_id)] = run_counters
                mismatches[int(delay)] = mismatches.get(int(delay), 0) + int(
                    join_mismatches
                )
                total_mismatches += int(join_mismatches)
                print(
                    f"  {cohort_id} {delay}s {policy['id']}: {len(rows)} filled, "
                    f"{join_mismatches} join mismatch(es)",
                    file=sys.stderr,
                    flush=True,
                )
            common_entries[int(delay)] = common_entry(
                rows_by_policy, policies, caveat
            )
            print(
                f"  {cohort_id} {delay}s common entries: "
                f"{common_entries[int(delay)]['common_n']}",
                file=sys.stderr,
                flush=True,
            )
        for key in inventory_totals:
            inventory_totals[key] += int(inventory_diagnostics[key])
        cohort_blocks[cohort_id] = _cohort_block(
            cohort=cohort,
            delays=delays,
            policies=policies,
            summaries=summaries,
            counters=counters,
            mismatches=mismatches,
            common_entries=common_entries,
        )

    generated_from = {
        "code_version": config.code_version(),
        "factor_data_version": factor_data_version(),
        "event_frame_path": _display_path(args.event_frame),
        "membership_path": _display_path(args.membership),
        "registration_path": _display_path(args.registration),
        "registration_sha256": digest,
    }
    diagnostics = {
        **data_counts,
        "wallets": len(wallets),
        "inventory_events": inventory_totals["event_rows"],
        "conditions": inventory_totals["conditions"],
        "dropped_price_rows": inventory_totals["dropped_price_rows"],
        "dropped_share_rows": inventory_totals["dropped_share_rows"],
        "rows_written": len(all_rows),
        "join_mismatches_total": int(total_mismatches),
        "policies_run": [str(policy["id"]) for policy in policies],
        "fees": "not available: the tape has no fee column; net excludes fees",
        "warnings": [
            "Cohort B is a hindsight set, not a tradeable selector",
            "fees are unavailable: the tape has no fee column; net excludes fees",
            "no profitability claim: descriptive historical simulation only",
            "a complement purchase is neither a reduction nor an exit",
            "a missing or zero signal-time holding means the threshold is never reached",
            "reductions in the 50-99 % bucket are reported separately and are not "
            "evidence of a clean exit signal",
            "unresolved positions are counted and excluded from net, never zeroed",
        ],
    }
    method_notes = [
        "Descriptive historical simulation only; no profitability is claimed.",
        "Execution is the frozen Conservative profile with the wallet_only fill "
        "model, fixed-stake sizing and the permanent position policy.",
        "Five frozen exit policies are applied to the same signal universe: "
        "first wallet sell, 50 % reduction in full, 50 % reduction "
        "proportional, 100 % reduction in full, and hold to settlement.",
        "Each policy's exit timing frees a (wallet, token) slot at a different "
        "moment, so per-policy entry samples differ; the common-entry "
        "intersection is the like-for-like comparison and the all-entry "
        "numbers are reported separately. Entry fills can still differ because "
        "the shared print pool is consumed in policy-specific order: the "
        "intersection removes the entry-selection difference, not every "
        "liquidity interaction.",
        "Wallet and copy share quantities use abs(cost_usd) / exec_price for "
        "buys and sells alike; numerator and denominator share one source.",
        "A reduction trigger is the first wallet sell whose cumulative same-side "
        "reduction reaches the policy threshold; a missing or zero signal-time "
        "holding never reaches it.",
        "A complement purchase is neither a reduction nor an exit.",
        "Fees are unavailable; net is gross minus slippage and excludes fees.",
        "Unresolved exits are counted but excluded from PnL and win rate, never "
        "zeroed.",
        "The 50-99 % reduction bucket is reported separately; a threshold "
        "crossing inside it is not evidence of a clean exit signal.",
        "Cohort B is a hindsight set and is never pooled with Cohort A.",
    ]
    artifact = assemble_artifact(
        generated_from=generated_from,
        settings=build_settings(spec),
        cohorts=cohort_blocks,
        diagnostics=diagnostics,
        method_notes=method_notes,
    )
    sorted_rows = sort_trade_rows(all_rows)
    _atomic_write_json(args.output, artifact)
    _atomic_write_parquet(args.trades, trade_rows_frame(sorted_rows))
    _atomic_write_text(args.note, render_note(_clean(artifact)))
    print(
        "copy_trade_exit_policy: "
        f"artifact={args.output} trades={args.trades} note={args.note}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cohort",
        action="append",
        choices=("A", "B"),
        default=None,
        help="cohort to run (repeatable; default: both)",
    )
    parser.add_argument(
        "--delay",
        action="append",
        type=int,
        default=None,
        help="delay in seconds (repeatable; default: frozen ladder)",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    return parser


def _note_only(args: argparse.Namespace, digest: str) -> int:
    """Re-render the note from the stored artifact, or fail loudly."""

    artifact = json.loads(args.output.read_text(encoding="utf-8"))
    if not isinstance(artifact, dict):
        _fail("artifact must be a JSON object")
    if artifact.get("schema") != ARTIFACT_SCHEMA:
        _fail(
            f"artifact schema is {artifact.get('schema')!r}, "
            f"expected {ARTIFACT_SCHEMA!r}"
        )
    generated = artifact.get("generated_from") or {}
    if generated.get("registration_sha256") != digest:
        _fail(
            "artifact registration hash mismatch: "
            f"{generated.get('registration_sha256')!r} != {digest!r}"
        )
    rendered = render_note(artifact)
    if args.note.exists():
        existing = args.note.read_text(encoding="utf-8")
        if existing != rendered:
            _fail(
                f"the note at {args.note} cannot be reproduced from "
                f"{args.output}; regenerate the study instead"
            )
        print(f"copy_trade_exit_policy: note reproduced at {args.note}")
        return 0
    _atomic_write_text(args.note, rendered)
    print(f"copy_trade_exit_policy: note={args.note}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec, digest = load_registration(args.registration)
        if args.note_only:
            return _note_only(args, digest)
        return run(args, spec, digest)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_exit_policy: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
