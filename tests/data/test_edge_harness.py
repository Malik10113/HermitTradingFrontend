"""Known-answer and property tests for the edge evaluation harness (A4).

Synthetic data only: every frame is built inline.  Nothing here touches var/ or the sibling repo.
"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness as H


def _epoch(*args: int) -> int:
    return int(datetime(*args, tzinfo=timezone.utc).timestamp())


# ---------------------------------------------------------------------------
# BH-FDR
# ---------------------------------------------------------------------------


def test_bh_known_answer_by_hand():
    # m = 5.  p_(r) * m / r = [0.05, 0.05, 0.05, 0.05, 0.5]; monotone already.
    out = H.bh_fdr([0.01, 0.02, 0.03, 0.04, 0.5], alpha=0.1)
    assert out["q_values"] == pytest.approx([0.05, 0.05, 0.05, 0.05, 0.5])
    assert out["rejected"] == [True, True, True, True, False]


def test_bh_step_up_is_monotone():
    # Raw p*m/r: rank1 0.06, rank2 0.04 -> the rank-1 q is pulled down to 0.04.
    out = H.bh_fdr([0.03, 0.04], alpha=0.05)
    assert out["q_values"] == pytest.approx([0.04, 0.04])
    assert out["rejected"] == [True, True]


def test_bh_none_stays_none_and_not_counted():
    out = H.bh_fdr([0.01, None, 0.02], alpha=0.1)
    # m = 2 non-null: q = [0.01*2/1, None, 0.02*2/2] -> [0.02, None, 0.02]
    assert out["q_values"] == pytest.approx([0.02, None, 0.02])
    assert out["rejected"] == [True, False, True]


def test_bh_all_none_and_empty():
    assert H.bh_fdr([None, None]) == {"q_values": [None, None], "rejected": [False, False]}
    assert H.bh_fdr([]) == {"q_values": [], "rejected": []}


def test_bh_rejects_out_of_range_p():
    with pytest.raises(ValueError):
        H.bh_fdr([1.5])


# ---------------------------------------------------------------------------
# MDE / power verdict
# ---------------------------------------------------------------------------


def test_mde_known_answer_1300():
    # Exact normal quantiles: (1.959963985 + 0.841621234) * 0.5 / sqrt(1300) = 0.0388510...
    # (the brief's 0.038857 comes from rounding z_{0.975} to 1.96 in hand arithmetic).
    value = H.mde(1300)
    assert value == pytest.approx(0.0388510, abs=1e-6)
    assert value == pytest.approx(0.038857, abs=1e-5)


def test_mde_formula_and_degenerate_n():
    assert H.mde(1) is None
    assert H.mde(0) is None
    assert H.mde(4, sd=1.0, alpha=0.05, power=0.8) == pytest.approx((1.959963985 + 0.841621234) * 1.0 / 2.0, abs=1e-6)


def test_power_verdict_flags_underpowered():
    ok = H.power_verdict(1300)
    assert ok["n"] == 1300
    assert ok["effect"] == C.EFFECT_SIZE_PER_SHARE
    assert ok["mde"] == pytest.approx(0.038851, abs=1e-5)
    assert ok["underpowered"] is False
    small = H.power_verdict(1000)
    assert small["mde"] > C.EFFECT_SIZE_PER_SHARE
    assert small["underpowered"] is True
    none = H.power_verdict(1)
    assert none["mde"] is None and none["underpowered"] is True


# ---------------------------------------------------------------------------
# Cluster bootstrap
# ---------------------------------------------------------------------------


def test_bootstrap_constant_values_give_degenerate_ci():
    frame = pl.DataFrame({"match_key": [f"m{i}" for i in range(6) for _ in range(3)], "v": [0.3] * 18})
    ci = H.cluster_bootstrap(frame, "v", n_boot=500, seed=1)
    assert ci.mean == pytest.approx(0.3)
    assert ci.lo == pytest.approx(0.3)
    assert ci.hi == pytest.approx(0.3)
    assert ci.n_clusters == 6
    assert ci.n_rows == 18


def test_bootstrap_weighted_mean_known_answer():
    # cluster a: v=1, w=1 ; cluster b: v=0, w=3 -> (1*1 + 0*3) / (1 + 3) = 0.25
    frame = pl.DataFrame({"match_key": ["a", "b"], "v": [1.0, 0.0], "w": [1.0, 3.0]})
    ci = H.cluster_bootstrap(frame, "v", weight_col="w", n_boot=200, seed=2)
    assert ci.mean == pytest.approx(0.25)
    assert ci.lo is not None and ci.lo <= 0.25 <= ci.hi


def test_bootstrap_is_seeded_and_reproducible():
    rng = np.random.default_rng(11)
    frame = pl.DataFrame(
        {"match_key": [f"m{i % 50}" for i in range(400)], "v": rng.normal(0.02, 0.5, 400).tolist()}
    )
    a = H.cluster_bootstrap(frame, "v", n_boot=300, seed=7)
    b = H.cluster_bootstrap(frame, "v", n_boot=300, seed=7)
    c = H.cluster_bootstrap(frame, "v", n_boot=300, seed=8)
    assert a == b
    assert a.lo is not None and a.hi is not None and a.lo < a.mean < a.hi
    assert (a.lo, a.hi) != (c.lo, c.hi)


def test_bootstrap_drops_nulls_and_handles_few_clusters():
    frame = pl.DataFrame({"match_key": ["a", "a", "b", "c"], "v": [1.0, None, 3.0, None]})
    ci = H.cluster_bootstrap(frame, "v", n_boot=100, seed=3)
    assert ci.n_rows == 2
    assert ci.n_clusters == 2
    assert ci.mean == pytest.approx(2.0)
    single = H.cluster_bootstrap(pl.DataFrame({"match_key": ["a", "a"], "v": [1.0, 2.0]}), "v", n_boot=50)
    assert single.mean == pytest.approx(1.5)
    assert single.lo is None and single.hi is None and single.n_clusters == 1
    empty = H.cluster_bootstrap(pl.DataFrame({"match_key": ["a"], "v": [None]}, schema={"match_key": pl.Utf8, "v": pl.Float64}), "v")
    assert empty == C.CI(None, None, None, 0, 0)


def test_bootstrap_full_scale_runs_and_brackets_mean():
    rng = np.random.default_rng(5)
    n_clusters = 1500
    frame = pl.DataFrame(
        {
            "match_key": [f"k{i:04d}" for i in range(n_clusters) for _ in range(2)],
            "v": rng.normal(0.05, 0.5, 2 * n_clusters).tolist(),
        }
    )
    ci = H.cluster_bootstrap(frame, "v")
    assert ci.n_clusters == n_clusters
    assert ci.lo is not None and ci.hi is not None
    assert ci.lo < ci.mean < ci.hi
    # Each cluster is the mean of 2 rows (row sd 0.5 -> cluster-mean sd 0.5/sqrt(2)); with 1500
    # clusters the 95% CI width is 2 * 1.96 * (0.5/sqrt(2)) / sqrt(1500) ~ 0.0358.
    expected_width = 2 * 1.96 * (0.5 / np.sqrt(2)) / np.sqrt(n_clusters)
    assert ci.hi - ci.lo == pytest.approx(expected_width, rel=0.25)


# ---------------------------------------------------------------------------
# Sign-flip permutation
# ---------------------------------------------------------------------------


def test_sign_flip_small_p_for_clearly_positive_clusters():
    values = [1.0] * 40
    clusters = [f"c{i}" for i in range(40)]
    p = H.sign_flip_pvalue(values, clusters, n_perm=2000, seed=C.SEED)
    # Only the all-plus configuration reaches the observed statistic: p = 1/2001 (floor).
    assert p is not None and p < 0.01


def test_sign_flip_near_half_for_symmetric_clusters():
    values = [1.0 if i % 2 == 0 else -1.0 for i in range(1000)]
    clusters = [f"c{i}" for i in range(1000)]
    p = H.sign_flip_pvalue(values, clusters, n_perm=2000, seed=C.SEED)
    assert p is not None
    assert abs(p - 0.5) < 0.05


def test_sign_flip_uses_cluster_sums_and_empty_is_none():
    # Two rows in one cluster with opposite signs have S_c = 0, so the statistic is always 0.
    p = H.sign_flip_pvalue([1.0, -1.0], ["x", "x"], n_perm=100, seed=1)
    assert p == pytest.approx(1.0)
    assert H.sign_flip_pvalue([], [], n_perm=10) is None
    with pytest.raises(ValueError):
        H.sign_flip_pvalue([1.0], ["a", "b"])


# ---------------------------------------------------------------------------
# T0 test
# ---------------------------------------------------------------------------


def test_t0_passes_for_clearly_positive_and_fails_for_negative():
    rng = np.random.default_rng(21)
    keys = [f"m{i}" for i in range(200)]
    pos = pl.DataFrame({"match_key": keys, "v": rng.normal(0.2, 0.1, 200).tolist()})
    out = H.t0_test(pos, "v", n_boot=500, seed=C.SEED)
    assert set(out) == {"ci", "passed", "n_clusters", "n_rows"}
    assert out["passed"] is True
    assert out["n_clusters"] == 200 and out["n_rows"] == 200
    neg = pl.DataFrame({"match_key": keys, "v": rng.normal(-0.2, 0.1, 200).tolist()})
    assert H.t0_test(neg, "v", n_boot=500, seed=C.SEED)["passed"] is False


def test_t0_fails_when_lower_bound_crosses_zero():
    frame = pl.DataFrame({"match_key": ["a", "b", "c", "d"], "v": [1.0, -1.0, 1.0, -0.9]})
    out = H.t0_test(frame, "v", n_boot=300, seed=4)
    assert out["ci"].mean == pytest.approx(0.025)
    assert out["ci"].lo is not None and out["ci"].lo < 0
    assert out["passed"] is False


# ---------------------------------------------------------------------------
# Folds and purge/embargo
# ---------------------------------------------------------------------------


def _matches() -> pl.DataFrame:
    rows = [
        # key, month, kickoff_s, end_s
        ("nov_a", "2025-11", _epoch(2025, 11, 15, 20, 0), None),
        ("dec_a", "2025-12", _epoch(2025, 12, 15, 15, 0), _epoch(2025, 12, 15, 16, 45)),
        ("dec_edge_embargo", "2025-12", _epoch(2025, 12, 31, 23, 30), None),
        ("dec_edge_purge", "2025-12", _epoch(2025, 12, 31, 23, 30), _epoch(2026, 1, 1, 1, 15)),
        ("dec_no_times", "2025-12", None, None),
        ("jan_a", "2026-01", _epoch(2026, 1, 10, 15, 0), _epoch(2026, 1, 10, 16, 45)),
        ("feb_a", "2026-02", _epoch(2026, 2, 7, 15, 0), _epoch(2026, 2, 7, 16, 45)),
        ("oct_a", "2026-10", _epoch(2026, 10, 3, 15, 0), None),
    ]
    return pl.DataFrame(
        {
            "match_key": [r[0] for r in rows],
            "month": [r[1] for r in rows],
            "kickoff_s": pl.Series([r[2] for r in rows], dtype=pl.Int64),
            "end_s": pl.Series([r[3] for r in rows], dtype=pl.Int64),
        }
    )


def test_make_folds_walk_forward_order_and_exclusion():
    folds = H.make_folds(_matches())
    assert [f.test_month for f in folds] == ["2026-01", "2026-02"]
    assert folds[0].train_months == ("2025-11", "2025-12")
    assert folds[1].train_months == ("2025-11", "2025-12", "2026-01")
    assert all(isinstance(f, C.Fold) for f in folds)
    # 2026-10 is excluded and is not a test month: it never appears as train or test.
    assert all("2026-10" not in f.train_months for f in folds)


def test_make_folds_skips_absent_test_months_and_honours_excluded():
    folds = H.make_folds(_matches(), excluded=("2025-11",))
    assert folds[0].train_months == ("2025-12",)
    # 2026-03 is a test month with no data: no fold for it.
    assert "2026-03" not in [f.test_month for f in folds]


def test_split_matches_purge_and_embargo_for_2026_01_fold():
    matches = _matches()
    fold = H.make_folds(matches, ("2026-01",))[0]
    parts = H.split_matches(matches, fold, embargo_s=C.EMBARGO_S)
    assert parts["test"] == {"jan_a"}
    # 23:30 kickoff, no end: span ends at 23:30 on 2025-12-31, inside the 24 h embargo window.
    assert "dec_edge_embargo" in parts["embargoed"]
    assert "dec_edge_embargo" not in parts["train"]
    # Ends at 01:15 on 2026-01-01: span overlaps the test month, so it is purged.
    assert "dec_edge_purge" in parts["purged"]
    # No times: span end is the last second of its month (2025-12-31 23:59:59), inside the embargo.
    assert "dec_no_times" in parts["embargoed"]
    assert parts["train"] == {"nov_a", "dec_a"}
    # Test-month and post-window matches never leak into train.
    assert "feb_a" not in parts["train"] and "oct_a" not in parts["train"]
    assert parts["train"].isdisjoint(parts["purged"] | parts["embargoed"] | parts["test"])


def test_split_matches_with_zero_embargo_keeps_pre_midnight_match():
    matches = _matches()
    fold = H.make_folds(matches, ("2026-01",))[0]
    parts = H.split_matches(matches, fold, embargo_s=0)
    # Without an embargo the 23:30 match (no end) is a training match; the purged one stays purged.
    assert "dec_edge_embargo" in parts["train"]
    assert "dec_edge_purge" in parts["purged"]
    assert "dec_no_times" in parts["train"]
    assert parts["embargoed"] == set()


def test_split_matches_rejects_negative_embargo():
    matches = _matches()
    fold = H.make_folds(matches, ("2026-01",))[0]
    with pytest.raises(ValueError):
        H.split_matches(matches, fold, embargo_s=-1)
