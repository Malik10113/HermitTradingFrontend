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
    adjust_p_values,
    clustered_bootstrap_ci,
    concentration_stats,
    newey_west_paired_t,
    paired_mde_pp,
    paired_month_uplift,
    paired_power,
    student_t_quantile,
    student_t_two_sided_p,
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


# ---------------------------------------------------------------------------
# multiplicity adjustment
# ---------------------------------------------------------------------------

_FAMILY = [0.01, 0.02, 0.03, 0.5]
"""Four looks; the first three are the small ones the family must penalise."""


def test_adjust_p_values_holm_matches_hand_computation() -> None:
    result = adjust_p_values(_FAMILY, method="holm", alpha=0.05)

    assert result["method"] == "holm"
    assert result["alpha"] == 0.05
    assert result["family_size"] == 4
    assert result["n_tested"] == 4
    assert result["n_missing"] == 0
    assert [entry["index"] for entry in result["tests"]] == [0, 1, 2, 3]

    # m = 4: 4 * 0.01 = 0.04; max(0.04, 3 * 0.02) = 0.06;
    # max(0.06, 2 * 0.03) = 0.06; max(0.06, 1 * 0.5) = 0.5.
    adjusted = [entry["p_adjusted"] for entry in result["tests"]]
    assert adjusted == pytest.approx([0.04, 0.06, 0.06, 0.5], abs=1e-12)
    assert [entry["reject"] for entry in result["tests"]] == [True, False, False, False]

    # Step-down is monotone in rank and never below the raw p-value.
    assert all(high >= low for low, high in zip(adjusted, adjusted[1:]))
    for entry in result["tests"]:
        assert entry["p_adjusted"] >= entry["p_raw"]


def test_adjust_p_values_benjamini_hochberg_matches_hand_computation() -> None:
    result = adjust_p_values(_FAMILY, method="bh", alpha=0.05)

    # min_{j>=i} (4 / j) * p_(j) over ranks 1..4:
    # rank 1 min(0.04, 0.04, 0.04, 0.5) = 0.04, likewise ranks 2 and 3; rank 4 0.5.
    adjusted = [entry["p_adjusted"] for entry in result["tests"]]
    assert adjusted == pytest.approx([0.04, 0.04, 0.04, 0.5], abs=1e-12)
    assert [entry["reject"] for entry in result["tests"]] == [True, True, True, False]
    assert result["family_size"] == 4
    for entry in result["tests"]:
        assert entry["p_adjusted"] >= entry["p_raw"]


@pytest.mark.parametrize("method", ["holm", "bh"])
def test_adjust_p_values_single_look_is_identity(method: str) -> None:
    result = adjust_p_values([0.03], method=method)

    assert result["family_size"] == 1
    assert result["tests"][0]["p_adjusted"] == 0.03
    assert result["tests"][0]["reject"] is True


@pytest.mark.parametrize("method", ["holm", "bh"])
def test_adjust_p_values_all_missing_keeps_an_empty_family(method: str) -> None:
    result = adjust_p_values([None, None], method=method)

    assert result["family_size"] == 0
    assert result["n_tested"] == 0
    assert result["n_missing"] == 2
    assert result["tests"] == [
        {"index": 0, "p_raw": None, "p_adjusted": None, "reject": None},
        {"index": 1, "p_raw": None, "p_adjusted": None, "reject": None},
    ]

    empty = adjust_p_values([], method=method)
    assert empty["family_size"] == 0
    assert empty["tests"] == []


def test_adjust_p_values_mixed_missing_entries_keep_alignment() -> None:
    result = adjust_p_values([0.02, None, 0.01])

    assert result["family_size"] == 2
    assert result["n_missing"] == 1
    assert [entry["index"] for entry in result["tests"]] == [0, 1, 2]
    assert result["tests"][1] == {
        "index": 1,
        "p_raw": None,
        "p_adjusted": None,
        "reject": None,
    }
    # The family is the pair (0.01, 0.02): Holm gives both 2 * 0.01 = 0.02.
    assert result["tests"][0]["p_adjusted"] == pytest.approx(0.02, abs=1e-12)
    assert result["tests"][2]["p_adjusted"] == pytest.approx(0.02, abs=1e-12)
    assert result["tests"][2]["reject"] is True


