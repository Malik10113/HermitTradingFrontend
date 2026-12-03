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
    assert document["cuts"]["gte_10"]["raw"]["n_months"] == 2
    assert document["cuts"]["gte_10"]["raw"]["mean_diff_pp"] == pytest.approx(6.0)
    assert document["cuts"]["gte_10"]["winsorized"]["n_months"] == 2
    assert document["cuts"]["gte_20"]["raw"]["n_months"] == 1
    assert document["cuts"]["gte_20"]["winsorized"]["n_months"] == 1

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
    single = document["cuts"]["gte_20"]["raw"]
    assert single["n_months"] == 1
    for key in ("mean_diff_pp", "sd_diff_pp", "t_stat", "power", "mde_pp"):
        assert single[key] is None, key
    assert document["cuts"]["gte_20"]["winsorized"]["n_months"] == 1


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


def _labels(start_year: int, start_month: int, count: int) -> list[str]:
    labels: list[str] = []
    year, month = start_year, start_month
    for _ in range(count):
        labels.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
    return labels


def _frozen_settings() -> dict:
    return {
        "metric": "shrunk_roi",
        "min_notional_usd": 10000.0,
        "min_resolved_markets": 20,
        "delay_days": 7,
        "window": "next_trading_2",
        "q_grid": [0.01, 0.03, 0.05],
        "warmup_months": 6,
        "min_closed_months": 6,
        "alpha": 0.05,
    }


def _eighteen_month_fixture(tmp_path: Path):
    """A self-consistent 18-month fake: panel, artifact, forward, sources."""
    labels = _labels(2025, 5, 18)
    panel = _panel(labels, wallets=40)
    artifact = {
        "schema": "rolling_cohort_adaptive_q_v1",
        "data_version": "sha256:fixture",
        "settings": _frozen_settings(),
        "q_path": [{"month": label, "q": 0.5} for label in labels],
        "months": [
            {"month": label, "cohort_size": 20, "mean_diff_vs_baseline_pp": None}
            for label in labels
        ],
        "summary": {},
        "provenance": {
            key: str(tmp_path / f"{key}.parquet")
            for key in ("tape", "settlement", "lifecycle", "markets")
        },
    }
    primary = labels[:12]
    rows: list[tuple[str, str, str, float | None]] = []
    for position, label in enumerate(primary):
        scale = 1.0 + 0.1 * position
        for member in range(4):
            rows.append(
                (
                    f"A{position:02d}{member}",
                    label,
                    "adaptive_member",
                    0.02 * (member + 1) * scale,
                )
            )
        rows.append((f"B{position:02d}", label, "active_10k", 0.01 * scale))
    forward = _forward(rows)
    return panel, artifact, forward


def test_gap_mapping_is_restricted_to_the_two_frozen_months(fragility):
    labels = _panel(
        [
            "2024-05",
            "2024-08",
            "2024-09",
            "2025-05",
            "2025-08",
            "2025-09",
            "2026-05",
            "2026-08",
            "2026-09",
        ],
        wallets=2,
    )
    mapping = fragility.gap_mapping(fragility.month_labels(labels))
    assert mapping == {
        "2025-05": ["2025-08", "2025-09"],
        "2026-05": ["2026-08", "2026-09"],
    }


def test_forward_frame_calls_the_runner_gap_helper_once(fragility, monkeypatch):
    labels = _panel(
        ["2025-05", "2025-08", "2025-09", "2026-05", "2026-08", "2026-09"],
        wallets=4,
    )
    artifact = {"q_path": []}
    sources = {
        "tape": Path("/tmp/tape.parquet"),
        "settlement": Path("/tmp/settlement.parquet"),
        "lifecycle": Path("/tmp/lifecycle.parquet"),
        "markets": Path("/tmp/markets.parquet"),
    }
    calls: list[dict] = []

    def recorder(panel, args, month_labels, gap, cohort_names, forwarded_sources):
        calls.append(
            {
                "args": args,
                "labels": month_labels,
                "gap": gap,
                "cohort_names": cohort_names,
                "sources": forwarded_sources,
            }
        )
        return pl.DataFrame(
            {
                "wallet": ["w0"],
                "month_index": [0],
                "cohort": ["active_10k"],
                "forward_roi": [0.0],
            }
        )

    monkeypatch.setattr(fragility._RUNNER, "_forward_with_gaps", recorder)
    frame = fragility.forward_frame(labels, artifact, sources)

    assert len(calls) == 1
    call = calls[0]
    assert call["cohort_names"] == ("active_10k", "adaptive_member")
    assert call["args"].horizon_months == 2
    assert call["args"].decision_delay_days == 7
    assert call["gap"] == {
        "2025-05": ["2025-08", "2025-09"],
        "2026-05": ["2026-08", "2026-09"],
    }
    assert call["sources"] == sources
    assert frame.height == 1


