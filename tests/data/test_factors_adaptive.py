"""Unit tests for the adaptive-``q`` path core.

All data here is plain Python dictionaries; no tape, Parquet, fixture catalog or
``var/`` directory is touched.  The tests pin the frozen contract from the
experiment-B handoff: the warm-up gate, the closed-history gate, gap-aware
availability, strict no-lookahead, smallest-``q`` tie-break, null skipping,
chronological history and summary parity with the shared statistics helpers.
"""

from __future__ import annotations

import math
import statistics

import pytest

from backend.data.factors.adaptive import (
    DEFAULT_Q_GRID,
    choose_q_path,
    summarise_adaptive,
)
from backend.data.factors.walkforward_stats import (
    newey_west_paired_t,
    paired_mde_pp,
    paired_power,
)

MONTHS: tuple[str, ...] = tuple(f"2025-{month:02d}" for month in range(1, 13))


def _previous_month(index: int) -> str:
    return MONTHS[index - 1]


def _closed_previous_month(months: tuple[str, ...]) -> dict[str, str]:
    """Every month's window closes at the end of the month before it."""

    result: dict[str, str] = {}
    previous = months[0]
    year, month = (int(part) for part in previous.split("-"))
    month -= 1
    if month == 0:
        year -= 1
        month = 12
    previous = f"{year:04d}-{month:02d}"
    for month_label in months:
        result[month_label] = previous
        previous = month_label
    return result


def _flat_differences(
    months: tuple[str, ...],
    q_grid: tuple[float, ...],
    value: float = 0.0,
) -> dict[float, dict[str, float]]:
    return {q: {month: value for month in months} for q in q_grid}


def test_default_q_grid_is_frozen():
    assert DEFAULT_Q_GRID == (0.05, 0.10, 0.20)


def test_warmup_gate_emits_from_first_eligible_position():
    path = choose_q_path(
        _flat_differences(MONTHS, DEFAULT_Q_GRID),
        MONTHS,
        DEFAULT_Q_GRID,
        warmup_months=3,
        min_closed_months=0,
        window_end_by_month=_closed_previous_month(MONTHS),
    )
    assert [entry["month"] for entry in path] == list(MONTHS[3:])
    assert path[0] == {
        "month": "2025-04",
        "q": 0.05,
        "n_closed": 3,
        "history": ["2025-01", "2025-02", "2025-03"],
    }


def test_min_closed_months_gate_delays_first_selection():
    path = choose_q_path(
        _flat_differences(MONTHS, DEFAULT_Q_GRID),
        MONTHS,
        DEFAULT_Q_GRID,
        warmup_months=0,
        min_closed_months=4,
        window_end_by_month=_closed_previous_month(MONTHS),
    )
    assert path[0]["month"] == "2025-05"
    assert path[0]["n_closed"] == 4
    assert all(entry["n_closed"] >= 4 for entry in path)


def test_gap_month_window_enters_history_when_it_closes():
    months = MONTHS[:10]
    window_ends = _closed_previous_month(months)
    # The May window is gap-aware: it closes at the end of August.
    window_ends["2025-05"] = "2025-08"

    path = choose_q_path(
        _flat_differences(months, DEFAULT_Q_GRID),
        months,
        DEFAULT_Q_GRID,
        warmup_months=0,
        min_closed_months=0,
        window_end_by_month=window_ends,
    )
    by_month = {entry["month"]: entry for entry in path}

    # August decision: May's window ends in August, not strictly before it.
    assert "2025-05" not in by_month["2025-08"]["history"]
    # September decision: August window end (2025-08) is strictly earlier.
    assert "2025-05" in by_month["2025-09"]["history"]
    assert by_month["2025-09"]["n_closed"] == 8
    assert by_month["2025-09"]["history"] == list(months[:8])


def test_history_is_chronological_and_months_ascend():
    path = choose_q_path(
        _flat_differences(MONTHS, DEFAULT_Q_GRID),
        MONTHS,
        DEFAULT_Q_GRID,
        warmup_months=2,
        min_closed_months=2,
        window_end_by_month=_closed_previous_month(MONTHS),
    )
    emitted = [entry["month"] for entry in path]
    assert emitted == sorted(emitted)
    for entry in path:
        assert entry["history"] == sorted(entry["history"])
        assert entry["history"][-1] < entry["month"]


