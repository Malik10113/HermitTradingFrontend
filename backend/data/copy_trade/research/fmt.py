"""Number formatting for research notes and report tables.

Only the variants whose output is identical across scripts live here. The
sentinel-, precision- and percent-convention variants stay in their scripts.
"""

from __future__ import annotations

from typing import Any


def fmt_number(value: Any, digits: int = 3) -> str:
    """Grouped fixed-point number; ``None`` renders as ``not available``."""

    if value is None:
        return "not available"
    return f"{float(value):,.{digits}f}"


def usd_or_na(value: Any) -> str:
    """Two-decimal grouped number; ``None`` renders as ``n/a``."""

    if value is None:
        return "n/a"
    return f"{float(value):,.2f}"


def pct_feasibility(value: Any) -> str:
    """Fraction shown as a two-decimal percentage (``0.5`` -> ``50.00%``)."""

    if value is None:
        return "n/a"
    return f"{100.0 * float(value):.2f}%"
