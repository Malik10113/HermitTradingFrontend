"""Shared UTC calendar-month helpers for the copy-trade modules.

Every helper here is copied from a call site it replaces, so existing outputs
are unchanged.  All values are UTC; nothing reads the wall clock.

Two month-start helpers are kept because the call sites they came from differ
on malformed input:

* :func:`month_start_epoch` coerces its argument with ``str()`` and splits on
  the first ``-`` (``entry_filters``).
* :func:`month_start_epoch_strict` requires a ``str`` with exactly one ``-``
  (``sizing_model``).

For every well-formed ``YYYY-MM`` string the two return the same value.
"""

from __future__ import annotations

from datetime import datetime, timezone

import polars as pl

__all__ = [
    "epoch_to_month",
    "epoch_to_month_expr",
    "month_start_epoch",
    "month_start_epoch_strict",
]


def month_start_epoch(month: str) -> int:
    """UTC epoch seconds of the first instant of ``YYYY-MM``."""

    year_text, _, month_text = str(month).partition("-")
    return int(
        datetime(int(year_text), int(month_text), 1, tzinfo=timezone.utc).timestamp()
    )


def month_start_epoch_strict(month: str) -> int:
    """UTC epoch seconds of the first instant of a ``YYYY-MM`` month.

    Raises ``AttributeError`` for a non-string and ``ValueError`` unless the
    string has exactly one ``-``.
    """

    year, number = (int(part) for part in month.split("-"))
    return int(datetime(year, number, 1, tzinfo=timezone.utc).timestamp())


def epoch_to_month(epoch_seconds: int) -> str:
    """UTC calendar month of an epoch-second timestamp, as ``YYYY-MM``."""

    return datetime.fromtimestamp(int(epoch_seconds), tz=timezone.utc).strftime("%Y-%m")


def epoch_to_month_expr(epoch_seconds: pl.Expr) -> pl.Expr:
    """Polars expression: UTC ``YYYY-MM`` label of an integer epoch-seconds expression."""

    return pl.from_epoch(epoch_seconds, time_unit="s").dt.strftime("%Y-%m")
