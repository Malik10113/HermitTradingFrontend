"""Pinned outputs for the shared UTC month helpers in ``copy_trade.months``.

Literal epoch values are cross-checked against ``datetime`` when written.
Synthetic inputs only: no panel, no ``var/`` writes, no network, no wall clock.
"""

from __future__ import annotations

import polars as pl
import pytest

from backend.data.copy_trade import months
from backend.data.copy_trade import entry_filters, sizing_model

# (YYYY-MM, UTC epoch seconds of its first instant)
MONTH_STARTS = [
    ("1970-01", 0),
    ("2024-02", 1706745600),
    ("2024-03", 1709251200),  # leap February is 29 days
    ("2025-12", 1764547200),
    ("2026-01", 1767225600),  # Dec -> Jan rollover
]


@pytest.mark.parametrize(("month", "start_s"), MONTH_STARTS)
def test_month_start_epoch_pins_first_instant(month: str, start_s: int) -> None:
    assert months.month_start_epoch(month) == start_s
    assert months.month_start_epoch_strict(month) == start_s


@pytest.mark.parametrize(
    ("epoch_s", "label"),
    [
        (0, "1970-01"),
        (1764547199, "2025-11"),  # last second of November
        (1764547200, "2025-12"),  # first second of December
        (1767225599, "2025-12"),  # last second of December
        (1767225600, "2026-01"),  # first second of January
    ],
)
def test_epoch_to_month_pins_boundaries(epoch_s: int, label: str) -> None:
    assert months.epoch_to_month(epoch_s) == label


@pytest.mark.parametrize(("month", "start_s"), MONTH_STARTS)
def test_epoch_round_trips_through_month_start(month: str, start_s: int) -> None:
    assert months.epoch_to_month(start_s) == month
    assert months.epoch_to_month(start_s - 1) != month


def test_both_start_helpers_agree_on_well_formed_months() -> None:
    for year in (1999, 2000, 2024, 2026):
        for number in range(1, 13):
            month = f"{year}-{number:02d}"
            assert months.month_start_epoch(month) == months.month_start_epoch_strict(
                month
            )


def test_strict_start_rejects_non_string_and_extra_separator() -> None:
    with pytest.raises(AttributeError):
        months.month_start_epoch_strict(202601)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        months.month_start_epoch_strict("2026-01-05")


def test_lenient_start_rejects_missing_separator() -> None:
    assert months.month_start_epoch("2026-01") == 1767225600
    with pytest.raises(ValueError):
        months.month_start_epoch("2026")


def test_epoch_to_month_expr_labels_polars_column_with_nulls() -> None:
    frame = pl.DataFrame(
        {"timestamp": [1764547199, 1764547200, 1767225599, 1767225600, None]},
        schema={"timestamp": pl.Int64},
    )
    labelled = frame.select(
        months.epoch_to_month_expr(pl.col("timestamp")).alias("month")
    )
    assert labelled["month"].to_list() == [
        "2025-11",
        "2025-12",
        "2025-12",
        "2026-01",
        None,
    ]


def test_epoch_to_month_expr_matches_python_label() -> None:
    stamps = [start_s + offset for _, start_s in MONTH_STARTS for offset in (0, 86_399)]
    frame = pl.DataFrame({"timestamp": stamps}, schema={"timestamp": pl.Int64})
    via_expr = frame.select(
        months.epoch_to_month_expr(pl.col("timestamp")).alias("month")
    )["month"].to_list()
    assert via_expr == [months.epoch_to_month(s) for s in stamps]


def test_private_aliases_still_resolve_to_shared_helpers() -> None:
    assert entry_filters._month_start_s("2026-01") == 1767225600
    assert sizing_model._month_start_s("2026-01") == 1767225600
    with pytest.raises(AttributeError):
        sizing_model._month_start_s(202601)  # type: ignore[arg-type]
