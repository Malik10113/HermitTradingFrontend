"""Offline tests for the portfolio-reporting runner.

Synthetic trades and an injected cohort result only: no real tape, no ``var/``
read, no network, no wall clock.  The runner's simulation seam is monkeypatched,
so the fast suite never runs ``sltp.simulate`` over the real signal universe.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from backend import config

FORBIDDEN_NOTE_WORDS = ("profit", "edge", "works")
HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
T_JAN1_0000 = 1767225600
T_JAN1_0030 = 1767227400
T_JAN1_0100 = 1767229200
T_JAN1_0130 = 1767231000
T_JAN3_0000 = 1767398400
BASE = 100_000.0


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_portfolio.py"
    spec = importlib.util.spec_from_file_location("htf_portfolio", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _cohort(cohort_id: str) -> SimpleNamespace:
    return SimpleNamespace(cohort_id=cohort_id)


def _cell_rows(cohort_id: str, sizing_mode: str) -> list[dict]:
    """Three synthetic trades: +200, unresolved 0, +50; -100 in between.

    ``fixed_fraction`` halves every notional so the two cells differ.
    """

    scale = 1.0 if sizing_mode == "fixed_stake" else 0.5
    common = {"cohort": cohort_id, "sizing_mode": sizing_mode}
    return [
        {
            **common,
            "trade_index": 0,
            "wallet": "0x" + "11" * 20,
            "token_id": 7,
            "condition_code": 3,
            "entry_ts": T_JAN1_0000,
            "exit_ts": T_JAN1_0100,
            "entry_cost_usd": 1_000.0 * scale,
            "realized_net_usd": 200.0 * scale,
            "exit_kind": "wallet_sell",
            "holding_seconds": T_JAN1_0100 - T_JAN1_0000,
        },
        {
            **common,
            "trade_index": 1,
            "wallet": "0x" + "22" * 20,
            "token_id": 8,
            "condition_code": 4,
            "entry_ts": T_JAN1_0030,
            "exit_ts": T_JAN3_0000,
            "entry_cost_usd": 2_000.0 * scale,
            "realized_net_usd": -100.0 * scale,
            "exit_kind": "settlement",
            "holding_seconds": T_JAN3_0000 - T_JAN1_0030,
        },
        {
            **common,
            "trade_index": 2,
            "wallet": "0x" + "33" * 20,
            "token_id": 9,
            "condition_code": 5,
            "entry_ts": T_JAN1_0130,
            "exit_ts": T_JAN3_0000,
            "entry_cost_usd": 1_500.0 * scale,
            "realized_net_usd": 50.0 * scale,
            "exit_kind": "wallet_sell",
            "holding_seconds": T_JAN3_0000 - T_JAN1_0130,
        },
    ]


@pytest.fixture
def fake_matrix(monkeypatch, script):
    """Replace the data loader and the simulation with fixed synthetic rows."""

    def fake_prepare(*, event_frame, membership):
        return {"A": _cohort("A"), "B": _cohort("B")}, {}

    def fake_cell(cohort, sizing_mode, *, delay_s):
        assert delay_s == 30
        return _cell_rows(cohort.cohort_id, sizing_mode)

    monkeypatch.setattr(script, "prepare_cohorts", fake_prepare)
    monkeypatch.setattr(script, "cell_trades", fake_cell)
    # Provenance is injected: the unit suite never hashes the sibling data.
    monkeypatch.setattr(
        script, "factor_data_version", lambda: "sha256:" + "ab" * 32
    )
    monkeypatch.setattr(script, "code_version", lambda: "test-code-version")
    return script


def _paths(tmp_path: Path) -> list[str]:
    return [
        "--output",
        str(tmp_path / "portfolio.json"),
        "--trades-output",
        str(tmp_path / "trades.parquet"),
        "--note",
        str(tmp_path / "note.md"),
    ]


def _run(script, tmp_path: Path, extra: list[str] | None = None) -> int:
    return script.main(_paths(tmp_path) + list(extra or []))


def _artifact(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "portfolio.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# CLI and registration
# ---------------------------------------------------------------------------


def test_help_exits_zero_without_reading_data(script, monkeypatch, capsys):
    def boom(**kwargs):  # pragma: no cover - must never run
        raise AssertionError("--help read data")

    monkeypatch.setattr(script, "prepare_cohorts", boom)
    monkeypatch.setattr(script, "cell_trades", boom)
    with pytest.raises(SystemExit) as excinfo:
        script.main(["--help"])
    assert excinfo.value.code == 0
    assert "copy-trade matrix" in capsys.readouterr().out


def test_registration_loads_the_frozen_hash(script):
    spec, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    assert spec["matrix"]["delay_seconds"] == 30


def test_registration_hash_mismatch_exits_nonzero(
    script, monkeypatch, tmp_path, capsys
):
    spec = json.loads(script.DEFAULT_REGISTRATION.read_text(encoding="utf-8"))
    spec["capital"]["base_usd"] = 50_000.0
    altered = tmp_path / "altered_registration.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(script, "DEFAULT_REGISTRATION", altered)

    code = _run(script, tmp_path)
    assert code == 2
    captured = capsys.readouterr()
    assert str(altered) in captured.err
    assert "hash mismatch" in captured.err


# ---------------------------------------------------------------------------
# Artifact shape
# ---------------------------------------------------------------------------


def test_artifact_shape_and_matrix(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    artifact = _artifact(tmp_path)
    assert set(artifact) == {
        "schema",
        "registration_sha256",
        "generated_from",
        "capital",
        "matrix",
        "cells",
        "fees",
    }
    assert artifact["schema"] == "copy_trade_portfolio_v1"
    assert artifact["registration_sha256"] == fake_matrix.FROZEN_REGISTRATION_SHA256
    generated = artifact["generated_from"]
    assert set(generated) == {
        "code_version",
        "factor_data_version",
        "event_frame_path",
        "membership_path",
        "registration_sha256",
    }
    assert generated["code_version"] == "test-code-version"
    assert generated["factor_data_version"] == "sha256:" + "ab" * 32
    assert generated["registration_sha256"] == fake_matrix.FROZEN_REGISTRATION_SHA256
    assert generated["event_frame_path"].endswith("trader_tape_events.parquet")
    assert generated["membership_path"].endswith("walkforward_consistency.json")
    assert artifact["capital"] == {
        "base_usd": BASE,
        "basis": "closed_trade_realized_net_pnl_only",
        "open_positions_marked": False,
    }
    assert artifact["matrix"] == {
        "delay_seconds": 30,
        "profile": "frictionless",
        "exit_policy": "first_sell",
    }
    assert artifact["fees"] == "null_not_available"
    keys = [(cell["cohort"], cell["sizing_mode"]) for cell in artifact["cells"]]
    assert keys == [
        ("A", "fixed_stake"),
        ("A", "fixed_fraction"),
        ("A", "risk_to_stop"),
        ("B", "fixed_stake"),
        ("B", "fixed_fraction"),
        ("B", "risk_to_stop"),
    ]


def test_evaluable_cell_metrics(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    cell = _artifact(tmp_path)["cells"][0]
    assert cell["status"] == "ok"
    assert cell["reason"] is None
    summary = cell["summary"]
    assert summary["n_trades"] == 3
    assert summary["n_unresolved"] == 0
    assert summary["final_equity_usd"] == BASE + 150.0
    assert summary["total_return_pct"] == pytest.approx(0.15)
    assert summary["peak_open_positions"] == 2
    assert summary["n_daily_rows"] == 2
    assert summary["max_drawdown_usd"] == pytest.approx(50.0)
    assert cell["equity_curve"][-1]["equity_usd"] == BASE + 150.0


def test_risk_to_stop_is_not_applicable_without_metrics(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    cells = [
        cell
        for cell in _artifact(tmp_path)["cells"]
        if cell["sizing_mode"] == "risk_to_stop"
    ]
    assert len(cells) == 2
    for cell in cells:
        assert cell["status"] == "not_applicable"
        assert cell["reason"] == "no_stop_in_exit_policy"
        assert cell["summary"] is None
        assert cell["daily_returns"] is None
        assert cell["equity_curve"] is None
        assert cell["drawdown"] is None
        assert cell["utilisation"] is None
        assert cell["concurrency"] is None


def test_cell_trades_rejects_risk_to_stop(script):
    with pytest.raises(script.RunnerError):
        script.cell_trades(_cohort("A"), "risk_to_stop", delay_s=30)


def test_selection_narrows_the_matrix(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path, ["--cohort", "B", "--sizing", "fixed_stake"]) == 0
    artifact = _artifact(tmp_path)
    assert [(cell["cohort"], cell["sizing_mode"]) for cell in artifact["cells"]] == [
        ("B", "fixed_stake")
    ]


def test_sizing_choice_rejects_risk_to_stop(fake_matrix, tmp_path):
    with pytest.raises(SystemExit) as excinfo:
        _run(fake_matrix, tmp_path, ["--sizing", "risk_to_stop"])
    assert excinfo.value.code == 2


# ---------------------------------------------------------------------------
# Determinism and note
# ---------------------------------------------------------------------------


def test_two_runs_are_byte_identical(fake_matrix, tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    assert _run(fake_matrix, first) == 0
    assert _run(fake_matrix, second) == 0
    for name in ("portfolio.json", "trades.parquet", "note.md"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


def test_artifact_json_is_canonical(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    raw = (tmp_path / "portfolio.json").read_text(encoding="utf-8")
    canonical = (
        json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")) + "\n"
    )
    assert raw == canonical


def test_note_only_reproduces_the_note_byte_for_byte(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    original = (tmp_path / "note.md").read_bytes()
    (tmp_path / "note.md").unlink()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 0
    assert (tmp_path / "note.md").read_bytes() == original


def test_note_only_rejects_a_wrong_digest(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    artifact = _artifact(tmp_path)
    artifact["registration_sha256"] = "sha256:" + "0" * 64
    (tmp_path / "portfolio.json").write_text(
        json.dumps(artifact, sort_keys=True), encoding="utf-8"
    )
    note = tmp_path / "note.md"
    before = note.read_bytes()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 2
    assert note.read_bytes() == before


def test_note_only_rejects_a_missing_provenance_block(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    artifact = _artifact(tmp_path)
    del artifact["generated_from"]
    (tmp_path / "portfolio.json").write_text(
        json.dumps(artifact, sort_keys=True), encoding="utf-8"
    )
    note = tmp_path / "note.md"
    before = note.read_bytes()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 2
    assert note.read_bytes() == before


def test_note_has_no_claim_wording(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    prose = HASH_TOKEN.sub("", (tmp_path / "note.md").read_text(encoding="utf-8"))
    lowered = prose.lower()
    found = [word for word in FORBIDDEN_NOTE_WORDS if word in lowered]
    assert found == []


def test_note_covers_every_cell_and_the_boundary(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    note = (tmp_path / "note.md").read_text(encoding="utf-8")
    for cohort in ("A", "B"):
        for mode in ("fixed_stake", "fixed_fraction"):
            assert f"Cohort {cohort} — {mode}" in note
    assert "not_applicable" in note
    assert "no_stop_in_exit_policy" in note
    assert "hindsight set" in note
    assert "before fees" in note
    assert "not a recommendation" in note
    assert "Data version: `sha256:" + "ab" * 32 + "`" in note
    assert "Code version: `test-code-version`" in note
    assert "trader_tape_events.parquet" in note


# ---------------------------------------------------------------------------
# Trade rows
# ---------------------------------------------------------------------------


def test_trade_rows_fail_closed_without_the_net_table(script):
    with pytest.raises(script.RunnerError, match="_trade_rows"):
        script.trade_rows(
            "A", "fixed_stake", {"trades": [], "profiles": {"frictionless": {}}}
        )
    with pytest.raises(script.RunnerError, match="no closed net row"):
        script.trade_rows(
            "A",
            "fixed_stake",
            {
                "trades": [
                    {
                        "trade_index": 0,
                        "wallet": "w",
                        "token_id": 1,
                        "condition_code": 1,
                        "entry_ts": 1,
                        "exit_ts": 2,
                        "entry_cost_usd": 10.0,
                        "exit_kind": "wallet_sell",
                        "holding_seconds": 1,
                    }
                ],
                "profiles": {"frictionless": {"_trade_rows": {}}},
            },
        )


def test_unresolved_trade_books_zero_net(script):
    rows = script.trade_rows(
        "A",
        "fixed_stake",
        {
            "trades": [
                {
                    "trade_index": 4,
                    "wallet": "w",
                    "token_id": 1,
                    "condition_code": 1,
                    "entry_ts": 10,
                    "exit_ts": 20,
                    "entry_cost_usd": 10.0,
                    "exit_kind": "unresolved",
                    "holding_seconds": 10,
                }
            ],
            "profiles": {"frictionless": {"_trade_rows": {4: {"net": 999.0}}}},
        },
    )
    assert rows[0]["realized_net_usd"] == 0.0


def test_trade_frame_schema_and_frozen_order(script):
    rows = list(reversed(_cell_rows("A", "fixed_stake"))) + _cell_rows(
        "B", "fixed_fraction"
    )
    frame = script.trade_frame(rows)
    assert frame.columns == list(script.TRADE_COLUMNS)
    assert frame.schema == script.TRADE_SCHEMA
    ordered = frame.select(
        ["cohort", "sizing_mode", "exit_ts", "wallet", "token_id"]
    ).rows()
    assert ordered == sorted(ordered)
    assert frame.filter(pl.col("cohort") == "B").height == 3


def test_trades_parquet_is_written(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    frame = pl.read_parquet(tmp_path / "trades.parquet")
    assert frame.columns == list(fake_matrix.TRADE_COLUMNS)
    assert frame.height == 4 * 3
    # Two fixed_stake cells at +150 and two fixed_fraction cells at +75.
    assert frame["realized_net_usd"].sum() == pytest.approx(2 * 150.0 + 2 * 75.0)