@pytest.mark.parametrize("method", ["holm", "bh"])
def test_adjust_p_values_is_monotone_in_family_size(method: str) -> None:
    """Adding an extra look may raise an earlier adjusted value, never lower it."""

    base = adjust_p_values([0.01, 0.02, 0.03], method=method)
    grown = adjust_p_values([0.01, 0.02, 0.03, 0.9], method=method)

    assert grown["family_size"] == 4
    for before, after in zip(base["tests"], grown["tests"][:3]):
        assert after["p_adjusted"] >= before["p_adjusted"] - 1e-12


def test_adjust_p_values_rejects_invalid_arguments() -> None:
    with pytest.raises(WalkforwardStatsError, match="method"):
        adjust_p_values(_FAMILY, method="bonferroni")
    for alpha in (0.0, 1.0, -0.1, 1.5, True):
        with pytest.raises(WalkforwardStatsError, match="alpha"):
            adjust_p_values(_FAMILY, alpha=alpha)
    with pytest.raises(WalkforwardStatsError, match=r"p_values\[1\]"):
        adjust_p_values([0.1, 1.5])
    with pytest.raises(WalkforwardStatsError, match=r"p_values\[0\]"):
        adjust_p_values([-0.01])
    with pytest.raises(WalkforwardStatsError, match=r"p_values\[0\]"):
        adjust_p_values([float("nan")])
    with pytest.raises(WalkforwardStatsError, match=r"p_values\[0\]"):
        adjust_p_values([float("inf")])
    with pytest.raises(WalkforwardStatsError, match=r"p_values\[0\]"):
        adjust_p_values([True])
    with pytest.raises(WalkforwardStatsError, match=r"p_values\[0\]"):
        adjust_p_values(["0.01"])
    with pytest.raises(WalkforwardStatsError, match="p_values"):
        adjust_p_values(None)


@pytest.mark.parametrize("method", ["holm", "bh"])
def test_adjust_p_values_result_is_json_safe(method: str) -> None:
    for family in (_FAMILY, [0.03], [None, None], [0.02, None, 0.01], []):
        result = adjust_p_values(family, method=method)
        encoded = json.dumps(result, allow_nan=False)
        assert "Infinity" not in encoded
        assert "NaN" not in encoded
        assert json.loads(encoded) == result


# ---------------------------------------------------------------------------
# Newey-West paired t
# ---------------------------------------------------------------------------

_SERIAL = [0.01, 0.012, 0.05, 0.052, 0.09, 0.092]
"""Three pairs of adjacent months: strongly positively autocorrelated."""


def test_newey_west_lag_zero_equals_plain_variance_of_mean() -> None:
    result = newey_west_paired_t(_SERIAL, lag=0)
    values = np.asarray(_SERIAL, dtype=float)

    # The frozen contract divides the sum of squares by n, so lag 0 is the
    # population (ddof=0) standard error of the mean, not the ddof=1 one.
    expected_se = values.std(ddof=0) / math.sqrt(values.size)
    expected_t = values.mean() / expected_se

    assert result["n"] == 6
    assert result["lag"] == 0
    assert result["mean"] == pytest.approx(values.mean(), rel=1e-12)
    assert result["se"] == pytest.approx(expected_se, rel=1e-12)
    assert result["t_stat"] == pytest.approx(expected_t, rel=1e-12)
    assert result["p_two_sided"] == pytest.approx(
        math.erfc(abs(expected_t) / math.sqrt(2.0)), rel=1e-12
    )


