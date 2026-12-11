"""Volatility estimate for a binary contract.

Binary-contract variance is ``p(1-p)``: at 50c the remaining uncertainty is
maximal and at 98c it is nearly spent, so a fixed-percentage stop is the wrong
geometry. :func:`estimate_volatility` decomposes the estimate into

* a realised component measured on the log-odds of the prints,
* a deadline component derived from the time left to expiry (``tau``), and
* an optional order-flow component driven by traded notional.

All inputs are market prints taken **strictly before** the signal; no print at
or after ``signal_ts`` may enter an estimate. A missing ``tau`` or spread is
reported explicitly through ``reason`` and is never invented, defaulted or
interpolated.

The function is pure and deterministic: it reads no clock and draws no random
number, so the same inputs always produce the same estimate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

_PRICE_FLOOR = 1e-6
_PRICE_CEILING = 1.0 - 1e-6


@dataclass(frozen=True)
class VolatilitySpec:
    horizon_seconds: int
    window_seconds: int
    ewma_lambda: float
    order_flow_k: float | None
    use_spread: bool


@dataclass(frozen=True)
class VolatilityEstimate:
    # ``sigma_price``, ``sigma_logit`` and ``realized_component`` are ``None``
    # when fewer than two observations exist (``reason ==
    # "insufficient_history"``): no realised variance was measured, and 0.0
    # would read as a measurement. Every other case carries real floats.
    sigma_price: float | None
    sigma_logit: float | None
    realized_component: float | None
    deadline_component: float
    order_flow_component: float | None
    observations: int
    reason: str | None  # missing_tau | missing_spread | insufficient_history


def _logit(p: float) -> float:
    """Clamp a probability off the logit poles, then take its log-odds."""

    clamped = min(max(p, _PRICE_FLOOR), _PRICE_CEILING)
    return math.log(clamped / (1.0 - clamped))


def _variance_budget(price: float) -> float:
    """``p(1-p)``, floored at zero for a price outside ``[0, 1]``."""

    return max(price * (1.0 - price), 0.0)


def estimate_volatility(
    *,
    times: Sequence[int],
    prices: Sequence[float],
    signal_ts: int,
    price: float,
    tau_seconds: int | None,
    spread: float | None,
    volume_usd: float | None,
    spec: VolatilitySpec,
) -> VolatilityEstimate:
    for index in range(1, len(times)):
        if int(times[index]) < int(times[index - 1]):
            # The collapse below keeps the last print per second and every
            # step assumes increasing time; an unsorted input would silently
            # floor the step, so it is rejected rather than guessed at.
            raise ValueError("times must be nondecreasing")

    window_start = signal_ts - spec.window_seconds
    window = [
        (t, p)
        for t, p in zip(times, prices)
        # Strictly before the signal: a print at ``signal_ts`` is not usable.
        if window_start <= t < signal_ts
    ]
    # The tape prints many trades inside the same second. One second is one
    # observation, keeping the last print of that second, so a same-second pair
    # is not read as a near-zero time step (a ``1e-9``-minute floor inflated the
    # variance by ~1e9). ``observations`` counts collapsed points, not raw
    # prints.
    used: list[tuple[int, float]] = []
    for t, p in window:
        if used and used[-1][0] == t:
            used[-1] = (t, p)
        else:
            used.append((t, p))
    observations = len(used)

    var_per_min = 0.0
    pair_weight = 0.0
    if observations >= 2:
        logits = [_logit(p) for _, p in used]
        last_ts = used[-1][0]
        weighted_sum = 0.0
        for index in range(1, observations):
            prev_ts = used[index - 1][0]
            curr_ts = used[index][0]
            d_logit = logits[index] - logits[index - 1]
            # Collapsed timestamps are distinct whole seconds, so the step is at
            # least 1/60 minute; never floor at a near-zero epsilon.
            dt_min = max((curr_ts - prev_ts) / 60.0, 1.0 / 60.0)
            variance = d_logit * d_logit / dt_min
            weight = spec.ewma_lambda ** ((last_ts - curr_ts) / 60.0)
            weighted_sum += weight * variance
            pair_weight += weight
        if pair_weight > 0.0:
            var_per_min = weighted_sum / pair_weight

    insufficient = observations < 2
    budget = _variance_budget(price)
    sigma_logit: float | None = None
    realized: float | None = None
    if not insufficient:
        sigma_logit = math.sqrt(max(var_per_min, 0.0))
        realized = (
            sigma_logit * math.sqrt(spec.horizon_seconds / 60.0) * budget
        )

    missing_tau = tau_seconds is None or tau_seconds <= 0
    if missing_tau:
        deadline = 0.0
    else:
        deadline = math.sqrt(
            budget
            * min(spec.horizon_seconds, tau_seconds)
            / tau_seconds
        )

    order_flow: float | None = None
    missing_spread = False
    if spec.use_spread:
        if spread is None:
            missing_spread = True
        elif spec.order_flow_k is not None and volume_usd is not None:
            order_flow = math.sqrt(
                spec.order_flow_k
                * math.log1p(max(volume_usd, 0.0))
                * spread**2
                / 4.0
                * spec.horizon_seconds
                / 3600.0
            )

    sigma_price: float | None = None
    if realized is not None:
        sigma_price = math.sqrt(
            realized**2 + deadline**2 + (order_flow or 0.0) ** 2
        )

    if insufficient:
        reason: str | None = "insufficient_history"
    elif missing_tau:
        reason = "missing_tau"
    elif missing_spread:
        reason = "missing_spread"
    else:
        reason = None

    return VolatilityEstimate(
        sigma_price=sigma_price,
        sigma_logit=sigma_logit,
        realized_component=realized,
        deadline_component=deadline,
        order_flow_component=order_flow,
        observations=observations,
        reason=reason,
    )
