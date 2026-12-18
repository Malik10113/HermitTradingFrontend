"""Closed forms used as simulator oracles. Bodies owned by atom F1-E1."""

from __future__ import annotations


def zero_edge_ceiling(target_usd: float, max_drawdown_usd: float) -> float:
    """L / (T + L)."""
    raise NotImplementedError


def gamblers_ruin_pass(i: int, n: int, p: float) -> float:
    """P(reach n before 0 | start i), unit steps, up-probability p."""
    raise NotImplementedError


def taker_fee_usd(shares: float, price: float, fee_rate: float, multiplier: float = 1.0) -> float:
    """fee_rate * multiplier * shares * price * (1 - price)."""
    raise NotImplementedError