def test_newey_west_lag_one_matches_hand_computed_bartlett_sum() -> None:
    # [1, 2, 4]: mean 7/3, deviations (-4/3, -1/3, 5/3).
    # gamma_0 = 42/27, gamma_1 = -1/27, kernel weight at lag 1 is 1 - 1/2 = 1/2.
    # long run = 42/27 - 1/27 = 41/27; var = 41/81; se = sqrt(41)/9.
    result = newey_west_paired_t([1.0, 2.0, 4.0], lag=1)

    assert result["mean"] == pytest.approx(7.0 / 3.0, rel=1e-12)
    assert result["se"] == pytest.approx(math.sqrt(41.0) / 9.0, rel=1e-12)
    assert result["t_stat"] == pytest.approx(21.0 / math.sqrt(41.0), rel=1e-12)
    assert result["p_two_sided"] == pytest.approx(
        math.erfc((21.0 / math.sqrt(41.0)) / math.sqrt(2.0)), rel=1e-12
    )


def test_newey_west_lag_widens_the_error_on_a_serial_series() -> None:
    plain = newey_west_paired_t(_SERIAL, lag=0)
    hac = newey_west_paired_t(_SERIAL, lag=1)

    assert hac["mean"] == plain["mean"]
    assert hac["se"] > 1.2 * plain["se"]
    assert abs(hac["t_stat"]) < abs(plain["t_stat"])
    assert hac["p_two_sided"] > plain["p_two_sided"]


def test_newey_west_degenerate_samples_report_nulls() -> None:
    single = newey_west_paired_t([0.05])
    assert single == {
        "n": 1,
        "mean": 0.05,
        "se": None,
        "t_stat": None,
        "p_two_sided": None,
        "lag": 0,
    }

    nothing = newey_west_paired_t([])
    assert nothing["n"] == 0
    assert nothing["mean"] is None
    assert nothing["se"] is None

    # Zero spread: no finite standard error, so no t.  Never 0 and never inf.
    flat = newey_west_paired_t([0.02, 0.02, 0.02])
    assert flat["mean"] == pytest.approx(0.02)
    assert flat["se"] is None
    assert flat["t_stat"] is None
    assert flat["p_two_sided"] is None


def test_newey_west_rejects_invalid_lag_and_values() -> None:
    with pytest.raises(WalkforwardStatsError, match="lag"):
        newey_west_paired_t(_SERIAL, lag=-1)
    with pytest.raises(WalkforwardStatsError, match="lag"):
        newey_west_paired_t(_SERIAL, lag=13)
    with pytest.raises(WalkforwardStatsError, match="lag"):
        newey_west_paired_t([0.01, 0.02, 0.03], lag=3)
    with pytest.raises(WalkforwardStatsError, match="lag"):
        newey_west_paired_t(_SERIAL, lag=True)
    with pytest.raises(WalkforwardStatsError, match="lag"):
        newey_west_paired_t(_SERIAL, lag=1.5)
    with pytest.raises(WalkforwardStatsError, match="lag"):
        newey_west_paired_t(_SERIAL, lag="1")
    with pytest.raises(WalkforwardStatsError, match=r"differences\[1\]"):
        newey_west_paired_t([0.01, float("nan")])
    with pytest.raises(WalkforwardStatsError, match=r"differences\[0\]"):
        newey_west_paired_t([float("-inf")])
    with pytest.raises(WalkforwardStatsError, match=r"differences\[0\]"):
        newey_west_paired_t([True])
    with pytest.raises(WalkforwardStatsError, match=r"differences\[0\]"):
        newey_west_paired_t(["0.01"])
    with pytest.raises(WalkforwardStatsError, match="differences"):
        newey_west_paired_t(None)


def test_newey_west_lag_is_allowed_to_equal_one_at_a_single_observation() -> None:
    """``lag < n`` only binds from two observations; one look reports nulls."""

    result = newey_west_paired_t([0.05], lag=1)

    assert result["lag"] == 1
    assert result["mean"] == 0.05
    assert result["se"] is None


