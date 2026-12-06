"""Offline tests for the stop-only policy study.

Synthetic rows and monkeypatched cohort loading only: no tape, no `var/` input,
no network. The engine path itself is covered by ``test_copy_trade_exits`` and
``test_copy_trade_sizing_sltp``; these tests pin this study's assembly,
common-entry intersection, portfolio mapping and provenance.
"""

from __future__ import annotations

import hashlib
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
    common_entry,
    portfolio_trades,
    summarise_policy,
    validate_policy,
)

VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest_stop_policy"
COHORTS = ("A", "B")
POLICY_IDS = (
    "first_sell_none",
    "first_sell_stop_500",
    "first_sell_stop_1000",
    "first_sell_stop_2000",
    "hold_none",
    "hold_stop_500",
    "hold_stop_1000",
    "hold_stop_2000",
)


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_stop_policy.py"
    spec = importlib.util.spec_from_file_location("htf_stop_policy", path)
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


def _row(wallet: str, token: int, signal_ts: int, net: float, *, kind="settlement") -> dict:
    return {
        "cohort": "A",
        "delay_seconds": 30,
        "policy": "p",
        "wallet": wallet,
        "token_id": token,
        "signal_ts": signal_ts,
        "entry_ts": signal_ts + 30,
        "exit_ts": signal_ts + 100,
        "exit_kind": kind,
        "stop_price": None,
        "entry_cost_usd": 100.0,
        "shares": 200.0,
        "realized_net_usd": net,
        "net_pnl_excl_fees_usd": net,
        "fees_usd": None,
    }


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_policy_validation():
    validate_policy({"id": "x", "wallet_exit_policy": "first_sell", "stop_bps": None})
    validate_policy({"id": "y", "wallet_exit_policy": "hold_to_settlement", "stop_bps": 500})
    with pytest.raises(StopPolicyError):
        validate_policy({"id": "z", "wallet_exit_policy": "unknown", "stop_bps": None})
    with pytest.raises(StopPolicyError):
        validate_policy({"id": "z", "wallet_exit_policy": "first_sell", "stop_bps": 0})


def test_common_entry_is_the_intersection_and_keeps_each_policy_rows():
    a = [_row("w1", 1, 10, 1.0), _row("w2", 2, 20, 2.0)]
    b = [_row("w1", 1, 10, 3.0), _row("w3", 3, 30, 4.0)]
    result = common_entry({"a": a, "b": b})
    assert result["common_n"] == 1
    assert result["common_keys"] == [("w1", 1, 10)]
    assert [row["realized_net_usd"] for row in result["rows"]["a"]] == [1.0]
    assert [row["realized_net_usd"] for row in result["rows"]["b"]] == [3.0]


def test_common_entry_rejects_a_duplicate_key():
    rows = [_row("w1", 1, 10, 1.0), _row("w1", 1, 10, 2.0)]
    with pytest.raises(StopPolicyError):
        common_entry({"a": rows})


def test_portfolio_trades_map_every_required_key():
    trades = portfolio_trades([_row("w1", 1, 10, 1.5)], start_index=7)
    assert trades == [
        {
            "trade_index": 7,
            "entry_ts": 40,
            "exit_ts": 110,
            "entry_cost_usd": 100.0,
            "realized_net_usd": 1.5,
            "exit_kind": "settlement",
            "wallet": "w1",
            "token_id": 1,
        }
    ]


def test_summarise_policy_counts_unresolved_and_reports_drawdown():
    rows = [
        _row("w1", 1, 10, 10.0),
        _row("w2", 2, 20, -5.0),
        _row("w3", 3, 30, 0.0, kind="unresolved"),
    ]
    summary = summarise_policy(
        rows,
        {"id": "p", "wallet_exit_policy": "first_sell", "stop_bps": 500},
        base_usd=100_000.0,
    )
    assert summary["n"] == 3
    assert summary["n_closed"] == 2
    assert summary["unresolved"] == 1
    assert summary["net_pnl_excl_fees_usd"] == pytest.approx(5.0)
    assert summary["mean_pnl_usd"] == pytest.approx(2.5)
    assert summary["win_rate"] == pytest.approx(0.5)
    assert summary["exit_mix"] == {"settlement": 2, "unresolved": 1}
    assert summary["max_drawdown_usd"] is not None


# ---------------------------------------------------------------------------
# Registration and runner
# ---------------------------------------------------------------------------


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


def test_runner_assembles_common_entries_and_a_deterministic_note(
    script, monkeypatch, tmp_path
):
    pin = script.load_registration(script.DEFAULT_REGISTRATION)[0]["inputs"]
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
    policy_order = {policy_id: index for index, policy_id in enumerate(POLICY_IDS)}

    def fake_run_policy(cohort, delay, policy, positions, *, fixed_stake_usd):
        assert fixed_stake_usd == 1000.0
        net = 1.0 - policy_order[str(policy["id"])] * 0.1
        rows = [
            _row("w1", 1, 10, net),
            _row("w2", 2, 20, net - 0.5),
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
    assert artifact["schema"] == "copy_trade_stop_policy_v1"
    assert artifact["registration_sha256"] == script.FROZEN_REGISTRATION_SHA256
    assert artifact["execution"]["fill_model"] == "first_fill_past"
    assert artifact["execution"]["take_bps"] is None
    for cohort_id in COHORTS:
        delays = artifact["cohorts"][cohort_id]["delays"]
        assert [block["delay_seconds"] for block in delays] == [10, 30]
        for block in delays:
            assert block["common_n"] == 2
            assert [policy["policy"] for policy in block["policies"]] == list(
                POLICY_IDS
            )
    note = (out / "note.md").read_text(encoding="utf-8")
    assert "common-entry" in note
    assert "Stop vs the same wallet exit" in note

    first = (out / "stop.json").read_bytes(), (out / "note.md").read_bytes()
    assert script.main(argv) == 0
    second = (out / "stop.json").read_bytes(), (out / "note.md").read_bytes()
    assert first == second


def test_runner_rejects_a_membership_version_mismatch(script, monkeypatch, tmp_path):
    membership = tmp_path / "membership.json"
    membership.write_text(json.dumps({"data_version": "sha256:" + "00" * 32}), encoding="utf-8")
    out = PYTEST_OUTPUT / "mismatch"
    out.mkdir(parents=True, exist_ok=True)
    code = script.main(
        [
            "--event-frame",
            str(tmp_path / "events.parquet"),
            "--membership",
            str(membership),
            "--output",
            str(out / "stop.json"),
            "--note",
            str(out / "note.md"),
        ]
    )
    assert code == 2
    assert not (out / "stop.json").exists()


def test_note_only_rejects_a_foreign_artifact(script, tmp_path):
    foreign = tmp_path / "foreign.json"
    foreign.write_text(
        json.dumps(
            {
                "schema": "copy_trade_stop_policy_v1",
                "registration_sha256": "sha256:" + "11" * 32,
            }
        ),
        encoding="utf-8",
    )
    out = PYTEST_OUTPUT / "foreign"
    out.mkdir(parents=True, exist_ok=True)
    assert (
        script.main(
            [
                "--note-only",
                "--output",
                str(foreign),
                "--note",
                str(out / "note.md"),
            ]
        )
        == 2
    )
