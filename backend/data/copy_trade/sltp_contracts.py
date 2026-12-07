"""Frozen contracts for the copy-trade sizing and stop-loss/take-profit study.

This module is the seam the wave-1 leaves import. It holds only the frozen
constants, the loaded registration and the dataclasses that pass between the
leaves and the engine; it deliberately carries no behaviour.

* :func:`scan_exit` is a pure trigger/priority decision.
* :func:`size_position` is a pure size decision.
* Fill quantities and liquidity are resolved by the engine, never here.

The three leaves — ``sizing.py``, ``exits.py`` and ``selection.py`` — are
implemented by later atoms; this file only fixes the types and the
registration they all read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from backend.data.factors.preregistration import (
    preregistration_hash as _preregistration_hash,
)

__all__ = [
    "REPO_ROOT",
    "REGISTRATION_PATH",
    "SCHEMA",
    "TICK",
    "STOP_BPS_GRID",
    "TAKE_BPS_GRID",
    "SIZING_MODES",
    "FILL_MODELS",
    "WALLET_EXIT_POLICIES",
    "SELECTION_METHODS",
    "PROFILES",
    "MIN_SELECTION_TRADES",
    "SizingSpec",
    "SizingDecision",
    "ExitSpec",
    "ExitDecision",
    "PricePath",
    "Pair",
    "PairMonthly",
    "load_registration",
    "registration_hash",
]

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
REGISTRATION_PATH: Path = (
    REPO_ROOT / "docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json"
)
SCHEMA = "copy_trade_sizing_sltp_preregistration_v1"
TICK = 0.001
STOP_BPS_GRID = (500, 1000, 2000, 3000)
TAKE_BPS_GRID = (500, 1000, 2000, 3000, 5000)
SIZING_MODES = ("fixed_stake", "fixed_fraction", "risk_to_stop")
FILL_MODELS = ("wallet_only", "trigger_limit", "first_fill_past")
#: Stage 4 wallet-exit policies. ``first_sell`` mirrors the first wallet sell,
#: ``reduction_*`` wait for a cumulative same-side reduction of the signal-time
#: position, and ``hold_to_settlement`` ignores wallet sells entirely.
WALLET_EXIT_POLICIES = (
    "first_sell",
    "reduction_full",
    "reduction_proportional",
    "hold_to_settlement",
)
SELECTION_METHODS = ("rolling_1m", "expanding", "full_sample")
PROFILES = ("frictionless", "conservative", "stress")
MIN_SELECTION_TRADES = 10


@dataclass(frozen=True)
class SizingSpec:
    mode: str
    fixed_stake_usd: float = 1000.0
    fraction: float = 0.01
    risk_fraction: float = 0.005
    max_position_fraction: float = 0.05
    signal_notional_fraction: float | None = 0.05


@dataclass(frozen=True)
class SizingDecision:
    size_usd: float
    shares: float
    reason: str | None  # "ok" | "capped" | "invalid_risk"
    risk_usd: float | None


@dataclass(frozen=True)
class ExitSpec:
    stop_bps: int | None
    take_bps: int | None
    fill_model: str  # "wallet_only" | "trigger_limit" | "first_fill_past"
    priority: str = "stop_then_take_then_wallet"
    wallet_exit_policy: str = "first_sell"
    wallet_reduction_threshold: float | None = None

    def __post_init__(self) -> None:
        if self.wallet_exit_policy not in WALLET_EXIT_POLICIES:
            raise ValueError(
                f"unknown wallet exit policy: {self.wallet_exit_policy!r}"
            )
        reduction = self.wallet_exit_policy in (
            "reduction_full",
            "reduction_proportional",
        )
        if reduction:
            threshold = self.wallet_reduction_threshold
            if threshold is None or not (0.0 < float(threshold) <= 1.0):
                raise ValueError(
                    "reduction policies require a threshold in (0, 1]: "
                    f"{self.wallet_reduction_threshold!r}"
                )
        elif self.wallet_reduction_threshold is not None:
            raise ValueError(
                "wallet_reduction_threshold is only valid for reduction policies: "
                f"{self.wallet_exit_policy!r}"
            )


@dataclass(frozen=True)
class ExitDecision:
    kind: str  # stop_loss | take_profit | wallet_sell | settlement | limit_unfilled | unresolved
    trigger_ts: int | None
    trigger_price: float | None
    fill_ts: int | None
    fill_price: float | None
    shares_sold: float  # 0.0 from scan_exit; the engine sets the realized amount
    reason: str | None


@dataclass(frozen=True)
class PricePath:
    times: Sequence[int]  # epoch seconds, ascending
    prices: Sequence[float]  # probability 0..1
    notionals: Sequence[float]  # USD at each print
    start: int = 0  # first index strictly after the entry fill ts


@dataclass(frozen=True)
class Pair:
    stop_bps: int | None
    take_bps: int | None


@dataclass(frozen=True)
class PairMonthly:
    pair: Pair
    month: str  # "YYYY-MM"
    net_usd: float
    closed_trades: int


def load_registration(path: Path | None = None) -> dict[str, Any]:
    """Load the frozen JSON, reject a wrong schema, return the dict."""

    target = REGISTRATION_PATH if path is None else Path(path)
    spec = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError(f"{target}: registration root is not an object")
    schema = spec.get("schema")
    if schema != SCHEMA:
        raise ValueError(
            f"{target}: schema is {schema!r}, expected {SCHEMA!r}"
        )
    return spec


def registration_hash(spec: Mapping[str, Any]) -> str:
    """Delegate to backend.data.factors.preregistration.preregistration_hash."""

    return _preregistration_hash(spec)
