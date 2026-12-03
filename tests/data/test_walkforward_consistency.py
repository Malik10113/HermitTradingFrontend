"""The consistency walk-forward runner: returns, gap merge, artifact, note.

Every frame below is built by hand; the forward engine is monkeypatched.  No
test reads the tape, the panel cache or ``var/``.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config
from backend.data.factors.consistency import (
    BASELINE_COHORT,
    EVALUATION_MONTHS,
    GAP_OVERRIDES,
    month_index,
)

FORBIDDEN_KEYS = {"verdict", "p_value", "pvalue", "reject", "significant"}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "walkforward_consistency.py"
    spec = importlib.util.spec_from_file_location(
        "htf_walkforward_consistency", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _panel(rows: list[tuple[str, str, float, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [row[0] for row in rows],
            "month": [row[1] for row in rows],
            "month_index": [month_index(row[1]) for row in rows],
            "cum_pnl_usd": [row[2] for row in rows],
            "cum_notional_usd": [row[3] for row in rows],
            "data_version": ["sha256:test"] * len(rows),
            "active_10k": [True] * len(rows),
        }
    )


def test_panel_monthly_returns_skip_first_and_gap_months(script):
    panel = _panel(
        [
            ("a", "2024-10", 10.0, 100.0),
            ("a", "2024-11", 30.0, 300.0),
            ("a", "2024-12", 60.0, 500.0),
            ("a", "2025-02", 100.0, 900.0),
            ("a", "2025-03", 120.0, 1000.0),
        ]
    )
    returns = script.panel_monthly_returns(panel)
    assert returns["month"].to_list() == ["2024-11", "2024-12", "2025-03"]
    rows = {row["month"]: row for row in returns.iter_rows(named=True)}
    assert rows["2024-11"]["pnl_usd"] == pytest.approx(20.0)
    assert rows["2024-11"]["notional_usd"] == pytest.approx(200.0)
    assert rows["2024-11"]["roi"] == pytest.approx(0.10)
    assert rows["2024-12"]["roi"] == pytest.approx(30.0 / 200.0)
    # 2025-01 is absent, so 2024-12 -> 2025-02 spans a gap and is skipped;
    # 2025-02 -> 2025-03 is consecutive and is kept.
    assert "2025-02" not in rows
    assert rows["2025-03"]["roi"] == pytest.approx(20.0 / 100.0)


def test_panel_monthly_returns_skip_zero_notional(script):
    panel = _panel(
        [
            ("a", "2024-10", 10.0, 100.0),
            ("a", "2024-11", 10.0, 100.0),
            ("a", "2024-12", 15.0, 150.0),
        ]
    )
    returns = script.panel_monthly_returns(panel)
    assert returns["month"].to_list() == ["2024-12"]


def test_forward_returns_with_gaps_merges_the_gap_override(
    script, monkeypatch
):
    captured: list[dict[str, Any]] = []

    def fake_forward_returns(panel, tape_path=None, **kwargs):
        captured.append(kwargs)
        if kwargs["window_mode"] == "contiguous":
            return pl.DataFrame(
                {
                    "month_index": [month_index("2025-05"), month_index("2025-08"), month_index("2025-09")],
                    "cohort": ["consistency_primary"] * 3,
                    "wallet": ["a"] * 3,
                    "forward_roi": [0.1, 0.2, 0.3],
                }
            )
        return pl.DataFrame(
            {
                "month_index": [month_index("2025-05")],
                "cohort": ["consistency_primary"],
                "wallet": ["a"],
                "forward_roi": [0.9],
            }
        )

    monkeypatch.setattr(
        "backend.data.factors.walkforward.forward_returns",
        fake_forward_returns,
    )
    panel = pl.DataFrame(
        {
            "wallet": ["a"] * 3,
            "month": ["2025-05", "2025-08", "2025-09"],
            "month_index": [
                month_index("2025-05"),
                month_index("2025-08"),
                month_index("2025-09"),
            ],
            "month_end": [
                datetime(2025, 5, 31, tzinfo=timezone.utc),
                datetime(2025, 8, 31, tzinfo=timezone.utc),
                datetime(2025, 9, 30, tzinfo=timezone.utc),
            ],
            "consistency_primary": [True, True, True],
        }
    )
    merged = script.forward_returns_with_gaps(
        panel,
        decision_months=EVALUATION_MONTHS,
        cohort_names=("consistency_primary",),
    )
    assert [call["window_mode"] for call in captured] == [
        "contiguous",
        "next_trading",
    ]
    assert captured[1]["outcome_months"] == {
        "2025-05": list(GAP_OVERRIDES["2025-05"])
    }
    values = {
        int(row["month_index"]): float(row["forward_roi"])
        for row in merged.iter_rows(named=True)
    }
    assert values[month_index("2025-05")] == pytest.approx(0.9)
    assert values[month_index("2025-08")] == pytest.approx(0.2)


def test_forward_returns_with_gaps_keeps_contiguous_without_outcomes(
    script, monkeypatch
):
    calls: list[str] = []

    def fake_forward_returns(panel, tape_path=None, **kwargs):
        calls.append(kwargs["window_mode"])
        return pl.DataFrame(
            {
                "month_index": [month_index("2025-05")],
                "cohort": ["consistency_primary"],
                "wallet": ["a"],
                "forward_roi": [0.1],
            }
        )

    monkeypatch.setattr(
        "backend.data.factors.walkforward.forward_returns",
        fake_forward_returns,
    )
    panel = pl.DataFrame(
        {
            "wallet": ["a"],
            "month": ["2025-04"],
            "month_index": [month_index("2025-04")],
            "month_end": [datetime(2025, 4, 30, tzinfo=timezone.utc)],
            "consistency_primary": [True],
        }
    )
    merged = script.forward_returns_with_gaps(
        panel,
        decision_months=EVALUATION_MONTHS,
        cohort_names=("consistency_primary",),
        gap_overrides=GAP_OVERRIDES,
    )
    assert calls == ["contiguous"]
    assert merged.height == 1


def test_forward_returns_with_gaps_refuses_a_missing_outcome(
    script, monkeypatch
):
    monkeypatch.setattr(
        "backend.data.factors.walkforward.forward_returns",
        lambda *args, **kwargs: pytest.fail("forward_returns must not be called"),
    )
    panel = pl.DataFrame(
        {
            "wallet": ["a", "a"],
            "month": ["2025-05", "2025-08"],
            "month_index": [
                month_index("2025-05"),
                month_index("2025-08"),
            ],
            "month_end": [
                datetime(2025, 5, 31, tzinfo=timezone.utc),
                datetime(2025, 8, 31, tzinfo=timezone.utc),
            ],
            "consistency_primary": [True, True],
        }
    )
    with pytest.raises(ValueError, match="absent from the panel"):
        script.forward_returns_with_gaps(
            panel,
            decision_months=EVALUATION_MONTHS,
            cohort_names=("consistency_primary",),
            gap_overrides=GAP_OVERRIDES,
        )


def _forward_frame() -> pl.DataFrame:
    rows: list[dict[str, Any]] = []
    for position, label in enumerate(EVALUATION_MONTHS):
        index = month_index(label)
        for wallet, base in (("a", 0.10), ("b", 0.20), ("c", 0.30)):
            rows.append(
                {
                    "month_index": index,
                    "month": label,
                    "cohort": BASELINE_COHORT,
                    "wallet": wallet,
                    "forward_roi": base + 0.001 * position,
                    "forward_notional_usd": 100.0,
                    "forward_pnl_usd": 10.0 * (position + 1),
                }
            )
        if label != "2026-08":
            for wallet, base in (("a", 0.10), ("b", 0.20)):
                rows.append(
                    {
                        "month_index": index,
                        "month": label,
                        "cohort": "consistency_primary",
                        "wallet": wallet,
                        "forward_roi": base + 0.002 * position,
                        "forward_notional_usd": 100.0,
                        "forward_pnl_usd": 12.0 * (position + 1),
                    }
                )
    return pl.DataFrame(rows)


def test_assemble_artifact_schema_and_null_month(script):
    spec, prereg_hash = script.load_preregistration(
        Path(config.ROOT) / "docs" / "experiment_c_consistency_preregistration.json"
    )
    memberships = {
        variant["column"]: {
            month: (["a", "b"] if variant["column"] == script.PRIMARY_COLUMN else [])
            for month in EVALUATION_MONTHS
        }
        for variant in script.VARIANTS
    }
    artifact = script.assemble_artifact(
        spec=spec,
        prereg_hash=prereg_hash,
        prereg_path=Path("docs/experiment_c_consistency_preregistration.json"),
        panel_path=Path("var/cache/walkforward/panel.parquet"),
        panel=pl.DataFrame(),
        returns=pl.DataFrame(),
        forward=_forward_frame(),
        memberships=memberships,
        data_version="sha256:test",
        seed=123,
        draws=50,
    )
    assert artifact["schema"] == "walkforward_consistency_v1"
    assert len(artifact["months"]) == len(EVALUATION_MONTHS)
    assert artifact["months"][-1]["month"] == "2026-08"
    assert artifact["months"][-1]["cohort_size"] == 0
    assert artifact["months"][-1]["paired_difference_pp"] is None
    assert artifact["summary"]["n_months"] == len(EVALUATION_MONTHS) - 1
    # The placebo aggregate and the summary are both in percentage points.
    assert artifact["placebo"]["aggregate_observed_pp"] == pytest.approx(
        artifact["summary"]["mean_diff_pp"]
    )
    assert artifact["gate"]["result"] in (
        "meets_scoping_gate",
        "inconclusive",
    )
    assert set(artifact["preregistration"]) == {"id", "path", "hash"}
    assert set(artifact["memberships"]) == {
        variant["column"] for variant in script.VARIANTS
    }
    assert artifact["memberships"][script.PRIMARY_COLUMN]["2025-04"] == [
        "a",
        "b",
    ]
    # The artifact must survive a strict JSON round-trip.
    encoded = json.dumps(artifact, allow_nan=False, sort_keys=True)
    assert json.loads(encoded)["schema"] == artifact["schema"]
    # No forbidden verdict key at any depth.
    script._assert_no_verdict_keys(artifact)


def test_artifact_rejects_forbidden_keys(script):
    with pytest.raises(ValueError):
        script._assert_no_verdict_keys({"summary": {"verdict": "pass"}})


def test_preregistration_hash_matches_the_frozen_note(script):
    path = Path(config.ROOT) / "docs" / "experiment_c_consistency_preregistration.json"
    spec, digest = script.load_preregistration(path)
    assert len(digest) == 64
    assert script._canonical_hash(spec) == digest
    note = (
        Path(config.ROOT)
        / "docs"
        / "EXPERIMENT_C_CONSISTENT_WALLET_PREREGISTRATION_2026-12-03.md"
    ).read_text(encoding="utf-8")
    assert digest in note
    assert "downside_deviation" in note
    assert "2026-08" in note


def test_render_note_is_rendered_from_the_artifact(script):
    spec, prereg_hash = script.load_preregistration(
        Path(config.ROOT) / "docs" / "experiment_c_consistency_preregistration.json"
    )
    memberships = {
        variant["column"]: {
            month: (["a", "b"] if variant["column"] == script.PRIMARY_COLUMN else [])
            for month in EVALUATION_MONTHS
        }
        for variant in script.VARIANTS
    }
    artifact = script.assemble_artifact(
        spec=spec,
        prereg_hash=prereg_hash,
        prereg_path=Path("docs/experiment_c_consistency_preregistration.json"),
        panel_path=Path("var/cache/walkforward/panel.parquet"),
        panel=pl.DataFrame(),
        returns=pl.DataFrame(),
        forward=_forward_frame(),
        memberships=memberships,
        data_version="sha256:test",
        seed=123,
        draws=50,
    )
    note = script.render_note(artifact)
    assert artifact["gate"]["result"] in note
    assert "## 2. Monthly path" in note
    assert "2026-08" in note
    assert "data_version" not in note or artifact["data_version"] in note
