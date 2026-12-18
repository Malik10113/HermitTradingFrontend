"""Closed forms used as simulator oracles. Bodies owned by atom F1-E1."""

from __future__ import annotations


def zero_edge_ceiling(target_usd: float, max_drawdown_usd: float) -> float:
    """L / (T + L)."""
    return max_drawdown_usd / (target_usd + max_drawdown_usd)


def gamblers_ruin_pass(i: int, n: int, p: float) -> float:
    """P(reach n before 0 | start i), unit steps, up-probability p."""
    if n < 1 or not 0 <= i <= n:
        raise ValueError(f"need 0 <= i <= n and n >= 1; got i={i!r}, n={n!r}")
    if not 0.0 <= p <= 1.0:
        raise ValueError(f"p must be in [0, 1]: {p!r}")
    if i == 0:
        return 0.0
    if i == n:
        return 1.0
    if p == 0.0:
        return 0.0
    if p == 1.0:
        return 1.0
    if p == 0.5:
        return i / n
    q = 1.0 - p
    if p > 0.5:
        r = q / p  # < 1: direct form, no overflow
        return (1.0 - r**i) / (1.0 - r**n)
    s = p / q  # < 1: mirrored form, avoids (q/p)^n overflow for large n
    return (s ** (n - i) - s**n) / (1.0 - s**n)


def taker_fee_usd(shares: float, price: float, fee_rate: float, multiplier: float = 1.0) -> float:
    """fee_rate * multiplier * shares * price * (1 - price)."""
    return fee_rate * multiplier * shares * price * (1 - price)
