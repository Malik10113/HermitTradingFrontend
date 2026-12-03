"""The post-hoc adaptive-``q`` fragility check: membership, cuts, winsorization.

Every frame is built by hand, so the assertions are about the script's own
arithmetic and refusals, never about a fixture file, the clock, the network or
``var/``.  The heavy forward engine is never called here.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config


def _load_script():
    path = Path(config.ROOT) / "scripts" / "adaptive_q_fragility.py"
    spec = importlib.util.spec_from_file_location(
        "htf_adaptive_q_fragility", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fragility():
    return _load_script()


def _month_end(label: str) -> datetime:
    year, month = int(label[:4]), int(label[5:7])
    return datetime(year, month, 1, tzinfo=timezone.utc)


def _index(label: str) -> int:
    return int(label[:4]) * 12 + int(label[5:7]) - 1


def _panel(months: list[str], wallets: int = 10) -> pl.DataFrame:
    """A minimal panel: every wallet eligible, ranks rising with position."""
    rows = []
    for label in months:
        for position in range(wallets):
            rows.append(
                {
                    "wallet": f"W{position:03d}",
                    "month_index": _index(label),
                    "month": label,
                    "month_end": _month_end(label),
                    "shrunk_roi": 0.01 * (position + 1),
                    "resolved_markets_count": 30,
                    "cum_notional_usd": 50_000.0,
                    "active_within_31d": True,
                    "active_10k": True,
                    "data_version": "sha256:fixture",
                }
            )
    return pl.DataFrame(
        rows, schema_overrides={"month_end": pl.Datetime("us", "UTC")}
    )


def _sizes(flagged: pl.DataFrame, labels: dict[int, str], column: str) -> dict[str, int]:
    observed = {
        int(row["month_index"]): int(row["members"])
        for row in flagged.group_by("month_index")
        .agg(pl.col(column).sum().alias("members"))
        .iter_rows(named=True)
    }
    return {
        label: observed.get(index, 0)
        for index, label in labels.items()
    }


def _forward(rows: list[tuple[str, str, str, float | None]]) -> pl.DataFrame:
    """``(wallet, month, cohort, roi)`` tuples to a minimal forward frame."""
    return pl.DataFrame(
        [
            {
                "wallet": wallet,
                "month_index": _index(month),
                "cohort": cohort,
                "forward_roi": roi,
            }
            for wallet, month, cohort, roi in rows
        ],
        schema={
            "wallet": pl.Utf8,
            "month_index": pl.Int32,
            "cohort": pl.Utf8,
            "forward_roi": pl.Float64,
        },
    )


def test_reproduce_membership_exact_and_zero_for_unmapped(fragility):
    labels = ["2025-01", "2025-02", "2025-03"]
    panel = _panel(labels, wallets=10)
    artifact = {
        "q_path": [
            {"month": "2025-01", "q": 0.5},
            {"month": "2025-02", "q": 0.2},
        ],
        "months": [
            {"month": "2025-01", "cohort_size": 5},
            {"month": "2025-02", "cohort_size": 2},
            {"month": "2025-03", "cohort_size": 0},
        ],
    }
    flagged = fragility.reproduce_membership(panel, artifact)
    mapping = fragility.month_labels(panel)
    # 0.5 * 10 = 5, 0.2 * 10 = 2, and the unmapped third month keeps 0.
    assert _sizes(flagged, mapping, "adaptive_member") == {
        "2025-01": 5,
        "2025-02": 2,
        "2025-03": 0,
    }


def test_reproduce_membership_rejects_a_forged_size(fragility):
    panel = _panel(["2025-01", "2025-02"], wallets=10)
    artifact = {
        "q_path": [{"month": "2025-01", "q": 0.5}],
        "months": [
            {"month": "2025-01", "cohort_size": 6},
            {"month": "2025-02", "cohort_size": 0},
        ],
    }
    with pytest.raises(ValueError, match="cohort_size mismatch"):
        fragility.reproduce_membership(panel, artifact)


MONTHS = ["2025-01", "2025-02", "2025-03", "2025-04"]
#: Adaptive cohort sizes designed to straddle both cuts.
COHORT_SIZES = {"2025-01": 25, "2025-02": 12, "2025-03": 8, "2025-04": 0}


def _four_month_fixture() -> tuple[pl.DataFrame, dict, pl.DataFrame]:
    panel = _panel(MONTHS, wallets=30)
    artifact = {
        "data_version": "sha256:fixture",
        "settings": {"window": "next_trading_2", "delay_days": 7},
        "q_path": [{"month": month, "q": 0.05} for month in MONTHS],
        "months": [
            {"month": month, "cohort_size": COHORT_SIZES[month]}
            for month in MONTHS
        ],
        "provenance": {"tape": "t", "settlement": "s", "lifecycle": "l", "markets": "m"},
    }
    rows: list[tuple[str, str, str, float | None]] = []
    # Month 1: 25 adaptive members, one ROI null (skipped, never zeroed).
    for position in range(24):
        rows.append((f"A{position:02d}", "2025-01", "adaptive_member", 0.10))
    rows.append(("A24", "2025-01", "adaptive_member", None))
    rows += [("B0", "2025-01", "active_10k", 0.02)]
    for position in range(12):
        rows.append((f"A{position:02d}", "2025-02", "adaptive_member", 0.05))
    rows += [("B0", "2025-02", "active_10k", 0.01)]
    for position in range(8):
        rows.append((f"A{position:02d}", "2025-03", "adaptive_member", 0.03))
    rows += [("B0", "2025-03", "active_10k", 0.01)]
    # Month 4 has a baseline but no adaptive row at all: the pair stays null.
    for position in range(10):
        rows.append((f"B{position}", "2025-04", "active_10k", 0.04))
    return panel, artifact, _forward(rows)


def test_build_fragility_raw_row_values_and_cuts(fragility):
    panel, artifact, forward = _four_month_fixture()
    document = fragility.build_fragility(panel, artifact, forward)

    months = {row["month"]: row for row in document["months"]}
    assert [row["month"] for row in document["months"]] == MONTHS
    assert months["2025-01"]["n_measured_adaptive"] == 24
    assert months["2025-01"]["n_measured_baseline"] == 1
    assert months["2025-01"]["mean_diff_vs_baseline_pp"] == pytest.approx(8.0)
    assert months["2025-02"]["mean_diff_vs_baseline_pp"] == pytest.approx(4.0)
    assert months["2025-03"]["mean_diff_vs_baseline_pp"] == pytest.approx(2.0)
    assert months["2025-04"]["mean_diff_vs_baseline_pp"] is None
    assert months["2025-04"]["n_measured_adaptive"] == 0
    assert months["2025-04"]["n_measured_baseline"] == 10
    assert months["2025-04"]["mean_forward_roi_adaptive"] is None

    # Small n puts both bounds at the pooled extremes, so clipping is a no-op.
    assert months["2025-01"]["winsorized_mean_diff_vs_baseline_pp"] == pytest.approx(8.0)
    assert document["summary"]["n_months"] == 3
    assert document["summary"]["mean_diff_pp"] == pytest.approx(14.0 / 3.0)

    # >= 10 keeps months 1 and 2; >= 20 keeps only month 1.
    assert document["cuts"]["gte_10"]["n_months"] == 2
    assert document["cuts"]["gte_10"]["mean_diff_pp"] == pytest.approx(6.0)
    assert document["cuts"]["gte_20"]["n_months"] == 1

    # Largest absolute difference is month 1; dropping it leaves 4 and 2.
    assert document["dropped_month"]["month"] == "2025-01"
    assert document["dropped_month"]["mean_diff_pp"] == pytest.approx(8.0)
    assert document["dropped_month"]["summary"]["mean_diff_pp"] == pytest.approx(3.0)

    distribution = document["cohort_size_distribution"]
    assert distribution == {
        "count": 4,
        "min": 0,
        "median": 10.0,
        "max": 25,
        "n_below_10": 2,
        "n_below_20": 3,
        "n_above_0": 3,
    }


def test_undefined_cut_statistics_are_null_never_zero(fragility):
    panel, artifact, forward = _four_month_fixture()
    document = fragility.build_fragility(panel, artifact, forward)
    single = document["cuts"]["gte_20"]
    assert single["n_months"] == 1
    for key in ("mean_diff_pp", "sd_diff_pp", "t_stat", "power", "mde_pp"):
        assert single[key] is None, key


def test_winsor_bounds_nearest_rank_and_clipping(fragility):
    month = "2025-01"
    base = [position / 100.0 for position in range(100)]
    values = base + [10.0, -10.0]
    rows = [(f"W{position:03d}", month, "adaptive_member", value)
            for position, value in enumerate(values)]
    rows += [("B0", month, "active_10k", 0.0)]
    forward = _forward(rows)
    index = _index(month)

    bounds = fragility.winsor_bounds(forward, [index])
    assert bounds["adaptive_member"]["n"] == 102
    assert bounds["adaptive_member"]["lower"] == pytest.approx(0.0)
    assert bounds["adaptive_member"]["upper"] == pytest.approx(0.99)
    assert bounds["adaptive_member"]["percentiles"] == [0.01, 0.99]
    assert bounds["adaptive_member"]["rule"] == "nearest_rank_ceil"

    panel = _panel([month], wallets=2)
    artifact = {
        "q_path": [{"month": month, "q": 1.0}],
        "months": [{"month": month, "cohort_size": 102}],
    }
    document = fragility.build_fragility(panel, artifact, forward)
    row = document["months"][0]
    expected = (sum(base) + bounds["adaptive_member"]["lower"] + bounds["adaptive_member"]["upper"]) / 102.0
    assert row["winsorized_mean_forward_roi_adaptive"] == pytest.approx(expected)
    # The raw mean still contains both outliers.
    assert row["mean_forward_roi_adaptive"] == pytest.approx(sum(values) / 102.0)


def test_assert_no_forbidden_keys_accepts_and_rejects_nested(fragility):
    panel, artifact, forward = _four_month_fixture()
    document = fragility.build_fragility(panel, artifact, forward)
    fragility.assert_no_forbidden_keys(document)
    with pytest.raises(ValueError, match="forbidden key"):
        fragility.assert_no_forbidden_keys({"outer": [{"inner": {"significant": 1}}]})


def test_main_missing_input_returns_nonzero_and_writes_nothing(fragility, tmp_path):
    out = tmp_path / "out.json"
    rc = fragility.main(
        ["--artifact", str(tmp_path / "absent.json"), "--panel", str(tmp_path / "absent.parquet"), "--out", str(out)]
    )
    assert rc != 0
    assert not out.exists()

    artifact = tmp_path / "artifact.json"
    artifact.write_text(json.dumps({"q_path": [], "months": []}))
    rc = fragility.main(
        ["--artifact", str(artifact), "--panel", str(tmp_path / "absent.parquet"), "--out", str(out)]
    )
    assert rc != 0
    assert not out.exists()


def test_build_fragility_is_deterministic(fragility):
    panel, artifact, forward = _four_month_fixture()
    first = fragility.build_fragility(panel, artifact, forward)
    second = fragility.build_fragility(panel, artifact, forward)
    assert first == second


def test_resolve_sources_rebases_an_identical_mirror(fragility, tmp_path):
    main, work = tmp_path / "main", tmp_path / "worktree"
    main.mkdir()
    work.mkdir()
    source, mirror = main / "settlement.parquet", work / "settlement.parquet"
    source.write_bytes(b"settlement")
    shutil.copyfile(source, mirror)
    shutil.copystat(source, mirror)
    other = tmp_path / "other.parquet"
    other.write_bytes(b"other")
    recorded = {
        "tape": str(other),
        "settlement": str(source),
        "lifecycle": str(other),
        "markets": str(other),
    }
    defaults = {
        "tape": other,
        "settlement": mirror,
        "lifecycle": other,
        "markets": other,
    }
    resolved, rebased = fragility._resolve_sources(recorded, defaults)
    assert rebased == ["settlement"]
    assert resolved["settlement"] == mirror

    panel = pl.DataFrame(
        {"settlement_path": [str(source)], "tape_path": [str(other)]}
    )
    rebased_panel = fragility._rebase_panel_paths(panel, recorded, resolved, rebased)
    assert rebased_panel["settlement_path"].to_list() == [str(mirror)]
    assert rebased_panel["tape_path"].to_list() == [str(other)]
