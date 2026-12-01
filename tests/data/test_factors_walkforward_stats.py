"""Tests for clustered inference and concentration statistics.

Every expectation below is hand-computed on a small Polars fixture written
inline; nothing here touches the sibling repository, the network or ``var/``.
The bootstrap comparison re-derives a naive i.i.d. interval inside the test
(with its own seeded generator) so the assertion is about the two resampling
schemes, not about this module reproducing itself.
"""

from __future__ import annotations

import json
import math

import numpy as np
import polars as pl
import pytest

from backend.data.factors.walkforward_stats import (
    WalkforwardStatsError,
    clustered_bootstrap_ci,
    concentration_stats,
    paired_month_uplift,
)


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


def _correlated_panel(clusters: int = 10, per_cluster: int = 4) -> pl.DataFrame:
    """Cluster means spread wide, rows inside a cluster almost identical.

    The row-level spread is dominated by the cluster means, so a resample that
    moves whole clusters has far less effective sample size than one that
    shuffles rows.
    """

    cluster: list[str] = []
    value: list[float] = []
    for index in range(clusters):
        base = 0.01 * index
        for offset in range(per_cluster):
            cluster.append(f"w{index}")
            value.append(base + 0.0007 * (offset - (per_cluster - 1) / 2.0))
    return pl.DataFrame({"cluster": cluster, "value": value})


def _month_fixture() -> pl.DataFrame:
    """Three paired months plus one month only cohort B trades in.

    2026-01: A 0.05, B 0.02 -> d = +0.03
    2026-02: A 0.10, B 0.08 -> d = +0.02
    2026-03: A 0.00, B 0.01 -> d = -0.01
    2026-04: B only           -> excluded, not a transition
    """

    return pl.DataFrame(
        {
            "month": [
                "2026-01",
                "2026-01",
                "2026-02",
                "2026-02",
                "2026-03",
                "2026-03",
                "2026-04",
            ],
            "cohort_a": [True, False, True, False, True, False, False],
            "cohort_b": [False, True, False, True, False, True, True],
            "ret": [0.05, 0.02, 0.10, 0.08, 0.00, 0.01, 0.04],
        }
    )


def _naive_iid_ci(values: np.ndarray, *, n_boot: int = 1000, seed: int = 0) -> tuple[float, float]:
    """Row-level percentile interval, the wrong-but-common comparator."""

    rng = np.random.default_rng(seed)
    draws = np.array(
        [values[rng.integers(0, values.size, values.size)].mean() for _ in range(n_boot)]
    )
    low, high = np.quantile(draws, [0.025, 0.975])
    return float(low), float(high)


# ---------------------------------------------------------------------------
# clustered bootstrap
# ---------------------------------------------------------------------------


def test_clustered_bootstrap_is_deterministic_and_wider_than_iid() -> None:
    panel = _correlated_panel()

    first = clustered_bootstrap_ci(panel, "value", "cluster", n_boot=1000, seed=7)
    again = clustered_bootstrap_ci(panel, "value", "cluster", n_boot=1000, seed=7)

    assert first == again
    assert first["n_clusters"] == 10.0
    # The pooled mean is the plain observed mean of the ten clusters' rows.
    assert first["mean"] == pytest.approx(0.045, abs=1e-12)
    assert first["ci_low"] < first["mean"] < first["ci_high"]

    iid_low, iid_high = _naive_iid_ci(panel["value"].to_numpy(), seed=0)
    clustered_width = first["ci_high"] - first["ci_low"]
    assert clustered_width > 1.5 * (iid_high - iid_low)


def test_clustered_bootstrap_changes_with_seed() -> None:
    panel = _correlated_panel()

    first = clustered_bootstrap_ci(panel, "value", "cluster", n_boot=200, seed=1)
    second = clustered_bootstrap_ci(panel, "value", "cluster", n_boot=200, seed=2)

    assert first["mean"] == second["mean"]
    assert (first["ci_low"], first["ci_high"]) != (second["ci_low"], second["ci_high"])


