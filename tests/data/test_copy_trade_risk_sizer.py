"""Offline tests for the two-stage risk sizer."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import polars as pl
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
from tests.data._helpers import load_script as _load_script

VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest_risk_sizer"


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_risk_sizer")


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


def test_v2_registrations_are_default_and_pinned_to_amended_inputs(script):
    docs = Path(config.ROOT) / "docs"
    spec, digest = script._load_registration(script.DEFAULT_REGISTRATION)
    assert script.DEFAULT_REGISTRATION.name == (
        "copy_trade_risk_sizer_preregistration_v2_2026-12-11.json"
    )
    assert digest == script.FROZEN_REGISTRATION_SHA256
    assert spec["supersedes"]["hash"] == script.REGISTRATION_PINS[
        "copy_trade_risk_sizer_preregistration_2026-12-07.json"
    ]
    assert spec["inputs"]["stage1_trades_sha256"] == (
        "sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19"
    )
    assert spec["inputs"]["stage1_trades_rows"] == 87404
    full_path = docs / "copy_trade_risk_sizer_full_delays_preregistration_v2_2026-12-11.json"
    full, full_digest = script._load_registration(full_path)
    assert full_digest == script.REGISTRATION_PINS[full_path.name]
    assert full["inputs"]["stage1_trades_rows"] == 87404
    assert full["execution"]["delays_seconds"] == [0, 1, 5, 10, 15, 20, 30]


def test_v1_registration_stays_pinned_and_refuses_the_amended_rows(script, tmp_path):
    import polars as pl

    v1 = Path(config.ROOT) / "docs" / "copy_trade_risk_sizer_preregistration_2026-12-07.json"
    spec, digest = script._load_registration(v1)
    assert digest == script.REGISTRATION_PINS[v1.name]
    assert spec["inputs"]["stage1_trades_rows"] == 85057
    rows = tmp_path / "trades.parquet"
    pl.DataFrame({"x": [1]}).write_parquet(rows)
    with pytest.raises(script.RunnerError, match="SHA-256"):
        script._load_rows(rows, spec)


def test_tampered_v2_registration_byte_is_rejected(script, tmp_path):
    text = script.DEFAULT_REGISTRATION.read_text(encoding="utf-8")
    altered_text = text.replace('"k": 20.0', '"k": 21.0', 1)
    assert altered_text != text
    altered = tmp_path / script.DEFAULT_REGISTRATION.name
    altered.write_text(altered_text, encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script._load_registration(altered)


# --- _sigma_by_signal: one estimate per unique (token, second, price) ----------
# The memo dedupes computation only; the reason tally counts every cohort row.

#: Deterministic prints: token 7 is quoted four times before the 2_000 s signal,
#: token 9 only once before its 1_500 s signal (one collapsed observation).
_PRINTS = {
    7: ([1000, 1060, 1200, 1800], [0.40, 0.44, 0.42, 0.50]),
    9: ([1400, 1500], [0.61, 0.62]),
}


class _StubPrints:
    """Read-only stand-in for the tape's ``window_before`` slice."""

    def window_before(self, token_id, *, since_ts, until_ts):
        times, prices = _PRINTS.get(int(token_id), ([], []))
        picked = [(t, p) for t, p in zip(times, prices) if since_ts <= t < until_ts]
        return (
            [t for t, _ in picked],
            [p for _, p in picked],
            [0.0 for _ in picked],
        )


def _stub_cohort(signals: list[dict]) -> SimpleNamespace:
    frame = pl.DataFrame(
        {
            "wallet": [row["wallet"] for row in signals],
            "token_id": [int(row["token_id"]) for row in signals],
            "timestamp": [int(row["timestamp"]) for row in signals],
            "signal_price": [float(row["signal_price"]) for row in signals],
        }
    )
    return SimpleNamespace(signals=frame, prints=_StubPrints())


def _counting_estimates(script, monkeypatch) -> list[tuple[int, float]]:
    calls: list[tuple[int, float]] = []
    real = script.estimate_volatility

    def wrapper(*args, **kwargs):
        calls.append((int(kwargs["signal_ts"]), float(kwargs["price"])))
        return real(*args, **kwargs)

    monkeypatch.setattr(script, "estimate_volatility", wrapper)
    return calls


def _signal(wallet: str, token: int, ts: int, price: float) -> dict:
    return {"wallet": wallet, "token_id": token, "timestamp": ts, "signal_price": price}