@pytest.mark.parametrize(
    ("q_grid", "expected"),
    [
        ((0.05, 0.10, 0.20), 0.05),
        ((0.20, 0.10, 0.05), 0.05),
        ((0.20, 0.05, 0.10), 0.05),
    ],
)
def test_ties_break_to_the_smallest_q_regardless_of_grid_order(q_grid, expected):
    path = choose_q_path(
        _flat_differences(MONTHS, q_grid, value=0.01),
        MONTHS,
        q_grid,
        warmup_months=0,
        min_closed_months=2,
        window_end_by_month=_closed_previous_month(MONTHS),
    )
    assert {entry["q"] for entry in path} == {expected}


def test_argmax_picks_the_best_mean_not_the_last():
    q_grid = (0.05, 0.10, 0.20)
    differences = _flat_differences(MONTHS, q_grid, value=0.0)
    for month in MONTHS[:6]:
        differences[0.10][month] = 0.02
    differences[0.20]["2025-01"] = 0.03  # one higher month, lower mean

    path = choose_q_path(
        differences,
        MONTHS,
        q_grid,
        warmup_months=0,
        min_closed_months=3,
        window_end_by_month=_closed_previous_month(MONTHS),
    )
    assert path[0]["month"] == "2025-04"
    assert path[0]["q"] == 0.10


def test_null_and_non_finite_differences_are_skipped_not_zeroed():
    q_grid = (0.05, 0.10, 0.20)
    differences = _flat_differences(MONTHS, q_grid, value=0.0)
    differences[0.20]["2025-02"] = None
    differences[0.10]["2025-03"] = math.nan

    path = choose_q_path(
        differences,
        MONTHS,
        q_grid,
        warmup_months=0,
        min_closed_months=0,
        window_end_by_month=_closed_previous_month(MONTHS),
    )
    by_month = {entry["month"]: entry for entry in path}
    assert by_month["2025-04"]["history"] == ["2025-01"]
    assert by_month["2025-04"]["n_closed"] == 1
    assert "2025-02" not in by_month["2025-04"]["history"]
    assert "2025-03" not in by_month["2025-04"]["history"]
    assert by_month["2025-05"]["history"] == ["2025-01", "2025-04"]


def test_missing_window_end_is_not_history():
    months = MONTHS[:8]
    window_ends = _closed_previous_month(months)
    del window_ends["2025-03"]

    path = choose_q_path(
        _flat_differences(months, DEFAULT_Q_GRID),
        months,
        DEFAULT_Q_GRID,
        warmup_months=0,
        min_closed_months=0,
        window_end_by_month=window_ends,
    )
    assert all("2025-03" not in entry["history"] for entry in path)


def test_no_lookahead_future_values_and_unclosed_window_do_not_change_past():
    months = MONTHS[:10]
    window_ends = _closed_previous_month(months)
    window_ends["2025-08"] = "2025-09"  # not closed until after September

    base = choose_q_path(
        _flat_differences(months, DEFAULT_Q_GRID),
        months,
        DEFAULT_Q_GRID,
        warmup_months=0,
        min_closed_months=2,
        window_end_by_month=window_ends,
    )

    perturbed_differences = _flat_differences(months, DEFAULT_Q_GRID)
    for q in DEFAULT_Q_GRID:
        for month in months[5:]:
            perturbed_differences[q][month] = 0.25 * (q * 100.0 + len(month))
    perturbed_window_ends = dict(window_ends)
    perturbed_window_ends["2025-08"] = "2099-01"

    perturbed = choose_q_path(
        perturbed_differences,
        months,
        DEFAULT_Q_GRID,
        warmup_months=0,
        min_closed_months=2,
        window_end_by_month=perturbed_window_ends,
    )

    cutoff = "2025-06"
    assert [entry for entry in base if entry["month"] <= cutoff] == [
        entry for entry in perturbed if entry["month"] <= cutoff
    ]


@pytest.mark.parametrize(
    "panel_months",
    [
        ("2025-01", "2025-01"),
        ("2025-03", "2025-02"),
        ("2025-01", "2025-1"),
        ("2025-13", "2025-14"),
    ],
)
def test_invalid_panel_months_raise(panel_months):
    with pytest.raises(ValueError, match="panel_months"):
        choose_q_path(
            {},
            panel_months,
            DEFAULT_Q_GRID,
            warmup_months=0,
            min_closed_months=0,
            window_end_by_month={},
        )


