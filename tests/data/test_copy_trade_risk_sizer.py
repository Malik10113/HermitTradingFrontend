"""Offline tests for the two-stage risk sizer."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

from backend import config
from backend.data.copy_trade.risk_sizer import (
    PRICE_EDGES,
    RiskSizerError,
    final_fractions,
    kelly_fractions,
    price_bucket,
    risk_overlay,
    vol_only_fractions,
    wallet_q,
)

VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest_risk_sizer"


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_risk_sizer.py"
    spec = importlib.util.spec_from_file_location("htf_risk_sizer", path)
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
    *,
    wallet: str = "w1",
    token: int = 1,
    signal_ts: int = 100,
    exit_ts: int = 10,
    price: float = 0.5,
    net: float | None = 1.0,
    month: str = "2025-01",
    volume: float = 1000.0,
) -> dict:
    return {
        "cohort": "A",
        "delay_seconds": 10,
        "wallet": wallet,
        "token_id": token,
        "signal_ts": signal_ts,
        "exit_ts": exit_ts,
        "exit_kind": "settlement" if net is not None else "unresolved",
        "decision_month": month,
        "signal_price": price,
        "entry_cost_usd": 100.0,
        "net_pnl_excl_fees_usd": net,
        "token_volume_60m_usd": volume,
        "time_to_scheduled_end_s": None,
    }


def test_price_bucket_edges_are_half_open_and_last_is_closed():
    assert price_bucket(0.0) == 0
    assert price_bucket(0.0999) == 0
    assert price_bucket(0.1) == 1
    assert price_bucket(0.5) == 3
    assert price_bucket(0.9) == 5
    assert price_bucket(1.0) == 5
    with pytest.raises(RiskSizerError):
        price_bucket(1.01)


def test_wallet_q_smooths_a_thin_sample_toward_the_pool():
    rows = [
        _row(wallet="w1", exit_ts=10, net=1.0),
        _row(wallet="w2", exit_ts=20, net=-1.0),
        _row(wallet="w1", signal_ts=100, exit_ts=200, net=1.0),
        _row(wallet="w2", signal_ts=100, exit_ts=200, net=-1.0),
        _row(wallet="w3", signal_ts=100, exit_ts=200, net=1.0),
    ]
    q = wallet_q(rows, k=20.0, alpha=10.0)
    # Pooled: one win and one loss in the bucket, shrunk toward p=0.5.
    assert q[("w1", 1, 100)]["pooled_rate"] == pytest.approx(0.5)
    # w1: 1/1 shrunk with k=20 toward 0.5.
    assert q[("w1", 1, 100)]["q"] == pytest.approx((1.0 + 20.0 * 0.5) / 21.0)
    assert q[("w2", 1, 100)]["q"] == pytest.approx((0.0 + 20.0 * 0.5) / 21.0)
    # w3 has no wallet history in the bucket and takes the pooled rate.
    assert q[("w3", 1, 100)]["q"] == pytest.approx(0.5)
    assert q[("w3", 1, 100)]["n"] == 0


def test_wallet_q_uses_only_exits_strictly_before_the_signal():
    rows = [
        _row(wallet="w1", exit_ts=100, net=1.0),
        _row(wallet="w1", signal_ts=100, exit_ts=200, net=1.0),
    ]
    q = wallet_q(rows, k=20.0, alpha=10.0)
    # The exit at the same second is not history.
    assert q[("w1", 1, 100)]["n"] == 0
    assert q[("w1", 1, 100)]["q"] == pytest.approx(0.5)


def test_wallet_q_falls_back_to_price_with_no_pooled_history():
    rows = [_row(wallet="w1", signal_ts=100, exit_ts=200, net=1.0, price=0.62)]
    q = wallet_q(rows, k=20.0, alpha=10.0)
    assert q[("w1", 1, 100)]["pooled_n"] == 0
    assert q[("w1", 1, 100)]["q"] == pytest.approx(0.62)


def test_kelly_fraction_and_no_edge_skip():
    rows = [
        _row(wallet="w1", signal_ts=100, price=0.5),
        _row(wallet="w2", signal_ts=100, price=0.5),
    ]
    q = {
        ("w1", 1, 100): {"q": 0.55},
        ("w2", 1, 100): {"q": 0.45},
    }
    fractions = kelly_fractions(rows, q, fractional=0.25)
    assert fractions[("w1", 1, 100)] == pytest.approx(0.25 * 0.1)
    assert fractions[("w2", 1, 100)] == 0.0


def test_risk_overlay_horizon_cancels_and_scales_with_volatility():
    rows = [
        _row(wallet="p1", signal_ts=10, exit_ts=20, month="2025-01"),
        _row(wallet="p2", signal_ts=10, exit_ts=20, month="2025-01"),
        _row(wallet="t1", signal_ts=100, exit_ts=200, month="2025-02"),
        _row(wallet="t2", signal_ts=100, exit_ts=200, month="2025-02"),
    ]
    sigma = {
        ("p1", 1, 10): 0.1,
        ("p2", 1, 10): 0.2,
        ("t1", 1, 100): 0.3,
        ("t2", 1, 100): 0.05,
    }
    first, diag = risk_overlay(rows, sigma, horizon_minutes=60.0)
    second, _ = risk_overlay(rows, sigma, horizon_minutes=30.0)
    # The fixed horizon cancels in the median / current ratio.
    assert first == pytest.approx(second)
    assert first[("t1", 1, 100)] < 1.0
    assert first[("t2", 1, 100)] > 1.0
    assert diag["horizon_minutes"] == 60.0
    assert diag["missing_sigma"] == 0


def test_risk_overlay_missing_sigma_is_neutral():
    rows = [
        _row(wallet="p", signal_ts=10, exit_ts=20, month="2025-01"),
        _row(wallet="t1", signal_ts=100, exit_ts=200, month="2025-02"),
    ]
    sigma = {("p", 1, 10): 0.1}
    overlay, diag = risk_overlay(rows, sigma, horizon_minutes=60.0)
    assert overlay[("t1", 1, 100)] == 1.0
    assert diag["missing_sigma"] == 1


def test_final_fraction_caps_and_vol_control_bounds():
    stage1 = {("a", 1, 1): 0.04, ("b", 1, 2): 0.0}
    overlay = {("a", 1, 1): 2.0, ("b", 1, 2): 1.0}
    final = final_fractions(stage1, overlay, cap=0.05)
    assert final[("a", 1, 1)] == 0.05
    assert final[("b", 1, 2)] == 0.0
    rows = [
        _row(wallet="p", signal_ts=10, exit_ts=20, month="2025-01"),
        _row(wallet="t", signal_ts=100, exit_ts=200, month="2025-02"),
    ]
    sigma = {("p", 1, 10): 0.1, ("t", 1, 100): 10.0}
    control = vol_only_fractions(
        rows, sigma, base_fraction=0.02, min_fraction=0.005, max_fraction=0.05
    )
    assert control[("t", 1, 100)] == 0.005


def test_registration_pin_and_tamper(script, tmp_path):
    _, digest = script._load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    spec = json.loads(script.DEFAULT_REGISTRATION.read_text(encoding="utf-8"))
    spec["stage1_baseline"]["smoothing"]["k"] = 5.0
    altered = tmp_path / script.DEFAULT_REGISTRATION.name
    altered.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script._load_registration(altered)


def test_note_only_rejects_a_foreign_artifact(script, tmp_path):
    foreign = tmp_path / "foreign.json"
    foreign.write_text(
        json.dumps(
            {
                "schema": "copy_trade_risk_sizer_v1",
                "registration_sha256": "sha256:" + "44" * 32,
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


def test_full_delay_registration_is_pinned_and_has_all_delays(script):
    path = Path(config.ROOT) / "docs" / (
        "copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json"
    )
    spec, digest = script._load_registration(path)
    assert digest == script.REGISTRATION_PINS[path.name]
    assert spec["execution"]["delays_seconds"] == [0, 1, 5, 10, 15, 20, 30]