def test_clustered_bootstrap_drops_null_rows_and_labels() -> None:
    panel = pl.DataFrame(
        {
            "cluster": ["a", "a", "b", "b", None, "c"],
            "value": [1.0, None, 3.0, 5.0, 7.0, 9.0],
        },
        schema={"cluster": pl.Utf8, "value": pl.Float64},
    )

    result = clustered_bootstrap_ci(panel, "value", "cluster", n_boot=100)

    # The null-valued row and the null-cluster row are both gone: (1 + 3 + 5 + 9) / 4.
    assert result["mean"] == pytest.approx(4.5)
    assert result["n_clusters"] == 3.0


def test_clustered_bootstrap_rejects_unusable_input() -> None:
    panel = _correlated_panel()

    with pytest.raises(WalkforwardStatsError, match="at least 2 usable clusters"):
        clustered_bootstrap_ci(panel.head(2), "value", "cluster")
    with pytest.raises(WalkforwardStatsError, match="n_boot"):
        clustered_bootstrap_ci(panel, "value", "cluster", n_boot=0)
    with pytest.raises(WalkforwardStatsError, match="alpha"):
        clustered_bootstrap_ci(panel, "value", "cluster", alpha=0.0)
    with pytest.raises(WalkforwardStatsError, match="missing column"):
        clustered_bootstrap_ci(panel, "nope", "cluster")
    with pytest.raises(WalkforwardStatsError, match="must be numeric"):
        clustered_bootstrap_ci(panel.with_columns(pl.col("cluster").alias("v")), "v", "cluster")


# ---------------------------------------------------------------------------
# paired month uplift
# ---------------------------------------------------------------------------


def test_paired_month_uplift_matches_hand_computation() -> None:
    result = paired_month_uplift(
        _month_fixture(), "month", "cohort_a", "cohort_b", "ret", min_months=3
    )

    # Paired differences (+0.03, +0.02, -0.01): mean 0.04/3, then the sample
    # standard deviation of that triple with ddof=1.
    differences = np.array([0.03, 0.02, -0.01])
    expected_t = differences.mean() / (differences.std(ddof=1) / np.sqrt(3))

    assert result["mean_diff_pp"] == pytest.approx(100.0 * 0.04 / 3.0, abs=1e-12)
    assert result["t_stat"] == pytest.approx(expected_t, rel=1e-12)
    assert result["n_months"] == 3.0  # 2026-04 is B-only and is not paired
    assert result["positive_month_rate"] == pytest.approx(2.0 / 3.0)


def test_paired_month_uplift_averages_rows_inside_a_month() -> None:
    panel = pl.DataFrame(
        {
            "month": ["2026-01", "2026-01", "2026-01", "2026-01"],
            "cohort_a": [True, True, False, False],
            "cohort_b": [False, False, True, True],
            "ret": [0.04, 0.06, 0.01, 0.02],
        }
    )

    with pytest.raises(WalkforwardStatsError, match="at least 2 shared months"):
        paired_month_uplift(panel, "month", "cohort_a", "cohort_b", "ret", min_months=1)

    two_months = panel.vstack(
        pl.DataFrame(
            {
                "month": ["2026-02", "2026-02"],
                "cohort_a": [True, False],
                "cohort_b": [False, True],
                "ret": [0.03, 0.01],
            }
        )
    )
    result = paired_month_uplift(
        two_months, "month", "cohort_a", "cohort_b", "ret", min_months=2
    )

    # January: A mean 0.05, B mean 0.015 -> +0.035.  February: +0.02.
    assert result["mean_diff_pp"] == pytest.approx(100.0 * (0.035 + 0.02) / 2.0)
    assert result["n_months"] == 2.0
    assert result["positive_month_rate"] == pytest.approx(1.0)


def test_paired_month_uplift_enforces_min_months() -> None:
    with pytest.raises(WalkforwardStatsError, match="need at least 6"):
        paired_month_uplift(_month_fixture(), "month", "cohort_a", "cohort_b", "ret")


