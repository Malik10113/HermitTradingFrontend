"""Volatility estimate for a binary contract, frozen as a contract only.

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

The body is implemented by a later atom; this module only fixes the public
signature every consumer imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class VolatilitySpec:
    horizon_seconds: int
    window_seconds: int
    ewma_lambda: float
    order_flow_k: float | None
    use_spread: bool


@dataclass(frozen=True)
class VolatilityEstimate:
    sigma_price: float
    sigma_logit: float
    realized_component: float
    deadline_component: float
    order_flow_component: float | None
    observations: int
    reason: str | None  # missing_tau | missing_spread | insufficient_history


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
    raise NotImplementedError