def test_winsorized_cuts_use_pooled_bounds_not_extremes(fragility):
    labels = ["2025-01", "2025-02", "2025-03", "2025-04"]
    sizes = [60, 30, 30, 15]
    rows: list[tuple[str, str, str, float | None]] = []
    for label, size in zip(labels, sizes):
        for position in range(size):
            rows.append(
                (f"A{label}{position:02d}", label, "adaptive_member", 0.01 + position / 100000.0)
            )
        rows.append((f"B{label}", label, "active_10k", 0.005))
    # Asymmetric outliers: both bounds sit inside the sample extremes.
    rows.append(("AOUT_UP", labels[0], "adaptive_member", 5.0))
    rows.append(("AOUT_DOWN", labels[0], "adaptive_member", -1.0))
    forward = _forward(rows)
    panel = _panel(labels, wallets=2)
    artifact = {
        "q_path": [{"month": label, "q": 1.0} for label in labels],
        "months": [
            {"month": label, "cohort_size": size}
            for label, size in zip(labels, sizes)
        ],
    }

    document = fragility.build_fragility(panel, artifact, forward)
    bounds = document["bounds"]["adaptive_member"]
    assert bounds["lower"] > -1.0
    assert bounds["upper"] < 5.0

    assert document["cuts"]["gte_10"]["raw"]["n_months"] == 4
    assert document["cuts"]["gte_20"]["raw"]["n_months"] == 3
    assert document["cuts"]["gte_20"]["winsorized"]["n_months"] == 3
    # The pooled bounds clip the first month's tail, so the winsorized cut
    # means differ from the raw ones used to reproduce the stored artifact.
    assert (
        document["cuts"]["gte_20"]["raw"]["mean_diff_pp"]
        > document["cuts"]["gte_20"]["winsorized"]["mean_diff_pp"]
    )
    assert (
        document["cuts"]["gte_10"]["raw"]["mean_diff_pp"]
        > document["cuts"]["gte_10"]["winsorized"]["mean_diff_pp"]
    )
    assert document["cuts"]["gte_10"]["winsorized"] == document["summary"][
        "winsorized_summary"
    ]


def test_reproduces_rejects_a_wrong_month_and_a_wrong_aggregate(fragility):
    panel, artifact, forward = _eighteen_month_fixture(Path("/tmp"))
    document = fragility.build_fragility(panel, artifact, forward)
    stored = {
        "months": [
            {
                "month": row["month"],
                "cohort_size": row["cohort_size"],
                "mean_diff_vs_baseline_pp": row["mean_diff_vs_baseline_pp"],
            }
            for row in document["months"]
        ],
        "summary": {
            key: document["summary"][key]
            for key in ("n_months", "mean_diff_pp", "sd_diff_pp", "t_stat")
        },
    }
    assert fragility._reproduces(document, stored)

    wrong_month = json.loads(json.dumps(stored))
    for index, row in enumerate(wrong_month["months"]):
        if row["mean_diff_vs_baseline_pp"] is not None:
            row["mean_diff_vs_baseline_pp"] += 0.5
            break
    assert not fragility._reproduces(document, wrong_month)

    wrong_aggregate = json.loads(json.dumps(stored))
    wrong_aggregate["summary"]["mean_diff_pp"] += 0.5
    assert not fragility._reproduces(document, wrong_aggregate)


def test_main_happy_path_writes_schema_and_rows(fragility, monkeypatch, tmp_path):
    panel, artifact, forward = _eighteen_month_fixture(tmp_path)
    document = fragility.build_fragility(panel, artifact, forward)
    artifact["months"] = [
        {
            "month": row["month"],
            "cohort_size": row["cohort_size"],
            "mean_diff_vs_baseline_pp": row["mean_diff_vs_baseline_pp"],
        }
        for row in document["months"]
    ]
    artifact["summary"] = {
        key: document["summary"][key]
        for key in ("n_months", "mean_diff_pp", "sd_diff_pp", "t_stat", "power", "mde_pp")
    }
    artifact_path = tmp_path / "artifact.json"
    artifact_path.write_text(json.dumps(artifact))
    panel_path = tmp_path / "panel.parquet"
    panel.write_parquet(panel_path)
    out = tmp_path / "out.json"

    monkeypatch.setattr(
        fragility._RUNNER, "_forward_with_gaps", lambda *args, **kwargs: forward
    )
    rc = fragility.main(
        ["--artifact", str(artifact_path), "--panel", str(panel_path), "--out", str(out)]
    )
    assert rc == 0
    written = json.loads(out.read_text())
    assert written["schema"] == "adaptive_q_fragility_v1"
    assert len(written["months"]) == 18
    assert written["summary"]["n_months"] == 12
    fragility.assert_no_forbidden_keys(written)
    assert "forward_cache" not in written["provenance"]


def test_main_aborts_before_writing_on_a_month_mismatch(
    fragility, monkeypatch, tmp_path
):
    panel, artifact, forward = _eighteen_month_fixture(tmp_path)
    document = fragility.build_fragility(panel, artifact, forward)
    artifact["months"] = [
        {
            "month": row["month"],
            "cohort_size": row["cohort_size"],
            "mean_diff_vs_baseline_pp": row["mean_diff_vs_baseline_pp"],
        }
        for row in document["months"]
    ]
    artifact["summary"] = {
        key: document["summary"][key]
        for key in ("n_months", "mean_diff_pp", "sd_diff_pp", "t_stat", "power", "mde_pp")
    }
    for row in artifact["months"]:
        if row["mean_diff_vs_baseline_pp"] is not None:
            row["mean_diff_vs_baseline_pp"] += 1.0
            break
    artifact_path = tmp_path / "artifact.json"
    artifact_path.write_text(json.dumps(artifact))
    panel_path = tmp_path / "panel.parquet"
    panel.write_parquet(panel_path)
    out = tmp_path / "out.json"

    monkeypatch.setattr(
        fragility._RUNNER, "_forward_with_gaps", lambda *args, **kwargs: forward
    )
    rc = fragility.main(
        ["--artifact", str(artifact_path), "--panel", str(panel_path), "--out", str(out)]
    )
    assert rc != 0
    assert not out.exists()