@pytest.mark.parametrize("lag", [0, 1, 12])
def test_newey_west_result_is_json_safe(lag: int) -> None:
    long_series = [0.01 * (index % 3) - 0.005 for index in range(13)]
    usable_lag = lag if lag < 13 else 0
    for series in (_SERIAL, long_series, [0.05], [], [0.02, 0.02, 0.02], [-0.03, 0.02, 0.0]):
        result = newey_west_paired_t(series, lag=usable_lag if lag < len(series) else 0)
        encoded = json.dumps(result, allow_nan=False)
        assert "Infinity" not in encoded
        assert "NaN" not in encoded
        assert json.loads(encoded) == result


# ---------------------------------------------------------------------------
# Student-t tail
# ---------------------------------------------------------------------------

#: ``(df, t_stat, expected two-sided p, tolerance)``; the critical values are
#: the published 5% two-sided points and the Cauchy closed form is exact.
_STUDENT_T_POINTS = (
    (1, 1.0, 0.5, 1e-12),
    (10, 2.0, 0.073388, 1e-6),
    (10, 2.2281389, 0.05, 1e-5),
    (30, 2.0422725, 0.05, 1e-5),
    (5, 0.0, 1.0, 1e-15),
)


@pytest.mark.parametrize("df, t_stat, expected, tolerance", _STUDENT_T_POINTS)
def test_student_t_matches_hand_computed_points(
    df: int, t_stat: float, expected: float, tolerance: float
) -> None:
    p_value = student_t_two_sided_p(t_stat, df)

    assert p_value is not None
    assert abs(p_value - expected) <= tolerance


def test_student_t_is_symmetric_monotone_and_bounded() -> None:
    for df in (1, 3, 6, 10, 30):
        previous = 1.0
        for t_stat in (0.0, 0.25, 0.5, 1.0, 2.0, 4.0, 12.0):
            p_value = student_t_two_sided_p(t_stat, df)
            assert p_value is not None
            assert 0.0 <= p_value <= 1.0
            # A heavier |t| can only carry less tail: never a non-monotone step.
            assert p_value <= previous
            previous = p_value

        # The tail only depends on |t|; the sign is not evidence.
        for t_stat in (0.25, 1.0, 2.5, 7.0):
            assert student_t_two_sided_p(-t_stat, df) == pytest.approx(
                student_t_two_sided_p(t_stat, df), abs=0.0, rel=1e-15
            )

    # A normal tail would say 0.0455 at 2; ten observations are heavier.
    assert student_t_two_sided_p(2.0, 10) > math.erfc(2.0 / math.sqrt(2.0))


def test_student_t_rejects_invalid_arguments() -> None:
    for bad_t in (True, float("nan"), float("inf"), float("-inf"), "1.96", None):
        with pytest.raises(WalkforwardStatsError, match="t_stat"):
            student_t_two_sided_p(bad_t, 10)  # type: ignore[arg-type]

    with pytest.raises(WalkforwardStatsError, match="df"):
        student_t_two_sided_p(2.0, 0)
    with pytest.raises(WalkforwardStatsError, match="df"):
        student_t_two_sided_p(2.0, -1)
    with pytest.raises(WalkforwardStatsError, match="df"):
        student_t_two_sided_p(2.0, True)
    with pytest.raises(WalkforwardStatsError, match="df"):
        student_t_two_sided_p(2.0, 10.0)  # type: ignore[arg-type]


@pytest.mark.parametrize("t_stat", [0.0, 0.3, 2.0, 9.5, -3.2])
def test_student_t_result_is_json_safe(t_stat: float) -> None:
    for df in (1, 2, 6, 10, 30, 120):
        p_value = student_t_two_sided_p(t_stat, df)
        encoded = json.dumps(p_value, allow_nan=False)
        assert "Infinity" not in encoded
        assert "NaN" not in encoded
        assert json.loads(encoded) == p_value