@pytest.mark.parametrize(
    "q_grid",
    [
        (),
        (0.05, 0.05),
        (0.0,),
        (1.5,),
        (math.nan,),
        (0.1, math.inf),
        (-0.1,),
    ],
)
def test_invalid_q_grid_raises(q_grid):
    with pytest.raises(ValueError, match="q_grid"):
        choose_q_path(
            {},
            MONTHS,
            q_grid,
            warmup_months=0,
            min_closed_months=0,
            window_end_by_month={},
        )


@pytest.mark.parametrize(
    ("warmup_months", "min_closed_months"),
    [(-1, 0), (0, -1), (1.5, 0), (0, None), (True, 0)],
)
def test_invalid_gates_raise(warmup_months, min_closed_months):
    with pytest.raises(ValueError):
        choose_q_path(
            {},
            MONTHS,
            DEFAULT_Q_GRID,
            warmup_months=warmup_months,
            min_closed_months=min_closed_months,
            window_end_by_month={},
        )


def test_q_grid_key_outside_grid_raises():
    with pytest.raises(ValueError, match="monthly_by_q"):
        choose_q_path(
            {0.30: {}},
            MONTHS,
            DEFAULT_Q_GRID,
            warmup_months=0,
            min_closed_months=0,
            window_end_by_month={},
        )


def test_path_is_deterministic():
    differences = _flat_differences(MONTHS, DEFAULT_Q_GRID)
    kwargs = {
        "warmup_months": 2,
        "min_closed_months": 2,
        "window_end_by_month": _closed_previous_month(MONTHS),
    }
    first = choose_q_path(differences, MONTHS, DEFAULT_Q_GRID, **kwargs)
    second = choose_q_path(differences, MONTHS, DEFAULT_Q_GRID, **kwargs)
    assert first == second


SAMPLE: tuple[float, ...] = (
    0.012,
    -0.004,
    0.020,
    0.005,
    -0.010,
    0.007,
    0.003,
    -0.002,
)


def test_summary_parity_with_shared_helpers():
    result = summarise_adaptive(SAMPLE, alpha=0.05)

    n = len(SAMPLE)
    mean = math.fsum(SAMPLE) / n
    sd = statistics.stdev(SAMPLE)

    assert result["n_months"] == n
    assert result["mean_diff_pp"] == pytest.approx(100.0 * mean)
    assert result["sd_diff_pp"] == pytest.approx(100.0 * sd)
    assert result["t_stat"] == newey_west_paired_t(SAMPLE, lag=1)["t_stat"]
    assert result["power"] == pytest.approx(
        paired_power(mean, sd, n, alpha=0.05), rel=0.0, abs=1e-15
    )
    assert result["mde_pp"] == pytest.approx(
        paired_mde_pp(mean, sd, n, alpha=0.05), rel=0.0, abs=1e-12
    )


@pytest.mark.parametrize(
    ("diffs", "expected_n"),
    [((), 0), ((0.01,), 1), ((math.nan,), 0), ((0.01, math.nan), 1)],
)
def test_summary_returns_none_stats_below_two_finite_values(diffs, expected_n):
    result = summarise_adaptive(diffs)
    assert set(result) == {
        "n_months",
        "mean_diff_pp",
        "sd_diff_pp",
        "t_stat",
        "power",
        "mde_pp",
    }
    assert result["n_months"] == expected_n
    for key in (
        "mean_diff_pp",
        "sd_diff_pp",
        "t_stat",
        "power",
        "mde_pp",
    ):
        assert result[key] is None


def test_summary_ignores_non_finite_values_and_has_no_nan():
    clean = summarise_adaptive(SAMPLE)
    dirty = summarise_adaptive((*SAMPLE, math.nan, math.inf))
    assert dirty == clean
    assert all(
        value is None or math.isfinite(value)
        for value in dirty.values()
        if isinstance(value, float)
    )


def test_summary_degenerate_sample_has_null_spread_and_power():
    result = summarise_adaptive((0.01, 0.01, 0.01))
    assert result["n_months"] == 3
    assert result["mean_diff_pp"] == pytest.approx(1.0)
    assert result["sd_diff_pp"] == pytest.approx(0.0)
    assert result["t_stat"] is None
    assert result["power"] is None
    assert result["mde_pp"] is None


@pytest.mark.parametrize("alpha", [0.0, 1.0, -0.05, 1.5, math.nan])
def test_summary_rejects_invalid_alpha(alpha):
    with pytest.raises(ValueError, match="alpha"):
        summarise_adaptive(SAMPLE, alpha=alpha)
