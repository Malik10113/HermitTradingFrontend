"""The rolling-cohort pilot CLI: guard rails, arithmetic and the artifact.

Every frame below is built by hand — explicit months, explicit wallets,
explicit ROI — so the assertions are about the pilot's arithmetic and its
refusals, never about a fixture file, the clock, the network or ``var/``.  The
builders and the forward engine are monkeypatched, so no test reads the tape.
"""

from __future__ import annotations

import calendar
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config

MONTHS = [f"2025-{month:02d}" for month in range(1, 13)] + [
    f"2026-{month:02d}" for month in range(1, 10)
]
BURN_IN = 12
NULL_MONTH = "2026-03"
FORBIDDEN_KEYS = {"verdict", "p_value", "pvalue", "reject", "significant"}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "rolling_cohort_pilot.py"
    spec = importlib.util.spec_from_file_location(
        "htf_rolling_cohort_pilot", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _month_end(label: str) -> datetime:
    year, month = int(label[:4]), int(label[5:7])
    day = calendar.monthrange(year, month)[1]
    return datetime(year, month, day, 23, 59, 59, 999999, tzinfo=timezone.utc)


def _month_index(label: str) -> int:
    return int(label[:4]) * 12 + int(label[5:7]) - 1


def _panel(
    months: list[str] = MONTHS, *, wallets: int = 8
) -> pl.DataFrame:
    """A synthetic panel: every wallet eligible every month with varying ROI."""
    rows: list[dict[str, Any]] = []
    for label in months:
        index = _month_index(label)
        for position in range(wallets):
            rows.append(
                {
                    "wallet": f"W{position:03d}",
                    "month_index": index,
                    "month": label,
                    "month_end": _month_end(label),
                    "resolved_markets_count": 30,
                    "cum_notional_usd": 50_000.0 + position,
                    "active_within_31d": True,
                    "active_10k": True,
                    "shrunk_roi": 0.01 * (position + 1),
                    "notional_shrunk_roi": 0.01 * (position + 1),
                    "data_version": "sha256:fixture",
                }
            )
    return pl.DataFrame(
        rows, schema_overrides={"month_end": pl.Datetime("us", "UTC")}
    )


def _roi(label: str, cohort: str) -> float | None:
    """Deterministic forward ROI; one cohort month is missing (null, not 0)."""
    if cohort != "active_10k" and label == NULL_MONTH:
        return None
    if cohort == "active_10k":
        return 0.03
    if cohort.startswith("rolling"):
        return 0.10 + 0.001 * MONTHS.index(label)
    return 0.02


def _fake_forward(calls: list[dict[str, Any]]):
    def forward(
        frame: pl.DataFrame,
        tape_path=None,
        *,
        horizon_months: int = 1,
        decision_delay_days: int = 0,
        window_mode: str = "contiguous",
        outcome_months=None,
        settlement_path=None,
        lifecycle_path=None,
        markets_path=None,
        cohort_names=None,
    ) -> pl.DataFrame:
        calls.append(
            {
                "window_mode": window_mode,
                "outcome_months": outcome_months,
                "cohort_names": cohort_names,
                "horizon_months": horizon_months,
                "decision_delay_days": decision_delay_days,
            }
        )
        assert cohort_names is not None
        months = (
            frame.select("month_index", "month", "month_end")
            .unique(subset=["month_index"], keep="first")
            .sort("month_index")
        )
        rows: list[dict[str, Any]] = []
        for month in months.iter_rows(named=True):
            for cohort in cohort_names:
                members = frame.filter(
                    (pl.col("month_index") == month["month_index"])
                    & pl.col(cohort)
                )["wallet"].to_list()
                for wallet in members:
                    rows.append(
                        {
                            "wallet": wallet,
                            "month_index": month["month_index"],
                            "month_end": month["month_end"],
                            "cohort": cohort,
                            "forward_roi": _roi(month["month"], cohort),
                            "forward_fills": 1,
                            "data_version": "sha256:fixture",
                        }
                    )
        return pl.DataFrame(
            rows,
            schema_overrides={
                "month_end": pl.Datetime("us", "UTC"),
                "forward_roi": pl.Float64,
            },
        )

    return forward


def _walk_keys(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            found.add(str(key))
            _walk_keys(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk_keys(value, found)


def test_main_writes_the_descriptive_artifact(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _panel()
    calls: list[dict[str, Any]] = []

    def fake_panel(**kwargs) -> pl.DataFrame:
        return panel

    monkeypatch.setattr(script, "build_wallet_month_panel", fake_panel)
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))

    cache = tmp_path / "panel.parquet"
    output = tmp_path / "pilot.json"
    code = script.main(
        [
            "--panel-cache",
            str(cache),
            "--output",
            str(output),
            "--burn-in-months",
            str(BURN_IN),
        ]
    )

    assert code == 0
    assert cache.exists()
    artifact = json.loads(output.read_text())

    assert artifact["schema"] == script.PILOT_SCHEMA
    assert artifact["builder_version"] == script.PILOT_BUILDER_VERSION
    assert artifact["data_version"] == "sha256:fixture"
    # Source provenance: the panel reads SII markets; results are the
    # settlement basis, recorded as its own key.
    assert artifact["sources"]["markets"] == str(config.MARKETS)
    assert artifact["sources"]["results"] == str(config.MARKETS_RESULTS)
    assert artifact["settings"]["alpha"] == script.ALPHA == 0.05
    assert artifact["settings"]["qs"] == [0.05, 0.10, 0.20]
    assert artifact["settings"]["horizon_months"] == 2
    assert artifact["panel"]["months"] == len(MONTHS)
    assert artifact["panel"]["wallets"] == 8

    # Burn-in is the leading months; evaluation is everything after them.
    assert artifact["burn_in_months"] == MONTHS[:BURN_IN]
    assert artifact["evaluation_months"] == MONTHS[BURN_IN:]

    qs = artifact["settings"]["qs"]
    assert len(artifact["series"]) == 2 * len(qs)
    assert [entry["cohort"] for entry in artifact["series"]] == [
        "rolling",
        "random",
    ] * len(qs)
    assert {entry["q"] for entry in artifact["series"]} == set(qs)

    # The two forward calls carry the frozen contract: contiguous first, the
    # two-month summer gap only for the `-05` decision months.
    assert [call["window_mode"] for call in calls] == [
        "contiguous",
        "next_trading",
    ]
    expected_gap = {
        "2025-05": ["2025-08", "2025-09"],
        "2026-05": ["2026-08", "2026-09"],
    }
    assert artifact["settings"]["gap_decisions"] == expected_gap
    assert calls[1]["outcome_months"] == expected_gap
    assert calls[0]["horizon_months"] == 2
    assert calls[0]["decision_delay_days"] == 7
    assert "active_10k" in calls[0]["cohort_names"]
    assert all(
        name.startswith(("rolling_q", "random_q"))
        for name in calls[0]["cohort_names"][1:]
    )

    # Every evaluation month is present; the missing-fill month keeps nulls.
    for entry in artifact["series"]:
        assert [row["month"] for row in entry["months"]] == MONTHS[BURN_IN:]
    rolling = artifact["series"][0]
    null_row = next(row for row in rolling["months"] if row["month"] == NULL_MONTH)
    assert null_row["mean_forward_roi"] is None
    assert null_row["mean_diff_vs_baseline_pp"] is None
    # ... and it is excluded from the summary rather than counted as zero.
    assert rolling["summary"]["n_months"] == len(MONTHS) - BURN_IN - 1

    # The arithmetic: 100 * (cohort mean - baseline mean), on the fixture.
    january = next(row for row in rolling["months"] if row["month"] == "2026-01")
    expected_diff = 100.0 * (_roi("2026-01", "rolling_q05") - 0.03)
    assert january["mean_forward_roi"] == pytest.approx(
        _roi("2026-01", "rolling_q05")
    )
    assert january["mean_diff_vs_baseline_pp"] == pytest.approx(expected_diff)
    assert january["cohort_size"] == 1  # q=0.05 on eight wallets
    # Turnover of the first evaluation month is measured against the last
    # burn-in month, so it is a number, not null.
    assert january["turnover"] is not None

    # A zero-spread paired sample propagates None: no invented power or MDE.
    random_summary = artifact["series"][1]["summary"]
    assert random_summary["sd_diff_pp"] == pytest.approx(0.0)
    assert random_summary["power"] is None
    assert random_summary["mde_pp"] is None

    # The artifact is strict JSON and carries no verdict language anywhere.
    json.dumps(artifact, allow_nan=False)
    found: set[str] = set()
    _walk_keys(artifact, found)
    assert not (found & FORBIDDEN_KEYS)


def test_builder_failure_returns_two_and_writes_nothing(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**kwargs) -> pl.DataFrame:
        raise AssertionError("tape is absent")

    monkeypatch.setattr(script, "build_wallet_month_panel", boom)
    output = tmp_path / "pilot.json"
    code = script.main(
        [
            "--panel-cache",
            str(tmp_path / "missing.parquet"),
            "--output",
            str(output),
        ]
    )
    assert code == 2
    assert not output.exists()


@pytest.mark.parametrize(
    "q_values",
    [
        ["0"],  # outside (0, 1]
        ["1.5"],  # outside (0, 1]
        ["0", "0.1"],
        ["0.05", "0.0500001"],  # both round to the rolling_q05 label
        ["0.10", "0.10000001"],
    ],
)
def test_bad_q_is_rejected_before_any_build(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, q_values: list[str]
) -> None:
    built: list[bool] = []

    def fake_panel(**kwargs) -> pl.DataFrame:
        built.append(True)
        return _panel()

    monkeypatch.setattr(script, "build_wallet_month_panel", fake_panel)
    output = tmp_path / "pilot.json"
    code = script.main(
        [
            "--q",
            *q_values,
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "p.parquet"),
        ]
    )
    assert code == 2
    assert not output.exists()
    assert built == []


def test_horizon_must_be_two(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: _panel()
    )
    code = script.main(
        [
            "--horizon-months",
            "1",
            "--output",
            str(tmp_path / "pilot.json"),
            "--panel-cache",
            str(tmp_path / "p.parquet"),
        ]
    )
    assert code == 2
    assert not (tmp_path / "pilot.json").exists()


def test_two_data_versions_are_refused(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _panel()
    panel = panel.with_columns(
        pl.when(pl.int_range(pl.len()) == 0)
        .then(pl.lit("sha256:other"))
        .otherwise(pl.col("data_version"))
        .alias("data_version")
    )
    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: panel
    )
    output = tmp_path / "pilot.json"
    code = script.main(
        ["--output", str(output), "--panel-cache", str(tmp_path / "p.parquet")]
    )
    assert code == 2
    assert not output.exists()


def test_missing_panel_column_is_refused(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _panel().drop("resolved_markets_count")
    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: panel
    )
    output = tmp_path / "pilot.json"
    code = script.main(
        ["--output", str(output), "--panel-cache", str(tmp_path / "p.parquet")]
    )
    assert code == 2
    assert not output.exists()


def test_cached_panel_is_read_without_rebuilding(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "panel.parquet"
    _panel().write_parquet(cache)

    def boom(**kwargs) -> pl.DataFrame:
        raise AssertionError("cache must be reused")

    monkeypatch.setattr(script, "build_wallet_month_panel", boom)
    monkeypatch.setattr(script, "forward_returns", _fake_forward([]))
    output = tmp_path / "pilot.json"
    code = script.main(
        ["--panel-cache", str(cache), "--output", str(output), "--q", "0.2"]
    )
    assert code == 0
    artifact = json.loads(output.read_text())
    assert len(artifact["series"]) == 2
    json.dumps(artifact, allow_nan=False)
