"""Point-in-time position sizing for the copy-trade study.

This module is pure: it takes the signal-time entry price, the frozen stop
level, the bankroll from closed trades and the current exposure counters, and
returns a :class:`SizingDecision`. It reads no files, touches no store and never
looks at a future print.

The caps mirror the frozen registration
(``docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json``); the absolute
dollar limits are re-exported from :mod:`backend.data.copy_trade.model` so the
two modules cannot drift.
"""

from __future__ import annotations

import math

from backend.data.copy_trade.model import (
    MARKET_CAP_USD,
    TOKEN_CAP_USD,
    TOTAL_OPEN_COST_CAP_USD,
)
from backend.data.copy_trade.sltp_contracts import (
    SIZING_MODES,
    SizingDecision,
    SizingSpec,
)

__all__ = [
    "MARKET_CAP_USD",
    "TOKEN_CAP_USD",
    "TOTAL_OPEN_COST_CAP_USD",
    "size_position",
]

#: A position at or below this size is not openable.
MIN_SIZE_USD: float = 0.01


def _invalid() -> SizingDecision:
    return SizingDecision(0.0, 0.0, "invalid_risk", None)


def _finite(value: float) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(float(value))


def size_position(
    *,
    entry_price: float,
    stop_price: float | None,
    signal_notional_usd: float,
    bankroll_usd: float,
    open_cost_usd: float,
    token_used_usd: float,
    market_used_usd: float,
    cash_usd: float,
    spec: SizingSpec,
    fraction_override: float | None = None,
) -> SizingDecision:
    """Size one copy trade from signal-time information only.

    The order of operations is fixed: validate the mode, derive the raw size,
    then apply the position-percent, signal-notional and absolute caps in that
    order. A cap that binds below the raw size is reported as ``capped``.

    ``risk_usd`` is the realised loss between the final entry notional and the
    stop, and is only recorded for ``risk_to_stop`` with a valid stop; every
    other mode records ``None``.
    """

    if spec.mode not in SIZING_MODES:
        raise ValueError(f"unknown sizing mode: {spec.mode!r}")

    if not _finite(entry_price) or float(entry_price) <= 0.0:
        return _invalid()

    entry = float(entry_price)

    if fraction_override is not None:
        if not _finite(fraction_override) or float(fraction_override) <= 0.0:
            return _invalid()
        raw = float(fraction_override) * float(bankroll_usd)
    elif spec.mode == "fixed_stake":
        raw = float(spec.fixed_stake_usd)
    elif spec.mode == "fixed_fraction":
        raw = float(spec.fraction) * float(bankroll_usd)
    else:  # risk_to_stop
        if (
            stop_price is None
            or not _finite(stop_price)
            or entry <= float(stop_price)
        ):
            return _invalid()
        stop = float(stop_price)
        shares = float(spec.risk_fraction) * float(bankroll_usd) / (entry - stop)
        raw = shares * entry
        risk_per_share: float | None = entry - stop
    if spec.mode != "risk_to_stop" or fraction_override is not None:
        risk_per_share = None

    pre_cap = raw
    caps: list[float] = [
        float(spec.max_position_fraction) * float(bankroll_usd),
        TOKEN_CAP_USD - float(token_used_usd),
        MARKET_CAP_USD - float(market_used_usd),
        TOTAL_OPEN_COST_CAP_USD - float(open_cost_usd),
        float(cash_usd),
    ]
    if spec.signal_notional_fraction is not None:
        caps.insert(
            1,
            float(spec.signal_notional_fraction) * float(signal_notional_usd),
        )
    capped = False
    for limit in caps:
        if limit < pre_cap:
            raw = min(raw, limit)
            capped = True

    size_usd = max(0.0, float(raw))
    if not math.isfinite(size_usd) or size_usd <= MIN_SIZE_USD:
        zero_risk = 0.0 if risk_per_share is not None else None
        return SizingDecision(0.0, 0.0, "capped", zero_risk)

    shares = size_usd / entry
    risk_usd = shares * risk_per_share if risk_per_share is not None else None

    return SizingDecision(
        size_usd=size_usd,
        shares=shares,
        reason="capped" if capped else "ok",
        risk_usd=risk_usd,
    )