# ---------------------------------------------------------------------------
# Student-t quantile, power and MDE
# ---------------------------------------------------------------------------


_STUDENT_T_QUANTILES = (
    (0.975, 16, 2.119905299221255),
    (0.9875, 16, 2.4728783224615736),
    (0.80, 16, 0.8646670017982925),
    (0.995, 4, 4.604094871349996),
    (0.05, 10, -1.8124611228107335),
)


@pytest.mark.parametrize("p, df, expected", _STUDENT_T_QUANTILES)
def test_student_t_quantile_matches_hand_computed_points(
    p: float, df: int, expected: float
) -> None:
    assert student_t_quantile(p, df) == pytest.approx(expected, abs=1e-6)


def test_student_t_quantile_inverts_the_two_sided_tail() -> None:
    for df in (1, 3, 6, 16, 30):
        for probability in (0.60, 0.80, 0.90, 0.975, 0.99):
            quantile = student_t_quantile(probability, df)
            tail = student_t_two_sided_p(quantile, df)
            assert tail is not None
            # P(|T| >= t_q) = 2 * (1 - p) is exactly what the quantile solves.
            assert tail == pytest.approx(2.0 * (1.0 - probability), abs=1e-9)

        # Symmetry and the median: t_0.5 = 0, t_p = -t_{1-p}.
        assert student_t_quantile(0.5, df) == 0.0
        assert student_t_quantile(0.25, df) == pytest.approx(
            -student_t_quantile(0.75, df), abs=1e-12
        )


def test_student_t_quantile_is_monotone_in_p() -> None:
    previous = -math.inf
    for probability in (0.01, 0.10, 0.25, 0.50, 0.75, 0.90, 0.975, 0.999):
        quantile = student_t_quantile(probability, 9)
        assert quantile > previous
        assert math.isfinite(quantile)
        previous = quantile


def test_student_t_quantile_rejects_invalid_arguments() -> None:
    for bad_p in (0.0, 1.0, -0.1, 1.5, float("nan"), float("inf"), True, "0.5"):
        with pytest.raises(WalkforwardStatsError, match="p"):
            student_t_quantile(bad_p, 10)  # type: ignore[arg-type]

    for bad_df in (0, -1, True, 10.0, 2.5):
        with pytest.raises(WalkforwardStatsError, match="df"):
            student_t_quantile(0.975, bad_df)  # type: ignore[arg-type]


#: (mean, sd, n, alpha, power, mde_pp) — the registered A2/A3-like samples.
_POWER_CASES = (
    (0.5526, 1.0893, 17, 0.025, 0.3515, 88.18),
    (0.7199, 1.1621, 17, 0.025, 0.5324, 94.07),
)


@pytest.mark.parametrize("mean, sd, n, alpha, expected_power, expected_mde", _POWER_CASES)
def test_paired_power_and_mde_match_the_hand_computed_values(
    mean: float,
    sd: float,
    n: int,
    alpha: float,
    expected_power: float,
    expected_mde: float,
) -> None:
    power = paired_power(mean, sd, n, alpha=alpha)
    mde = paired_mde_pp(mean, sd, n, alpha=alpha)

    assert power == pytest.approx(expected_power, abs=1e-4)
    assert mde == pytest.approx(expected_mde, abs=0.02)
    # The MDE is the effect 80% power could detect: at exactly the MDE the
    # power statement lands on 0.80 (up to the normal-approximation step the
    # pinned formula uses for the power integral).
    at_mde = paired_power(mde / 100.0, sd, n, alpha=alpha)
    assert at_mde == pytest.approx(0.80, abs=0.01)