def test_paired_month_uplift_rejects_non_boolean_flags() -> None:
    panel = _month_fixture().with_columns(pl.col("cohort_a").cast(pl.Int8))

    with pytest.raises(WalkforwardStatsError, match="must be a boolean column"):
        paired_month_uplift(panel, "month", "cohort_a", "cohort_b", "ret", min_months=1)


def _uniform_paired_fixture(diff: float, *, months: int = 3) -> pl.DataFrame:
    """``months`` paired months whose difference is exactly ``diff`` every time."""

    month: list[str] = []
    cohort_a: list[bool] = []
    cohort_b: list[bool] = []
    ret: list[float] = []
    for index in range(months):
        label = f"2026-{index + 1:02d}"
        month += [label, label]
        cohort_a += [True, False]
        cohort_b += [False, True]
        ret += [0.02 + diff, 0.02]
    return pl.DataFrame(
        {
            "month": month,
            "cohort_a": cohort_a,
            "cohort_b": cohort_b,
            "ret": ret,
        }
    )


@pytest.mark.parametrize("diff", [0.01, -0.03])
def test_paired_month_uplift_zero_spread_has_no_t_statistic(diff: float) -> None:
    panel = _uniform_paired_fixture(diff)

    result = paired_month_uplift(panel, "month", "cohort_a", "cohort_b", "ret", min_months=2)

    # Zero spread -> no finite standard error, so no finite t.  Not 0, not inf.
    assert result["t_stat"] is None
    assert result["mean_diff_pp"] == pytest.approx(100.0 * diff, rel=1e-9)
    assert result["n_months"] == 3.0
    assert result["positive_month_rate"] == (1.0 if diff > 0.0 else 0.0)


def test_paired_month_uplift_all_zero_differences() -> None:
    panel = _uniform_paired_fixture(0.0)

    result = paired_month_uplift(panel, "month", "cohort_a", "cohort_b", "ret", min_months=2)

    assert result["mean_diff_pp"] == 0.0
    assert result["t_stat"] is None
    assert result["positive_month_rate"] == 0.0


@pytest.mark.parametrize("diff", [0.01, 0.0, -0.03])
def test_paired_month_uplift_result_is_json_safe(diff: float) -> None:
    """Regression pin: no result may carry an ``Infinity``/``NaN`` literal."""

    panel = _uniform_paired_fixture(diff)

    result = paired_month_uplift(panel, "month", "cohort_a", "cohort_b", "ret", min_months=2)

    encoded = json.dumps(result, allow_nan=False)
    assert "Infinity" not in encoded
    assert "NaN" not in encoded
    assert json.loads(encoded)["t_stat"] is None


def test_every_statistic_is_finite_or_null() -> None:
    """Module-wide guarantee: the results never leak a non-finite float."""

    results = [
        clustered_bootstrap_ci(_correlated_panel(), "value", "cluster", n_boot=50, seed=3),
        paired_month_uplift(
            _uniform_paired_fixture(0.01), "month", "cohort_a", "cohort_b", "ret", min_months=2
        ),
        paired_month_uplift(
            _uniform_paired_fixture(0.0), "month", "cohort_a", "cohort_b", "ret", min_months=2
        ),
        concentration_stats(
            pl.DataFrame({"wallet": ["w1", "w2", "w3"], "pnl": [100.0, 0.0, 0.0]}),
            "wallet",
            "pnl",
        ),
    ]

    for result in results:
        for name, value in result.items():
            assert value is None or math.isfinite(value), name
        json.dumps(result, allow_nan=False)


# ---------------------------------------------------------------------------
# concentration
# ---------------------------------------------------------------------------


def test_concentration_one_wallet_holds_all_pnl() -> None:
    panel = pl.DataFrame({"wallet": ["w1", "w2", "w3"], "pnl": [100.0, 0.0, 0.0]})

    result = concentration_stats(panel, "wallet", "pnl")

    assert result["top_n_pnl_share"] == pytest.approx(1.0)
    assert result["positive_wallet_share"] == pytest.approx(1.0 / 3.0)
    assert result["n_wallets"] == 3.0
    # Gini of [0, 0, 100] = 2/3.
    assert result["gini_pnl"] == pytest.approx(2.0 / 3.0)


