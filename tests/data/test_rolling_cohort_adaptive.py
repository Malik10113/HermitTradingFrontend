"""The adaptive-``q`` rolling cohort runner: guards, wiring and the artifact.

Every frame below is built by hand — explicit months, wallets and ROI — so the
assertions are about the runner's own arithmetic and refusals, never about a
fixture file, the clock, the network or ``var/``.  The panel builder and the
forward engine are monkeypatched, so no test reads the tape.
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
WARMUP = 12
#: A decision month whose eligible pool is empty: no members, no baseline.
EMPTY_MONTH = "2026-05"
#: Decision months whose forward window has not closed yet.
UNREALISED = ("2026-08", "2026-09")
FORBIDDEN_KEYS = {"verdict", "p_value", "pvalue", "reject", "significant"}

FORWARD_SCHEMA = {
    "wallet": pl.Utf8,
    "month_index": pl.Int64,
    "month_end": pl.Datetime("us", "UTC"),
    "cohort": pl.Utf8,
    "forward_roi": pl.Float64,
    "forward_fills": pl.Int64,
    "data_version": pl.Utf8,
}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "rolling_cohort_adaptive.py"
    spec = importlib.util.spec_from_file_location(
        "htf_rolling_cohort_adaptive", path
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


def _panel(months: list[str] | None = None, *, wallets: int = 8) -> pl.DataFrame:
    """A synthetic panel; ``EMPTY_MONTH`` has no eligible wallet at all."""
    labels = MONTHS if months is None else months
    rows: list[dict[str, Any]] = []
    for label in labels:
        index = _month_index(label)
        empty = label == EMPTY_MONTH
        for position in range(wallets):
            rows.append(
                {
                    "wallet": f"W{position:03d}",
                    "month_index": index,
                    "month": label,
                    "month_end": _month_end(label),
                    "resolved_markets_count": 0 if empty else 30,
                    "cum_notional_usd": 0.0 if empty else 50_000.0 + position,
                    "active_within_31d": not empty,
                    "active_10k": not empty,
                    "shrunk_roi": 0.01 * (position + 1),
                    "notional_shrunk_roi": 0.01 * (position + 1),
                    "data_version": "sha256:fixture",
                }
            )
    return pl.DataFrame(
        rows, schema_overrides={"month_end": pl.Datetime("us", "UTC")}
    )


def _roi(label: str, cohort: str) -> float | None:
    """Deterministic forward ROI; unrealised windows stay null, never zero."""
    if label in UNREALISED:
        return None
    if cohort == "active_10k":
        return 0.03
    if cohort == "rolling_q05":
        return 0.10 + 0.001 * MONTHS.index(label)
    if cohort == "rolling_q10":
        return 0.08
    if cohort == "rolling_q20":
        return 0.06
    if cohort == "adaptive_member":
        return 0.12
    raise AssertionError(f"unexpected cohort {cohort!r}")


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
                "outcome_months": (
                    None if outcome_months is None else dict(outcome_months)
                ),
                "cohort_names": (
                    None if cohort_names is None else tuple(cohort_names)
                ),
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
        return pl.DataFrame(rows, schema=FORWARD_SCHEMA)

    return forward


def _walk_keys(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            found.add(str(key))
            _walk_keys(value, found)
    elif isinstance(node, list):
        for value in node:
            _walk_keys(value, found)


def _run(
    script,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
    panel: pl.DataFrame | None = None,
) -> tuple[int, Path, list[dict[str, Any]]]:
    """Run ``main`` with a fake panel and a recording forward engine."""
    calls: list[dict[str, Any]] = []
    frame = _panel() if panel is None else panel
    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: frame
    )
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))
    output = tmp_path / "adaptive.json"
    code = script.main(
        [
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
            "--output",
            str(output),
            *extra,
        ]
    )
    return code, output, calls


def test_main_writes_the_adaptive_artifact(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, output, calls = _run(
        script, tmp_path, monkeypatch, "--warmup-months", str(WARMUP)
    )

    assert code == 0
    artifact = json.loads(output.read_text())

    assert artifact["schema"] == script.ADAPTIVE_SCHEMA == (
        "rolling_cohort_adaptive_q_v1"
    )
    assert artifact["data_version"] == "sha256:fixture"
    assert artifact["settings"] == {
        "q_grid": [0.05, 0.10, 0.20],
        "metric": "shrunk_roi",
        "min_notional_usd": 10_000.0,
        "min_resolved_markets": 20,
        "warmup_months": WARMUP,
        "min_closed_months": 6,
        "window": "next_trading_2",
        "delay_days": 7,
        "alpha": 0.05,
    }

    q_path = artifact["q_path"]
    expected_months = MONTHS[WARMUP:]
    assert [entry["month"] for entry in q_path] == expected_months
    assert {entry["q"] for entry in q_path} == {0.05}
    assert all(entry["n_closed"] >= 6 for entry in q_path)
    # 2025-01..2025-10 all close before 2026-01, so the first choice rests
    # on ten closed and measurable months.
    assert q_path[0]["n_closed"] == 10
    assert q_path[0]["history"][-1] == "2025-10"
    assert q_path[0]["history"] == MONTHS[:10]

    # One month row per path month; money fields come from the adaptive
    # cohort against the baseline.
    months = artifact["months"]
    assert [row["month"] for row in months] == expected_months
    assert len(months) == len(q_path)
    for row in months:
        assert set(row) == {
            "month",
            "q",
            "cohort_size",
            "mean_forward_roi",
            "mean_diff_vs_baseline_pp",
            "turnover",
        }

    realised = next(row for row in months if row["month"] == "2026-01")
    assert realised["q"] == 0.05
    assert realised["cohort_size"] == 1  # q=0.05 on eight wallets
    assert realised["mean_forward_roi"] == pytest.approx(0.12)
    assert realised["mean_diff_vs_baseline_pp"] == pytest.approx(9.0)

    # A zero-pool month: no members, no baseline, null money fields.
    empty = next(row for row in months if row["month"] == EMPTY_MONTH)
    assert empty["cohort_size"] == 0
    assert empty["mean_forward_roi"] is None
    assert empty["mean_diff_vs_baseline_pp"] is None

    # An unrealised window keeps a null, not a zero.
    unrealised = next(row for row in months if row["month"] == "2026-08")
    assert unrealised["cohort_size"] == 1
    assert unrealised["mean_forward_roi"] is None
    assert unrealised["mean_diff_vs_baseline_pp"] is None

    summary = artifact["summary"]
    assert summary["n_months"] == 6
    assert summary["mean_diff_pp"] == pytest.approx(9.0)
    assert summary["sd_diff_pp"] == pytest.approx(0.0)
    assert summary["q_counts"] == {"0.05": len(q_path), "0.10": 0, "0.20": 0}
    assert sum(summary["q_counts"].values()) == len(q_path)

    # Provenance names the files actually read, defaults included.
    provenance = artifact["provenance"]
    assert provenance["tape"] == str(config.FOOTBALL_TAPE)
    assert provenance["settlement"] == str(config.SETTLEMENT_PATH)
    assert provenance["lifecycle"] == str(config.LIFECYCLE_PATH)
    assert provenance["markets"] == str(config.MARKETS)

    # Two fixed-cohort calls, then two adaptive-cohort calls; both keep the
    # contiguous/two-trading-month gap shape.
    assert [call["window_mode"] for call in calls] == [
        "contiguous",
        "next_trading",
        "contiguous",
        "next_trading",
    ]
    expected_gap = {
        "2025-05": ["2025-08", "2025-09"],
        "2026-05": ["2026-08", "2026-09"],
    }
    assert calls[0]["cohort_names"] == (
        "active_10k",
        "rolling_q05",
        "rolling_q10",
        "rolling_q20",
    )
    assert calls[1]["outcome_months"] == expected_gap
    assert calls[2]["cohort_names"] == ("active_10k", "adaptive_member")
    assert calls[3]["outcome_months"] == expected_gap
    assert calls[0]["horizon_months"] == 2
    assert calls[0]["decision_delay_days"] == 7

    # Strict JSON, and no verdict language anywhere in the tree.
    json.dumps(artifact, allow_nan=False)
    found: set[str] = set()
    _walk_keys(artifact, found)
    assert not (found & FORBIDDEN_KEYS)


def test_writer_refuses_a_verdict_key(
    script, tmp_path: Path
) -> None:
    target = tmp_path / "artifact.json"
    with pytest.raises(ValueError, match="verdict"):
        script._atomic_write_json({"summary": {"p_value": 0.5}}, target)
    assert not target.exists()


def test_window_ends_pin_nominal_closure(script) -> None:
    """Nominal closure: gap month -> last outcome month; no horizon -> omitted.

    Data coverage is a documented caveat in the results note, not a closure
    rule, so a window is never shortened or dropped because the tape ends
    inside it.
    """
    labels = {
        _month_index(label): label
        for label in ("2025-04", "2025-05", "2025-08", "2025-09", "2025-10")
    }
    ends = script._window_ends(
        sorted(labels), labels, {"2025-05": ["2025-08", "2025-09"]}, 2
    )
    assert ends["2025-05"] == "2025-09"  # the last outcome month, not the first
    assert ends["2025-08"] == "2025-10"
    # No full horizon left in the panel: omitted, never shortened.
    assert "2025-09" not in ends
    assert "2025-10" not in ends
    assert "2025-04" not in ends


def test_q_label_and_key_share_one_rounding(script) -> None:
    for q in (0.05, 0.10, 0.20, 0.055, 0.995):
        cents = script._q_cents(q)
        assert script._q_label(q) == f"rolling_q{cents:02d}"
        assert script._q_key(q) == f"{cents / 100:.2f}"
    # Values that collide on the label now collide on the key too, so the
    # duplicate-label guard is the only collision path.
    assert script._q_label(0.05) == script._q_label(0.0500001)
    assert script._q_key(0.05) == script._q_key(0.0500001)


def test_adaptive_duplicate_rows_are_refused(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    calls: list[dict[str, Any]] = []
    base = _fake_forward(calls)

    def forward(frame: pl.DataFrame, tape_path=None, **kwargs) -> pl.DataFrame:
        result = base(frame, tape_path, **kwargs)
        adaptive = result.filter(pl.col("cohort") == "adaptive_member")
        if adaptive.height == 0:
            return result
        doubled = adaptive.head(1).vstack(adaptive)
        return result.filter(pl.col("cohort") != "adaptive_member").vstack(
            doubled
        )

    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: _panel()
    )
    monkeypatch.setattr(script, "forward_returns", forward)
    output = tmp_path / "adaptive.json"
    code = script.main(
        [
            "--warmup-months",
            str(WARMUP),
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "p.parquet"),
        ]
    )
    assert code == 2
    assert not output.exists()
    assert "duplicate" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--q", "0"],
        ["--q", "1.5"],
        ["--q", "0", "0.1"],
        ["--q", "0.05", "0.0500001"],
        ["--horizon-months", "1"],
        ["--decision-delay-days", "-1"],
        ["--warmup-months", "-1"],
        ["--min-closed-months", "-1"],
        ["--min-resolved-markets", "-1"],
        ["--min-notional-usd", "-1"],
    ],
)
def test_bad_arguments_exit_two_before_any_io(
    script,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    built: list[bool] = []
    calls: list[dict[str, Any]] = []

    def fake_panel(**kwargs) -> pl.DataFrame:
        built.append(True)
        return _panel()

    monkeypatch.setattr(script, "build_wallet_month_panel", fake_panel)
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))
    output = tmp_path / "adaptive.json"
    code = script.main(
        [
            *argv,
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "p.parquet"),
        ]
    )
    assert code == 2
    assert not output.exists()
    assert built == []
    assert calls == []
    assert not (tmp_path / "p.parquet").exists()


def test_missing_baseline_column_is_refused(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        script,
        "build_wallet_month_panel",
        lambda **kwargs: _panel().drop("active_10k"),
    )
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))
    output = tmp_path / "adaptive.json"
    code = script.main(
        ["--output", str(output), "--panel-cache", str(tmp_path / "p.parquet")]
    )
    assert code == 2
    assert not output.exists()
    assert calls == []


def test_two_data_versions_are_refused(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _panel().with_columns(
        pl.when(pl.int_range(pl.len()) == 0)
        .then(pl.lit("sha256:other"))
        .otherwise(pl.col("data_version"))
        .alias("data_version")
    )
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: panel
    )
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))
    output = tmp_path / "adaptive.json"
    code = script.main(
        ["--output", str(output), "--panel-cache", str(tmp_path / "p.parquet")]
    )
    assert code == 2
    assert not output.exists()
    assert calls == []


def test_no_closed_history_exits_two(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _panel([f"2024-{month:02d}" for month in range(1, 5)])
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        script, "build_wallet_month_panel", lambda **kwargs: panel
    )
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))
    output = tmp_path / "adaptive.json"
    code = script.main(
        [
            "--warmup-months",
            "0",
            "--min-closed-months",
            "6",
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "p.parquet"),
        ]
    )
    assert code == 2
    assert not output.exists()


def test_builder_failure_exits_two_without_output(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**kwargs) -> pl.DataFrame:
        raise AssertionError("tape is absent")

    monkeypatch.setattr(script, "build_wallet_month_panel", boom)
    output = tmp_path / "adaptive.json"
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


def test_cached_panel_is_reused_without_a_second_write(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "panel.parquet"
    _panel().write_parquet(cache)
    before = cache.read_bytes()

    def boom(**kwargs) -> pl.DataFrame:
        raise AssertionError("cache must be reused")

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(script, "build_wallet_month_panel", boom)
    monkeypatch.setattr(script, "forward_returns", _fake_forward(calls))
    output = tmp_path / "adaptive.json"
    code = script.main(
        [
            "--panel-cache",
            str(cache),
            "--output",
            str(output),
            "--warmup-months",
            str(WARMUP),
        ]
    )
    assert code == 0
    assert output.exists()
    assert cache.read_bytes() == before
    artifact = json.loads(output.read_text())
    assert artifact["provenance"]["panel_cache"] == str(cache)
    json.dumps(artifact, allow_nan=False)
