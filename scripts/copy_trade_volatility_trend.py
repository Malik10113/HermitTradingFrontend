#!/usr/bin/env python3
"""Volatility/trend-aware copy-trade exit study (2026-12-04).

Runs the frozen matrix in
``docs/copy_trade_volatility_trend_preregistration_2026-12-04.json`` over the
two copy cohorts and writes one deterministic artifact plus a research note
rendered from that artifact only.

Research only: no orders, no venue credentials, no profitability claim.  Fees
are unavailable in the tape and stay ``null``; every net figure is
``net_pnl_excl_fees_usd``.

Usage:
    uv run python scripts/copy_trade_volatility_trend.py
    uv run python scripts/copy_trade_volatility_trend.py --note-only
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import multiprocessing
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import adaptive, model, sltp, volatility, wallet_behavior
from backend.data.copy_trade.research.fmt import pct_feasibility as _pct
from backend.data.copy_trade.sltp_contracts import (
    PROFILES,
    SIZING_MODES,
    TICK,
    ExitSpec,
    SizingSpec,
    registration_hash,
)
from backend.data.copy_trade.volatility import VolatilityEstimate, VolatilitySpec

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_volatility_trend_preregistration_2026-12-04.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_volatility_trend.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_volatility_trend_note.md"
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_PANEL = ROOT / "var" / "cache" / "walkforward" / "panel.parquet"
DEFAULT_SETTLEMENT = Path(config.SETTLEMENT_PATH)
BASE_REGISTRATION = ROOT / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"

ARTIFACT_SCHEMA = "copy_trade_volatility_trend_v1"
PREREGISTRATION_SCHEMA = "copy_trade_volatility_trend_preregistration_v1"
DELAYS = model.BAND_DELAYS
ABLATIONS = (
    "wallet_only",
    "fixed_grid",
    "volatility_no_gates",
    "volatility_chase",
    "volatility_chase_trend_regime",
    "position_policy_permanent",
)
FULL_GATES = "volatility_chase_trend_regime"
ESTIMATION_WINDOW = "trailing_30_days_strictly_before_the_utc_day"
FIXED_GRID_CELL = (2000, 5000)
FIXED_GRID_LABEL = "representative fixed cell, not the monthly-selection headline"
COHORT_B_LABEL = "hindsight set, not a tradeable selector"
FEATURE_WINDOW_SECONDS = 3600
LOGIT_CLAMP = 1e-6
TAU_SOURCES = ("actual_end_utc", "resolved_ts", "missing_tau")
VOLATILITY_REASONS = ("missing_tau", "missing_spread", "insufficient_history", "none")
WALLET_BEHAVIOR_KINDS = ("sold_before_entry", "sold_after_entry", "no_sell")
WORKERS = max(1, min(4, os.cpu_count() or 1))

#: ``gates`` selects which ``compute_levels`` reasons may block an entry.  The
#: wallet-sold filter is applied first and is not part of this map.
GATE_SETS: dict[str, frozenset[str]] = {
    "wallet": frozenset(),
    "chase": frozenset({"chase"}),
    "full": frozenset({"chase", "trend", "vol_regime", "invalid_levels"}),
}

#: Gate sets that apply the chase gate.  A signal whose chase cannot be
#: measured is skipped in these sets, counted as ``chase_unavailable``.
CHASE_GATED_SETS: frozenset[str] = frozenset(
    name for name, allowed in GATE_SETS.items() if "chase" in allowed
)

#: One row per (ablation, fill model, position policy).  ``None`` means the
#: fixed-grid path (``adaptive=None``).
CONFIG_PLAN: tuple[tuple[str, str | None, str, str], ...] = (
    ("wallet_only", None, "wallet_only", "permanent"),
    ("fixed_grid", None, "first_fill_past", "permanent"),
    ("volatility_no_gates", "wallet", "first_fill_past", "reentry"),
    ("volatility_chase", "chase", "first_fill_past", "reentry"),
    (FULL_GATES, "full", "first_fill_past", "reentry"),
    ("position_policy_permanent", "full", "first_fill_past", "permanent"),
    (FULL_GATES, "full", "trigger_limit", "reentry"),
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_fixed_grid():
    return _load_module(
        "htf_copy_trade_volatility_trend_base",
        ROOT / "scripts" / "copy_trade_sizing_sltp.py",
    )


FIXED = _load_fixed_grid()
BASE = FIXED.BASE


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def load_frozen_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen JSON, reject a changed schema and every frozen knob."""

    spec = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError(f"{path}: registration root is not an object")
    if spec.get("schema") != PREREGISTRATION_SCHEMA:
        raise ValueError(
            f"registration schema must be {PREREGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )
    if tuple(spec["delays_seconds"]) != DELAYS:
        raise ValueError("registration delay ladder changed")
    if tuple(spec["profiles"]) != PROFILES:
        raise ValueError("registration profiles changed")
    if tuple(spec["fill_models"]) != ("trigger_limit", "first_fill_past"):
        raise ValueError("registration fill models changed")
    if tuple(spec["ablations"]) != ABLATIONS:
        raise ValueError("registration ablations changed")

    vol = spec["volatility"]
    if int(vol["horizon_seconds"]) != 900:
        raise ValueError("registration volatility horizon changed")
    if int(vol["window_seconds"]) != FEATURE_WINDOW_SECONDS:
        raise ValueError("registration volatility window changed")
    if float(vol["ewma_lambda"]) != 0.94:
        raise ValueError("registration EWMA lambda changed")
    if float(vol["logit_clamp"]) != LOGIT_CLAMP:
        raise ValueError("registration logit clamp changed")
    if vol["order_flow"]["enabled"] is not False or vol["order_flow"]["k"] is not None:
        raise ValueError("registration order-flow term changed")
    if vol["tau_source"] != "sports_actual_end_utc_else_resolved_ts":
        raise ValueError("registration tau source changed")

    level = spec["adaptive"]
    if float(level["stop_multiple"]) != 2.0:
        raise ValueError("registration stop multiple changed")
    if float(level["reward_risk"]) != 2.0:
        raise ValueError("registration reward risk changed")
    if float(level["max_stop_fraction"]) != 1.0:
        raise ValueError("registration max stop fraction changed")
    if float(level["tick"]) != TICK:
        raise ValueError("registration tick changed")
    if level["trailing_stop"] is not False or level["partial_take_profit"] is not False:
        raise ValueError("registration trailing/partial flags changed")

    gates = spec["gates"]
    if float(gates["chase_threshold"]) != 1.5:
        raise ValueError("registration chase threshold changed")
    if float(gates["trend_threshold"]) != -1.0:
        raise ValueError("registration trend threshold changed")
    if float(gates["vol_percentile"]) != 0.9:
        raise ValueError("registration volatility percentile changed")
    if int(gates["vol_percentile_window_days"]) != 30:
        raise ValueError("registration volatility percentile window changed")
    if gates.get("estimation_window") != ESTIMATION_WINDOW:
        raise ValueError("registration estimation window label changed")
    if gates["applies_to"] != "entry_only":
        raise ValueError("registration gate scope changed")

    policy = spec["position_policy"]
    if policy["primary"] != "reentry_after_close":
        raise ValueError("registration primary position policy changed")
    if list(policy["variants"]) != ["reentry_after_close", "permanent_block"]:
        raise ValueError("registration position-policy variants changed")
    if policy["no_pyramiding"] is not True:
        raise ValueError("registration pyramiding flag changed")
    if int(policy["max_concurrent_positions"]) != sltp.MAX_CONCURRENT_POSITIONS:
        raise ValueError("registration concurrent-position cap changed")

    if spec["selection"]["monthly_best_pair"] is not False:
        raise ValueError("registration must not select a monthly best pair")
    if spec["selection"]["estimation_window"] != "prior_months_only":
        raise ValueError("registration estimation window changed")
    if spec["evaluation"]["holdout"] != "none":
        raise ValueError("registration holdout changed")
    if tuple(spec["cohorts"]["B"]["wallets"]) != model.COHORT_B_WALLETS:
        raise ValueError("registration Cohort B wallets changed")
    return spec, registration_hash(spec)


def volatility_spec(spec: Mapping[str, Any]) -> VolatilitySpec:
    vol = spec["volatility"]
    return VolatilitySpec(
        horizon_seconds=int(vol["horizon_seconds"]),
        window_seconds=int(vol["window_seconds"]),
        ewma_lambda=float(vol["ewma_lambda"]),
        order_flow_k=None,
        use_spread=False,
    )


def adaptive_spec(spec: Mapping[str, Any], *, vol_threshold: float | None):
    level = spec["adaptive"]
    gates = spec["gates"]
    return adaptive.AdaptiveSpec(
        stop_multiple=float(level["stop_multiple"]),
        reward_risk=float(level["reward_risk"]),
        max_stop_fraction=float(level["max_stop_fraction"]),
        chase_threshold=float(gates["chase_threshold"]),
        trend_threshold=float(gates["trend_threshold"]),
        vol_percentile=vol_threshold,
    )


# ---------------------------------------------------------------------------
# Feature helpers
# ---------------------------------------------------------------------------


def _logit(price: float) -> float:
    clamped = min(max(float(price), LOGIT_CLAMP), 1.0 - LOGIT_CLAMP)
    return math.log(clamped / (1.0 - clamped))


def _ema(values: Sequence[float], span: int) -> float:
    alpha = 2.0 / (span + 1.0)
    current = float(values[0])
    for value in values[1:]:
        current = alpha * float(value) + (1.0 - alpha) * current
    return current


def _levels_sigma(estimate: VolatilityEstimate) -> float:
    """The price sigma the stop and volatility gates have always used.

    With history, :attr:`VolatilityEstimate.sigma_price` is that value. With
    insufficient history it is ``None`` (no realised variance was measured); the
    levels then use the deadline and order-flow components alone, exactly the
    floats this script computed before the ``None`` contract, so the frozen
    outputs do not move. The ``None`` never reaches arithmetic here.
    """

    if estimate.sigma_price is not None:
        return float(estimate.sigma_price)
    return math.sqrt(
        estimate.deadline_component**2
        + (estimate.order_flow_component or 0.0) ** 2
    )


def _levels_estimate(estimate: VolatilityEstimate, sigma: float) -> VolatilityEstimate:
    """``estimate`` with ``sigma_price`` set to the levels sigma (see above)."""

    return VolatilityEstimate(**{**vars(estimate), "sigma_price": sigma})


def _trend_z(
    times: Sequence[int], prices: Sequence[float], sigma_logit: float | None
) -> float:
    """Last logit per minute bucket, then ``(EMA5 - EMA30) / (sigma * sqrt(30))``.

    A ``None`` sigma (insufficient history) takes the same neutral branch as a
    non-positive one.
    """

    buckets: dict[int, float] = {}
    for stamp, price in zip(times, prices):
        buckets[int(stamp) // 60] = _logit(float(price))
    values = [buckets[key] for key in sorted(buckets)]
    if len(values) < 2 or sigma_logit is None or sigma_logit <= 0.0:
        return 0.0
    return (_ema(values, 5) - _ema(values, 30)) / (sigma_logit * math.sqrt(30.0))


def _row_key(
    wallet: str,
    condition_id: str,
    token_symbol: str,
    timestamp: int,
    exec_price: float,
    cost_usd: float,
) -> tuple[str, str, str, int, float, float]:
    return (
        str(wallet),
        str(condition_id),
        str(token_symbol),
        int(timestamp),
        float(exec_price),
        float(cost_usd),
    )


def actual_end_index(frame: pl.DataFrame) -> dict[tuple[str, str, str, int, float, float], int]:
    """Map a tape BUY key to its observed actual-end epoch second."""

    index: dict[tuple[str, str, str, int, float, float], int] = {}
    if frame.height == 0:
        return index
    buys = frame.filter(pl.col("side") == "BUY").unique(
        subset=[
            "wallet",
            "condition_id",
            "token_symbol",
            "timestamp",
            "exec_price",
            "cost_usd",
        ]
    )
    for row in buys.iter_rows(named=True):
        end = row.get("actual_end_utc")
        if end is None:
            continue
        index[
            _row_key(
                row["wallet"],
                row["condition_id"],
                row["token_symbol"],
                row["timestamp"],
                row["exec_price"],
                row["cost_usd"],
            )
        ] = int(end.timestamp())
    return index


def _tau_seconds(
    signal: Mapping[str, Any],
    actual_end: Mapping[tuple[str, str, str, int, float, float], int],
) -> tuple[int | None, str]:
    signal_ts = int(signal["timestamp"])
    end = actual_end.get(
        _row_key(
            signal["wallet"],
            signal["condition_id"],
            signal["token_symbol"],
            signal_ts,
            signal["signal_price"],
            signal["signal_cost_usd"],
        )
    )
    if end is not None and end > signal_ts:
        return end - signal_ts, "actual_end_utc"
    resolved = signal.get("resolved_ts")
    if resolved is not None and int(resolved) > signal_ts:
        return int(resolved) - signal_ts, "resolved_ts"
    return None, "missing_tau"


def build_features(
    cohort: Any,
    *,
    actual_end: Mapping[tuple[str, str, str, int, float, float], int],
    spec: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Per-signal volatility and trend features, from strictly prior prints.

    Everything is computed once per cohort before any configuration runs; the
    returned list is immutable by convention and shared by every config.
    """

    vol_spec = volatility_spec(spec)
    features: list[dict[str, Any]] = []
    tau_counts = {source: 0 for source in TAU_SOURCES}
    reason_counts = {reason: 0 for reason in VOLATILITY_REASONS}
    trend_unavailable = 0
    for signal in cohort.signals.iter_rows(named=True):
        token_id = int(signal["token_id"])
        signal_ts = int(signal["timestamp"])
        price = float(signal["signal_price"])
        times, prices, _notionals = cohort.prints.window_before(
            token_id,
            since_ts=signal_ts - int(vol_spec.window_seconds),
            until_ts=signal_ts,
        )
        tau, tau_source = _tau_seconds(signal, actual_end)
        estimate = volatility.estimate_volatility(
            times=times,
            prices=prices,
            signal_ts=signal_ts,
            price=price,
            tau_seconds=tau,
            spread=None,
            volume_usd=None,
            spec=vol_spec,
        )
        # ``None`` when history is insufficient; treated as a missing sigma.
        sigma_logit = estimate.sigma_logit
        # ``_trend_z`` needs two minute buckets and a positive sigma; when either
        # is missing it returns the neutral 0 and the run records why.
        minute_buckets = {int(stamp) // 60 for stamp in times}
        trend_available = (
            len(minute_buckets) >= 2 and sigma_logit is not None and sigma_logit > 0.0
        )
        if not trend_available:
            trend_unavailable += 1
        tau_counts[tau_source] += 1
        reason_counts[estimate.reason or "none"] += 1
        features.append(
            {
                "decision_month": str(signal["decision_month"]),
                "signal_ts": signal_ts,
                "tau_source": tau_source,
                "tau_seconds": tau,
                "estimate": estimate,
                "sigma_price": _levels_sigma(estimate),
                "sigma_logit": sigma_logit,
                "trend_available": trend_available,
                "trend_z": _trend_z(times, prices, sigma_logit),
                "vol_threshold": None,
                "vol_threshold_source": "pending",
            }
        )
    threshold_counts = _attach_vol_thresholds(features, spec)
    stats = {
        "signals": len(features),
        "tau_source": tau_counts,
        "volatility_reason": reason_counts,
        "vol_threshold": threshold_counts,
        "trend_unavailable": trend_unavailable,
    }
    return features, stats


def _attach_vol_thresholds(
    features: list[dict[str, Any]],
    spec: Mapping[str, Any],
) -> dict[str, int]:
    """Day-aligned trailing N-day 90th percentile over earlier UTC days.

    ``N`` is ``gates["vol_percentile_window_days"]``.  For a signal on UTC day
    ``D = floor(t / 86400)`` the sample is every signal of the cohort with
    ``start_of_utc_day(D) - N days <= signal_ts < start_of_utc_day(D)``.  The
    window is aligned to UTC-day boundaries rather than to the signal's own
    clock time: a signal on day ``D - N`` is included regardless of its time
    of day, a signal on day ``D - N - 1`` is excluded, and no same-day signal
    (including the signal itself) can enter its own threshold.  The percentile
    is computed once per UTC day and shared by every signal in that day.
    """

    percentile = 100.0 * float(spec["gates"]["vol_percentile"])
    window_days = int(spec["gates"]["vol_percentile_window_days"])
    window_seconds = window_days * 86400
    source = f"prior_{window_days}_days"
    counts = {source: 0, "insufficient_prior_days": 0}
    order = sorted(
        range(len(features)), key=lambda index: features[index]["signal_ts"]
    )
    # Bucket the features once by UTC day; every signal in a day shares the
    # threshold computed from the days strictly before it.
    buckets: dict[int, list[int]] = {}
    for index in order:
        signal_ts = int(features[index]["signal_ts"])
        day_start = (signal_ts // 86400) * 86400
        buckets.setdefault(day_start, []).append(index)
    # Rolling list of ``(day_start, sigmas)`` for earlier days still inside the
    # window.  Each day enters and leaves the sample at most once.
    # Each day's sigmas are kept as one float64 array; the window sample is a
    # single concatenation of the arrays still inside it, in the same order as
    # a per-element rebuild would produce, so ``np.percentile`` sees identical
    # input.
    rolling: list[tuple[int, np.ndarray]] = []
    for day_start in sorted(buckets):
        cutoff = day_start - window_seconds
        while rolling and rolling[0][0] < cutoff:
            rolling.pop(0)
        if rolling:
            sample = np.concatenate([sigmas for _bucket_day, sigmas in rolling])
            threshold: float | None = float(np.percentile(sample, percentile))
        else:
            threshold = None
        source_key = source if threshold is not None else "insufficient_prior_days"
        indices = buckets[day_start]
        day_sigmas = np.asarray(
            [float(features[index]["sigma_price"]) for index in indices],
            dtype=np.float64,
        )
        for index in indices:
            feature = features[index]
            feature["vol_threshold"] = threshold
            feature["vol_threshold_source"] = source_key
            counts[source_key] += 1
        rolling.append((day_start, day_sigmas))
    return counts


class _BehaviorRow:
    """A minimal mapping-like trade row for :func:`classify_wallet_behavior`."""

    __slots__ = ("wallet", "token_id", "timestamp", "exec_price")

    def __init__(self, wallet: str, token_id: int, timestamp: int, exec_price: float):
        self.wallet = wallet
        self.token_id = token_id
        self.timestamp = timestamp
        self.exec_price = exec_price


def build_behavior_index(
    frame: pl.DataFrame,
    condition_codes: Mapping[str, int],
    *,
    wallets: Sequence[str],
) -> dict[str, dict[tuple[str, int], list[_BehaviorRow]]]:
    """Index one wallet's own trades by ``(wallet, token_id)``, split by side.

    Only the followed wallets' rows can classify a signal, so the index skips
    every other wallet.  Buys and sells are kept in separate maps because a buy
    is never a sell: the classifier reads them as different evidence.  Rows are
    kept in timestamp order.
    """

    allowed = {str(wallet) for wallet in wallets}
    grouped: dict[str, dict[tuple[str, int], list[_BehaviorRow]]] = {
        "BUY": {},
        "SELL": {},
    }
    if frame.height == 0:
        return grouped
    for row in frame.sort(
        ["wallet", "condition_id", "token_symbol", "timestamp", "exec_price"]
    ).iter_rows(named=True):
        side = str(row["side"])
        if side not in grouped:
            continue
        wallet = str(row["wallet"])
        if wallet not in allowed:
            continue
        code = condition_codes.get(str(row["condition_id"]))
        if code is None:
            continue
        token_id = int(code) * 2 + (1 if str(row["token_symbol"]) == "NO" else 0)
        grouped[side].setdefault((wallet, token_id), []).append(
            _BehaviorRow(wallet, token_id, int(row["timestamp"]), float(row["exec_price"]))
        )
    return grouped


def _estimate(feature: Mapping[str, Any]) -> VolatilityEstimate:
    estimate = feature["estimate"]
    assert isinstance(estimate, VolatilityEstimate)
    return estimate


def levels_for_delay(
    cohort: Any,
    features: Sequence[Mapping[str, Any]],
    behavior_index: Mapping[str, Mapping[tuple[str, int], Sequence[Any]]],
    delay: int,
    *,
    spec: Mapping[str, Any],
) -> tuple[dict[str, list[sltp.AdaptiveSignal]], dict[str, Any]]:
    """Adaptive levels and gate reasons for every signal at one entry delay.

    Levels and the wallet-behavior class are computed once; each gate set only
    selects which returned reasons block the entry.  ``compute_levels`` always
    receives the real per-signal ``vol_threshold``.
    """

    signals = cohort.signals
    if signals.height != len(features):
        raise ValueError("features must match the signal frame height")
    levels: dict[str, list[sltp.AdaptiveSignal]] = {
        name: [] for name in GATE_SETS
    }
    behavior_counts: dict[str, int] = {kind: 0 for kind in WALLET_BEHAVIOR_KINDS}
    behavior_counts["complement_exit_unmodeled"] = 0
    behavior_counts["added_after_first_buy"] = 0
    skip_counts: dict[str, dict[str, int]] = {name: {} for name in GATE_SETS}
    for signal, feature in zip(signals.iter_rows(named=True), features):
        token_id = int(signal["token_id"])
        signal_ts = int(signal["timestamp"])
        decision_ts = signal_ts + int(delay)
        wallet = str(signal["wallet"])
        price = float(signal["signal_price"])
        times, prices, _notionals = cohort.prints.window_before(
            token_id,
            since_ts=signal_ts + 1,
            until_ts=decision_ts + 1,
        )
        sigma = float(feature["sigma_price"])
        # The chase is measurable only with a print in (signal_ts, decision_ts]
        # and a positive sigma.  Otherwise chase_z is None, never 0.
        chase_measurable = len(prices) > 0 and sigma > 0.0
        chase_z: float | None = (
            (float(prices[-1]) - price) / sigma if chase_measurable else None
        )
        behavior = wallet_behavior.classify_wallet_behavior(
            # The classifier distinguishes an exit from a complement buy, so it
            # must see the wallet's complement-token buys too. Same-token buys
            # still drive ``added_after_first_buy``; the union only feeds the
            # ``complement_exit_unmodeled`` reason.
            buys=(
                *behavior_index["BUY"].get((wallet, token_id), ()),
                *behavior_index["BUY"].get((wallet, token_id ^ 1), ()),
            ),
            sells=behavior_index["SELL"].get((wallet, token_id), ()),
            wallet=wallet,
            token_id=token_id,
            signal_ts=signal_ts,
            decision_ts=decision_ts,
            window_end=int(signal["window_end"]),
            complement_token_id=token_id ^ 1,
        )
        behavior_counts[behavior.kind] += 1
        if behavior.reason == "complement_exit_unmodeled":
            behavior_counts["complement_exit_unmodeled"] += 1
        if behavior.added_after_first_buy:
            behavior_counts["added_after_first_buy"] += 1

        computed = adaptive.compute_levels(
            entry_price=price,
            estimate=_levels_estimate(_estimate(feature), sigma),
            trend_z=float(feature["trend_z"]),
            # NaN is a placeholder only when unmeasurable: it never exceeds the
            # chase threshold, and the chase gate is handled explicitly below.
            chase_z=math.nan if chase_z is None else chase_z,
            spec=adaptive_spec(spec, vol_threshold=feature["vol_threshold"]),
        )
        for name, allowed in GATE_SETS.items():
            skip_reason: str | None = None
            if behavior.kind == "sold_before_entry":
                skip_reason = "wallet_sold_before_entry"
            elif name in CHASE_GATED_SETS and not chase_measurable:
                skip_reason = "chase_unavailable"
            elif computed.skip_reason in allowed:
                skip_reason = computed.skip_reason
            levels[name].append(
                sltp.AdaptiveSignal(
                    stop_distance=computed.stop_distance,
                    take_distance=computed.take_distance,
                    skip_reason=skip_reason,
                    sigma_price=computed.sigma_price,
                    trend_z=computed.trend_z,
                    chase_z=chase_z,
                )
            )
            if skip_reason is not None:
                bucket = skip_counts[name]
                bucket[skip_reason] = bucket.get(skip_reason, 0) + 1
    summary = {
        "kinds": behavior_counts,
        "gate_counts": skip_counts,
    }
    return levels, summary


# ---------------------------------------------------------------------------
# Study runner
# ---------------------------------------------------------------------------


def _config_block(result: Mapping[str, Any]) -> dict[str, Any]:
    profiles = result["profiles"]
    return {
        "totals": {profile: profiles[profile]["totals"] for profile in PROFILES},
        "monthly": {profile: profiles[profile]["monthly"] for profile in PROFILES},
        "counters": dict(result["counters"]),
    }


def run_delay_configs(
    cohort: Any,
    *,
    spec: Mapping[str, Any],
    sizing: Mapping[str, SizingSpec],
    delay: int,
    levels: Mapping[str, Sequence[sltp.AdaptiveSignal]],
) -> dict[str, Any]:
    """Run the ablation matrix at one delay; returns ``ablation -> block``."""

    blocks: dict[str, Any] = {}
    for ablation, gate_name, fill_model, policy in CONFIG_PLAN:
        adaptive_signals = None if gate_name is None else levels[gate_name]
        stop_bps: int | None = None
        take_bps: int | None = None
        if ablation == "fixed_grid":
            stop_bps, take_bps = FIXED_GRID_CELL
        exit_spec = ExitSpec(
            stop_bps=stop_bps, take_bps=take_bps, fill_model=fill_model
        )
        ablation_block = blocks.setdefault(
            ablation,
            {
                "label": FIXED_GRID_LABEL if ablation == "fixed_grid" else None,
                "sizing": {},
            },
        )
        for mode in SIZING_MODES:
            cohort.prints.reset()
            result = sltp.simulate(
                signals=cohort.signal_frame,
                prints=cohort.prints,
                sells=cohort.sells,
                price_paths=cohort.paths,
                sizing=sizing[mode],
                exit_spec=exit_spec,
                delay_s=delay,
                profiles=PROFILES,
                adaptive=adaptive_signals,
                position_policy=policy,
            )
            ablation_block["sizing"].setdefault(mode, {"fill_models": {}})[
                "fill_models"
            ][fill_model] = _config_block(result)
    return blocks


#: Fork-inherited inputs for :func:`_run_delay_worker`.  Set in the parent just
#: before the pool is created; each child gets a copy-on-write view and mutates
#: only its own cohort print pool.
_WORKER_STATE: dict[str, Any] = {}


def _run_delay_worker(delay: int) -> tuple[int, dict[str, Any]]:
    state = _WORKER_STATE
    blocks = run_delay_configs(
        state["cohort"],
        spec=state["spec"],
        sizing=state["sizing"],
        delay=delay,
        levels=state["levels"][delay],
    )
    return delay, blocks


def run_study(
    *,
    cohorts: Mapping[str, Any],
    spec: Mapping[str, Any],
    behavior_frame: pl.DataFrame,
    actual_end: Mapping[tuple[str, str, str, int, float, float], int],
    sizing: Mapping[str, SizingSpec],
    delays: Sequence[int] = DELAYS,
    workers: int = WORKERS,
    verbose: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Pure study entry point: no I/O, no clock, deterministic."""

    global _WORKER_STATE

    sizing_map = dict(sizing)
    wallets = sorted(
        {wallet for cohort in cohorts.values() for wallet in cohort.wallets}
    )
    condition_codes: dict[str, int] = {}
    for cohort in cohorts.values():
        pairs = cohort.signals.select("condition_id", "condition_code").unique()
        for row in pairs.iter_rows(named=True):
            condition_codes[str(row["condition_id"])] = int(row["condition_code"])
    behavior_index = build_behavior_index(
        behavior_frame, condition_codes, wallets=wallets
    )

    cohort_blocks: dict[str, Any] = {}
    diagnostics: dict[str, Any] = {}
    for cohort_id in sorted(cohorts):
        cohort = cohorts[cohort_id]
        features, feature_stats = build_features(
            cohort, actual_end=actual_end, spec=spec
        )
        delay_blocks: list[dict[str, Any]] = []
        if workers <= 1:
            for delay in delays:
                levels, behavior_summary = levels_for_delay(
                    cohort, features, behavior_index, delay, spec=spec
                )
                ablation_blocks = run_delay_configs(
                    cohort,
                    spec=spec,
                    sizing=sizing_map,
                    delay=delay,
                    levels=levels,
                )
                delay_blocks.append(
                    {
                        "delay": model.BAND_DELAY_LABELS[delay],
                        "delay_seconds": int(delay),
                        "wallet_behavior": behavior_summary["kinds"],
                        "gate_counts": behavior_summary["gate_counts"],
                        "ablations": ablation_blocks,
                    }
                )
                if verbose:
                    print(
                        f"  cohort {cohort_id}: delay {delay}s done",
                        file=sys.stderr,
                        flush=True,
                    )
        else:
            levels_by_delay: dict[int, Any] = {}
            behavior_summaries: dict[int, Any] = {}
            for delay in delays:
                levels, behavior_summary = levels_for_delay(
                    cohort, features, behavior_index, delay, spec=spec
                )
                levels_by_delay[delay] = levels
                behavior_summaries[delay] = behavior_summary
            _WORKER_STATE = {
                "cohort": cohort,
                "spec": spec,
                "sizing": sizing_map,
                "levels": levels_by_delay,
            }
            pool = None
            try:
                context = multiprocessing.get_context("fork")
                pool = context.Pool(processes=min(workers, len(delays)))
                results = pool.map(_run_delay_worker, list(delays))
            finally:
                if pool is not None:
                    pool.close()
                    pool.join()
                _WORKER_STATE = {}
            ablation_by_delay: dict[int, dict[str, Any]] = {}
            for returned_delay, blocks in results:
                assert returned_delay not in ablation_by_delay
                ablation_by_delay[returned_delay] = blocks
            assert set(ablation_by_delay) == set(delays)
            for delay in delays:
                behavior_summary = behavior_summaries[delay]
                delay_blocks.append(
                    {
                        "delay": model.BAND_DELAY_LABELS[delay],
                        "delay_seconds": int(delay),
                        "wallet_behavior": behavior_summary["kinds"],
                        "gate_counts": behavior_summary["gate_counts"],
                        "ablations": ablation_by_delay[delay],
                    }
                )
                if verbose:
                    print(
                        f"  cohort {cohort_id}: delay {delay}s done",
                        file=sys.stderr,
                        flush=True,
                    )

        cohort_blocks[cohort_id] = {
            "id": cohort_id,
            "label": cohort.label,
            "hindsight": bool(cohort.hindsight),
            "signals": int(cohort.signals.height),
            "signals_by_decision_month": cohort.by_month(),
            "features": feature_stats,
            "delays": delay_blocks,
        }
        diagnostics[cohort_id] = {
            "signals": int(cohort.signals.height),
            "tau_source": feature_stats["tau_source"],
            "volatility_reason": feature_stats["volatility_reason"],
            "vol_threshold": feature_stats["vol_threshold"],
            "trend_unavailable": feature_stats["trend_unavailable"],
        }
    return cohort_blocks, diagnostics


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_settings(
    spec: Mapping[str, Any], sizing_spec: Mapping[str, Any]
) -> dict[str, Any]:
    sizing = sizing_spec["sizing"]
    caps = sizing["caps"]
    vol = spec["volatility"]
    level = spec["adaptive"]
    gates = spec["gates"]
    return {
        "delays": [model.BAND_DELAY_LABELS[delay] for delay in DELAYS],
        "delay_seconds": list(DELAYS),
        "profiles": list(PROFILES),
        "sizing_modes": list(SIZING_MODES),
        "ablations": list(ABLATIONS),
        "full_gates_ablation": FULL_GATES,
        "fixed_grid_cell": {
            "stop_bps": FIXED_GRID_CELL[0],
            "take_bps": FIXED_GRID_CELL[1],
            "fill_model": "first_fill_past",
            "label": FIXED_GRID_LABEL,
        },
        "volatility": {
            "horizon_seconds": int(vol["horizon_seconds"]),
            "window_seconds": int(vol["window_seconds"]),
            "ewma_lambda": float(vol["ewma_lambda"]),
            "logit_clamp": float(vol["logit_clamp"]),
            "order_flow_enabled": bool(vol["order_flow"]["enabled"]),
            "order_flow_k": vol["order_flow"]["k"],
            "use_spread": False,
            "tau_source": vol["tau_source"],
            "sigma_units": vol["sigma_units"],
        },
        "adaptive": {
            "stop_multiple": float(level["stop_multiple"]),
            "reward_risk": float(level["reward_risk"]),
            "max_stop_fraction": float(level["max_stop_fraction"]),
            "tick": TICK,
            "trailing_stop": bool(level["trailing_stop"]),
            "partial_take_profit": bool(level["partial_take_profit"]),
            "levels": level["levels"],
            "priority": list(level["priority"]),
        },
        "gates": {
            "chase_threshold": float(gates["chase_threshold"]),
            "trend_threshold": float(gates["trend_threshold"]),
            "vol_percentile": float(gates["vol_percentile"]),
            "vol_percentile_window_days": int(gates["vol_percentile_window_days"]),
            "applies_to": gates["applies_to"],
            "estimation_window": gates["estimation_window"],
        },
        "position_policy": {
            "primary": spec["position_policy"]["primary"],
            "variants": list(spec["position_policy"]["variants"]),
            "no_pyramiding": bool(spec["position_policy"]["no_pyramiding"]),
            "max_concurrent_positions": int(
                spec["position_policy"]["max_concurrent_positions"]
            ),
        },
        "wallet_behavior": dict(spec["wallet_behavior"]),
        "sizing": {
            "source": "docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json",
            "fixed_stake_usd": float(sizing["fixed_stake_usd"]),
            "fraction": float(sizing["fraction"]),
            "risk_fraction": float(sizing["risk_fraction"]),
            "max_position_fraction": float(caps["max_position_fraction"]),
            "signal_notional_fraction": float(caps["signal_notional_fraction"]),
            "token_cap_usd": float(caps["token_usd"]),
            "market_cap_usd": float(caps["market_usd"]),
            "total_open_cost_cap_usd": float(caps["total_open_cost_usd"]),
            "cash_floor_usd": float(caps["cash_floor_usd"]),
            "paper_bankroll_usd": sltp.BASE_BANKROLL_USD,
            "bankroll_basis": "closed_trade_realized_net_pnl_only",
        },
        "fees_usd": None,
    }


def assemble_artifact(
    *,
    spec: Mapping[str, Any],
    digest: str,
    data: Mapping[str, Any],
    settings: Mapping[str, Any],
    cohorts: Mapping[str, Any],
    diagnostics: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "preregistration": {
            "id": spec.get("id", "copy-trade-volatility-trend-2026-12-04"),
            "path": "docs/copy_trade_volatility_trend_preregistration_2026-12-04.json",
            "hash": f"sha256:{digest}",
        },
        "data": dict(data),
        "settings": dict(settings),
        "cohorts": dict(cohorts),
        "diagnostics": {
            **dict(diagnostics),
            # Top-level contract flag, not a per-signal ``reason``: the tape has
            # no bid-ask spread, so the registration disables the term entirely.
            "order_flow": "disabled_by_registration_missing_spread_source",
        },
        "provenance": {
            "script": "scripts/copy_trade_volatility_trend.py",
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
            "polars": pl.__version__,
        },
    }


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _block(
    delay_block: Mapping[str, Any], ablation: str, mode: str, fill_model: str
) -> Mapping[str, Any]:
    return delay_block["ablations"][ablation]["sizing"][mode]["fill_models"][
        fill_model
    ]


def _money(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.2f}"


def _exit_mix(totals: Mapping[str, Any]) -> str:
    kinds = totals.get("exit_kinds") or {}
    return "/".join(
        str(int(kinds.get(name, 0)))
        for name in ("stop_loss", "take_profit", "wallet_sell", "settlement", "unresolved")
    )


def _skip_rate(counters: Mapping[str, Any]) -> str:
    signals = int(counters.get("signals", 0))
    skipped = sum(
        int(value)
        for key, value in counters.items()
        if key.startswith("skip_")
    )
    if not signals:
        return "n/a"
    return f"{skipped:,} ({100.0 * skipped / signals:.2f}%)"


def _skip_detail(counters: Mapping[str, Any]) -> str:
    items = sorted(
        (key[len("skip_") :], int(value))
        for key, value in counters.items()
        if key.startswith("skip_") and int(value) > 0
    )
    if not items:
        return "none"
    return ", ".join(f"{name}:{count:,}" for name, count in items)


def _main_fill_model(ablation: str) -> str:
    return "wallet_only" if ablation == "wallet_only" else "first_fill_past"


def render_note(artifact: Mapping[str, Any], *, artifact_bytes: int | None = None) -> str:
    """Render the research note from the artifact only (no clock, no data)."""

    a = artifact
    settings = a.get("settings") or {}
    cohorts = a.get("cohorts") or {}
    diagnostics = a.get("diagnostics") or {}
    lines: list[str] = []
    lines.append("# Volatility + trend-aware copy-trade exits (2026-12-04)")
    lines.append("")
    lines.append(
        "> **Research comparison, not a verdict.** Not a profitability, "
        "significance, effectiveness or tradeability claim. Fees are **not "
        "available** in the tape and are never assumed zero; every net figure "
        "is `net_pnl_excl_fees_usd`. Cohort B is a "
        f"**{COHORT_B_LABEL}**. No monthly best-pair selection is used; the "
        "fixed-grid ablation is a single representative cell, not a headline."
    )
    lines.append("")
    preregistration = a.get("preregistration") or {}
    lines.append(
        f"- Canonical preregistration: `{preregistration.get('path', 'n/a')}` "
        f"({preregistration.get('hash', 'n/a')})"
    )
    if artifact_bytes is not None:
        lines.append(
            f"- Artifact: `{DEFAULT_OUTPUT.relative_to(ROOT).as_posix()}` "
            f"({int(artifact_bytes):,} bytes, generated and not committed)."
        )
    lines.append(
        "- Every decision uses prints strictly before the signal; levels are "
        "fixed at the entry fill; the volatility percentile uses a trailing "
        "30-day window that ends strictly before the signal's own UTC day."
    )
    lines.append("")
    lines.append("## Design")
    lines.append("")
    volume = settings.get("volatility") or {}
    order_flow_enabled = bool(volume.get("order_flow_enabled"))
    order_flow_note = (
        "the order-flow term is enabled by the registration and evaluated per "
        "signal."
        if order_flow_enabled
        else "the order-flow term is disabled by the registration because the "
        "tape has no bid-ask spread source; it is not evaluated per signal."
    )
    lines.append(
        "- Volatility: horizon "
        f"{volume.get('horizon_seconds', 0)} s, window "
        f"{volume.get('window_seconds', 0)} s, EWMA lambda "
        f"`{volume.get('ewma_lambda')}`, log-odds clamp "
        f"`{volume.get('logit_clamp')}`. Order-flow term "
        f"**{'on' if order_flow_enabled else 'off'}**: {order_flow_note}"
    )
    lines.append(
        "- Tau: "
        f"`{volume.get('tau_source')}`; a missing tau disables the deadline "
        "term and is recorded, never replaced by a nominal duration."
    )
    level = settings.get("adaptive") or {}
    lines.append(
        f"- Levels: stop `{level.get('stop_multiple')}` x sigma, reward:risk "
        f"`{level.get('reward_risk')}`, capped at "
        f"`{level.get('max_stop_fraction')}` x p(1-p), tick "
        f"`{level.get('tick')}`; fixed at entry, no trailing stop, no partial "
        "take. Priority: " + ", ".join(level.get("priority") or []) + "."
    )
    gates = settings.get("gates") or {}
    lines.append(
        f"- Gates (entry only): chase `{gates.get('chase_threshold')}` sigma, "
        f"trend `{gates.get('trend_threshold')}` z, volatility above the "
        f"`{gates.get('vol_percentile')}` percentile of the trailing "
        f"`{gates.get('vol_percentile_window_days')}` days "
        f"(estimator `{gates.get('estimation_window')}`)."
    )
    policy = settings.get("position_policy") or {}
    lines.append(
        f"- Position policy: primary `{policy.get('primary')}`, variant "
        f"`{'/'.join(policy.get('variants') or [])}`, no pyramiding, cap "
        f"`{policy.get('max_concurrent_positions')}` positions."
    )
    sizing = settings.get("sizing") or {}
    lines.append(
        "- Sizing: fixed stake "
        f"${sizing.get('fixed_stake_usd', 0):,.0f}; fixed fraction "
        f"{100.0 * float(sizing.get('fraction', 0)):.2f}% of bankroll; "
        f"risk-to-stop {100.0 * float(sizing.get('risk_fraction', 0)):.2f}% of "
        "bankroll between the signal price and the stop. Bankroll is closed-trade "
        "realised net PnL only."
    )
    cell = settings.get("fixed_grid_cell") or {}
    lines.append(
        f"- Ablations: {', '.join(f'`{name}`' for name in settings.get('ablations', []))}. "
        f"The fixed-grid cell is stop `{cell.get('stop_bps')}` bps / take "
        f"`{cell.get('take_bps')}` bps, `{cell.get('fill_model')}` "
        f"({cell.get('label')})."
    )
    lines.append("")
    lines.append(
        "Skip columns read stop/take/wallet/settlement/unresolved exit counts; "
        "gate skips are counted before any print is consumed."
    )
    lines.append("")

    for cohort_id in ("A", "B"):
        cohort = cohorts.get(cohort_id)
        if not cohort:
            continue
        suffix = f" — {COHORT_B_LABEL}" if cohort.get("hindsight") else ""
        lines.append(f"## Cohort {cohort_id}{suffix}")
        lines.append("")
        lines.append(f"- {cohort.get('label', '')}")
        lines.append(
            f"- Signals: {cohort.get('signals', 0):,} across "
            f"{len(cohort.get('signals_by_decision_month') or {})} decision months."
        )
        features = cohort.get("features") or {}
        tau = features.get("tau_source") or {}
        reasons = features.get("volatility_reason") or {}
        threshold = features.get("vol_threshold") or {}
        lines.append(
            "- Tau source: "
            + ", ".join(f"{name} {int(tau.get(name, 0)):,}" for name in TAU_SOURCES)
            + ". Volatility reason: "
            + ", ".join(
                f"{name} {int(reasons.get(name, 0)):,}" for name in VOLATILITY_REASONS
            )
            + ". Volatility threshold: "
            + ", ".join(
                f"{name} {int(threshold.get(name, 0)):,}"
                for name in ("prior_30_days", "insufficient_prior_days")
            )
            + "."
        )
        lines.append("")
        for delay_block in cohort.get("delays") or []:
            lines.append(f"### Delay `{delay_block.get('delay')}`")
            lines.append("")
            kinds = delay_block.get("wallet_behavior") or {}
            lines.append(
                "- Wallet behavior: "
                + ", ".join(
                    f"{name} {int(kinds.get(name, 0)):,}"
                    for name in (*WALLET_BEHAVIOR_KINDS, "complement_exit_unmodeled", "added_after_first_buy")
                )
                + "."
            )
            lines.append("")
            lines.append(
                "**Full gates (`volatility_chase_trend_regime`, `first_fill_past`)**"
            )
            lines.append("")
            lines.append(
                "| Sizing | Profile | Closed | Gross | Slippage | Net excl fees "
                "| Stop/Take/Wallet/Settle/Unresolved | Gate skips |"
            )
            lines.append("|---|---|---:|---:|---:|---:|---|---|")
            for mode in SIZING_MODES:
                block = _block(delay_block, FULL_GATES, mode, "first_fill_past")
                for profile in PROFILES:
                    totals = block["totals"][profile]
                    lines.append(
                        "| {} | {} | {:,} | {} | {} | {} | {} | {} |".format(
                            mode,
                            profile,
                            int(totals.get("trades_closed") or 0),
                            _money(totals.get("gross_pnl_usd")),
                            _money(totals.get("slippage_cost_usd")),
                            _money(totals.get("net_pnl_excl_fees_usd")),
                            _exit_mix(totals),
                            _skip_rate(block["counters"]),
                        )
                    )
            lines.append("")
            lines.append("**Ablations — Conservative**")
            lines.append("")
            lines.append(
                "| Ablation | Fill model | Sizing | Closed | Gross | Slippage "
                "| Net excl fees | Gate skips |"
            )
            lines.append("|---|---|---|---:|---:|---:|---:|---|")
            for ablation in settings.get("ablations", []):
                fill_model = _main_fill_model(ablation)
                for mode in SIZING_MODES:
                    block = _block(delay_block, ablation, mode, fill_model)
                    totals = block["totals"]["conservative"]
                    lines.append(
                        "| {} | {} | {} | {:,} | {} | {} | {} | {} |".format(
                            ablation,
                            fill_model,
                            mode,
                            int(totals.get("trades_closed") or 0),
                            _money(totals.get("gross_pnl_usd")),
                            _money(totals.get("slippage_cost_usd")),
                            _money(totals.get("net_pnl_excl_fees_usd")),
                            _skip_detail(block["counters"]),
                        )
                    )
            lines.append("")
            lines.append(
                f"**Fill-model sensitivity — `{FULL_GATES}` — Conservative**"
            )
            lines.append("")
            lines.append(
                "| Fill model | Sizing | Closed | Gross | Slippage | Net excl fees |"
            )
            lines.append("|---|---|---:|---:|---:|---:|")
            for fill_model in ("first_fill_past", "trigger_limit"):
                for mode in SIZING_MODES:
                    block = _block(delay_block, FULL_GATES, mode, fill_model)
                    totals = block["totals"]["conservative"]
                    lines.append(
                        "| {} | {} | {:,} | {} | {} | {} |".format(
                            fill_model,
                            mode,
                            int(totals.get("trades_closed") or 0),
                            _money(totals.get("gross_pnl_usd")),
                            _money(totals.get("slippage_cost_usd")),
                            _money(totals.get("net_pnl_excl_fees_usd")),
                        )
                    )
            lines.append("")
    lines.append("## Diagnostics")
    lines.append("")
    lines.append(
        "- Fees: not available; the tape has no fee or rebate column, so every "
        "net figure excludes fees."
    )
    for cohort_id in ("A", "B"):
        entry = diagnostics.get(cohort_id) or {}
        if not entry:
            continue
        tau = entry.get("tau_source") or {}
        reasons = entry.get("volatility_reason") or {}
        lines.append(
            f"- Cohort {cohort_id}: signals {int(entry.get('signals', 0)):,}; tau "
            + ", ".join(f"{name} {int(tau.get(name, 0)):,}" for name in TAU_SOURCES)
            + "; volatility reason "
            + ", ".join(
                f"{name} {int(reasons.get(name, 0)):,}" for name in VOLATILITY_REASONS
            )
            + "."
        )
    lines.append("")
    lines.append("## What this does not say")
    lines.append("")
    lines.append(
        "- It does not say any ablation, sizing mode, fill model or gate is "
        "profitable, significant, effective, working or tradeable."
    )
    lines.append(
        "- Fees are unavailable; every net figure excludes fees. Frictionless "
        "is a labelled upper bound, not a cost estimate."
    )
    lines.append(
        "- `trigger_limit` is a hypothetical resting limit, not a native "
        "prediction-market stop. `first_fill_past` is the marketable-order model."
    )
    lines.append(
        "- MFE/MAE are evaluation-only and never feed a sizing or exit decision."
    )
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append("uv run python scripts/copy_trade_volatility_trend.py")
    lines.append("uv run pytest tests/data/test_copy_trade_volatility_trend.py -q")
    lines.append("scripts/test_domains.sh --domain data")
    lines.append("```")
    lines.append("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    FIXED._atomic_write_text(path, text)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    FIXED._atomic_write_json(path, dict(payload))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--settlement", type=Path, default=DEFAULT_SETTLEMENT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    parser.add_argument(
        "--workers",
        type=int,
        default=WORKERS,
        help="forked delay-level worker processes (default: %(default)s)",
    )
    return parser


def _display_path(path: Path) -> str:
    """A deterministic provenance path: repo-relative, else just the name.

    Absolute worktree and temporary paths must never leak into an artifact: they
    differ per run and would break byte-for-byte reproducibility.
    """

    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


#: Provenance path keys the fixed-grid ``validate_versions`` returns.  Every one
#: is relativised before it enters the artifact, including the tape path.
_PROVENANCE_PATH_KEYS = (
    "event_frame_path",
    "membership_path",
    "panel_path",
    "settlement_path",
    "tape_path",
)


def _relativise_provenance_paths(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``data`` with every recorded dataset path repo-relative."""

    relativised = dict(data)
    for key in _PROVENANCE_PATH_KEYS:
        if key in relativised and relativised[key] is not None:
            relativised[key] = _display_path(Path(relativised[key]))
    return relativised


def load_behavior_frame(
    event_frame: Path, wallets: Sequence[str]
) -> pl.DataFrame:
    """One read of the followed wallets' own rows, plus observed match ends.

    The same usability filter the cohort builder applies to the tape is applied
    here, so the wallet-behavior index and the prepared signal frames agree:
    a known side and symbol, a non-zero notional and a price inside ``(0, 1)``.
    Rows are not deduplicated: a repeated print is real tape evidence.
    """

    columns = [
        "wallet",
        "condition_id",
        "token_symbol",
        "timestamp",
        "side",
        "exec_price",
        "cost_usd",
        "actual_end_utc",
    ]
    return (
        pl.scan_parquet(event_frame)
        .select(columns)
        .filter(pl.col("wallet").is_in(list(wallets)))
        .filter(pl.col("side").is_in(["BUY", "SELL"]))
        .filter(pl.col("token_symbol").is_in(["YES", "NO"]))
        .filter(pl.col("cost_usd").abs() > 0.0)
        .filter((pl.col("exec_price") > 0.0) & (pl.col("exec_price") < 1.0))
        .collect()
    )


def _warnings(cohort_blocks: Mapping[str, Any]) -> list[str]:
    warnings = [
        "fees_usd stays null: the tape has no fee or rebate column",
        "Cohort B is a hindsight set, not a tradeable selector",
        "the fixed-grid ablation is a representative cell, not the monthly-selection headline",
        "unresolved exits are excluded from net, not zeroed",
        "risk_to_stop with wallet_only has no stop and records invalid_risk",
        "order-flow and spread terms stay off: the order-flow term is disabled "
        "by the registration because the tape has no bid-ask spread source; it "
        "is not evaluated per signal.",
        "the volatility percentile uses a trailing 30 days that ends strictly "
        "before the signal's own UTC day",
    ]
    for cohort_id, cohort in cohort_blocks.items():
        for delay_block in cohort["delays"]:
            if int(delay_block["wallet_behavior"].get("sold_before_entry", 0)) == 0:
                warnings.append(
                    f"{cohort_id}/{delay_block['delay']}: no wallet_sold_before_entry skips"
                )
            for mode, sizing_block in delay_block["ablations"]["wallet_only"][
                "sizing"
            ].items():
                counters = sizing_block["fill_models"]["wallet_only"]["counters"]
                signals = int(counters.get("signals", 0))
                if mode == "risk_to_stop" and signals:
                    if int(counters.get("invalid_risk", 0)) != signals:
                        warnings.append(
                            f"{cohort_id}/{delay_block['delay']}: risk_to_stop "
                            "wallet_only did not record invalid_risk for every signal"
                        )
    return warnings


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.note_only:
            artifact = json.loads(args.output.read_text(encoding="utf-8"))
            if artifact.get("schema") != ARTIFACT_SCHEMA:
                raise ValueError(
                    f"artifact schema is {artifact.get('schema')!r}, "
                    f"expected {ARTIFACT_SCHEMA!r}"
                )
            _atomic_write_text(
                args.note,
                render_note(artifact, artifact_bytes=args.output.stat().st_size),
            )
            print(f"copy_trade_volatility_trend: note={args.note}")
            return 0

        spec, digest = load_frozen_registration(args.registration)
        fixed_spec, _fixed_digest = FIXED.load_frozen_registration(
            FIXED.DEFAULT_REGISTRATION
        )
        base_spec, _base_digest = BASE.load_preregistration(BASE_REGISTRATION)
        data = BASE.validate_versions(
            spec=base_spec,
            event_frame=args.event_frame,
            membership_path=args.membership,
            panel_path=args.panel,
            tape_path=Path(config.FOOTBALL_TAPE),
        )
        data = _relativise_provenance_paths(data)
        if args.settlement != Path(config.SETTLEMENT_PATH):
            raise ValueError(
                "settlement path is fixed by backend.config.SETTLEMENT_PATH "
                f"({config.SETTLEMENT_PATH}); got {args.settlement}"
            )
        if not args.settlement.exists():
            raise ValueError(
                f"settlement dataset is missing: {args.settlement}; "
                "see docs/DATA_REGISTER.md"
            )
        sizing = FIXED.sizing_specs(fixed_spec)
        cohorts, data_counts = FIXED.load_cohorts(
            event_frame=args.event_frame,
            membership_path=args.membership,
        )
        wallets = sorted(
            {wallet for cohort in cohorts.values() for wallet in cohort.wallets}
        )
        behavior_frame = load_behavior_frame(args.event_frame, wallets)
        actual_end = actual_end_index(behavior_frame)
        cohort_blocks, diagnostics = run_study(
            cohorts=cohorts,
            spec=spec,
            behavior_frame=behavior_frame,
            actual_end=actual_end,
            sizing=sizing,
            workers=args.workers,
            verbose=True,
        )
        diagnostics = {
            "rows": data_counts,
            "cohorts": diagnostics,
            "fees": "not available: the tape has no fee or rebate column",
            "warnings": _warnings(cohort_blocks),
        }
        artifact = assemble_artifact(
            spec=spec,
            digest=digest,
            data=data,
            settings=build_settings(spec, fixed_spec),
            cohorts=cohort_blocks,
            diagnostics=diagnostics,
        )
        _atomic_write_json(args.output, artifact)
        _atomic_write_text(
            args.note,
            render_note(artifact, artifact_bytes=args.output.stat().st_size),
        )
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_volatility_trend: {error}", file=sys.stderr)
        return 2

    print(
        "copy_trade_volatility_trend: "
        f"artifact={args.output} note={args.note} hash=sha256:{digest}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
