"""Offline tests for the Stage 3 entry-filter runner.

Synthetic rows, a hand-built Stage 1 registration and artifact, and path flags:
no real tape, no ``var/`` access, no network, no wall clock.  The runner is
exercised through ``main`` so the CLI contract (fail-closed inputs, the cohort-B
mode guard, byte-identical reruns and the artifact-only note) is what is tested,
not a helper.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.entry_filter_contracts import registration_hash

REGENERATE = "uv run python scripts/copy_trade_entry_attribution.py"
FORBIDDEN = re.compile(r"profit|edge|works", re.IGNORECASE)
ROW_SCHEMA = {
    "cohort": pl.Utf8,
    "delay_seconds": pl.Int64,
    "condition_id": pl.Utf8,
    "decision_month": pl.Utf8,
    "exit_ts": pl.Int64,
    "signal_price": pl.Float64,
    "wallet_settlement_roi": pl.Float64,
    "wallet_insufficient_history": pl.Boolean,
    "exit_kind": pl.Utf8,
    "holding_seconds": pl.Int64,
    "net_pnl_excl_fees_usd": pl.Float64,
}


def _settled_ts(month: str) -> int | None:
    """An exit inside ``month``: one hour after its first instant (UTC).

    ``None`` for a label that is not ``YYYY-MM``; such a row is never settled.
    """

    year, sep, mon = month.partition("-")
    if not sep:
        return None
    start = datetime(int(year), int(mon), 1, tzinfo=timezone.utc)
    return int(start.timestamp()) + 3600


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_entry_filters.py"
    spec = importlib.util.spec_from_file_location("htf_entry_filters", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(autouse=True)
def _stub_factor_data_version(script, monkeypatch):
    """Never hash real factor inputs from an offline test.

    Every runner test sees a stable current factor version; the mismatch test
    overrides it with a different value.
    """

    monkeypatch.setattr(
        script, "factor_data_version", lambda: "sha256:" + "ab" * 32
    )


def _rows() -> list[dict]:
    rows: list[dict] = []
    for cohort, months in (("A", ("2026-01", "2026-02")), ("B", ("all",))):
        for stamp in months:
            for index in range(6):
                rows.append(
                    {
                        "cohort": cohort,
                        "delay_seconds": 30,
                        "condition_id": f"{cohort}-{stamp}-c{index % 3}",
                        "decision_month": stamp,
                        "exit_ts": _settled_ts(stamp),
                        "signal_price": 0.05 + 0.15 * index,
                        "wallet_settlement_roi": -0.3 + 0.2 * index,
                        "wallet_insufficient_history": index == 5,
                        "exit_kind": "settlement",
                        "holding_seconds": 600 + index,
                        "net_pnl_excl_fees_usd": 0.5 if index % 2 == 0 else -0.25,
                    }
                )
            # One unresolved row per month: counted, never zeroed into net.
            rows.append(
                {
                    "cohort": cohort,
                    "delay_seconds": 30,
                    "condition_id": f"{cohort}-{stamp}-c9",
                    "decision_month": stamp,
                    "exit_ts": _settled_ts(stamp),
                    "signal_price": 0.45,
                    "wallet_settlement_roi": 0.1,
                    "wallet_insufficient_history": False,
                    "exit_kind": "unresolved",
                    "holding_seconds": None,
                    "net_pnl_excl_fees_usd": None,
                }
            )
    return rows


def _stage1_inputs(tmp_path: Path) -> dict[str, Path]:
    """A synthetic Stage 1 registration, artifact and trade parquet."""

    rows_path = tmp_path / "trades.parquet"
    pl.DataFrame(_rows(), schema=ROW_SCHEMA).write_parquet(rows_path)

    registration = {
        "schema": "copy_trade_entry_attribution_preregistration_v1",
        "cohorts": {"B": {"wallets": ["0x" + "22" * 20]}},
    }
    registration_path = tmp_path / "stage1_registration.json"
    registration_path.write_text(json.dumps(registration), encoding="utf-8")

    artifact = {
        "schema": "copy_trade_entry_attribution_v1",
        "generated_from": {
            "registration_sha256": "sha256:" + registration_hash(registration),
            "registration_path": str(registration_path),
            "factor_data_version": "sha256:" + "ab" * 32,
        },
    }
    artifact_path = tmp_path / "stage1_artifact.json"
    artifact_path.write_text(json.dumps(artifact), encoding="utf-8")
    return {
        "trades": rows_path,
        "stage1": artifact_path,
        "registration": registration_path,
        "output": tmp_path / "filters.json",
        "note": tmp_path / "filters_note.md",
    }


def _args(inputs: dict[str, Path], *extra: str) -> list[str]:
    return [
        "--trades",
        str(inputs["trades"]),
        "--stage1-artifact",
        str(inputs["stage1"]),
        "--output",
        str(inputs["output"]),
        "--note",
        str(inputs["note"]),
        *extra,
    ]


# ---------------------------------------------------------------------------
# fail-closed inputs
# ---------------------------------------------------------------------------


def test_missing_input_exits_non_zero_naming_the_regeneration_command(
    script, tmp_path, capsys
):
    inputs = _stage1_inputs(tmp_path)
    inputs["trades"].unlink()
    code = script.main(_args(inputs, "--cohort", "A", "--delay", "30"))
    assert code == 2
    assert REGENERATE in capsys.readouterr().err
    assert not inputs["output"].exists()


def test_missing_stage1_artifact_exits_non_zero_naming_the_command(
    script, tmp_path, capsys
):
    inputs = _stage1_inputs(tmp_path)
    inputs["stage1"].unlink()
    code = script.main(_args(inputs, "--cohort", "A", "--delay", "30"))
    assert code == 2
    assert REGENERATE in capsys.readouterr().err
    assert not inputs["output"].exists()


def test_frozen_stage3_registration_hash_mismatch_fails_closed(
    script, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(script, "FROZEN_REGISTRATION_SHA256", "sha256:" + "00" * 32)
    inputs = _stage1_inputs(tmp_path)
    code = script.main(_args(inputs, "--cohort", "A", "--delay", "30"))
    captured = capsys.readouterr()
    assert code == 2
    assert "Stage 3 registration hash mismatch" in captured.err
    assert "copy_trade_entry_filter_preregistration_2026-12-06.json" in captured.err
    assert not inputs["output"].exists()


def test_stage1_data_version_mismatch_fails_closed(
    script, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(script, "factor_data_version", lambda: "sha256:" + "cd" * 32)
    inputs = _stage1_inputs(tmp_path)
    code = script.main(_args(inputs, "--cohort", "A", "--delay", "30"))
    captured = capsys.readouterr()
    assert code == 2
    assert "current factor data version" in captured.err
    assert REGENERATE in captured.err
    assert not inputs["output"].exists()
    assert not inputs["note"].exists()


def test_stage1_row_count_mismatch_fails_closed(script, tmp_path, capsys):
    inputs = _stage1_inputs(tmp_path)
    artifact = json.loads(inputs["stage1"].read_text(encoding="utf-8"))
    artifact["diagnostics"] = {"rows_written": 999}
    inputs["stage1"].write_text(json.dumps(artifact), encoding="utf-8")

    code = script.main(_args(inputs, "--cohort", "A", "--delay", "30"))
    captured = capsys.readouterr()
    assert code == 2
    assert "reports 999" in captured.err
    assert not inputs["output"].exists()


def test_stage1_row_count_match_is_recorded(script, tmp_path):
    inputs = _stage1_inputs(tmp_path)
    artifact = json.loads(inputs["stage1"].read_text(encoding="utf-8"))
    artifact["diagnostics"] = {"rows_written": 21}
    inputs["stage1"].write_text(json.dumps(artifact), encoding="utf-8")

    assert script.main(_args(inputs, "--cohort", "A", "--delay", "30")) == 0
    written = json.loads(inputs["output"].read_text(encoding="utf-8"))
    assert written["source"]["stage1_rows"] == 21
    assert written["source"]["stage1_rows_source"] == "diagnostics.rows_written"
    assert written["source"]["trades_rows"] == 21


def test_clean_keeps_precision_on_small_p_values(script):
    cleaned = script._clean({"p_raw": 1e-9, "net_pnl_usd": 1.23456789})
    assert cleaned["p_raw"] == 1e-9
    assert cleaned["net_pnl_usd"] == 1.234568


def test_stage1_registration_hash_mismatch_fails_closed(
    script, tmp_path, capsys
):
    inputs = _stage1_inputs(tmp_path)
    artifact = json.loads(inputs["stage1"].read_text(encoding="utf-8"))
    artifact["generated_from"]["registration_sha256"] = "sha256:" + "00" * 32
    inputs["stage1"].write_text(json.dumps(artifact), encoding="utf-8")

    code = script.main(_args(inputs, "--cohort", "A", "--delay", "30"))
    assert code == 2
    assert "registration hash mismatch" in capsys.readouterr().err
    assert not inputs["output"].exists()


# ---------------------------------------------------------------------------
# cohort B has no month dimension
# ---------------------------------------------------------------------------


def test_cohort_b_with_expanding_is_rejected(script, tmp_path, capsys):
    inputs = _stage1_inputs(tmp_path)
    code = script.main(
        _args(inputs, "--cohort", "B", "--mode", "expanding", "--delay", "30")
    )
    assert code == 2
    captured = capsys.readouterr()
    assert "no_month_dimension" in captured.err
    assert not inputs["output"].exists()
    assert not inputs["note"].exists()


def test_expanding_with_the_default_cohorts_is_rejected_by_cohort_b(
    script, tmp_path, capsys
):
    inputs = _stage1_inputs(tmp_path)
    code = script.main(_args(inputs, "--mode", "expanding", "--delay", "30"))
    assert code == 2
    assert "no_month_dimension" in capsys.readouterr().err


def test_cohort_b_runs_its_registered_full_sample_mode(script, tmp_path):
    inputs = _stage1_inputs(tmp_path)
    code = script.main(
        _args(inputs, "--cohort", "B", "--mode", "full_sample", "--delay", "30")
    )
    assert code == 0
    artifact = json.loads(inputs["output"].read_text(encoding="utf-8"))
    assert {cell["cohort"] for cell in artifact["cells"]} == {"B"}
    assert {cell["mode"] for cell in artifact["cells"]} == {"full_sample"}
    assert [cell["family"] for cell in artifact["cells"]] == ["price_band", "wallet_roi"]


# ---------------------------------------------------------------------------
# byte-identical reruns and the artifact contract
# ---------------------------------------------------------------------------


def test_two_runs_are_byte_identical(script, tmp_path, capsys):
    inputs = _stage1_inputs(tmp_path)
    args = _args(inputs, "--delay", "30")
    assert script.main(args) == 0
    first_json = inputs["output"].read_bytes()
    first_note = inputs["note"].read_bytes()
    capsys.readouterr()

    assert script.main(args) == 0
    assert inputs["output"].read_bytes() == first_json
    assert inputs["note"].read_bytes() == first_note

    artifact = json.loads(first_json)
    assert artifact["schema"] == "copy_trade_entry_filters_v1"
    assert artifact["fees"] == "null_not_available"
    assert artifact["registration_sha256"].startswith("sha256:")
    assert artifact["source"]["stage1_factor_data_version"] == "sha256:" + "ab" * 32
    assert artifact["source"]["current_factor_data_version"] == "sha256:" + "ab" * 32
    assert artifact["source"]["stage1_registration_sha256"].startswith("sha256:")
    assert set(artifact["generated_from"]) == {"code_version", "python", "polars"}
    cells = artifact["cells"]
    assert [(c["family"], c["cohort"], c["delay_s"], c["mode"]) for c in cells] == [
        ("price_band", "A", 30, "expanding"),
        ("price_band", "A", 30, "full_sample"),
        ("price_band", "B", 30, "full_sample"),
        ("wallet_roi", "A", 30, "expanding"),
        ("wallet_roi", "A", 30, "full_sample"),
        ("wallet_roi", "B", 30, "full_sample"),
    ]
    for cell in cells:
        assert cell["family"] in {"price_band", "wallet_roi"}
        assert cell["delay_s"] == 30
        assert set(cell["baseline"]) == {"n", "n_resolved", "net_pnl_usd"}
        for spec in cell["specs"]:
            assert sum(spec["coverage"].values()) == cell["n_rows"]
            assert spec["p_raw"] is None or spec["p_adj"] >= spec["p_raw"]


def test_note_is_rendered_from_the_artifact_only(script, tmp_path, capsys):
    inputs = _stage1_inputs(tmp_path)
    assert script.main(_args(inputs, "--delay", "30")) == 0
    note = inputs["note"].read_text(encoding="utf-8")
    artifact = json.loads(inputs["output"].read_text(encoding="utf-8"))

    assert note.count(artifact["registration_sha256"]) == 1
    assert artifact["source"]["stage1_registration_sha256"] not in note
    assert artifact["source"]["stage1_factor_data_version"] in note
    assert artifact["source"]["current_factor_data_version"] in note
    assert artifact["source"]["trades_sha256"] in note
    assert "Paired p (Holm)" in note
    assert "null_not_available" in note
    assert "hindsight" in note
    assert "clustered" in note.lower()
    assert "unresolved" in note.lower()
    assert FORBIDDEN.search(note) is None, FORBIDDEN.search(note).group(0)

    # The grid prints display labels, never the frozen ids.
    for display in (
        "0.00 <= p < 0.10",
        "0.90 <= p <= 1.00",
        "ROI < -20%",
        "ROI >= 50%",
    ):
        assert display in note
    for raw_id in ("p000_010", "p090_100", "roi_le_m20", "roi_gt_050"):
        assert raw_id not in note

    # --note-only re-renders exactly the same bytes without the inputs.
    inputs["trades"].unlink()
    inputs["stage1"].unlink()
    assert script.main(_args(inputs, "--note-only")) == 0
    assert inputs["note"].read_text(encoding="utf-8") == note


def test_note_prints_n_a_for_an_unresolved_baseline(script, tmp_path):
    inputs = _stage1_inputs(tmp_path)
    unresolved = [
        {
            **row,
            "exit_kind": "unresolved",
            "holding_seconds": None,
            "net_pnl_excl_fees_usd": None,
        }
        for row in _rows()
    ]
    pl.DataFrame(unresolved, schema=ROW_SCHEMA).write_parquet(inputs["trades"])

    assert script.main(_args(inputs, "--cohort", "A", "--delay", "30")) == 0
    artifact = json.loads(inputs["output"].read_text(encoding="utf-8"))
    anchor = next(
        cell
        for cell in artifact["cells"]
        if cell["cohort"] == "A" and cell["mode"] == "full_sample"
    )
    assert anchor["baseline"]["n_resolved"] == 0
    assert anchor["baseline"]["net_pnl_usd"] is None
    note = inputs["note"].read_text(encoding="utf-8")
    assert "| n/a |" in note


def test_unregistered_delay_is_rejected(script, tmp_path, capsys):
    inputs = _stage1_inputs(tmp_path)
    code = script.main(_args(inputs, "--cohort", "A", "--delay", "60"))
    assert code == 2
    assert "unregistered delays" in capsys.readouterr().err


def test_help_imports_without_touching_data(script):
    with pytest.raises(SystemExit) as error:
        script.main(["--help"])
    assert error.value.code == 0