def test_paired_power_with_a_hac_se_is_lower_than_the_iid_approximation() -> None:
    # A trending series has positive lag-1 autocorrelation, so the HAC standard
    # error is wider than the iid one and the honest power is lower.
    differences = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
    n = len(differences)
    mean = math.fsum(differences) / n
    variance = math.fsum((value - mean) ** 2 for value in differences) / (n - 1)
    sd = math.sqrt(variance)
    test = newey_west_paired_t(differences, lag=1)
    assert test["se"] > sd / math.sqrt(n)

    iid_power = paired_power(mean, sd, n, alpha=0.025)
    hac_power = paired_power(mean, 0.0, n, alpha=0.025, se=test["se"])
    assert hac_power < iid_power
    assert paired_mde_pp(
        mean, 0.0, n, alpha=0.025, se=test["se"]
    ) > paired_mde_pp(mean, sd, n, alpha=0.025)


def test_paired_power_rises_with_the_effect_and_the_sample() -> None:
    powers = [
        paired_power(mean, 1.0, 17, alpha=0.025)
        for mean in (0.0, 0.1, 0.3, 0.6, 1.0)
    ]
    assert all(value is not None for value in powers)
    assert powers == sorted(powers)
    # A zero effect is the null: its rejection rate is the per-test alpha, up
    # to the normal-approximation step of the pinned formula.
    assert 0.0 < powers[0] < 0.05

    # A larger sample can only detect a smaller difference at the same power.
    mdes = [
        paired_mde_pp(0.2, 1.0, n, alpha=0.025) for n in (6, 12, 24, 48)
    ]
    assert all(value is not None for value in mdes)
    assert mdes == sorted(mdes, reverse=True)


def test_paired_power_and_mde_report_none_for_a_degenerate_sample() -> None:
    for n in (0, 1):
        assert paired_power(0.2, 1.0, n, alpha=0.05) is None
        assert paired_mde_pp(0.2, 1.0, n, alpha=0.05) is None

    assert paired_power(0.2, 0.0, 17, alpha=0.05) is None
    assert paired_mde_pp(0.2, 0.0, 17, alpha=0.05) is None
    assert paired_power(0.2, -1.0, 17, alpha=0.05) is None
    assert paired_mde_pp(0.2, -1.0, 17, alpha=0.05) is None

    for bad in (float("nan"), float("inf"), float("-inf")):
        assert paired_power(0.2, bad, 17, alpha=0.05) is None
        assert paired_mde_pp(0.2, bad, 17, alpha=0.05) is None
        assert paired_power(bad, 1.0, 17, alpha=0.05) is None
        assert paired_mde_pp(bad, 1.0, 17, alpha=0.05) is None


def test_paired_power_and_mde_reject_a_bad_alpha_or_count() -> None:
    for bad_alpha in (0.0, 1.0, -0.05, 1.2, float("nan")):
        with pytest.raises(WalkforwardStatsError, match="alpha"):
            paired_power(0.2, 1.0, 17, alpha=bad_alpha)
        with pytest.raises(WalkforwardStatsError, match="alpha"):
            paired_mde_pp(0.2, 1.0, 17, alpha=bad_alpha)

    for bad_n in (True, 17.0, "17"):
        with pytest.raises(WalkforwardStatsError, match="n"):
            paired_power(0.2, 1.0, bad_n, alpha=0.05)  # type: ignore[arg-type]
        with pytest.raises(WalkforwardStatsError, match="n"):
            paired_mde_pp(0.2, 1.0, bad_n, alpha=0.05)  # type: ignore[arg-type]


@pytest.mark.parametrize("mean, sd", [(0.0, 1.0), (0.55, 1.09), (-0.4, 2.3)])
def test_paired_power_and_mde_are_json_safe(mean: float, sd: float) -> None:
    for n in (2, 6, 17, 60):
        for value in (
            paired_power(mean, sd, n, alpha=0.025),
            paired_mde_pp(mean, sd, n, alpha=0.025),
        ):
            encoded = json.dumps(value, allow_nan=False)
            assert json.loads(encoded) == value