def test_sigma_by_signal_memoises_duplicate_market_history(script, monkeypatch):
    calls = _counting_estimates(script, monkeypatch)
    cohort = _stub_cohort(
        [
            _signal("w1", 7, 2000, 0.55),
            _signal("w2", 7, 2000, 0.55),
        ]
    )
    values, reasons = script._sigma_by_signal(cohort)
    # One wallet's duplicate must reuse the other's estimate object.
    assert calls == [(2000, 0.55)]
    assert values[("w1", 7, 2000)] == values[("w2", 7, 2000)]
    assert values[("w1", 7, 2000)]["price"] > 0.0
    # The reason is tallied once per cohort row, so the duplicate wallet counts
    # in the same bucket it would have reached by computing its own estimate.
    assert reasons == {"missing_tau": 2}


def test_sigma_by_signal_distinguishes_signal_prices(script, monkeypatch):
    calls = _counting_estimates(script, monkeypatch)
    cohort = _stub_cohort(
        [
            _signal("w1", 7, 2000, 0.55),
            _signal("w2", 7, 2000, 0.80),
        ]
    )
    values, reasons = script._sigma_by_signal(cohort)
    # Same token and second, different signal price: two distinct estimates.
    assert calls == [(2000, 0.55), (2000, 0.80)]
    assert values[("w1", 7, 2000)]["price"] != values[("w2", 7, 2000)]["price"]
    # Two unique keys, so the reason is tallied twice.
    assert reasons == {"missing_tau": 2}
    assert set(values) == {("w1", 7, 2000), ("w2", 7, 2000)}


def test_sigma_by_signal_reason_counts_tally_every_cohort_row(script, monkeypatch):
    calls = _counting_estimates(script, monkeypatch)
    single_values, single_reasons = script._sigma_by_signal(
        _stub_cohort([_signal("w1", 7, 2000, 0.55), _signal("w3", 9, 1500, 0.61)])
    )
    single_calls = list(calls)
    duplicate_values, duplicate_reasons = script._sigma_by_signal(
        _stub_cohort(
            [
                _signal("w1", 7, 2000, 0.55),
                _signal("w2", 7, 2000, 0.55),
                _signal("w3", 9, 1500, 0.61),
                _signal("w4", 9, 1500, 0.61),
            ]
        )
    )
    duplicate_calls = calls[len(single_calls):]
    assert len(single_calls) == 2
    # Duplicate wallets reuse both estimates; only the unique keys are computed.
    assert len(duplicate_calls) == 2
    assert single_reasons == {"insufficient_history": 1, "missing_tau": 1}
    # The memo saves computation only: the tally is per cohort signal row, so a
    # cache hit lands in the bucket its freshly computed estimate would have.
    assert duplicate_reasons == {"insufficient_history": 2, "missing_tau": 2}
    assert sum(duplicate_reasons.values()) == 4
    # Same buckets as the single-wallet cohort, scaled by the row multiplicity:
    # two wallets sharing a key change the count, never the reason itself.
    for reason, count in single_reasons.items():
        assert duplicate_reasons[reason] == 2 * count
    assert duplicate_values[("w1", 7, 2000)] == single_values[("w1", 7, 2000)]
    assert duplicate_values[("w4", 9, 1500)] == single_values[("w3", 9, 1500)]



def test_sigma_by_signal_insufficient_history_carries_no_sigma(script, monkeypatch):
    # Token 9 at 1_500 s has one collapsed print: insufficient history. Its sigma
    # is None in both fields, never a 0.0 that could be read as a measurement.
    _counting_estimates(script, monkeypatch)
    values, reasons = script._sigma_by_signal(
        _stub_cohort([_signal("w3", 9, 1500, 0.61)])
    )
    assert reasons == {"insufficient_history": 1}
    assert values[("w3", 9, 1500)] == {"logit": None, "price": None}


# --- build_artifact: the registered missing-sigma rule, per delay --------------
# The engine and the volatility estimator are stubbed at their seams; the
# per-arm wiring under test (overrides, n, counters, recorded inputs) is real.


def _artifact_spec() -> dict:
    return {
        "inputs": {},
        "stage1_baseline": {
            "name": "stub",
            "smoothing": {"k": 20.0, "alpha": 10.0},
            "fractional_kelly": 0.25,
        },
        "stage2_risk_overlay": {"horizon_minutes": 60},
        "execution": {
            "delays_seconds": [10],
            "profile": "conservative",
            "fill_model": "wallet_only",
            "exit_policy": "first_sell",
            "base_capital_usd": 100000.0,
            "caps": {"signal_notional_fraction": None},
        },
        "evaluation": {"months": ["2025-02"]},
    }


