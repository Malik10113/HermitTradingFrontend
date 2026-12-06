"""Offline tests for the stop-only v2 study (risk-to-stop + full metrics)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import config
from backend.data.copy_trade.stop_policy import (
    StopPolicyError,
    summarise_policy,
    validate_policy,
)

VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest_stop_policy_v2"
POLICY_IDS = (
    "fixed_first_sell_none",
    "fixed_first_sell_stop_500",
    "fixed_first_sell_stop_1000",
    "fixed_first_sell_stop_2000",
    "fixed_hold_none",
    "fixed_hold_stop_500",
    "fixed_hold_stop_1000",
    "fixed_hold_stop_2000",
    "risk_first_sell_stop_500",
    "risk_first_sell_stop_1000",
    "risk_first_sell_stop_2000",
    "risk_hold_stop_500",
    "risk_hold_stop_1000",
    "risk_hold_stop_2000",
)


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_stop_policy_v2.py"
    spec = importlib.util.spec_from_file_location("htf_stop_policy_v2", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(autouse=True)
def _clean_pytest_outputs():
    yield
    shutil.rmtree(PYTEST_OUTPUT, ignore_errors=True)


def _row(
    wallet: str,
    token: int,
    signal_ts: int,
    net: float,
    *,
    kind: str = "settlement",
    month: str = "2025-10",
    sizing: str = "fixed_stake",
) -> dict:
    return {
        "cohort": "A",
        "delay_seconds": 30,
        "policy": "p",
        "wallet": wallet,
        "token_id": token,
        "signal_ts": signal_ts,
        "entry_ts": signal_ts + 30,
        "exit_ts": signal_ts + 3600,
        "exit_kind": kind,
        "stop_price": 0.45,
        "entry_cost_usd": 100.0,
        "entry_price": 0.5,
        "shares": 200.0,
        "realized_net_usd": net,
        "net_pnl_excl_fees_usd": None if kind == "unresolved" else net,
        "gross_pnl_usd": None if kind == "unresolved" else net + 1.0,
        "slippage_usd": None if kind == "unresolved" else 1.0,
        "fees_usd": None,
        "holding_seconds": 3600,
        "bankroll_at_entry": 100_000.0,
        "risk_usd": 5.0 if sizing == "risk_to_stop" else None,
        "size_reason": "ok",
        "capacity_capped": False,
        "mfe_price": 0.6,
        "mae_price": 0.4,
        "signal_month": month,
        "market_code": 7,
        "sizing_mode": sizing,
    }


def test_policy_validation_requires_a_stop_for_risk_sizing():
    validate_policy(
        {"id": "a", "sizing_mode": "fixed_stake", "wallet_exit_policy": "first_sell", "stop_bps": None}
    )
    with pytest.raises(StopPolicyError):
        validate_policy(
            {"id": "b", "sizing_mode": "risk_to_stop", "wallet_exit_policy": "first_sell", "stop_bps": None}
        )


def test_summary_reports_the_full_metric_set():
    rows = [
        _row("w1", 1, 10, 10.0, month="2025-10", sizing="risk_to_stop"),
        _row("w2", 2, 20, -4.0, month="2025-11", kind="stop_loss", sizing="risk_to_stop"),
        _row("w3", 3, 30, 0.0, kind="unresolved", sizing="risk_to_stop"),
    ]
    summary = summarise_policy(
        rows,
        {"id": "p", "sizing_mode": "risk_to_stop", "wallet_exit_policy": "first_sell", "stop_bps": 500},
        base_usd=100_000.0,
        counters={"max_positions": 2, "invalid_risk": 1, "filled": 3},
    )
    assert summary["net_pnl_excl_fees_usd"] == pytest.approx(6.0)
    assert summary["gross_pnl_usd"] == pytest.approx(8.0)
    assert summary["slippage_usd"] == pytest.approx(2.0)
    assert summary["roi"] == pytest.approx(6.0 / 300.0)
    assert summary["cost_bps"] == pytest.approx((2.0 / 300.0) * 10_000.0)
    assert summary["turnover"] == pytest.approx(300.0 / 100_000.0)
    assert summary["stop_hit_rate"] == pytest.approx(1.0 / 3.0)
    assert summary["take_hit_rate"] == 0.0
    assert summary["average_position_usd"] == pytest.approx(100.0)
    assert summary["average_position_pct_bankroll"] == pytest.approx(0.001)
    assert summary["average_risk_usd"] == pytest.approx(5.0)
    assert summary["mfe_usd_mean"] == pytest.approx(20.0)
    assert summary["mae_usd_mean"] == pytest.approx(20.0)
    assert summary["cap_reasons"] == {"max_positions": 2, "invalid_risk": 1}
    assert summary["top_wallet_abs_share"] == pytest.approx(10.0 / 14.0)
    assert summary["top_month_abs_share"] == pytest.approx(10.0 / 14.0)
    assert summary["monthly_path"] == {"2025-10": 10.0, "2025-11": -4.0}
    assert summary["average_holding_seconds"] == pytest.approx(3600.0)


def test_registration_hash_matches_the_runtime_pin(script):
    _, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256


def test_tampered_registration_is_rejected(script, tmp_path):
    spec = json.loads(script.DEFAULT_REGISTRATION.read_text(encoding="utf-8"))
    spec["delays_seconds"] = [10]
    altered = tmp_path / "altered.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script.load_registration(altered)


def test_runner_assembles_fourteen_policies_and_deltas(
    script, monkeypatch, tmp_path
):
    registration = json.loads(
        script.DEFAULT_REGISTRATION.read_text(encoding="utf-8")
    )
    pin = registration["inputs"]
    monkeypatch.setattr(script, "factor_data_version", lambda: pin["factor_data_version"])
    cohort = SimpleNamespace(cohort_id="A", signals=None, wallets=[])
    monkeypatch.setattr(
        script.EXIT.SLTP,
        "load_cohorts",
        lambda **kwargs: (
            {"A": cohort, "B": cohort},
            {"event_rows_used": 1, "buy_prints": 1, "copied_wallet_sells": 1},
        ),
    )
    monkeypatch.setattr(
        script.EXIT,
        "load_inventory_events",
        lambda **kwargs: (
            [],
            {
                "event_rows": 0,
                "conditions": 0,
                "dropped_price_rows": 0,
                "dropped_share_rows": 0,
            },
        ),
    )
    monkeypatch.setattr(script.EXIT, "wallet_position_list", lambda signals, events: [])
    order = {policy_id: index for index, policy_id in enumerate(POLICY_IDS)}

    def fake_run_policy(cohort, delay, policy, positions, *, fixed_stake_usd, risk_fraction):
        assert fixed_stake_usd == 1000.0
        assert risk_fraction == 0.005
        net = 1.0 - order[str(policy["id"])] * 0.05
        rows = [
            _row(
                "w1",
                1,
                10,
                net,
                sizing=str(policy["sizing_mode"]),
            ),
            _row(
                "w2",
                2,
                20,
                net - 0.2,
                sizing=str(policy["sizing_mode"]),
            ),
        ]
        for row in rows:
            row["delay_seconds"] = delay
            row["policy"] = str(policy["id"])
        return rows, {"signals": 2, "filled": 2}

    monkeypatch.setattr(script, "run_policy", fake_run_policy)
    membership = tmp_path / "membership.json"
    membership.write_text(
        json.dumps({"data_version": pin["membership_data_version"]}), encoding="utf-8"
    )
    event_frame = tmp_path / "events.parquet"
    event_frame.write_bytes(b"not-read")
    out = PYTEST_OUTPUT / "run"
    out.mkdir(parents=True, exist_ok=True)
    argv = [
        "--event-frame",
        str(event_frame),
        "--membership",
        str(membership),
        "--output",
        str(out / "stop.json"),
        "--note",
        str(out / "note.md"),
    ]
    assert script.main(argv) == 0
    artifact = json.loads((out / "stop.json").read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_stop_policy_v2"
    assert artifact["registration_sha256"] == script.FROZEN_REGISTRATION_SHA256
    for cohort_id in ("A", "B"):
        for block in artifact["cohorts"][cohort_id]["delays"]:
            assert block["common_n"] == 2
            assert [p["policy"] for p in block["policies"]] == list(POLICY_IDS)
            assert block["deltas"]["risk_first_sell_stop_500"]["kind"] == (
                "risk_vs_fixed_same_stop"
            )
            assert block["deltas"]["fixed_first_sell_stop_500"]["kind"] == (
                "stop_vs_no_stop"
            )
            assert block["deltas"]["fixed_first_sell_none"] is None
    note = (out / "note.md").read_text(encoding="utf-8")
    assert "risk_to_stop" in note
    assert "MFE/MAE" in note

    first = (out / "stop.json").read_bytes(), (out / "note.md").read_bytes()
    assert script.main(argv) == 0
    second = (out / "stop.json").read_bytes(), (out / "note.md").read_bytes()
    assert first == second


def test_note_only_rejects_a_foreign_artifact(script, tmp_path):
    foreign = tmp_path / "foreign.json"
    foreign.write_text(
        json.dumps(
            {
                "schema": "copy_trade_stop_policy_v2",
                "registration_sha256": "sha256:" + "22" * 32,
            }
        ),
        encoding="utf-8",
    )
    out = PYTEST_OUTPUT / "foreign"
    out.mkdir(parents=True, exist_ok=True)
    assert (
        script.main(
            ["--note-only", "--output", str(foreign), "--note", str(out / "note.md")]
        )
        == 2
    )
