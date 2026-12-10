"""Offline tests for the markout direction model.

Hand-built frames and ``tmp_path`` parquet fixtures only: no real panel, no
``var/`` writes, no network and no wall clock.  The synthetic panels are tiny
and the model is numpy-only, so the whole file runs in a few seconds.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import direction

BASE_TS = int(
    datetime.fromisoformat("2026-01-15T12:00:00+00:00").timestamp()
)


def _ts(month: str, day: int = 15) -> int:
    return int(datetime.fromisoformat(f"{month}-{day:02d}T12:00:00+00:00").timestamp())


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_direction.py"
    spec = importlib.util.spec_from_file_location("htf_direction", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _panel(overrides: list[dict[str, object]]) -> pl.DataFrame:
    """Panel rows with every required column defaulted, overrides applied."""

    defaults: dict[str, object] = {
        "wallet": "0xabc",
        "token_id": 1,
        "timestamp": BASE_TS,
        "role": "taker",
        "phase": "pre_match",
        "exec_price": 0.50,
        "flow_60s_usd": 0.0,
        "flow_300s_usd": 0.0,
        "fills_60s": 0,
        "secs_since_prev_fill": 10,
        "maker_share_trailing": 0.5,
        "time_to_kickoff_s": 1_000,
        "markout_bp_30s": 5.0,
        "league": "epl",
    }
    rows = [{**defaults, **override} for override in overrides]
    return pl.DataFrame(rows)


def _dataset(rows: list[dict[str, object]]) -> pl.DataFrame:
    defaults: dict[str, object] = {
        "label": 1,
        "month": "2026-01",
        "markout_bp_30s": 5.0,
        **{feature: 0.0 for feature in direction.NUMERIC_FEATURES},
        "league": "epl",
    }
    return pl.DataFrame([{**defaults, **row} for row in rows])


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


def test_build_dataset_filters_cohort_role_and_unlabelled_rows() -> None:
    panel = _panel(
        [
            {"markout_bp_30s": 5.0},
            {"markout_bp_30s": 5.0, "wallet": "0xother"},
            {"markout_bp_30s": 5.0, "role": "maker"},
            {"markout_bp_30s": None},
            {"markout_bp_30s": 1.0},
            {"markout_bp_30s": -1.0},
            {"markout_bp_30s": 1.000_001},
            {"markout_bp_30s": -1.000_001},
        ]
    )
    dataset = direction.build_dataset(panel, cohort_wallets={"0xABC"})

    assert dataset.height == 3
    assert dataset["label"].to_list() == [1, 1, 0]
    assert tuple(dataset.columns) == direction.DATASET_COLUMNS


def test_build_dataset_label_boundaries_are_strict() -> None:
    panel = _panel(
        [
            {"markout_bp_30s": 1.000_000_1},
            {"markout_bp_30s": -1.000_000_1},
        ]
    )
    dataset = direction.build_dataset(panel, cohort_wallets={"0xabc"})
    assert dataset.height == 2
    assert dataset.filter(pl.col("markout_bp_30s") > 0)["label"].to_list() == [1]
    assert dataset.filter(pl.col("markout_bp_30s") < 0)["label"].to_list() == [0]


def test_build_dataset_derives_month_and_phase_and_keeps_nulls() -> None:
    panel = _panel(
        [
            {
                "timestamp": _ts("2026-02"),
                "phase": "in_play",
                "maker_share_trailing": None,
            },
            {"timestamp": _ts("2026-03"), "phase": "not-a-phase"},
        ]
    )
    dataset = direction.build_dataset(panel, cohort_wallets={"0xabc"})

    # Chronological order, not panel order.
    assert dataset["month"].to_list() == ["2026-02", "2026-03"]
    assert dataset["phase_code"].to_list() == [2.0, 0.0]
    # Imputation belongs to the walk-forward; the dataset keeps the null.
    assert dataset["maker_share_trailing"].to_list()[0] is None


def test_build_dataset_requires_the_registered_columns() -> None:
    with pytest.raises(ValueError, match="missing required column"):
        direction.build_dataset(
            pl.DataFrame({"wallet": ["0xabc"]}), cohort_wallets={"0xabc"}
        )
    # The v1-only features are not panel columns and are not required.
    for name in ("price_delta_60s", "spread_proxy", "maker_share_token_30m"):
        assert name not in direction.PANEL_COLUMNS


def test_m0_price_is_not_a_feature_in_v3() -> None:
    # v3 removes the markout's own anchor from the model, the dataset builder
    # and the panel read: every remaining feature is strictly pre-fill.
    assert "m0_price" not in direction.FEATURES
    assert "m0_price" not in direction.NUMERIC_FEATURES
    assert "m0_price" not in direction.PANEL_COLUMNS
    assert "m0_price" not in direction.DATASET_COLUMNS
    assert "exec_price" in direction.FEATURES


# ---------------------------------------------------------------------------
# League encoding
# ---------------------------------------------------------------------------


def test_league_levels_use_frequency_order_and_always_end_with_other() -> None:
    levels = direction.league_levels(
        pl.Series(["b", "a", "a", "c", None, "c", "c"])
    )
    assert levels == ("c", "a", "b", "other")


def test_league_one_hot_maps_an_unseen_league_to_other() -> None:
    train = _dataset(
        [{"league": "epl"}, {"league": "epl"}, {"league": "bun"}, {"league": "fl1"}]
    )
    levels = direction.league_levels(train["league"])
    assert levels == ("epl", "bun", "fl1", "other")

    test = _dataset(
        [{"league": "epl"}, {"league": "unseen"}, {"league": None}]
    )
    matrix = direction.design_matrix(test, levels)
    one_hot = matrix[:, len(direction.NUMERIC_FEATURES) :]

    # The trailing column is `other`, and only it absorbs unseen and null.
    assert one_hot.sum() == 3.0
    assert one_hot[1:].sum(axis=1).tolist() == [1.0, 1.0]
    assert one_hot[1:, -1].tolist() == [1.0, 1.0]
    assert one_hot.shape[1] == len(levels)


def test_design_matrix_keeps_nulls_as_nan_until_the_fold_imputes() -> None:
    frame = _dataset([{"maker_share_trailing": None}])
    levels = direction.league_levels(frame["league"])
    matrix = direction.design_matrix(frame, levels)
    column = direction.NUMERIC_FEATURES.index("maker_share_trailing")
    assert np.isnan(matrix[0, column])


# ---------------------------------------------------------------------------
# Walk-forward
# ---------------------------------------------------------------------------


def test_fold_specs_respect_ordering_and_skip_a_low_month() -> None:
    dataset = _dataset(
        [
            {"month": "2026-01", "label": 1},
            {"month": "2026-02", "label": 1},
            {"month": "2026-02", "label": 1},
            {"month": "2026-03", "label": 1},
            {"month": "2026-03", "label": 1},
        ]
    )
    specs = direction._fold_specs(dataset, months=2, min_positives=2)
    assert [month for month, _ in specs] == ["2026-02", "2026-03"]
    for month, train_months in specs:
        assert month not in train_months
        assert all(value < month for value in train_months)

    narrower = direction._fold_specs(dataset, months=3, min_positives=2)
    assert [month for month, _ in narrower] == ["2026-02", "2026-03"]

    all_months = direction._fold_specs(dataset, months=3, min_positives=1)
    assert [month for month, _ in all_months] == [
        "2026-01",
        "2026-02",
        "2026-03",
    ]


def _separating_dataset() -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    for month in ("2026-01", "2026-02", "2026-03"):
        for feature, label in ((2.0, 1), (1.0, 1), (-1.0, 0), (-2.0, 0)):
            rows.append(
                {
                    "label": label,
                    "month": month,
                    "markout_bp_30s": 5.0 if label else -5.0,
                    "flow_60s_usd": feature,
                    "league": "epl",
                }
            )
    return _dataset(rows)


def test_walk_forward_pools_hand_computed_auc() -> None:
    summary = direction.walk_forward_direction(
        _separating_dataset(), months=2, min_positives=1
    )
    # Perfect separation on the single informative feature: AUC is exactly 1.
    assert summary["pooled_auc"] == 1.0
    assert summary["n"] == 8
    assert [cell["month"] for cell in summary["monthly"]] == [
        "2026-02",
        "2026-03",
    ]
    assert all(
        cell["n"] == 4 and cell["positives"] == 2
        for cell in summary["monthly"]
    )
    assert summary["top_decile_mean_bp"] > summary["overall_mean_bp"]
    assert len(summary["deciles"]) == 8


def test_walk_forward_test_labels_do_not_enter_the_fold_fit() -> None:
    dataset = _separating_dataset()
    train = dataset.filter(pl.col("month") == "2026-01")
    test = dataset.filter(pl.col("month") == "2026-02")
    flipped = test.with_columns((1 - pl.col("label")).alias("label"))

    first = direction._fit_fold(train, test)
    second = direction._fit_fold(train, flipped)
    assert first is not None and second is not None
    assert np.array_equal(first[0], second[0])


def test_walk_forward_handles_an_empty_dataset() -> None:
    summary = direction.walk_forward_direction(direction._empty_dataset())
    assert summary["pooled_auc"] is None
    assert summary["monthly"] == []
    assert summary["deciles"] == []
    assert summary["spearman_median"] is None
    assert summary["top_decile_winsor_mean_bp"] is None
    assert summary["top_decile_ci"] == [None, None]
    assert summary["winsor_bounds"] == []
    assert summary["n"] == 0


def test_winsor_bounds_come_from_the_training_fold_only() -> None:
    train_values = [float(value) for value in range(1, 101)]
    train = _dataset(
        [
            {"month": "2026-01", "markout_bp_30s": value, "label": index % 2}
            for index, value in enumerate(train_values)
        ]
    )
    # Outliers confined to the test month must not move the bounds.
    test = _dataset(
        [
            {"month": "2026-02", "markout_bp_30s": 1e9, "label": 1},
            {"month": "2026-02", "markout_bp_30s": -1e9, "label": 0},
        ]
    )
    fitted = direction._fit_fold(train, test)
    assert fitted is not None
    lower, upper = fitted[2]
    assert lower == pytest.approx(float(np.percentile(train_values, 1)))
    assert upper == pytest.approx(float(np.percentile(train_values, 99)))
    assert upper < 1e9


def _winsor_dataset(test_values: list[float]) -> pl.DataFrame:
    rows = [
        {"month": "2026-01", "markout_bp_30s": float(value), "label": index % 2}
        for index, value in enumerate(range(1, 101))
    ]
    rows += [
        {
            "month": "2026-02",
            "markout_bp_30s": value,
            "label": index % 2,
        }
        for index, value in enumerate(test_values)
    ]
    return _dataset(rows)


def test_walk_forward_clips_the_test_month_with_the_training_bounds() -> None:
    summary = direction.walk_forward_direction(
        _winsor_dataset([1e6, 1e6, 1e6, 1e6]), months=1, min_positives=1
    )
    assert [cell["month"] for cell in summary["winsor_bounds"]] == ["2026-02"]
    upper = summary["winsor_bounds"][0]["upper_bp"]
    assert upper == pytest.approx(float(np.percentile(range(1, 101), 99)))
    # The raw top markout is unclipped, the winsorised statistics are capped.
    assert summary["top_decile_mean_bp"] == pytest.approx(1e6)
    assert summary["top_decile_winsor_mean_bp"] <= upper
    assert summary["overall_winsor_mean_bp"] <= upper

    lower = summary["winsor_bounds"][0]["lower_bp"]
    below = direction.walk_forward_direction(
        _winsor_dataset([-1e6, -1e6, -1e6, -1e6]), months=1, min_positives=1
    )
    assert below["overall_winsor_mean_bp"] >= lower
    assert below["top_decile_mean_bp"] == pytest.approx(-1e6)

    # A wilder test month leaves the training-fold bounds byte-identical.
    wilder = direction.walk_forward_direction(
        _winsor_dataset([1e9, 1e9, 1e9, 1e9]), months=1, min_positives=1
    )
    assert wilder["winsor_bounds"] == summary["winsor_bounds"]


def test_stationary_bootstrap_is_seeded_and_deterministic() -> None:
    values = np.linspace(-4.0, 4.0, 200)
    first = direction._stationary_bootstrap_ci(values)
    second = direction._stationary_bootstrap_ci(values)
    assert first == second
    assert first[0] < float(values.mean()) < first[1]
    assert direction._stationary_bootstrap_ci([]) == [None, None]


def test_stationary_bootstrap_block_starts_are_uniform() -> None:
    # block=1 makes every position a block start, so resampling is iid and
    # the CI must stay centred on the series mean instead of drifting toward
    # the end of the series (the old running-max start bug).
    values = np.arange(1000, dtype=float)
    lower, upper = direction._stationary_bootstrap_ci(
        values, block=1, resamples=2000
    )
    assert lower is not None and upper is not None
    assert abs((lower + upper) / 2.0 - 499.5) < 5.0
    assert 30.0 <= upper - lower <= 45.0


def test_stationary_bootstrap_width_matches_iid_reference() -> None:
    rng = np.random.default_rng(7)
    values = rng.normal(size=500)
    lower, upper = direction._stationary_bootstrap_ci(values, block=1)
    assert lower is not None and upper is not None
    reference = 2 * 1.96 * float(values.std(ddof=1)) / np.sqrt(500)
    assert abs((upper - lower) - reference) <= 0.2 * reference


# ---------------------------------------------------------------------------
# Deciles
# ---------------------------------------------------------------------------


def test_decile_table_has_equal_counts_and_a_monotone_spearman() -> None:
    count = 25
    scores = np.arange(count, dtype=float)
    dataset = _dataset(
        [
            {
                "markout_bp_30s": float(index),
                "label": 1 if index > 1 else 0,
            }
            for index in range(count)
        ]
    )
    table = direction.decile_table(dataset, scores)

    assert [cell["decile"] for cell in table] == list(range(1, 11))
    sizes = [cell["n"] for cell in table]
    assert sum(sizes) == count
    assert max(sizes) - min(sizes) <= 1
    assert table[0]["score_lo"] == 0.0
    assert table[-1]["score_hi"] == 24.0
    assert direction._spearman(
        [cell["decile"] for cell in table],
        [cell["median_markout_bp"] for cell in table],
    ) == pytest.approx(1.0)
    assert direction._spearman(
        [cell["decile"] for cell in table],
        [cell["mean_markout_bp"] for cell in table],
    ) == pytest.approx(1.0)


def test_decile_median_disagrees_with_the_mean_on_a_skewed_fixture() -> None:
    # Each bin has two typical rows whose value falls with the bin and one
    # outlier whose value rises with it. The mean therefore rises with the
    # decile while the median falls: exactly the pathology v3 addresses.
    rows: list[dict[str, object]] = []
    for index in range(10):
        typical = 10.0 - index
        rows.append({"markout_bp_30s": typical})
        rows.append({"markout_bp_30s": typical})
        rows.append({"markout_bp_30s": 1_000.0 * (index + 1)})
    dataset = _dataset(rows)
    table = direction.decile_table(dataset, np.arange(len(rows), dtype=float))

    assert len(table) == 10
    assert table[0]["median_markout_bp"] == pytest.approx(10.0)
    assert table[-1]["median_markout_bp"] == pytest.approx(1.0)
    medians = [cell["median_markout_bp"] for cell in table]
    means = [cell["mean_markout_bp"] for cell in table]
    assert direction._spearman([cell["decile"] for cell in table], medians) == (
        pytest.approx(-1.0)
    )
    assert direction._spearman([cell["decile"] for cell in table], means) == (
        pytest.approx(1.0)
    )


def test_decile_table_ties_are_deterministic() -> None:
    dataset = _dataset(
        [
            {"markout_bp_30s": 1.0},
            {"markout_bp_30s": 2.0},
            {"markout_bp_30s": 3.0},
            {"markout_bp_30s": 4.0},
        ]
    )
    scores = np.array([0.0, 1.0, 1.0, 2.0])
    first = direction.decile_table(dataset, scores, bins=2)
    second = direction.decile_table(dataset, scores, bins=2)
    assert first == second
    # Stable sort keeps the dataset order inside the score tie.
    assert first[0]["mean_markout_bp"] == pytest.approx(1.5)
    assert first[1]["mean_markout_bp"] == pytest.approx(3.5)


def test_decile_table_rejects_misaligned_scores() -> None:
    with pytest.raises(ValueError):
        direction.decile_table(_dataset([{}]), np.array([0.1, 0.2]))


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------


def _summary(
    *,
    auc: float | None = 0.56,
    spearman: float | None = 0.9,
    top_raw: float | None = 10.0,
    top_winsor: float | None = 10.0,
    top_median: float | None = 9.0,
    overall_raw: float | None = 2.0,
    overall_winsor: float | None = 2.0,
    interval: list[float | None] | None = None,
) -> dict[str, object]:
    return {
        "pooled_auc": auc,
        "spearman": spearman,
        "spearman_median": spearman,
        "spearman_mean": 0.0,
        "top_decile_mean_bp": top_raw,
        "top_decile_median_bp": top_median,
        "top_decile_winsor_mean_bp": top_winsor,
        "overall_mean_bp": overall_raw,
        "overall_winsor_mean_bp": overall_winsor,
        "top_decile_ci": [1.0, 5.0] if interval is None else interval,
    }


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (_summary(), "directional"),
        (_summary(auc=0.55), "directional"),
        (_summary(auc=0.549), "not_directional"),
        # The acceptance reads the median-based Spearman, not the mean-based one
        # (`spearman_mean` is high in every case and must not rescue the fold).
        (_summary(spearman=0.79), "not_directional"),
        (_summary(interval=[0.0, 5.0]), "not_directional"),
        (_summary(interval=[-5.0, 0.0]), "not_directional"),
        (
            _summary(top_raw=-1.0, top_winsor=-1.0, top_median=-1.0,
                     overall_raw=-5.0, overall_winsor=-5.0,
                     interval=[-3.0, -0.5]),
            "directional",
        ),
        # The top-decile test is on the winsorised mean: a raw mean below the
        # overall raw mean does not veto a winsorised mean above it ...
        (
            _summary(top_raw=1.0, top_winsor=3.0, overall_raw=2.0,
                     overall_winsor=2.0),
            "directional",
        ),
        # ... and a raw mean above the overall raw mean does not rescue a
        # winsorised mean below the overall winsorised mean.
        (
            _summary(top_raw=10.0, top_winsor=1.0, overall_raw=2.0,
                     overall_winsor=2.0),
            "not_directional",
        ),
        (_summary(auc=None), "not_directional"),
        (_summary(top_winsor=None), "not_directional"),
        (_summary(interval=[None, None]), "not_directional"),
        # The accepted failure mode: AUC ok, deciles flat.
        (_summary(auc=0.60, spearman=0.2), "not_directional"),
    ],
)
def test_verdict_acceptance_combinations(
    summary: dict[str, object], expected: str
) -> None:
    assert direction.verdict(summary) == expected


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _write_inputs(tmp_path: Path) -> tuple[Path, Path]:
    panel = _panel(
        [
            {"timestamp": BASE_TS + index, "markout_bp_30s": 4.0 + index}
            for index in range(6)
        ]
    )
    panel_path = tmp_path / "panel.parquet"
    panel.write_parquet(panel_path)

    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            # Window [2025-12-08, 2026-02-01) covers the fixture's 2026-01 fills.
            {"memberships": {"consistency_primary": {"2025-11": ["0xabc"]}}}
        ),
        encoding="utf-8",
    )
    return panel_path, membership_path


def test_runner_missing_panel_exits_two(tmp_path: Path, script, capsys) -> None:
    code = script.main(["--panel", str(tmp_path / "absent.parquet")])
    captured = capsys.readouterr()
    assert code == 2
    assert len(captured.err.strip().splitlines()) == 1
    assert "missing panel input" in captured.err


def test_runner_artifact_is_byte_deterministic(tmp_path: Path, script) -> None:
    panel_path, membership_path = _write_inputs(tmp_path)
    preregistration = script.PREREGISTRATION
    assert preregistration.name == (
        "COPY_TRADE_MARKOUT_DIRECTION_PREREGISTRATION_V3_2026-12-09.md"
    )
    kwargs = {
        "panel_path": panel_path,
        "membership_path": membership_path,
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
    ]
    assert script.main([*argv, "--out", str(out_a), "--note", str(note_a)]) == 0
    assert script.main([*argv, "--out", str(out_b), "--note", str(note_b)]) == 0
    assert out_a.read_bytes() == out_b.read_bytes()
    assert note_a.read_bytes() == note_b.read_bytes()

    artifact = json.loads(out_a.read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_direction_v1"
    assert artifact["registration"] == "v3"
    assert artifact["v2_reference"] == {"auc": 0.5646}
    assert artifact["verdict"] in {"directional", "not_directional"}
    assert artifact["dataset"]["features"] == list(direction.FEATURES)
    assert "m0_price" not in artifact["dataset"]["features"]
    assert artifact["dataset"]["removed_features"] == ["m0_price"]
    assert artifact["dataset"]["dropped_features"] == [
        "price_delta_60s",
        "spread_proxy",
        "maker_share_token_30m",
    ]
    assert artifact["summary"]["winsor_bounds"] == []
    assert artifact["summary"]["spearman_median"] is None
    assert artifact["preregistration"]["sha256"] == hashlib.sha256(
        preregistration.read_bytes()
    ).hexdigest()
    note = note_a.read_text(encoding="utf-8")
    assert "markout direction" in note.lower()
    assert "removed in v3" in note


DECISION_WALLET = "0x" + "aa" * 20
OTHER_VARIANT_WALLET = "0x" + "bb" * 20
# Decision month 2025-05 -> window [2025-06-08, 2025-10-01) UTC.
MAY_20 = 1_747_699_200  # 2025-05-20T00:00:00Z, before the window
JUN_20 = 1_750_377_600  # 2025-06-20T00:00:00Z, inside the window
OCT_02 = 1_759_363_200  # 2025-10-02T00:00:00Z, after the window


def test_runner_passes_only_decision_window_fills_as_cohort_a(
    tmp_path: Path, script, monkeypatch
) -> None:
    rows = [
        {"wallet": DECISION_WALLET, "timestamp": JUN_20 + index}
        for index in range(6)
    ]
    rows += [
        {"wallet": DECISION_WALLET, "timestamp": MAY_20},
        {"wallet": DECISION_WALLET, "timestamp": OCT_02},
        {"wallet": OTHER_VARIANT_WALLET, "timestamp": JUN_20},
    ]
    panel_path = tmp_path / "panel.parquet"
    _panel(rows).write_parquet(panel_path)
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

    received: list[pl.DataFrame] = []
    real_build_dataset = script.direction.build_dataset

    def record(panel, **kwargs):
        received.append(panel)
        return real_build_dataset(panel, **kwargs)

    monkeypatch.setattr(script.direction, "build_dataset", record)
    script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION,
    )

    cohort_panel = received[0]
    assert set(cohort_panel.get_column("timestamp").to_list()) == {
        JUN_20 + index for index in range(6)
    }
    assert OTHER_VARIANT_WALLET not in cohort_panel.get_column("wallet").to_list()
