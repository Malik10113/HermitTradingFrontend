"""Frozen contracts for funded-challenge modelling (C1/C2).

Pure Python; no Nautilus import. Firm rules are external facts: every field
loaded from a firm JSON carries its source URL and read date in ``sources``.
A value of ``None`` means not disclosed (ND); the engine then disables that
rule and the grid must say so. Money is USD, prices are 0-1 probabilities.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping

DrawdownKind = Literal["static", "trailing_eod", "trailing_intraday"]
Breach = Literal["strict", "inclusive"]  # strict: equity < limit; inclusive: equity <= limit
Monitoring = Literal["continuous", "eod"]  # continuous: after every mark/settle; eod: day end only
Mark = Literal["bid", "mid", "last"]  # open-position mark: price - half_spread, price, fill price
Outcome = Literal["pass", "breach_floor", "breach_daily", "timeout"]


@dataclass(frozen=True)
class Sourced:
    """Provenance of one firm-rule field. ``value is None`` means ND."""

    value: Any
    source_url: str | None
    read_date: str | None  # ISO date, UTC
    tier: str | None = None  # 1P / 3P / AFF / IND, as in the research report
    note: str | None = None


@dataclass(frozen=True)
class FirmRules:
    firm: str
    plan: str
    start_balance_usd: float
    target_usd: float  # profit target T above start
    max_drawdown_usd: float  # L
    drawdown_kind: DrawdownKind
    drawdown_lock_at_start: bool  # trailing floor never rises above start
    fee_rate: float  # taker fee: fee_rate * shares * p * (1 - p); engine charges cash at entry (FP: shares on buys)
    challenge_fee_usd: float | None = None
    daily_loss_usd: float | None = None
    max_days: int | None = None
    entry_cap: float | None = None  # max entry price
    entry_floor: float | None = None  # min entry price
    max_shares_per_event: float | None = None
    consistency_best_day_share: float | None = None  # best day / total profit at pass
    # One-off time-limit extension: once at most ``extension_window_days`` days
    # remain, the trader may add ``extension_days`` once, if (when required) the
    # end-of-day equity is at least the starting balance. The engine takes it at
    # the first eligible day end (it is free). None disables it.
    extension_days: int | None = None
    extension_window_days: int | None = None
    extension_requires_breakeven: bool = True
    rules_hash: str | None = None  # sha256 of canonical firm JSON
    sources: Mapping[str, Sourced] = field(default_factory=dict)


@dataclass(frozen=True)
class Conventions:
    """Undisclosed or conflicting conventions; the grid varies these."""

    breach: Breach = "inclusive"
    monitoring: Monitoring = "continuous"
    mark: Mark = "mid"
    fee_multiplier: float = 1.0
    entry_cap_override: float | None = None  # replaces FirmRules.entry_cap when set
