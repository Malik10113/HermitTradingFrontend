"""Entry-quality attribution helpers for the copy-trade study (skeleton).

This module holds the pure, deterministic feature and aggregation helpers used by
``scripts/copy_trade_entry_attribution.py``.  Nothing here reads the tape, a
clock, or a database; callers pass plain rows and values.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

LOGIT_CLAMP = 1e-6
DECILE_COUNT = 10
#: Copy-entry probability buckets frozen in the registration.
PRICE_BUCKET_EDGES: tuple[float, ...] = (0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0)
RESOLVED_EXIT_KINDS: tuple[str, ...] = ("settlement", "wallet_sell")


def logit(price: float, *, clamp: float = LOGIT_CLAMP) -> float:
    """Natural log-odds of a probability in ``(0, 1)``, clamped away from 0/1."""

    raise NotImplementedError("attribution.logit")


def logit_change(entry_price: float, signal_price: float) -> float | None:
    """``logit(entry) - logit(signal)``; positive means a worse buy price.

    Returns ``None`` when either price is outside ``(0, 1)``.
    """

    raise NotImplementedError("attribution.logit_change")


def price_deterioration_bps(entry_price: float, signal_price: float) -> float | None:
    """Signed move from the wallet's signal price to the copy entry, in bps."""

    raise NotImplementedError("attribution.price_deterioration_bps")


def price_bucket(
    price: float, *, edges: Sequence[float] = PRICE_BUCKET_EDGES
) -> str:
    """Pre-registered entry-probability bucket label, or ``"unknown"``."""

    raise NotImplementedError("attribution.price_bucket")


def rank_deciles(values: Sequence[float]) -> list[int]:
    """Deterministic rank deciles in ``1..10`` for finite, non-null values.

    Ties are broken by original position so the assignment is reproducible.
    The lowest decile is ``1``.
    """

    raise NotImplementedError("attribution.rank_deciles")


def summarise_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate one attribution row group.

    Canonical ``exit_kind`` values are ``settlement``, ``wallet_sell`` and
    ``unresolved``.  Unresolved rows are counted, never zeroed into PnL.
    """

    raise NotImplementedError("attribution.summarise_rows")


def group_by(
    rows: Sequence[Mapping[str, Any]],
    *,
    key: str,
    order: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Group rows by ``row[key]`` (string) and attach :func:`summarise_rows`."""

    raise NotImplementedError("attribution.group_by")
