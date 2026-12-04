"""Entry-quality attribution helpers for the copy-trade study.

This module holds the pure, deterministic feature and aggregation helpers used by
``scripts/copy_trade_entry_attribution.py``.  Nothing here reads the tape, a
clock, or a database; callers pass plain rows and values.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

LOGIT_CLAMP = 1e-6
DECILE_COUNT = 10
#: Copy-entry probability buckets frozen in the registration.
PRICE_BUCKET_EDGES: tuple[float, ...] = (0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0)
RESOLVED_EXIT_KINDS: tuple[str, ...] = ("settlement", "wallet_sell")

_EXIT_KINDS: frozenset[str] = frozenset((*RESOLVED_EXIT_KINDS, "unresolved"))


def _require_finite(value: float, *, name: str) -> float:
    """Return ``value`` as a float, or raise when it is not finite."""

    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


def logit(price: float, *, clamp: float = LOGIT_CLAMP) -> float:
    """Natural log-odds of a probability in ``(0, 1)``, clamped away from 0/1."""

    if not (0.0 < clamp < 0.5):
        raise ValueError(f"clamp must lie in (0, 0.5), got {clamp!r}")
    number = _require_finite(price, name="price")
    bounded = min(max(number, clamp), 1.0 - clamp)
    return math.log(bounded / (1.0 - bounded))


def logit_change(entry_price: float, signal_price: float) -> float | None:
    """``logit(entry) - logit(signal)``; positive means a worse buy price.

    Returns ``None`` when either price is outside ``(0, 1)``.
    """

    entry = float(entry_price)
    signal = float(signal_price)
    if not (math.isfinite(entry) and math.isfinite(signal)):
        return None
    if not (0.0 < entry < 1.0 and 0.0 < signal < 1.0):
        return None
    return logit(entry) - logit(signal)


def price_deterioration_bps(entry_price: float, signal_price: float) -> float | None:
    """Signed move from the wallet's signal price to the copy entry, in bps."""

    entry = float(entry_price)
    signal = float(signal_price)
    if not (math.isfinite(entry) and math.isfinite(signal)):
        return None
    if signal <= 0.0:
        return None
    return 10_000.0 * (entry - signal) / signal


def price_bucket(
    price: float, *, edges: Sequence[float] = PRICE_BUCKET_EDGES
) -> str:
    """Pre-registered entry-probability bucket label, or ``"unknown"``."""

    if len(edges) < 2:
        return "unknown"
    number = float(price)
    if not math.isfinite(number):
        return "unknown"
    lo_edge = float(edges[0])
    hi_edge = float(edges[-1])
    if number < lo_edge or number > hi_edge:
        return "unknown"
    for index in range(len(edges) - 1):
        lo = float(edges[index])
        hi = float(edges[index + 1])
        is_last = index == len(edges) - 2
        if (lo <= number < hi) or (is_last and number == hi):
            return f"{lo:.2f}-{hi:.2f}"
    return "unknown"


def rank_deciles(values: Sequence[float]) -> list[int]:
    """Deterministic rank deciles in ``1..10`` for finite, non-null values.

    Ties are broken by original position so the assignment is reproducible.
    The lowest decile is ``1``.
    """

    numbers: list[float] = []
    for value in values:
        numbers.append(_require_finite(value, name="value"))
    n = len(numbers)
    if n == 0:
        return []
    ranked = sorted(range(n), key=lambda index: (numbers[index], index))
    deciles = [0] * n
    for rank, index in enumerate(ranked):
        deciles[index] = min(DECILE_COUNT, rank * DECILE_COUNT // n + 1)
    return deciles


def _optional_float(value: Any, *, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number


def summarise_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate one attribution row group.

    Canonical ``exit_kind`` values are ``settlement``, ``wallet_sell`` and
    ``unresolved``.  Unresolved rows are counted, never zeroed into PnL.
    """

    settlement_n = 0
    settlement_net_usd = 0.0
    wallet_sell_n = 0
    wallet_sell_net_usd = 0.0
    unresolved_n = 0
    resolved_wins = 0
    resolved_n = 0
    holdings: list[float] = []

    for row in rows:
        exit_kind = row.get("exit_kind")
        if exit_kind is None:
            exit_kind = "unresolved"
        if not isinstance(exit_kind, str) or exit_kind not in _EXIT_KINDS:
            raise ValueError(
                "exit_kind must be one of "
                f"{sorted(_EXIT_KINDS)}, got {exit_kind!r}"
            )

        holding = _optional_float(row.get("holding_seconds"), name="holding_seconds")
        if holding is not None:
            holdings.append(holding)

        if exit_kind == "unresolved":
            unresolved_n += 1
            continue

        net = _optional_float(
            row.get("net_pnl_excl_fees_usd"), name="net_pnl_excl_fees_usd"
        )
        if net is None:
            raise ValueError(
                f"net_pnl_excl_fees_usd is required for exit_kind={exit_kind!r}"
            )
        resolved_n += 1
        if net > 0.0:
            resolved_wins += 1
        if exit_kind == "settlement":
            settlement_n += 1
            settlement_net_usd += net
        else:
            wallet_sell_n += 1
            wallet_sell_net_usd += net

    return {
        "n": len(rows),
        "settlement_n": settlement_n,
        "settlement_net_usd": settlement_net_usd,
        "wallet_sell_n": wallet_sell_n,
        "wallet_sell_net_usd": wallet_sell_net_usd,
        "unresolved_n": unresolved_n,
        "total_net_usd": settlement_net_usd + wallet_sell_net_usd,
        "win_rate": (resolved_wins / resolved_n) if resolved_n else None,
        "mean_holding_seconds": (
            sum(holdings) / len(holdings) if holdings else None
        ),
    }


def group_by(
    rows: Sequence[Mapping[str, Any]],
    *,
    key: str,
    order: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Group rows by ``row[key]`` (string) and attach :func:`summarise_rows`."""

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        value = row.get(key)
        label = "unknown" if value is None else str(value)
        groups.setdefault(label, []).append(row)

    if order is None:
        keys = sorted(groups)
    else:
        preferred = [str(item) for item in order]
        seen = set(preferred)
        keys = [item for item in preferred if item in groups]
        keys.extend(sorted(item for item in groups if item not in seen))

    result: list[dict[str, Any]] = []
    for label in keys:
        entry: dict[str, Any] = {key: label}
        entry.update(summarise_rows(groups[label]))
        result.append(entry)
    return result
