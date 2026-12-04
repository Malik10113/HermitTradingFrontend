"""Adaptive stop/take levels for the volatility-aware copy-trade exit.

Levels are fixed at entry and do not move afterwards. The stop distance is
scaled by the probability variance of the contract and bounded by
``c_max * p(1-p)``, so a stop can neither be a hair inside a noisy 50c quote
nor unreachable near 98c. The reward:risk multiple sets the take distance from
the same stop.

``compute_levels`` also reports the entry gates (chase, trend, volatility
regime). Those gates are entry filters: when one rejects the trade the levels
are returned with ``skip_reason`` set instead of being widened or narrowed.
A gate is never folded into the stop multiple.

The body is implemented by a later atom; this module only fixes the public
signature every consumer imports.
"""

from __future__ import annotations

from dataclasses import dataclass

from .volatility import VolatilityEstimate


@dataclass(frozen=True)
class AdaptiveSpec:
    stop_multiple: float
    reward_risk: float
    max_stop_fraction: float
    chase_threshold: float
    trend_threshold: float
    vol_percentile: float | None


@dataclass(frozen=True)
class AdaptiveLevels:
    stop_price: float
    take_price: float
    stop_distance: float
    take_distance: float
    sigma_price: float
    trend_z: float
    chase_z: float
    skip_reason: str | None  # chase | trend | vol_regime | invalid_levels


def compute_levels(
    *,
    entry_price: float,
    estimate: VolatilityEstimate,
    trend_z: float,
    chase_z: float,
    spec: AdaptiveSpec,
) -> AdaptiveLevels:
    raise NotImplementedError
