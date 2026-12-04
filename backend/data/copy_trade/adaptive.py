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

The function is pure: it reads no clock, no settlement and no future print, and
every returned level is a finite probability inside ``[TICK, 1 - TICK]``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .volatility import VolatilityEstimate

TICK = 0.001

_LEVEL_FLOOR = TICK
_LEVEL_CEILING = 1.0 - TICK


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


def _clamp(value: float, low: float, high: float) -> float:
    return min(max(value, low), high)


def compute_levels(
    *,
    entry_price: float,
    estimate: VolatilityEstimate,
    trend_z: float,
    chase_z: float,
    spec: AdaptiveSpec,
) -> AdaptiveLevels:
    p = entry_price
    sigma = estimate.sigma_price
    budget = p * (1.0 - p) if math.isfinite(p) else 0.0
    raw_stop = spec.stop_multiple * sigma
    d_stop = min(max(raw_stop, TICK), spec.max_stop_fraction * budget)
    invalid = (
        not math.isfinite(p)
        or not math.isfinite(sigma)
        or budget <= 0.0
        or sigma <= 0.0
        or not math.isfinite(d_stop)
        or d_stop <= 0.0
    )

    if invalid:
        # Unusable estimate: report it through ``skip_reason`` but still
        # return a finite, strictly positive bracket.
        d_stop = TICK
        d_take = TICK
    else:
        d_take = spec.reward_risk * d_stop

    # Keep the bracket inside the tradable range even at extreme entries.
    geometry_p = p if math.isfinite(p) else 0.5
    geometry_p = _clamp(geometry_p, 2.0 * TICK, 1.0 - 2.0 * TICK)
    stop_price = _clamp(geometry_p - d_stop, _LEVEL_FLOOR, _LEVEL_CEILING)
    take_price = _clamp(geometry_p + d_take, _LEVEL_FLOOR, _LEVEL_CEILING)
    stop_distance = geometry_p - stop_price
    take_distance = take_price - geometry_p

    if stop_distance <= 0.0 or take_distance <= 0.0:
        # The clamps collapsed a bracket; fall back to the minimal geometry.
        invalid = True
        stop_price = _clamp(
            geometry_p - TICK, _LEVEL_FLOOR, _LEVEL_CEILING
        )
        take_price = _clamp(
            geometry_p + TICK, _LEVEL_FLOOR, _LEVEL_CEILING
        )
        stop_distance = geometry_p - stop_price
        take_distance = take_price - geometry_p

    skip_reason: str | None = None
    if chase_z > spec.chase_threshold:
        skip_reason = "chase"
    elif trend_z < spec.trend_threshold:
        skip_reason = "trend"
    elif (
        spec.vol_percentile is not None
        and sigma > spec.vol_percentile
    ):
        skip_reason = "vol_regime"
    elif invalid:
        skip_reason = "invalid_levels"

    return AdaptiveLevels(
        stop_price=stop_price,
        take_price=take_price,
        stop_distance=stop_distance,
        take_distance=take_distance,
        sigma_price=sigma,
        trend_z=trend_z,
        chase_z=chase_z,
        skip_reason=skip_reason,
    )