class _NoPrints:
    def reset(self) -> None:
        return None


def _stub_simulate(calls: list[dict]):
    """Stand-in engine: sizes every row whose override is absent or positive."""

    def simulate(
        *,
        signals,
        prints,
        sells,
        price_paths,
        sizing,
        exit_spec,
        delay_s,
        profiles,
        collect_trades,
        position_policy,
        wallet_positions,
        fraction_overrides,
    ):
        calls.append(
            {
                "mode": sizing.mode,
                "overrides": None if fraction_overrides is None else list(fraction_overrides),
            }
        )
        trades: list[dict] = []
        pnl: dict[int, dict] = {}
        for index, row in enumerate(signals.iter_rows(named=True)):
            size = 1.0 if fraction_overrides is None else float(fraction_overrides[index] or 0.0)
            if size <= 0.0:
                continue
            pnl[len(trades)] = {"closed": True, "net": 1.0, "gross": 1.0, "slip": 0.0}
            trades.append(
                {
                    "wallet": str(row["wallet"]),
                    "token_id": int(row["token_id"]),
                    "signal_ts": int(row["timestamp"]),
                    "entry_ts": int(row["timestamp"]),
                    "exit_ts": 200,
                    "exit_kind": "settlement",
                    "entry_cost_usd": 100.0,
                    "stop_price": None,
                    "raw_entry": 0.5,
                    "shares": 200.0,
                    "holding_seconds": 100,
                    "bankroll_at_entry": 100000.0,
                    "risk_usd": None,
                    "size_reason": None,
                    "capacity_capped": False,
                    "mfe_price": None,
                    "mae_price": None,
                    "signal_month": "2025-02",
                    "condition_code": 1,
                }
            )
        return {
            "trades": trades,
            "counters": {},
            "profiles": {"conservative": {"_trade_rows": pnl}},
        }

    return simulate


def _run_insufficient_case(script, monkeypatch, tmp_path, *, duplicate: bool):
    # p (2025-01, prior month): measured sigma 0.1, one winning exit at 20 s.
    # u (2025-02): no measured sigma (insufficient history).
    # m (2025-02): measured sigma 0.3.
    rows = [
        _row(wallet="p", token=1, signal_ts=10, exit_ts=20, price=0.5, net=1.0,
             month="2025-01", volume=1000.0),
        _row(wallet="u", token=2, signal_ts=100, exit_ts=200, price=0.5, net=1.0,
             month="2025-02", volume=1000.0),
        _row(wallet="m", token=1, signal_ts=100, exit_ts=200, price=0.5, net=-1.0,
             month="2025-02", volume=1000.0),
    ]
    cohort_keys = [("u", 2, 100), ("m", 1, 100)]
    if duplicate:
        cohort_keys.insert(1, ("u", 2, 100))
    signals = pl.DataFrame(
        {
            "wallet": [k[0] for k in cohort_keys],
            "token_id": [k[1] for k in cohort_keys],
            "timestamp": [k[2] for k in cohort_keys],
            "signal_price": [0.5 for _ in cohort_keys],
        }
    )
    cohort = SimpleNamespace(
        signals=signals, prints=_NoPrints(), sells=None, paths=None, wallets=["u", "m"]
    )
    sigma = {
        ("p", 1, 10): {"logit": 0.1, "price": 0.1},
        ("u", 2, 100): {"logit": None, "price": None},
        ("m", 1, 100): {"logit": 0.3, "price": 0.3},
    }
    trades = tmp_path / "trades.parquet"
    trades.write_bytes(b"trades-stub")
    event = tmp_path / "events.parquet"
    event.write_bytes(b"events-stub")
    membership = tmp_path / "membership.json"
    membership.write_text("{}", encoding="utf-8")
    calls: list[dict] = []
    monkeypatch.setattr(script, "_load_rows", lambda path, spec: rows)
    monkeypatch.setattr(script, "_sigma_by_signal", lambda cohort: (sigma, {"insufficient_history": 1}))
    monkeypatch.setattr(script, "_membership_version", lambda path: "sha256:stub")
    monkeypatch.setattr(script, "factor_data_version", lambda: "sha256:stub")
    monkeypatch.setattr(script.sltp, "build_signal_frame", lambda frame: frame)
    monkeypatch.setattr(script.sltp, "simulate", _stub_simulate(calls))
    monkeypatch.setattr(script.EXIT, "load_inventory_events", lambda **kw: ({}, {}))
    monkeypatch.setattr(
        script.EXIT,
        "wallet_position_list",
        lambda signals, events: [0.0] * signals.height,
    )
    artifact = script.build_artifact(
        spec=_artifact_spec(),
        digest="sha256:stub",
        trades_path=trades,
        event_frame=event,
        membership=membership,
        cohort=cohort,
        data_counts={},
    )
    return artifact, calls, (trades, event, membership)


