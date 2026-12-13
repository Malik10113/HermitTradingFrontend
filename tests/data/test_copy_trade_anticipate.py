"""Offline tests for the anticipation model.

Hand-built frames and ``tmp_path`` parquet fixtures only: no real panel, no
``var/`` writes, no network and no wall clock.  The synthetic panels are tiny
and the model is numpy-only, so the whole file runs in a few seconds.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import anticipate
from tests.data._helpers import load_script as _load_script

BASE_TS = 1_746_057_600  # 2025-05-01T00:00:00Z


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_anticipate")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _fills(
    rows: list[tuple[int, int, str, float, int | None]] | None = None,
) -> pl.DataFrame:
    rows = rows or [(1, BASE_TS + 1_000, "taker", 10.0, 5_000)]
    return pl.DataFrame(
        {
            "token_id": [row[0] for row in rows],
            "timestamp": [row[1] for row in rows],
            "role": [row[2] for row in rows],
            "cost_usd": [row[3] for row in rows],
            "phase": ["pre_match"] * len(rows),
            "time_to_kickoff_s": [row[4] for row in rows],
        }
    )


def _prices(
    *,
    token_id: int = 1,
    start: int = 0,
    stop: int = 20_000,
    step: int = 1_000,
) -> pl.DataFrame:
    stamps = list(range(start, stop + 1, step))
    # A varying but deterministic print so the distinct-price features exist.
    values = [0.40 + 0.05 * (index % 5) for index in range(len(stamps))]
    return pl.DataFrame(
        {
            "token_id": [token_id] * len(stamps),
            "timestamp": [BASE_TS + value for value in stamps],
            "price": values,
            "kickoff_ts": [BASE_TS + 100_000] * len(stamps),
            "end_ts": [BASE_TS + 200_000] * len(stamps),
        }
    )


# ---------------------------------------------------------------------------
# Sampler
# ---------------------------------------------------------------------------


def test_sampler_is_deterministic_with_the_frozen_ratio() -> None:
    fills = _fills(
        [
            (1, BASE_TS + 1_000, "taker", 10.0, 5_000),
            (1, BASE_TS + 5_000, "taker", 20.0, 5_000),
            (1, BASE_TS + 9_000, "taker", 30.0, 5_000),
        ]
    )
    # A ten-million-second span makes a 60 s exclusion collision negligible.
    prices = _prices(stop=10_000_000, step=1_000)

    first = anticipate.sample_buckets(fills, prices, seed=20261209)
    second = anticipate.sample_buckets(fills, prices, seed=20261209)

    assert first.equals(second)
    assert first["label"].sum() == 3
    assert first.filter(pl.col("label") == 1).height == 3
    assert first.filter(pl.col("label") == 0).height == 12
    assert set(anticipate.FEATURES).issubset(first.columns)
    assert {"label", "month"}.issubset(first.columns)


def test_sampler_exclusion_and_prediction_window() -> None:
    fills = _fills([(1, BASE_TS + 1_000, "taker", 10.0, 5_000)])
    prices = _prices(start=0, stop=3_000, step=1)

    dataset = anticipate.sample_buckets(
        fills, prices, seed=11, negatives_per_positive=200, lead_s=5
    )
    negatives = dataset.filter(pl.col("label") == 0)
    assert negatives.height > 0
    distance = (negatives["timestamp"] - (BASE_TS + 1_000)).abs()
    assert (distance >= 60).all()

    # The negative's own 5 s window is (instant, bucket]; with lead_s = 120
    # the window reaches further than the 60 s exclusion, so the window rule
    # must drop buckets that the exclusion alone would keep.
    wide = anticipate.sample_buckets(
        fills, prices, seed=11, negatives_per_positive=200, lead_s=120
    )
    kept = wide.filter(pl.col("label") == 0)["timestamp"]
    assert not ((kept > BASE_TS + 1_000) & (kept <= BASE_TS + 1_120)).any()


def test_sampler_features_are_causal_and_do_not_use_their_own_fill() -> None:
    early = _fills([(1, BASE_TS + 1_000, "taker", 10.0, 5_000)])
    early_features = anticipate.sample_buckets(
        early, _prices(stop=20_000, step=100), negatives_per_positive=0
    ).filter(pl.col("label") == 1)

    # A later fill (at 9,000 s instead of 2,000 s) must not change the earlier
    # row's features: nothing at or after the instant may leak in.
    later = _fills(
        [
            (1, BASE_TS + 1_000, "taker", 10.0, 5_000),
            (1, BASE_TS + 9_000, "maker", 99.0, 5_000),
        ]
    )
    moved = anticipate.sample_buckets(
        later, _prices(stop=20_000, step=100), negatives_per_positive=0
    ).filter(pl.col("label") == 1)

    assert early_features.equals(moved)
    row = early_features.row(0, named=True)
    assert row["fills_60s"] == 0.0
    assert row["trail_flow_60s"] == 0.0
    assert row["trail_flow_300s"] == 0.0
    assert row["secs_since_cohort_fill"] is None


def test_sampler_rejects_a_non_positive_lead() -> None:
    with pytest.raises(ValueError):
        anticipate.sample_buckets(_fills(), _prices(), lead_s=0)


def _flow_row(rows: list[tuple[int, int, str, float | None, int | None]]) -> dict:
    """Features of the positive that is the last fill, at ``BASE_TS + 5_000``.

    The prediction instant is 60 s before that fill, so the trailing 60 s
    window holds the fills placed in the 100 s and 90 s before the fill.
    """

    frame = anticipate.sample_buckets(
        _fills(rows), _prices(stop=20_000, step=100), lead_s=60, negatives_per_positive=0
    ).filter((pl.col("label") == 1) & (pl.col("timestamp") == BASE_TS + 5_000))
    assert frame.height == 1
    return frame.row(0, named=True)


def test_missing_role_column_raises_naming_the_column() -> None:
    fills = _fills().drop("role")
    with pytest.raises(ValueError, match="role"):
        anticipate.sample_buckets(fills, _prices(), negatives_per_positive=0)


def test_null_cost_is_excluded_from_the_flow_sum_not_summed_as_zero() -> None:
    row = _flow_row(
        [
            (1, BASE_TS + 4_900, "taker", 10.0, 5_000),
            (1, BASE_TS + 4_910, "taker", None, 5_000),
            (1, BASE_TS + 5_000, "taker", 4.0, 5_000),
        ]
    )
    # The unpriced fill still counts as a fill but adds nothing to the flow.
    assert row["fills_60s"] == 2.0
    assert row["trail_flow_60s"] == pytest.approx(10.0)


def test_window_with_only_unpriced_fills_has_null_flow_not_zero() -> None:
    row = _flow_row(
        [
            (1, BASE_TS + 4_900, "taker", None, 5_000),
            (1, BASE_TS + 5_000, "taker", 4.0, 5_000),
        ]
    )
    assert row["fills_60s"] == 1.0
    assert row["trail_flow_60s"] is None


def test_positive_after_a_cohort_fill_within_60s_is_dropped() -> None:
    fills = _fills(
        [
            (1, BASE_TS + 1_000, "taker", 10.0, 5_000),
            (1, BASE_TS + 1_030, "taker", 10.0, 5_000),
        ]
    )
    dataset = anticipate.sample_buckets(
        fills, _prices(stop=20_000, step=100), negatives_per_positive=0
    )
    positives = dataset.filter(pl.col("label") == 1)
    assert positives.height == 1
    assert positives["timestamp"].to_list() == [BASE_TS + 1_000]
    assert anticipate.positive_counts(fills) == {
        "taker_fills": 2,
        "matched_positives": 1,
        "dropped_by_matching": 1,
    }


def test_positive_exactly_60s_after_is_kept_and_same_second_does_not_disqualify() -> None:
    spaced = _fills(
        [
            (1, BASE_TS + 1_000, "taker", 10.0, 5_000),
            (1, BASE_TS + 1_060, "taker", 10.0, 5_000),
        ]
    )
    dataset = anticipate.sample_buckets(
        spaced, _prices(stop=20_000, step=100), negatives_per_positive=0
    )
    assert dataset.filter(pl.col("label") == 1)["timestamp"].to_list() == [
        BASE_TS + 1_000,
        BASE_TS + 1_060,
    ]
    assert anticipate.positive_counts(spaced)["matched_positives"] == 2

    same_second = _fills(
        [
            (1, BASE_TS + 1_000, "taker", 10.0, 5_000),
            (1, BASE_TS + 1_000, "taker", 20.0, 5_000),
        ]
    )
    kept = anticipate.sample_buckets(
        same_second, _prices(stop=20_000, step=100), negatives_per_positive=0
    )
    assert kept.filter(pl.col("label") == 1).height == 2
    assert anticipate.positive_counts(same_second) == {
        "taker_fills": 2,
        "matched_positives": 2,
        "dropped_by_matching": 0,
    }


def test_matched_classes_share_the_60s_window() -> None:
    fills = _fills(
        [
            (1, BASE_TS + 1_000, "taker", 10.0, 5_000),
            (1, BASE_TS + 1_030, "taker", 11.0, 5_000),  # burst: dropped
            (1, BASE_TS + 5_000, "taker", 12.0, 5_000),  # isolated
            (1, BASE_TS + 5_050, "maker", 13.0, 5_000),
            (1, BASE_TS + 9_000, "taker", 14.0, 5_000),  # 3,950 s after a fill
            (1, BASE_TS + 12_000, "maker", 15.0, 5_000),
            (1, BASE_TS + 12_030, "taker", 16.0, 5_000),  # 30 s after a maker: dropped
        ]
    )
    dataset = anticipate.sample_buckets(
        fills, _prices(stop=20_000, step=1), seed=20261209
    )

    positives = dataset.filter(pl.col("label") == 1)
    assert positives["timestamp"].to_list() == [
        BASE_TS + 1_000,
        BASE_TS + 5_000,
        BASE_TS + 9_000,
    ]
    assert anticipate.positive_counts(fills) == {
        "taker_fills": 5,
        "matched_positives": 3,
        "dropped_by_matching": 2,
    }

    fills_60s = positives["fills_60s"].drop_nulls()
    trail_flow_60s = positives["trail_flow_60s"].drop_nulls()
    secs = positives["secs_since_cohort_fill"].drop_nulls()
    assert (fills_60s == 0).all()
    assert (trail_flow_60s == 0).all()
    assert (secs >= 55).all()


# ---------------------------------------------------------------------------
# Logistic
# ---------------------------------------------------------------------------


def test_logistic_converges_on_separable_data() -> None:
    x = np.array([[0.0], [0.1], [0.2], [10.0], [10.1], [10.2]])
    y = np.array([0.0, 0.0, 0.0, 1.0, 1.0, 1.0])
    weights = anticipate.fit_logistic(x, y, c=1.0, iterations=200)
    score = np.column_stack([np.ones(x.shape[0]), x]) @ weights
    assert anticipate._auc(y, score) >= 0.9


def test_logistic_l2_shrinks_as_c_falls_and_is_deterministic() -> None:
    x = np.linspace(-3.0, 3.0, 40).reshape(-1, 1)
    y = (x[:, 0] > 0).astype(float)
    y[[5, 14, 25, 34]] = 1.0 - y[[5, 14, 25, 34]]  # overlapping classes

    tight = anticipate.fit_logistic(x, y, c=0.01, iterations=200)
    loose = anticipate.fit_logistic(x, y, c=100.0, iterations=200)
    assert np.linalg.norm(tight[1:]) < np.linalg.norm(loose[1:])

    again = anticipate.fit_logistic(x, y, c=0.01, iterations=200)
    assert np.array_equal(tight, again)


# ---------------------------------------------------------------------------
# Walk-forward
# ---------------------------------------------------------------------------


def test_fold_training_includes_a_month_below_the_floor() -> None:
    # 2026-01 has 1 positive (below a floor of 2): it is not a test month, but
    # the test month 2026-02 trains on it, as the registered rule states.
    dataset = pl.DataFrame(
        {
            "month": ["2026-01", "2026-02", "2026-02", "2026-02", "2026-02", "2026-02"],
            "label": [1, 1, 1, 0, 0, 0],
        }
    )
    specs = anticipate._fold_specs(dataset, months=1, min_positives=2)
    assert specs == [("2026-02", ["2026-01"])]


def test_fold_specs_respect_ordering_and_skip_a_low_month() -> None:
    dataset = pl.DataFrame(
        {
            "month": ["2026-01", "2026-01", "2026-02", "2026-03", "2026-03"],
            "label": [1, 1, 1, 1, 1],
        }
    )
    specs = anticipate._fold_specs(dataset, months=2, min_positives=1)
    assert [month for month, _ in specs] == ["2026-02", "2026-03"]
    for month, train_months in specs:
        assert month not in train_months
        assert all(value < month for value in train_months)

    skipped = anticipate._fold_specs(dataset, months=3, min_positives=2)
    assert [month for month, _ in skipped] == ["2026-01", "2026-03"]
    assert "2026-02" not in [month for month, _ in skipped]


def _separating_dataset() -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    for month in ("2026-01", "2026-02", "2026-03"):
        for feature, label in ((2.0, 1), (1.0, 1), (-1.0, 0), (-2.0, 0)):
            row: dict[str, object] = {
                "label": label,
                "month": month,
                "token_id": 1,
                "timestamp": BASE_TS,
            }
            row.update({name: 0.0 for name in anticipate.FEATURES})
            row["price"] = feature
            rows.append(row)
    return pl.DataFrame(rows)


def test_walk_forward_pools_hand_computed_auc() -> None:
    summary = anticipate.walk_forward(
        _separating_dataset(), months=2, min_positives=1
    )
    # Perfect separation on the single informative feature: AUC is exactly 1
    # by hand, and the two test months contribute four rows each.
    assert summary["pooled_auc"] == 1.0
    assert summary["pooled_n"] == 8
    assert [cell["month"] for cell in summary["monthly"]] == [
        "2026-02",
        "2026-03",
    ]
    assert all(cell["n"] == 4 and cell["positives"] == 2 for cell in summary["monthly"])
    assert summary["brier_skill"] is not None and summary["brier_skill"] > 0


def test_walk_forward_handles_an_empty_dataset() -> None:
    summary = anticipate.walk_forward(pl.DataFrame({"label": []}))
    assert summary["pooled_auc"] is None
    assert summary["monthly"] == []
    assert summary["pooled_n"] == 0


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------


def _summary(auc: float, skill: float, good_months: int) -> dict[str, object]:
    monthly = []
    for index in range(6):
        monthly.append(
            {
                "month": f"2026-{index + 1:02d}",
                "auc": 0.60 if index < good_months else 0.50,
                "n": 1_000,
                "positives": 200,
            }
        )
    return {
        "pooled_auc": auc,
        "monthly": monthly,
        "brier_skill": skill,
        "calibration_slope": 1.0,
        "calibration_intercept": 0.0,
        "top_decile_lift": 1.0,
        "pooled_n": 6_000,
    }


@pytest.mark.parametrize(
    ("auc", "skill", "good_months", "expected"),
    [
        (0.61, 0.10, 4, "predictable"),
        (0.60, 0.001, 4, "predictable"),
        (0.59, 0.10, 6, "not_predictable"),
        (0.61, -0.01, 6, "not_predictable"),
        (0.61, 0.10, 3, "not_predictable"),
        (0.60, 0.0, 6, "not_predictable"),
    ],
)
def test_verdict_acceptance_combinations(
    auc: float, skill: float, good_months: int, expected: str
) -> None:
    assert anticipate.verdict(_summary(auc, skill, good_months)) == expected


def _monthly_summary(aucs: list[float | None]) -> dict[str, object]:
    summary = _summary(0.61, 0.10, 6)
    summary["monthly"] = [
        {"month": f"2026-{index + 1:02d}", "auc": auc, "n": 10, "positives": 5}
        for index, auc in enumerate(aucs)
    ]
    return summary


def test_verdict_zero_test_months_is_insufficient_data() -> None:
    summary = _monthly_summary([])
    summary["pooled_auc"] = None
    summary["brier_skill"] = None
    assert anticipate.verdict(summary) == "insufficient_data"
    assert anticipate.verdict_reason(summary) == (
        "0 evaluated test months; 6 are required for a predictability verdict"
    )


@pytest.mark.parametrize("months", [1, 5])
def test_verdict_fewer_than_six_test_months_is_insufficient_data(months: int) -> None:
    # Would be predictable under the acceptance rule if six months existed.
    summary = _monthly_summary([0.60] * months)
    assert anticipate.verdict(summary) == "insufficient_data"
    assert anticipate.verdict_reason(summary) == (
        f"{months} evaluated test months; 6 are required for a predictability verdict"
    )


def test_verdict_month_without_an_auc_does_not_count_as_evaluated() -> None:
    summary = _monthly_summary([0.60, 0.60, 0.60, 0.60, 0.60, None])
    assert anticipate.evaluated_test_months(summary) == 5
    assert anticipate.verdict(summary) == "insufficient_data"


def test_verdict_six_evaluated_months_applies_the_existing_rule() -> None:
    assert anticipate.verdict_reason(_monthly_summary([0.60] * 6)) is None
    assert anticipate.verdict(_monthly_summary([0.60] * 6)) == "predictable"
    assert anticipate.verdict(_monthly_summary([0.50] * 6)) == "not_predictable"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _write_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    panel = pl.DataFrame(
        {
            "wallet": ["0xabc"] * 6,
            "token_id": [0] * 6,
            "condition_id": ["c1"] * 6,
            "token_symbol": ["YES"] * 6,
            "timestamp": [
                BASE_TS + 100,
                BASE_TS + 400,
                BASE_TS + 700,
                BASE_TS + 1_000,
                BASE_TS + 4_200,
                BASE_TS + 4_600,
            ],
            "role": ["maker", "taker", "maker", "taker", "taker", "maker"],
            "cost_usd": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            "phase": ["pre_match"] * 6,
            "time_to_kickoff_s": [5_000] * 6,
        }
    )
    panel_path = tmp_path / "panel.parquet"
    panel.write_parquet(panel_path)

    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            # Window [2025-04-08, 2025-06-01) covers the fixture's 2025-05 fills.
            {"memberships": {"consistency_primary": {"2025-03": ["0xabc"]}}}
        ),
        encoding="utf-8",
    )

    events = pl.DataFrame(
        {
            "condition_id": ["c1"] * 10,
            "token_symbol": ["YES"] * 10,
            "timestamp": [
                BASE_TS + 50,
                BASE_TS + 90,
                BASE_TS + 150,
                BASE_TS + 390,
                BASE_TS + 690,
                BASE_TS + 990,
                BASE_TS + 4_100,
                BASE_TS + 4_500,
                BASE_TS + 4_700,
                BASE_TS + 4_900,
            ],
            "exec_price": [0.40, 0.42, 0.45, 0.50, 0.48, 0.52, 0.55, 0.60, 0.58, 0.62],
            "actual_kickoff_utc": [BASE_TS + 100_000] * 10,
            "actual_end_utc": [BASE_TS + 200_000] * 10,
        }
    ).with_columns(
        pl.from_epoch("actual_kickoff_utc", time_unit="s")
        .dt.replace_time_zone("UTC")
        .alias("actual_kickoff_utc"),
        pl.from_epoch("actual_end_utc", time_unit="s")
        .dt.replace_time_zone("UTC")
        .alias("actual_end_utc"),
    )
    events_path = tmp_path / "events.parquet"
    events.write_parquet(events_path)
    return panel_path, membership_path, events_path


def test_runner_missing_panel_exits_two(tmp_path: Path, script, capsys) -> None:
    code = script.main(["--panel", str(tmp_path / "absent.parquet")])
    captured = capsys.readouterr()
    assert code == 2
    assert len(captured.err.strip().splitlines()) == 1
    assert "missing panel input" in captured.err


def test_runner_artifact_is_byte_deterministic(tmp_path: Path, script) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    preregistration = Path(config.ROOT) / "docs" / (
        "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md"
    )
    kwargs = {
        "panel_path": panel_path,
        "membership_path": membership_path,
        "events_path": events_path,
        "preregistration_path": preregistration,
    }
    first = json.dumps(script.build_artifact(**kwargs), sort_keys=True, indent=2)
    second = json.dumps(script.build_artifact(**kwargs), sort_keys=True, indent=2)
    assert first == second

    out_a = tmp_path / "a.json"
    out_b = tmp_path / "b.json"
    note_a = tmp_path / "a.md"
    note_b = tmp_path / "b.md"
    argv = [
        "--panel",
        str(panel_path),
        "--membership",
        str(membership_path),
        "--events",
        str(events_path),
        "--prereg",
        str(preregistration),
    ]
    assert script.main([*argv, "--out", str(out_a), "--note", str(note_a)]) == 0
    assert script.main([*argv, "--out", str(out_b), "--note", str(note_b)]) == 0
    assert out_a.read_bytes() == out_b.read_bytes()
    assert note_a.read_bytes() == note_b.read_bytes()

    artifact = json.loads(out_a.read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_anticipation_v2"
    counts = artifact["dataset"]
    assert counts["taker_fills"] == counts["matched_positives"] + counts["dropped_by_matching"]
    # One month of fixture data cannot clear any floor: no test month exists.
    assert artifact["verdict"] == "insufficient_data"
    assert artifact["verdict_reason"].startswith("0 evaluated test months")
    assert artifact["dataset"]["features"] == list(anticipate.FEATURES)
    assert artifact["preregistration"]["sha256"]


DECISION_WALLET = "0x" + "aa" * 20
OTHER_VARIANT_WALLET = "0x" + "bb" * 20
# Decision month 2025-05 -> window [2025-06-08, 2025-10-01) UTC.
MAY_20 = 1_747_699_200  # 2025-05-20T00:00:00Z, before the window
JUN_20 = 1_750_377_600  # 2025-06-20T00:00:00Z, inside the window
OCT_02 = 1_759_363_200  # 2025-10-02T00:00:00Z, after the window
KICKOFF = OCT_02 + 10 * 86_400


def test_runner_feeds_only_decision_window_fills_to_the_sampler(
    tmp_path: Path, script, monkeypatch
) -> None:
    stamps = [MAY_20, JUN_20, JUN_20 + 60, JUN_20 + 120, OCT_02, JUN_20 + 180]
    wallets = [DECISION_WALLET] * 5 + [OTHER_VARIANT_WALLET]
    panel = pl.DataFrame(
        {
            "wallet": wallets,
            "token_id": [0] * len(wallets),
            "condition_id": ["c1"] * len(wallets),
            "token_symbol": ["YES"] * len(wallets),
            "timestamp": stamps,
            "role": ["taker"] * len(wallets),
            "cost_usd": [1.0] * len(wallets),
            "phase": ["pre_match"] * len(wallets),
            "time_to_kickoff_s": [KICKOFF - ts for ts in stamps],
        }
    )
    panel_path = tmp_path / "panel.parquet"
    panel.write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            {
                "memberships": {
                    "consistency_primary": {"2025-05": [DECISION_WALLET]},
                    "consistency_secondary": {"2025-05": [OTHER_VARIANT_WALLET]},
                }
            }
        ),
        encoding="utf-8",
    )
    grid = range(MAY_20 - 86_400, OCT_02 + 86_400, 3_600)
    events = pl.DataFrame(
        {
            "condition_id": ["c1"] * len(grid),
            "token_symbol": ["YES"] * len(grid),
            "timestamp": list(grid),
            "exec_price": [0.40 + 0.05 * (index % 5) for index in range(len(grid))],
            "actual_kickoff_utc": [KICKOFF] * len(grid),
            "actual_end_utc": [KICKOFF + 3_600] * len(grid),
        }
    ).with_columns(
        pl.from_epoch("actual_kickoff_utc", time_unit="s")
        .dt.replace_time_zone("UTC")
        .alias("actual_kickoff_utc"),
        pl.from_epoch("actual_end_utc", time_unit="s")
        .dt.replace_time_zone("UTC")
        .alias("actual_end_utc"),
    )
    events_path = tmp_path / "events.parquet"
    events.write_parquet(events_path)

    received: list[pl.DataFrame] = []
    real_sample_buckets = script.anticipate.sample_buckets

    def record(cohort, prices):
        received.append(cohort)
        return real_sample_buckets(cohort, prices)

    monkeypatch.setattr(script.anticipate, "sample_buckets", record)
    script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )

    cohort = received[0]
    assert set(cohort.get_column("timestamp").to_list()) == {
        JUN_20,
        JUN_20 + 60,
        JUN_20 + 120,
    }
    assert OTHER_VARIANT_WALLET not in cohort.get_column("wallet").to_list()


def test_runner_records_full_input_provenance_hashes(tmp_path: Path, script) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )

    def digest(path: Path) -> str:
        return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()

    inputs = artifact["inputs"]
    assert inputs["panel"]["sha256"] == digest(panel_path)
    assert inputs["membership"]["sha256"] == digest(membership_path)
    assert inputs["events"]["sha256"] == digest(events_path)
    # The short panel hash stays as it was; it is a prefix of the full one.
    assert artifact["panel"]["sha256_16"] == inputs["panel"]["sha256"][len("sha256:") :][:16]
    assert artifact["preregistration"]["sha256"] == hashlib.sha256(
        script.REGISTRY[-1].path.read_bytes()
    ).hexdigest()


def _runner_argv(panel_path: Path, membership_path: Path, events_path: Path, *extra: str) -> list[str]:
    return [
        "--panel",
        str(panel_path),
        "--membership",
        str(membership_path),
        "--events",
        str(events_path),
        *extra,
    ]


def test_runner_refuses_an_unregistered_prereg_file(tmp_path: Path, script, capsys) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    prereg_path = tmp_path / "prereg_alt.md"
    prereg_path.write_text("alternative registration fixture\n", encoding="utf-8")
    out = tmp_path / "out.json"
    code = script.main(
        _runner_argv(
            panel_path,
            membership_path,
            events_path,
            "--prereg",
            str(prereg_path),
            "--out",
            str(out),
        )
    )
    assert code == 2
    assert "is not a pinned preregistration" in capsys.readouterr().err
    assert not out.exists()


def test_runner_refuses_a_registration_whose_bytes_changed(
    tmp_path: Path, script, monkeypatch, capsys
) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    registered = tmp_path / "registered.md"
    registered.write_bytes(b"pinned registration fixture\n")
    pin = hashlib.sha256(registered.read_bytes()).hexdigest()
    entry = dataclasses.replace(script.REGISTRY[-1], path=registered, sha256=pin)
    monkeypatch.setattr(script, "REGISTRY", (entry,))
    out = tmp_path / "out.json"
    argv = _runner_argv(
        panel_path,
        membership_path,
        events_path,
        "--prereg",
        str(registered),
        "--out",
        str(out),
        "--note",
        str(tmp_path / "note.md"),
    )
    # The pinned bytes are accepted.
    assert script.main(argv) == 0
    assert out.exists()

    registered.write_bytes(b"pinned registration fixture, edited\n")
    out.unlink()
    assert script.main(argv) == 2
    assert "does not match the pinned sha256" in capsys.readouterr().err
    assert not out.exists()


def test_registry_pins_match_the_committed_registration_files(script) -> None:
    assert [entry.schema for entry in script.REGISTRY] == [
        "copy_trade_anticipation_v2",
        "copy_trade_anticipation_v3",
        "copy_trade_anticipation_v4",
    ]
    for entry in script.REGISTRY:
        assert _sha256(entry.path) == entry.sha256, entry.path.name


def test_default_registration_is_v5(script) -> None:
    assert script.PREREGISTRATION == script.REGISTRY_V5[-1].path
    assert script.PREREGISTRATION.name == "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md"
    entry = script.resolve_registration(script.PREREGISTRATION)
    assert entry.schema == "copy_trade_anticipation_v5"
    assert entry.phase_matched


def test_registry_v4_is_still_selectable_with_floor_200(script) -> None:
    assert script.REGISTRY[-1].path.name == "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md"
    entry = script.resolve_registration(script.REGISTRY[-1].path)
    assert entry.schema == "copy_trade_anticipation_v4"
    assert entry.min_positives == 200
    assert entry.default_out.name == "copy_trade_anticipation_v4.json"
    assert entry.default_note.name == "copy_trade_anticipation_v4_note.md"


def test_registry_v2_and_v3_keep_the_2000_floor(script) -> None:
    for name in (
        "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md",
        "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V3_2026-12-11.md",
    ):
        entry = script.resolve_registration(Path(config.ROOT) / "docs" / name)
        assert entry.min_positives == 2_000


def test_runner_passes_the_registry_floor_to_the_walk_forward(
    tmp_path: Path, script, monkeypatch
) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    floors: list[int] = []
    real_walk_forward = script.anticipate.walk_forward

    def record(dataset, **kwargs):
        floors.append(kwargs["min_positives"])
        return real_walk_forward(dataset, **kwargs)

    monkeypatch.setattr(script.anticipate, "walk_forward", record)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )
    assert floors == [200]
    assert artifact["schema"] == "copy_trade_anticipation_v4"
    assert artifact["preregistration"]["sha256"] == script.resolve_registration(
        script.REGISTRY[-1].path
    ).sha256


def test_runner_missing_prereg_exits_two(tmp_path: Path, script, capsys) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    code = script.main(
        [
            "--panel",
            str(panel_path),
            "--membership",
            str(membership_path),
            "--events",
            str(events_path),
            "--prereg",
            str(tmp_path / "absent.md"),
        ]
    )
    assert code == 2
    assert "missing preregistration input" in capsys.readouterr().err


def _share_dataset(
    per_month: tuple[tuple[tuple[float | None, ...], tuple[float | None, ...]], ...],
) -> pl.DataFrame:
    """Rows per month: (positive fills_60s values, negative fills_60s values)."""

    rows: list[dict[str, object]] = []
    for index, (positive_fills, negative_fills) in enumerate(per_month):
        month = f"2026-0{index + 1}"
        for label, fills, price in (
            (1, positive_fills, 2.0),
            (0, negative_fills, -1.0),
        ):
            for fill in fills:
                row: dict[str, object] = {
                    "label": label,
                    "month": month,
                    "token_id": 1,
                    "timestamp": BASE_TS,
                }
                row.update({name: 0.0 for name in anticipate.FEATURES})
                row["price"] = price
                row["fills_60s"] = fill
                rows.append(row)
    return pl.DataFrame(rows, schema_overrides={"fills_60s": pl.Float64})


def test_fills_60s_nonzero_share_is_recorded_per_class(
    tmp_path: Path, script, monkeypatch
) -> None:
    # Hand-counted: positives 0,2,1,3,0,0 -> 3 of 6 non-zero = 0.5.
    # Negatives 0,null,0,1,0,0 -> null excluded, 1 of 5 non-zero = 0.2.
    dataset = _share_dataset(
        (
            ((0.0, 2.0), (0.0, None)),
            ((1.0, 3.0), (0.0, 1.0)),
            ((0.0, 0.0), (0.0, 0.0)),
        )
    )
    monkeypatch.setattr(script.anticipate, "sample_buckets", lambda *_: dataset)
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )
    share = artifact["diagnostics"]["fills_60s_nonzero_share"]
    assert share == pytest.approx({"positive": 0.5, "negative": 0.2})


def test_fills_60s_nonzero_share_is_none_for_an_empty_class(
    tmp_path: Path, script, monkeypatch
) -> None:
    dataset = _share_dataset((((), (0.0, 1.0)), ((), (0.0, 0.0))))
    monkeypatch.setattr(script.anticipate, "sample_buckets", lambda *_: dataset)
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )
    share = artifact["diagnostics"]["fills_60s_nonzero_share"]
    assert share["positive"] is None
    assert share["negative"] == pytest.approx(1 / 4)


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------

V4_SCHEMA = "copy_trade_anticipation_v4"
V4_EXPECTED = [
    "2025-12",
    "2026-01",
    "2026-02",
    "2026-03",
    "2026-04",
    "2026-05",
]


def _note_artifact(schema: str, monthly: list[tuple[str, float | None]]) -> dict:
    """A hand-built artifact: the note is rendered from it alone."""

    return {
        "schema": schema,
        "verdict": "insufficient_data",
        "verdict_reason": (
            f"{sum(1 for _, auc in monthly if auc is not None)} evaluated test "
            "months; 6 are required for a predictability verdict"
        ),
        "summary": {
            "pooled_auc": None,
            "brier_skill": None,
            "calibration_slope": None,
            "calibration_intercept": None,
            "top_decile_lift": None,
            "pooled_n": 0,
            "monthly": [
                {"month": month, "auc": auc, "n": 10, "positives": 5}
                for month, auc in monthly
            ],
        },
        "dataset": {
            "positives": 0,
            "negatives": 0,
            "taker_fills": 0,
            "matched_positives": 0,
            "dropped_by_matching": 0,
            "features": list(anticipate.FEATURES),
        },
        "limitations": ["fixture limitation"],
        "preregistration": {"path": "docs/fixture.md", "sha256": "f" * 64},
        "panel": {"path": "var/fixture.parquet", "sha256_16": "f" * 16},
    }


def test_v4_note_carries_the_registered_disclosure(script) -> None:
    note = script.render_note(
        _note_artifact(V4_SCHEMA, [(month, 0.6) for month in V4_EXPECTED])
    )
    assert "## Disclosure" in note
    assert "commit `2572ac6`" in note
    assert "v2 (`copy_trade_anticipation.json`) is superseded" in note
    assert "its `not_predictable` verdict rests on zero test months and is vacuous" in note
    assert "floor of 2,000 positives per month was met by no test month" in note


def test_v4_note_expected_months_match_the_evaluated_months(script) -> None:
    note = script.render_note(
        _note_artifact(V4_SCHEMA, [(month, 0.6) for month in V4_EXPECTED])
    )
    assert "- expected test months (registration): 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05" in note
    assert "- evaluated test months (artifact): 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05" in note
    assert "**Match.** The evaluated test months are the expected test months." in note
    assert "**Mismatch.**" not in note


def test_v4_note_flags_a_mismatch_and_names_the_difference(script) -> None:
    # 2026-05 has no AUC, so it is not evaluated; 2026-08 is evaluated but not expected.
    monthly = [(month, 0.6) for month in V4_EXPECTED[:-1]]
    monthly += [("2026-05", None), ("2026-08", 0.6)]
    note = script.render_note(_note_artifact(V4_SCHEMA, monthly))
    assert "- evaluated test months (artifact): 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-08" in note
    assert "**Mismatch.** The run is not read as a v4 result" in note
    assert "Missing from the evaluated set: 2026-05." in note
    assert "Evaluated but not expected: 2026-08." in note
    assert "**Match.**" not in note


def test_v4_note_with_no_evaluated_month_reports_none(script) -> None:
    note = script.render_note(_note_artifact(V4_SCHEMA, []))
    assert "- evaluated test months (artifact): none" in note
    assert "**Mismatch.**" in note
    assert "Missing from the evaluated set: 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05." in note


@pytest.mark.parametrize(
    "schema",
    ["copy_trade_anticipation_v2", "copy_trade_anticipation_v3"],
)
def test_v2_and_v3_notes_are_unchanged_by_the_v4_sections(script, schema: str) -> None:
    note = script.render_note(
        _note_artifact(schema, [(month, 0.6) for month in V4_EXPECTED])
    )
    assert "## Disclosure" not in note
    assert "## Expected consequence" not in note
    assert "**Match.**" not in note and "**Mismatch.**" not in note
    # The verdict section still runs straight into the dataset section.
    between = note[note.index("## Verdict") : note.index("## Dataset")]
    assert "Verdict" in between and "expected" not in between


def test_v4_pin_is_the_sha256_of_the_registration_file(script) -> None:
    assert script.REGISTRY[-1].schema == V4_SCHEMA
    assert script.REGISTRY[-1].sha256 == _sha256(script.REGISTRY[-1].path)


# ---------------------------------------------------------------------------
# V5: phase-matched sampler, reduced features, secondary result (2026-12-13)
# ---------------------------------------------------------------------------

V5_DROPPED = ("phase_code", "time_to_kickoff_s")
V5_WALLETS = ["0x" + f"{index:02x}" * 20 for index in (1, 2, 3, 4, 5, 6)]


def _fills_v5(rows: list[tuple[int, int, str, float, str]]) -> pl.DataFrame:
    """Fills with a wallet column: (token_id, timestamp, role, cost_usd, wallet)."""

    return pl.DataFrame(
        {
            "token_id": [row[0] for row in rows],
            "timestamp": [row[1] for row in rows],
            "role": [row[2] for row in rows],
            "cost_usd": [row[3] for row in rows],
            "wallet": [row[4] for row in rows],
            "phase": ["pre_match"] * len(rows),
            "time_to_kickoff_s": [None] * len(rows),
        },
        schema_overrides={"time_to_kickoff_s": pl.Int64},
    )


def _phase_prices(
    token_id: int,
    *,
    kickoff: int | None,
    end: int | None,
    start: int = 0,
    stop: int = 300_000,
    step: int = 1_000,
) -> pl.DataFrame:
    stamps = list(range(start, stop + 1, step))
    return pl.DataFrame(
        {
            "token_id": [token_id] * len(stamps),
            "timestamp": [BASE_TS + value for value in stamps],
            "price": [0.40 + 0.05 * (index % 5) for index in range(len(stamps))],
            "kickoff_ts": [kickoff] * len(stamps),
            "end_ts": [end] * len(stamps),
        },
        schema_overrides={"kickoff_ts": pl.Int64, "end_ts": pl.Int64},
    )


KICKOFF = BASE_TS + 100_000
END = BASE_TS + 200_000


def _three_phase_inputs() -> tuple[pl.DataFrame, pl.DataFrame]:
    """Token 1: one positive in each of pre, in-play and post. Token 3: unknown phase."""

    fills = _fills_v5(
        [
            (1, BASE_TS + 50_000, "taker", 10.0, V5_WALLETS[0]),
            (1, BASE_TS + 150_000, "taker", 11.0, V5_WALLETS[1]),
            (1, BASE_TS + 250_000, "taker", 12.0, V5_WALLETS[2]),
            (3, BASE_TS + 20_000, "taker", 13.0, V5_WALLETS[3]),
        ]
    )
    prices = pl.concat(
        [
            _phase_prices(1, kickoff=KICKOFF, end=END),
            _phase_prices(3, kickoff=None, end=None, stop=50_000),
        ]
    )
    return fills, prices


def test_v5_negatives_share_their_positives_phase_and_token() -> None:
    fills, prices = _three_phase_inputs()
    dataset, stats = anticipate.sample_buckets_phase_matched(
        fills, prices, negatives_per_positive=4
    )
    positives = dataset.filter(pl.col("label") == 1).select(
        ["pair_id", "token_id", "timestamp", pl.col("phase_code").alias("positive_phase")]
    )
    negatives = dataset.filter(pl.col("label") == 0)
    paired = negatives.join(positives, on="pair_id", how="left", suffix="_pos")
    assert paired.height == negatives.height > 0
    assert (paired["phase_code"] == paired["positive_phase"]).all()
    assert (paired["token_id"] == paired["token_id_pos"]).all()
    assert stats["phase_mismatch_negatives"] == 0
    assert set(positives["positive_phase"].to_list()) == {0, 1, 2, 3}

    # Realised-window checks, independent of the phase_code column: a negative
    # paired with the in-play positive has instant t - 5 inside [kickoff, end].
    in_play = paired.filter(pl.col("positive_phase") == 2)
    instants = in_play["timestamp"] - 5
    assert in_play.height > 0
    assert ((instants >= KICKOFF) & (instants <= END)).all()
    pre = paired.filter(pl.col("positive_phase") == 1)
    assert pre.height > 0 and ((pre["timestamp"] - 5) < KICKOFF).all()
    post = paired.filter(pl.col("positive_phase") == 3)
    assert post.height > 0 and ((post["timestamp"] - 5) > END).all()
    unknown = paired.filter(pl.col("positive_phase") == 0)
    assert unknown.height > 0 and (unknown["token_id"] == 3).all()


def test_v5_negatives_are_seeded_and_deterministic() -> None:
    fills, prices = _three_phase_inputs()
    first, first_stats = anticipate.sample_buckets_phase_matched(
        fills, prices, seed=20261209, negatives_per_positive=4
    )
    second, second_stats = anticipate.sample_buckets_phase_matched(
        fills, prices, seed=20261209, negatives_per_positive=4
    )
    assert first.equals(second)
    assert first_stats == second_stats
    other, _ = anticipate.sample_buckets_phase_matched(
        fills, prices, seed=7, negatives_per_positive=4
    )
    assert not first.equals(other)


def test_v5_positive_with_no_print_series_is_kept_with_zero_negatives() -> None:
    fills = _fills_v5(
        [
            (1, BASE_TS + 50_000, "taker", 10.0, V5_WALLETS[0]),
            (2, BASE_TS + 1_000, "taker", 10.0, V5_WALLETS[1]),  # token 2 has no prints
        ]
    )
    prices = _phase_prices(1, kickoff=KICKOFF, end=END)
    dataset, stats = anticipate.sample_buckets_phase_matched(fills, prices)
    positives = dataset.filter(pl.col("label") == 1)
    assert positives.height == 2
    assert set(positives["token_id"].to_list()) == {1, 2}
    zero_pair = positives.filter(pl.col("token_id") == 2)["pair_id"].item()
    assert dataset.filter((pl.col("label") == 0) & (pl.col("pair_id") == zero_pair)).height == 0
    assert stats["negatives_per_positive"]["0"] == 1
    assert stats["positives_with_zero_negatives"] == 1
    assert stats["positives_kept"] == 2


def _contaminated_inputs(tokens: int) -> tuple[pl.DataFrame, pl.DataFrame]:
    """One in-play positive per token, placed so about half of its window is contaminated."""

    fill_rows = []
    price_frames = []
    kickoff = BASE_TS + 200_000
    end = kickoff + 199
    for index in range(tokens):
        token = 100 + index
        fill_rows.append((token, kickoff + 50, "taker", 10.0, V5_WALLETS[index % 6]))
        price_frames.append(
            _phase_prices(token, kickoff=kickoff, end=end, stop=400_000)
        )
    return _fills_v5(fill_rows), pl.concat(price_frames)


def test_v5_fewer_than_four_negatives_are_kept_and_counted() -> None:
    fills, prices = _contaminated_inputs(tokens=200)
    dataset, stats = anticipate.sample_buckets_phase_matched(
        fills, prices, negatives_per_positive=4
    )
    distribution = stats["negatives_per_positive"]
    assert sum(distribution.values()) == stats["positives_kept"] == 200
    assert set(distribution) == {"4", "3", "2", "1", "0"}
    assert sum(int(key) * count for key, count in distribution.items()) == stats["negatives_kept"]
    assert stats["negatives_kept"] == dataset.filter(pl.col("label") == 0).height
    fewer = sum(count for key, count in distribution.items() if int(key) < 4)
    assert fewer > 0
    assert dataset.filter(pl.col("label") == 1).height == 200


def test_v5_fewer_than_target_positives_are_dropped_when_the_flag_is_off() -> None:
    fills, prices = _contaminated_inputs(tokens=200)
    dataset, stats = anticipate.sample_buckets_phase_matched(
        fills, prices, negatives_per_positive=4, allow_fewer_negatives=False
    )
    distribution = stats["negatives_per_positive"]
    assert set(k for k, v in distribution.items() if v) <= {"4"}
    assert dataset.filter(pl.col("label") == 1).height == distribution["4"] == stats["positives_kept"]
    assert stats["positives_dropped_fewer_negatives"] == 200 - stats["positives_kept"] > 0


def test_v5_dropped_features_are_absent_from_the_model_and_the_artifact(
    tmp_path: Path, script, monkeypatch
) -> None:
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    seen: list[list[str]] = []
    real_walk_forward = script.anticipate.walk_forward

    def record(dataset, **kwargs):
        seen.append(list(kwargs["features"]))
        return real_walk_forward(dataset, **kwargs)

    monkeypatch.setattr(script.anticipate, "walk_forward", record)
    v5 = script.REGISTRY_V5[0].path
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=v5,
    )
    assert seen and all(features == artifact["dataset"]["features"] for features in seen)
    for features in seen:
        assert not set(V5_DROPPED) & set(features)
        assert set(features) == set(anticipate.FEATURES) - set(V5_DROPPED)
    assert artifact["schema"] == "copy_trade_anticipation_v5"
    assert artifact["dataset"]["features"] == [
        name for name in anticipate.FEATURES if name not in V5_DROPPED
    ]
    assert set(artifact["sampling"]["negatives_per_positive"]) == {"4", "3", "2", "1", "0"}
    assert set(artifact["sampling"]["phase_counts"]) == {"positive", "negative"}
    assert "secondary_excluding_top3" in artifact


def test_top_positive_wallets_are_ranked_by_count_then_address() -> None:
    rows = [
        {"label": 1, "month": "2026-02", "pair_wallet": V5_WALLETS[2]},
        {"label": 1, "month": "2026-02", "pair_wallet": V5_WALLETS[0]},
        {"label": 1, "month": "2026-02", "pair_wallet": V5_WALLETS[1]},
        {"label": 1, "month": "2026-02", "pair_wallet": V5_WALLETS[1]},
        {"label": 0, "month": "2026-02", "pair_wallet": V5_WALLETS[5]},
        {"label": 1, "month": "2026-03", "pair_wallet": V5_WALLETS[5]},
    ]
    dataset = pl.DataFrame(rows)
    ranked = anticipate.top_positive_wallets(dataset, "2026-02", 3)
    assert ranked == [(V5_WALLETS[1], 2), (V5_WALLETS[0], 1), (V5_WALLETS[2], 1)]
    assert anticipate.top_positive_wallets(dataset, "2026-02", 0) == []


def _secondary_dataset() -> pl.DataFrame:
    rng = np.random.default_rng(20261213)
    counts = [6, 5, 4, 2, 1, 1]  # per wallet, per test month
    rows: list[dict[str, object]] = []
    pair = 0
    for month in ("2026-01", "2026-02", "2026-03"):
        for wallet_index, count in enumerate(counts):
            for _ in range(count):
                for label in (1, 0, 0):
                    row: dict[str, object] = {
                        "label": label,
                        "month": month,
                        "token_id": 1,
                        "timestamp": BASE_TS + pair,
                        "pair_id": pair,
                        "pair_wallet": V5_WALLETS[wallet_index],
                    }
                    row.update({name: float(rng.normal()) for name in anticipate.FEATURES})
                    rows.append(row)
                pair += 1
    return pl.DataFrame(rows)


def test_secondary_excludes_the_top_three_wallets_from_each_test_month(script) -> None:
    dataset = _secondary_dataset()
    features = list(anticipate.FEATURES)
    primary = anticipate.walk_forward(dataset, min_positives=1, features=features)
    secondary = script._secondary_block(
        dataset, min_positives=1, features=features, top_n=3
    )
    assert secondary is not None and secondary["top_n"] == 3
    primary_n = {cell["month"]: cell["n"] for cell in primary["monthly"]}
    checked = 0
    for cell in secondary["monthly"]:
        month = cell["month"]
        top = [item["wallet"] for item in cell["excluded_wallets"]]
        assert top == V5_WALLETS[:3]  # counts 6, 5, 4 are the three largest
        assert [item["positives"] for item in cell["excluded_wallets"]] == [6, 5, 4]
        in_month = dataset.filter(pl.col("month") == month)
        removed = in_month.filter(pl.col("pair_wallet").is_in(top)).height
        assert cell["n"] == primary_n[month] - removed
        assert removed == (6 + 5 + 4) * 3  # each positive with its two negatives
        checked += 1
    assert checked == len(secondary["monthly"]) > 0


def test_secondary_block_is_none_without_a_top_n(script) -> None:
    assert script._secondary_block(
        _secondary_dataset(), min_positives=1, features=list(anticipate.FEATURES), top_n=0
    ) is None


def test_v5_registration_pin_is_the_sha256_of_the_document(script) -> None:
    entry = script.REGISTRY_V5[0]
    assert entry.path.name == "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md"
    assert entry.sha256 == _sha256(entry.path)
    assert entry.schema == "copy_trade_anticipation_v5"
    assert entry.min_positives == 200
    assert entry.default_out.name == "copy_trade_anticipation_v5.json"
    assert entry.default_note.name == "copy_trade_anticipation_v5_note.md"
    assert entry.phase_matched and entry.secondary_top_n == 3
    assert entry.drop_features == V5_DROPPED
    # The v2-v4 tuple is unchanged and v4 stays the default.
    assert [item.schema for item in script.REGISTRY] == [
        "copy_trade_anticipation_v2",
        "copy_trade_anticipation_v3",
        "copy_trade_anticipation_v4",
    ]
    assert script.PREREGISTRATION == script.REGISTRY_V5[-1].path


def test_v5_note_carries_the_disclosure_and_the_sampling_and_secondary_tables(script) -> None:
    artifact = _note_artifact(
        "copy_trade_anticipation_v5", [(month, 0.6) for month in V4_EXPECTED]
    )
    artifact["sampling"] = {
        "negatives_target_per_positive": 4,
        "positives_matched": 6,
        "positives_kept": 6,
        "positives_dropped_fewer_negatives": 0,
        "negatives_per_positive": {"4": 4, "3": 1, "2": 0, "1": 0, "0": 1},
        "positives_with_zero_negatives": 1,
        "draws": 24,
        "draws_without_phase_window": 0,
        "draws_removed_by_exclusion": 3,
        "negatives_kept": 19,
        "phase_counts": {
            "positive": {"unknown": 1, "pre_match": 2, "in_play": 2, "post_match": 1},
            "negative": {"unknown": 4, "pre_match": 6, "in_play": 5, "post_match": 4},
        },
        "phase_mismatch_negatives": 0,
    }
    artifact["secondary_excluding_top3"] = {
        "top_n": 3,
        "monthly": [
            {
                "month": month,
                "excluded_wallets": [{"wallet": "0xabc", "positives": 2}],
                "n": 10,
                "positives": 2,
                "auc": 0.6,
            }
            for month in V4_EXPECTED
        ],
        "pooled_auc": 0.6,
        "pooled_n": 60,
    }
    note = script.render_note(artifact)
    assert "## Disclosure" in note
    assert "v4 was not run as a registered study" in note
    assert "**Match.** The evaluated test months are the expected test months." in note
    assert "## Negatives and phase" in note
    assert "negatives per positive (number of positives): 4: 4, 3: 1, 2: 0, 1: 0, 0: 1" in note
    assert "- phase mismatch between a negative and its positive: 0 (required to be 0)" in note
    assert "## Secondary: top wallets excluded from each test month" in note
    assert "| 2025-12 | `0xabc` (2) | 10 | 2 | 0.6000 |" in note


def test_v4_note_has_no_v5_tables(script) -> None:
    note = script.render_note(
        _note_artifact("copy_trade_anticipation_v4", [(month, 0.6) for month in V4_EXPECTED])
    )
    assert "## Negatives and phase" not in note
    assert "## Secondary" not in note
    assert "## Disclosure" in note


# ---------------------------------------------------------------------------
# Code provenance (code_sha / code_dirty)
# ---------------------------------------------------------------------------


def _fake_git(sha_stdout: str, status_stdout: str, calls: list):
    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[1:] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, stdout=sha_stdout, stderr="")
        if args[1:] == ["status", "--porcelain"]:
            return subprocess.CompletedProcess(args, 0, stdout=status_stdout, stderr="")
        raise AssertionError(f"unexpected git call: {args}")

    return run


def test_code_provenance_records_sha_and_clean_tree(script, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(script.subprocess, "run", _fake_git("a" * 40 + "\n", "", calls))
    assert script.code_provenance() == {"code_sha": "a" * 40, "code_dirty": False}
    for args, kwargs in calls:
        assert isinstance(args, list) and args[0] == "git"
        assert kwargs.get("shell") is not True
        assert kwargs["cwd"] == script.ROOT


def test_code_provenance_marks_a_dirty_tree(script, monkeypatch) -> None:
    calls: list = []
    monkeypatch.setattr(
        script.subprocess, "run", _fake_git("b" * 40 + "\n", " M scripts/x.py\n", calls)
    )
    assert script.code_provenance() == {"code_sha": "b" * 40, "code_dirty": True}


def test_code_provenance_is_null_when_git_is_unavailable(script, monkeypatch) -> None:
    def missing(args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(script.subprocess, "run", missing)
    assert script.code_provenance() == {"code_sha": None, "code_dirty": None}


def test_code_provenance_is_null_when_git_fails(script, monkeypatch) -> None:
    def failing(args, **kwargs):
        raise subprocess.CalledProcessError(128, args)

    monkeypatch.setattr(script.subprocess, "run", failing)
    assert script.code_provenance() == {"code_sha": None, "code_dirty": None}


def test_code_provenance_is_null_when_status_fails(script, monkeypatch) -> None:
    def half_failing(args, **kwargs):
        if args[1:] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, stdout="c" * 40 + "\n", stderr="")
        raise subprocess.CalledProcessError(128, args)

    monkeypatch.setattr(script.subprocess, "run", half_failing)
    assert script.code_provenance() == {"code_sha": None, "code_dirty": None}


def test_artifact_carries_code_sha_and_dirty_flag(tmp_path: Path, script, monkeypatch) -> None:
    monkeypatch.setattr(
        script, "code_provenance", lambda: {"code_sha": "d" * 40, "code_dirty": True}
    )
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )
    assert artifact["code_sha"] == "d" * 40
    assert artifact["code_dirty"] is True


def test_artifact_records_null_code_fields_when_git_is_unavailable(
    tmp_path: Path, script, monkeypatch
) -> None:
    monkeypatch.setattr(script, "code_provenance", lambda: {"code_sha": None, "code_dirty": None})
    panel_path, membership_path, events_path = _write_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        events_path=events_path,
        preregistration_path=script.REGISTRY[-1].path,
    )
    assert artifact["code_sha"] is None
    assert artifact["code_dirty"] is None


# ---------------------------------------------------------------------------
# AUC precision in the note
# ---------------------------------------------------------------------------


def test_monthly_auc_renders_to_four_decimals_and_not_as_meeting_the_threshold(script) -> None:
    # 2026-03 is 0.5497: three decimals printed "0.550", which reads as meeting 0.55.
    monthly = [(month, 0.6) for month in V4_EXPECTED]
    monthly[3] = ("2026-03", 0.5497)
    note = script.render_note(_note_artifact(V4_SCHEMA, monthly))
    assert "| 2026-03 | 0.5497 |" in note
    assert "0.550" not in note


def test_pooled_auc_in_the_verdict_uses_four_decimals(script) -> None:
    artifact = _note_artifact(V4_SCHEMA, [(month, 0.6) for month in V4_EXPECTED])
    artifact["summary"]["pooled_auc"] = 0.5497
    note = script.render_note(artifact)
    assert "pooled out-of-fold AUC 0.5497," in note
    assert "0.550" not in note
