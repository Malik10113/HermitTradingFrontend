"""Unit tests for the consistency-first selector core.

Every frame is plain Python / Polars data built in the test.  No tape, Parquet,
fixture catalog or ``var/`` directory is touched, and no test imports the
forward engine.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from backend.data.factors.consistency import (
    BASELINE_COHORT,
    DEFAULT_MIN_ACTIVE_MONTHS,
    DEFAULT_MIN_POSITIVE_SHARE,
    DEFAULT_RANDOM_SEED,
    EVALUATION_MONTHS,
    PRIMARY_SCORE,
    add_membership_column,
    build_consistency_table,
    concentration,
    consistency_statistics,
    monthly_metrics,
    placebo_summary,
    select_consistency_members,
    summarise_differences,
)


def _returns(rows: list[tuple[str, str, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [wallet for wallet, _, _ in rows],
            "month": [month for _, month, _ in rows],
            "roi": [roi for _, _, roi in rows],
        }
    )


def _table(rows: list[dict]) -> pl.DataFrame:
    columns = {
        "month": pl.Utf8,
        "wallet": pl.Utf8,
        "active_months": pl.Int64,
        "positive_months": pl.Int64,
        "positive_share": pl.Float64,
        "median_monthly_roi": pl.Float64,
        "mean_monthly_roi": pl.Float64,
        "sd_monthly_roi": pl.Float64,
        "downside_deviation": pl.Float64,
        "consistency_score": pl.Float64,
        "mean_minus_half_sd": pl.Float64,
    }
    return pl.DataFrame(rows, schema=columns)


def test_score_arithmetic_on_hand_computed_fixture():
    returns = _returns(
        [
            ("a", "2024-10", 0.10),
            ("a", "2024-11", -0.05),
            ("a", "2024-12", 0.20),
            ("a", "2025-01", 0.15),
        ]
    )
    stats = consistency_statistics(returns, through_month="2025-01")
    row = stats.row(0, named=True)
    assert row["active_months"] == 4
    assert row["positive_months"] == 3
    assert row["positive_share"] == pytest.approx(0.75)
    assert row["median_monthly_roi"] == pytest.approx(0.125)
    assert row["mean_monthly_roi"] == pytest.approx(0.10)
    # Sample sd (ddof=1) of [0.10, -0.05, 0.20, 0.15].
    assert row["sd_monthly_roi"] == pytest.approx(math.sqrt(0.035 / 3))
    # sqrt(mean([0, 0.05^2, 0, 0])) = 0.025.
    assert row["downside_deviation"] == pytest.approx(0.025)
    assert row["consistency_score"] == pytest.approx(0.125 / 0.025)
    assert row["consistency_score"] == pytest.approx(5.0)
    assert row["mean_minus_half_sd"] == pytest.approx(
        0.10 - 0.5 * math.sqrt(0.035 / 3)
    )


def test_downside_floor_applies_to_an_all_positive_wallet():
    returns = _returns(
        [("a", "2024-10", 0.02), ("a", "2024-11", 0.03)]
    )
    row = consistency_statistics(returns, through_month="2024-11").row(
        0, named=True
    )
    assert row["downside_deviation"] == pytest.approx(0.0)
    # median 0.025 / floor 0.01
    assert row["consistency_score"] == pytest.approx(2.5)


def test_null_and_missing_months_are_skipped_not_zeroed():
    returns = _returns(
        [("a", "2024-10", 0.10), ("a", "2024-12", 0.20)]
    )
    row = consistency_statistics(returns, through_month="2024-12").row(
        0, named=True
    )
    assert row["active_months"] == 2
    assert row["median_monthly_roi"] == pytest.approx(0.15)
    assert row["mean_monthly_roi"] == pytest.approx(0.15)


def test_history_window_never_reads_a_future_month():
    returns = _returns(
        [
            ("a", "2024-10", 0.10),
            ("a", "2024-11", 0.20),
            ("a", "2024-12", 0.30),
            ("a", "2025-01", -0.90),
        ]
    )
    before = consistency_statistics(returns, through_month="2024-12")
    with_future = returns.vstack(
        _returns([("a", "2025-02", -0.90)])
    )
    after = consistency_statistics(with_future, through_month="2024-12")
    assert before.equals(after)
    assert before.row(0, named=True)["active_months"] == 3


def test_selection_applies_the_frozen_eligibility_floors():
    table = _table(
        [
            {
                "month": "2025-04",
                "wallet": "a",
                "active_months": 4,
                "positive_months": 3,
                "positive_share": 0.75,
                "median_monthly_roi": 0.10,
                "mean_monthly_roi": 0.10,
                "sd_monthly_roi": 0.05,
                "downside_deviation": 0.02,
                "consistency_score": 5.0,
                "mean_minus_half_sd": 0.075,
            },
            {
                "month": "2025-04",
                "wallet": "b",
                "active_months": 3,
                "positive_months": 3,
                "positive_share": 1.0,
                "median_monthly_roi": 0.10,
                "mean_monthly_roi": 0.10,
                "sd_monthly_roi": 0.05,
                "downside_deviation": 0.01,
                "consistency_score": 10.0,
                "mean_minus_half_sd": 0.075,
            },
            {
                "month": "2025-04",
                "wallet": "c",
                "active_months": 6,
                "positive_months": 3,
                "positive_share": 0.50,
                "median_monthly_roi": 0.10,
                "mean_monthly_roi": 0.10,
                "sd_monthly_roi": 0.05,
                "downside_deviation": 0.01,
                "consistency_score": 10.0,
                "mean_minus_half_sd": 0.075,
            },
            {
                "month": "2025-04",
                "wallet": "d",
                "active_months": 6,
                "positive_months": 4,
                "positive_share": 0.80,
                "median_monthly_roi": -0.01,
                "mean_monthly_roi": -0.01,
                "sd_monthly_roi": 0.05,
                "downside_deviation": 0.02,
                "consistency_score": -0.5,
                "mean_minus_half_sd": -0.035,
            },
            {
                "month": "2025-04",
                "wallet": "e",
                "active_months": 4,
                "positive_months": 3,
                "positive_share": 0.75,
                "median_monthly_roi": 0.10,
                "mean_monthly_roi": 0.10,
                "sd_monthly_roi": 0.05,
                "downside_deviation": 0.02,
                "consistency_score": 5.0,
                "mean_minus_half_sd": 0.075,
            },
        ]
    )
    members = select_consistency_members(
        table,
        month="2025-04",
        min_active_months=DEFAULT_MIN_ACTIVE_MONTHS,
        min_positive_share=DEFAULT_MIN_POSITIVE_SHARE,
        cohort_size=2,
        score_column=PRIMARY_SCORE,
    )
    # b and c fail the history floor; c also fails the positive-share floor;
    # d fails the median > 0 floor.  a and e tie on score and wallet order.
    assert members == ["a", "e"]


def test_selection_is_deterministic_across_calls():
    table = _table(
        [
            {
                "month": "2025-04",
                "wallet": wallet,
                "active_months": 4,
                "positive_months": 4,
                "positive_share": 1.0,
                "median_monthly_roi": 0.10,
                "mean_monthly_roi": 0.10,
                "sd_monthly_roi": 0.0,
                "downside_deviation": 0.0,
                "consistency_score": 10.0,
                "mean_minus_half_sd": 0.10,
            }
            for wallet in ("c", "a", "b")
        ]
    )
    first = select_consistency_members(table, month="2025-04", cohort_size=2)
    second = select_consistency_members(table, month="2025-04", cohort_size=2)
    assert first == second == ["a", "b"]


def test_build_consistency_table_keeps_only_active_10k():
    panel = pl.DataFrame(
        {
            "wallet": ["a", "b", "a", "b"],
            "month": ["2025-03", "2025-03", "2025-04", "2025-04"],
            "active_10k": [True, False, True, False],
        }
    )
    returns = _returns(
        [
            ("a", "2025-03", 0.10),
            ("a", "2025-04", 0.20),
            ("b", "2025-04", 0.30),
        ]
    )
    table = build_consistency_table(
        panel, returns, decision_months=["2025-04"]
    )
    assert table["wallet"].to_list() == ["a"]
    assert table["month"].to_list() == ["2025-04"]
    assert table.row(0, named=True)["active_months"] == 2


def test_build_consistency_table_has_no_lookahead():
    panel = pl.DataFrame(
        {
            "wallet": ["a", "a"],
            "month": ["2025-03", "2025-04"],
            "active_10k": [True, True],
        }
    )
    base = _returns(
        [("a", "2025-03", 0.10), ("a", "2025-04", 0.20)]
    )
    table = build_consistency_table(panel, base, decision_months=["2025-04"])
    future = base.vstack(_returns([("a", "2025-05", -0.90)]))
    table_after = build_consistency_table(
        panel, future, decision_months=["2025-04"]
    )
    assert table.equals(table_after)


def test_add_membership_column_marks_only_the_exact_pair():
    panel = pl.DataFrame(
        {
            "wallet": ["a", "b", "a", "b"],
            "month": ["2025-03", "2025-03", "2025-04", "2025-04"],
            "month_index": [24314, 24314, 24315, 24315],
        }
    )
    flagged = add_membership_column(
        panel,
        members_by_month={"2025-04": ["a"]},
        out_column="consistency_primary",
    )
    assert flagged["consistency_primary"].to_list() == [False, False, True, False]


def test_summary_reuses_the_shared_aggregator_and_skips_null_months():
    summary = summarise_differences([2.0, None, 4.0])
    assert summary["n_months"] == 2
    assert summary["mean_diff_pp"] == pytest.approx(3.0)


def test_placebo_aggregate_is_in_the_same_unit_as_the_monthly_rows():
    rows: list[dict] = []
    for position, label in enumerate(("2025-04", "2025-05", "2025-08")):
        index = 2025 * 12 + int(label[5:7]) - 1
        for wallet, value in (("a", 0.10), ("b", 0.20), ("c", 0.30)):
            rows.append(
                {
                    "month_index": index,
                    "month": label,
                    "cohort": BASELINE_COHORT,
                    "wallet": wallet,
                    "forward_roi": value,
                    "forward_notional_usd": 100.0,
                    "forward_pnl_usd": 10.0,
                }
            )
        for wallet, value in (("a", 0.10), ("b", 0.20)):
            rows.append(
                {
                    "month_index": index,
                    "month": label,
                    "cohort": "consistency_primary",
                    "wallet": wallet,
                    "forward_roi": value,
                    "forward_notional_usd": 100.0,
                    "forward_pnl_usd": 12.0,
                }
            )
    forward = pl.DataFrame(rows)
    months = monthly_metrics(
        forward,
        cohort="consistency_primary",
        months=["2025-04", "2025-05", "2025-08"],
    )
    assert [row["paired_difference_pp"] for row in months] == pytest.approx(
        [-5.0, -5.0, -5.0]
    )
    placebo = placebo_summary(
        forward,
        cohort="consistency_primary",
        months=months,
        seed=7,
        draws=50,
    )
    # 0.15 - 0.20 = -0.05 fraction = -5 pp, never -500 pp.
    assert placebo["aggregate_observed_pp"] == pytest.approx(-5.0)
    assert placebo["placebo"]["mean_pp"] == pytest.approx(0.0, abs=0.05)
    assert 0.0 <= placebo["placebo"]["p_two_sided"] <= 1.0


def test_concentration_shares_share_one_absolute_denominator():
    forward = pl.DataFrame(
        {
            "month_index": [1, 1, 2, 2],
            "cohort": ["c", "c", "c", "c"],
            "wallet": ["a", "b", "a", "b"],
            "forward_pnl_usd": [10.0, -5.0, 20.0, 30.0],
        }
    )
    result = concentration(forward, cohort="c")
    # Row-level |PnL| = 10 + 5 + 20 + 30 = 65.
    assert result["total_abs_pnl_usd"] == pytest.approx(65.0)
    assert result["top_wallet_share"] == pytest.approx(35.0 / 65.0)
    assert result["top_month_share"] == pytest.approx(50.0 / 65.0)
    assert result["wallet_hhi"] == pytest.approx(
        (30.0 / 65.0) ** 2 + (35.0 / 65.0) ** 2
    )
    assert result["month_hhi"] == pytest.approx(
        (15.0 / 65.0) ** 2 + (50.0 / 65.0) ** 2
    )


def test_default_decision_months_are_the_frozen_order():
    assert EVALUATION_MONTHS[0] == "2025-04"
    assert EVALUATION_MONTHS[-1] == "2026-08"
    assert "2025-06" not in EVALUATION_MONTHS
    assert "2026-09" not in EVALUATION_MONTHS
    assert DEFAULT_RANDOM_SEED == 20261203