def test_build_artifact_sizes_insufficient_sigma_by_the_registered_rule(
    script, monkeypatch, tmp_path
):
    artifact, calls, _paths = _run_insufficient_case(
        script, monkeypatch, tmp_path, duplicate=False
    )
    block = artifact["delays"][0]
    arms = {arm["arm"]: arm for arm in block["arms"]}
    # Every arm sizes the insufficient signal (u) and the measured one (m).
    for name, arm in arms.items():
        assert arm["summary"]["n"] == 2, name
        assert arm["skipped_no_edge"] == 0, name
    # One distinct key with no measured sigma, counted, not skipped.
    assert block["sigma_missing_overlay_defaulted"] == 1
    assert "skip_reasons" not in block
    by_arm = dict(zip(script.ARMS, calls))
    assert by_arm["fixed_stake_1000"]["overrides"] is None
    assert by_arm["fixed_fraction_2pct"]["overrides"] is None
    # Stage 1: q = pooled rate (6/11) for both; fraction = 0.25 * (q - p) / (1 - p).
    stage1 = 0.25 * (6.0 / 11.0 - 0.5) / 0.5
    kelly = by_arm["kelly_only"]["overrides"]
    assert kelly == pytest.approx([stage1, stage1])
    # Missing sigma: overlay 1.0, so combined == stage 1 for u.
    combined = by_arm["kelly_risk_overlay"]["overrides"]
    assert combined[0] == pytest.approx(stage1)
    # Measured m: vol = median prior move / move = 0.1 / 0.3; liquidity 1.0.
    assert combined[1] == pytest.approx(stage1 * (0.1 / 0.3))
    # vol_only: missing sigma takes the base 0.02 (overlay 1.0); m is scaled.
    vol = by_arm["vol_only"]["overrides"]
    assert vol[0] == pytest.approx(0.02)
    assert vol[1] == pytest.approx(0.02 * 0.1 / 0.3)


def test_build_artifact_counts_missing_sigma_in_key_units(script, monkeypatch, tmp_path):
    artifact, calls, _paths = _run_insufficient_case(
        script, monkeypatch, tmp_path, duplicate=True
    )
    block = artifact["delays"][0]
    # Two cohort rows share the insufficient key: the counter stays 1, the
    # same key unit as skipped_no_edge; each arm still sizes both rows.
    assert block["sigma_missing_overlay_defaulted"] == 1
    for arm in block["arms"]:
        assert arm["summary"]["n"] == 3, arm["arm"]
        assert arm["skipped_no_edge"] == 0, arm["arm"]


def test_note_reports_the_missing_sigma_counter_not_a_skip(script, monkeypatch, tmp_path):
    artifact, _calls, _paths = _run_insufficient_case(
        script, monkeypatch, tmp_path, duplicate=False
    )
    note = script.render_note(artifact)
    assert (
        "Out-of-sample signals with missing sigma (overlay 1.0): 1 (distinct keys)."
        in note
    )
    assert "insufficient_history" not in note


def test_build_artifact_records_the_cli_input_paths(script, monkeypatch, tmp_path):
    artifact, _calls, (trades, event, membership) = _run_insufficient_case(
        script, monkeypatch, tmp_path, duplicate=False
    )
    inputs = artifact["inputs"]
    assert inputs["trades"] == str(trades)
    assert inputs["event_frame"] == str(event)
    assert inputs["membership"] == str(membership)
    assert inputs["trades_sha256"] == "sha256:" + hashlib.sha256(
        trades.read_bytes()
    ).hexdigest()
    assert inputs["event_frame_sha256"] == "sha256:" + hashlib.sha256(
        event.read_bytes()
    ).hexdigest()