def test_concentration_matches_hand_computed_gini_and_top_share() -> None:
    # w_a contributes two rows and must be summed to 10 before any statistic.
    panel = pl.DataFrame(
        {
            "wallet": ["w_a", "w_a", "w_b", "w_c", "w_d"],
            "pnl": [4.0, 6.0, 20.0, 30.0, 40.0],
        }
    )

    result = concentration_stats(panel, "wallet", "pnl", top_n=2)

    # Per-wallet PnL is [10, 20, 30, 40]: total 100, head (40 + 30) = 70.
    assert result["top_n_pnl_share"] == pytest.approx(0.70)
    assert result["positive_wallet_share"] == pytest.approx(1.0)
    assert result["n_wallets"] == 4.0
    # Gini of [10, 20, 30, 40]: 2*300/(4*100) - 5/4 = 0.25.
    assert result["gini_pnl"] == pytest.approx(0.25)


def test_concentration_shifts_a_loss_making_cohort() -> None:
    panel = pl.DataFrame({"wallet": ["w1", "w2"], "pnl": [-10.0, 30.0]})

    result = concentration_stats(panel, "wallet", "pnl", top_n=1)

    # Shifted by the negative minimum: [0, 40] -> Gini 0.5 (maximum inequality).
    assert result["gini_pnl"] == pytest.approx(0.5)
    assert result["top_n_pnl_share"] == pytest.approx(30.0 / 20.0)
    assert result["positive_wallet_share"] == pytest.approx(0.5)


def test_concentration_drops_null_rows() -> None:
    panel = pl.DataFrame(
        {"wallet": ["w1", "w2", None, "w1"], "pnl": [10.0, None, 5.0, 10.0]},
        schema={"wallet": pl.Utf8, "pnl": pl.Float64},
    )

    result = concentration_stats(panel, "wallet", "pnl")

    assert result["n_wallets"] == 1.0
    assert result["top_n_pnl_share"] == pytest.approx(1.0)
    assert result["gini_pnl"] == pytest.approx(0.0)


def test_concentration_rejects_unusable_input() -> None:
    panel = pl.DataFrame({"wallet": ["w1", "w2"], "pnl": [10.0, -10.0]})

    with pytest.raises(WalkforwardStatsError, match="total wallet pnl is zero"):
        concentration_stats(panel, "wallet", "pnl")
    with pytest.raises(WalkforwardStatsError, match="top_n"):
        concentration_stats(panel, "wallet", "pnl", top_n=0)


# ---------------------------------------------------------------------------
# shared empty-input contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", ["empty", "null_only"])
def test_empty_or_null_only_input_raises(case: str) -> None:
    if case == "empty":
        panel = pl.DataFrame(
            {
                "cluster": pl.Series([], dtype=pl.Utf8),
                "month": pl.Series([], dtype=pl.Utf8),
                "flag_a": pl.Series([], dtype=pl.Boolean),
                "flag_b": pl.Series([], dtype=pl.Boolean),
                "wallet": pl.Series([], dtype=pl.Utf8),
                "value": pl.Series([], dtype=pl.Float64),
            }
        )
    else:
        panel = pl.DataFrame(
            {
                "cluster": [None, None],
                "month": [None, None],
                "flag_a": [False, False],
                "flag_b": [False, False],
                "wallet": [None, None],
                "value": [None, None],
            },
            schema={
                "cluster": pl.Utf8,
                "month": pl.Utf8,
                "flag_a": pl.Boolean,
                "flag_b": pl.Boolean,
                "wallet": pl.Utf8,
                "value": pl.Float64,
            },
        )

    with pytest.raises(ValueError):
        clustered_bootstrap_ci(panel, "value", "cluster")
    with pytest.raises(ValueError):
        paired_month_uplift(panel, "month", "flag_a", "flag_b", "value", min_months=1)
    with pytest.raises(ValueError):
        concentration_stats(panel, "wallet", "value")
