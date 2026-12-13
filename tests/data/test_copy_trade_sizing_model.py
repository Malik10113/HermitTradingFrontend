"""Offline tests for the expanding-window ridge sizing model."""

from __future__ import annotations

import json
import math
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backend import config
from backend.data.copy_trade.sizing_model import (
    FEATURES,
    build_rows,
    fit_ridge,
    monthly_fractions,
    predict_ridge,
    target_of,
    vol_only_fractions,
)
from tests.data._helpers import load_script as _load_script

VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest_sizing_model"


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_sizing_model")


@pytest.fixture(autouse=True)
def _clean_pytest_outputs():
    yield
    shutil.rmtree(PYTEST_OUTPUT, ignore_errors=True)


def _month_start(month: str) -> int:
    year, number = (int(part) for part in month.split("-"))
    return int(datetime(year, number, 1, tzinfo=timezone.utc).timestamp())


def _row(
    month: str,
    *,
    wallet="w1",
    token=1,
    signal_ts=100,
    cost=100.0,
    net=10.0,
    exit_ts=None,
) -> dict:
    return {
        "cohort": "A",
        "delay_seconds": 10,
        "wallet": wallet,
        "token_id": token,
        "signal_ts": signal_ts,
        "decision_month": month,
        "exit_ts": _month_start(month) + 86_400 if exit_ts is None else exit_ts,
        "signal_price": 0.5,
        "entry_cost_usd": cost,
        "net_pnl_excl_fees_usd": net,
        "token_volume_60m_usd": 1000.0,
        "signal_size_to_volume": 0.1,
        "time_to_scheduled_end_s": 3600.0,
        "wallet_settlement_roi_shrunk": 0.05,
        "wallet_brier": 0.2,
        "prior_buys_same_token": 2.0,
    }


def test_target_is_per_dollar_and_missing_values_are_excluded():
    assert target_of({"entry_cost_usd": 100.0, "net_pnl_excl_fees_usd": 10.0}) == pytest.approx(0.1)
    assert target_of({"entry_cost_usd": 0.0, "net_pnl_excl_fees_usd": 10.0}) is None
    assert target_of({"entry_cost_usd": 100.0, "net_pnl_excl_fees_usd": None}) is None


def test_build_rows_attaches_features_and_handles_missing_sigma():
    rows = [_row("2025-01"), _row("2025-01", wallet="w2", token=2, signal_ts=200)]
    sigma = {("w1", 1, 100): 0.5}
    built = build_rows(rows, sigma_by_key=sigma, delay_s=10)
    assert len(built) == 2
    first = built[0]
    assert set(first["features"]) == set(FEATURES)
    assert first["features"]["sigma_logit_60m"] == pytest.approx(0.5)
    assert first["features"]["sigma_missing"] == 0.0
    second = built[1]
    assert second["features"]["sigma_logit_60m"] is None
    assert second["features"]["sigma_missing"] == 1.0
    assert second["features"]["logit_signal_price"] == pytest.approx(0.0)


def test_ridge_recovers_a_linear_signal():
    rng = np.random.default_rng(7)
    rows = []
    for index in range(200):
        x = float(rng.normal())
        rows.append(
            {
                "month": "2025-01",
                "key": ("w", index, index),
                "target": 0.05 + 0.02 * x,
                "features": {
                    "sigma_logit_60m": x,
                    "log1p_token_volume_60m_usd": 0.0,
                    "signal_size_to_volume": 0.0,
                    "time_to_scheduled_end_hours": 0.0,
                    "logit_signal_price": 0.0,
                    "wallet_settlement_roi_shrunk": 0.0,
                    "wallet_brier": 0.0,
                    "prior_buys_same_token": 0.0,
                    "sigma_missing": 0.0,
                    "time_to_end_missing": 0.0,
                },
            }
        )
    model = fit_ridge(rows, alpha=1.0, lower_quantile=0.0, upper_quantile=1.0)
    predictions = predict_ridge(model, rows)
    assert np.corrcoef(predictions, [row["target"] for row in rows])[0, 1] > 0.99
    assert model["weights"][0] > 0.0


def _features(sigma: float, price: float = 0.5) -> dict:
    return {
        "sigma_logit_60m": sigma,
        "log1p_token_volume_60m_usd": 1.0,
        "signal_size_to_volume": 0.1,
        "time_to_scheduled_end_hours": 1.0,
        "logit_signal_price": math.log(price / (1.0 - price)),
        "wallet_settlement_roi_shrunk": 0.05,
        "wallet_brier": 0.2,
        "prior_buys_same_token": 2.0,
        "sigma_missing": 0.0,
        "time_to_end_missing": 0.0,
    }


def _monthly_rows() -> list[dict]:
    rows = []
    for month_index, month in enumerate(
        ["2025-01", "2025-02", "2025-03", "2025-04"]
    ):
        for index in range(4):
            rows.append(
                {
                    "month": month,
                    "key": ("w", month_index * 10 + index, month_index * 100 + index),
                    "target": 0.01 * (index + 1) + 0.001 * month_index,
                    "exit_ts": _month_start(month) + 86_400,
                    "features": _features(0.1 * (index + 1)),
                }
            )
    return rows


def _fit_kwargs(**overrides) -> dict:
    kwargs = dict(
        alpha=1.0,
        base_fraction=0.02,
        k=0.5,
        min_fraction=0.005,
        max_fraction=0.05,
        min_training_months=2,
        min_training_rows=4,
    )
    kwargs.update(overrides)
    return kwargs


def test_training_excludes_trades_that_exit_after_the_test_month_starts():
    rows = _monthly_rows()
    # A February trade that exits after March starts: unknown when March is fitted,
    # but known before April starts, so it may train April.
    def with_late_exit(target: float) -> list[dict]:
        return [
            {**row, "target": target, "exit_ts": _month_start("2025-03") + 100}
            if row["month"] == "2025-02" and row["key"][1] == 10
            else row
            for row in rows
        ]

    # Same late-exiting row, two different outcomes: March's fit must not move.
    low = monthly_fractions(with_late_exit(0.0), **_fit_kwargs())
    high = monthly_fractions(with_late_exit(0.9), **_fit_kwargs())
    march_low = [e for e in low["coefficients"] if e["month"] == "2025-03"][0]
    march_high = [e for e in high["coefficients"] if e["month"] == "2025-03"][0]
    assert march_low == march_high
    # April may train on it, since it exited before April started.
    april_low = [e for e in low["coefficients"] if e["month"] == "2025-04"][0]
    april_high = [e for e in high["coefficients"] if e["month"] == "2025-04"][0]
    assert april_low != april_high


def test_trades_without_an_exit_are_never_training_rows():
    rows = _monthly_rows()
    unexited = [
        {**row, "exit_ts": None} if row["month"] == "2025-01" else row for row in rows
    ]
    result = monthly_fractions(unexited, **_fit_kwargs())
    train_rows = {d["month"]: d["train_rows"] for d in result["diagnostics"]}
    # January has no exit time, so March trains on February alone and April on
    # February and March (4 + 4 rows), never on the unexited January rows.
    assert result["oos_months"] == ["2025-03", "2025-04"]
    assert train_rows == {"2025-03": 4, "2025-04": 8}


def _settlement_month_rows(*, late_exit_rows: int) -> list[dict]:
    """Six 1,000-row months; the first ``late_exit_rows`` of May and of June
    exit after July starts, so they are not settled when July is fitted."""

    rows = []
    for month_index, month in enumerate(
        ["2025-01", "2025-02", "2025-03", "2025-04", "2025-05", "2025-06"]
    ):
        for index in range(1000):
            exit_ts = _month_start(month) + 86_400
            if month in ("2025-05", "2025-06") and index < late_exit_rows:
                exit_ts = _month_start("2025-07") + 100
            rows.append(
                {
                    "month": month,
                    "key": ("w", month_index, index),
                    "target": 0.01 * ((index % 7) + 1),
                    "exit_ts": exit_ts,
                    "features": _features(0.1 * ((index % 10) + 1)),
                }
            )
    rows.append(
        {
            "month": "2025-07",
            "key": ("w", 7, 0),
            "target": 0.02,
            "exit_ts": _month_start("2025-07") + 86_400,
            "features": _features(0.5),
        }
    )
    return rows


def test_month_needs_min_settled_training_rows_not_just_prior_rows():
    # Six prior months and 5,000 training rows are both required. July has
    # 6,000 rows in its prior months; training counts only rows settled before
    # July starts (sizing_model.py:78-87, 299-302).
    kwargs = _fit_kwargs(min_training_months=6, min_training_rows=5000)
    # 500 late rows in May and June: 5,500 settled, July is evaluated.
    settled = monthly_fractions(_settlement_month_rows(late_exit_rows=250), **kwargs)
    assert settled["oos_months"] == ["2025-07"]
    assert settled["diagnostics"][0]["train_rows"] == 5500
    # 1,002 late rows: 4,998 settled, below the minimum, so July is warm-up.
    below = monthly_fractions(_settlement_month_rows(late_exit_rows=501), **kwargs)
    assert below["oos_months"] == []
    assert below["n_test"] == 0
    # No late exits: all 6,000 prior rows are settled and July is evaluated.
    ungated = monthly_fractions(_settlement_month_rows(late_exit_rows=0), **kwargs)
    assert ungated["oos_months"] == ["2025-07"]
    assert ungated["diagnostics"][0]["train_rows"] == 6000


def test_input_paths_record_resolved_cli_path_and_sha256(script, tmp_path):
    import hashlib

    trades = tmp_path / "trades.parquet"
    trades.write_bytes(b"trade-bytes")
    frame = tmp_path / "frame.parquet"
    frame.write_bytes(b"frame-bytes")
    membership = tmp_path / "membership.json"
    membership.write_bytes(b"{}")
    recorded = script._input_paths(
        trades=trades, event_frame=frame, membership=membership
    )
    assert recorded["trades_path"] == str(trades.resolve())
    assert Path(recorded["trades_path"]).is_absolute()
    assert recorded["trades_sha256"] == (
        "sha256:" + hashlib.sha256(b"trade-bytes").hexdigest()
    )
    assert recorded["event_frame_path"] == str(frame.resolve())
    assert recorded["event_frame_sha256"] == (
        "sha256:" + hashlib.sha256(b"frame-bytes").hexdigest()
    )
    assert recorded["membership_path"] == str(membership.resolve())
    assert recorded["membership_sha256"] == (
        "sha256:" + hashlib.sha256(b"{}").hexdigest()
    )
    # Outside the repo the display name is the bare file name, so the resolved
    # path is the only field that identifies the file that was read.
    assert recorded["trades"] == "trades.parquet"


def test_default_trades_is_the_registration_pinned_v2_rows(script):
    spec, _ = script._load_registration(script.DEFAULT_REGISTRATION)
    pinned = Path(config.ROOT) / spec["inputs"]["stage1_trades"]
    assert script.DEFAULT_TRADES == pinned


def test_build_rows_rejects_a_row_without_an_exit_column():
    row = _row("2025-01")
    del row["exit_ts"]
    with pytest.raises(ValueError, match="exit_ts"):
        build_rows([row], sigma_by_key={}, delay_s=10)


def test_monthly_fit_never_reads_the_evaluation_month():
    rows = _monthly_rows()
    first = monthly_fractions(
        rows,
        alpha=1.0,
        base_fraction=0.02,
        k=0.5,
        min_fraction=0.005,
        max_fraction=0.05,
        min_training_months=2,
        min_training_rows=4,
    )
    assert first["oos_months"] == ["2025-03", "2025-04"]
    # Change only the last month's target; its own fit must not move.
    altered = [
        {**row, "target": 0.9} if row["month"] == "2025-04" else row for row in rows
    ]
    second = monthly_fractions(
        altered,
        alpha=1.0,
        base_fraction=0.02,
        k=0.5,
        min_fraction=0.005,
        max_fraction=0.05,
        min_training_months=2,
        min_training_rows=4,
    )
    april = [entry for entry in first["coefficients"] if entry["month"] == "2025-04"][0]
    april_after = [entry for entry in second["coefficients"] if entry["month"] == "2025-04"][0]
    assert april == april_after
    for key, value in first["fractions"].items():
        if key[2] >= 300:  # April keys are 300+
            assert second["fractions"][key] == pytest.approx(value)


def test_oos_r2_uses_the_training_target_mean_as_baseline():
    # January and February are settled before March starts. February has no
    # prior settled training rows, so it is warm-up; March trains on January
    # and February only (min_training_months=2 with January alone is not enough).
    def month(name: str, targets: list[float]) -> list[dict]:
        return [
            {
                "month": name,
                "key": ("w", index, index),
                "target": target,
                "exit_ts": _month_start(name) + 86_400,
                "features": _features(0.1 * (index + 1)),
            }
            for index, target in enumerate(targets)
        ]

    rows = (
        month("2025-01", [0.0, 0.0, 0.0, 0.0])
        + month("2025-02", [0.2, 0.2, 0.2, 0.2])
        + month("2025-03", [0.0, 0.4, 0.0, 0.4])
    )
    # Training mean = 0.1. Test mean = 0.2 (differs), SST_test = 0.16.
    # With a huge alpha the ridge collapses to its intercept (the training
    # mean), so SSE = 2*(0.1)^2 + 2*(0.3)^2 = 0.2.
    # Hand-computed R^2 on the training-mean baseline: 1 - 0.2/0.2 = 0.
    # The old per-month baseline would give 1 - 0.2/0.16 = -0.25.
    result = monthly_fractions(
        rows,
        **_fit_kwargs(alpha=1e12, min_training_rows=4, lower_quantile=0.0, upper_quantile=1.0),
    )
    assert result["oos_months"] == ["2025-03"]
    assert result["oos_r2"] == pytest.approx(0.0, abs=1e-6)


def test_vol_only_uses_the_prior_median_sigma():
    rows = _monthly_rows()
    fractions = vol_only_fractions(
        rows,
        base_fraction=0.02,
        min_fraction=0.005,
        max_fraction=0.05,
        min_training_months=2,
    )
    assert fractions
    for value in fractions.values():
        assert 0.005 <= value <= 0.05


def test_registration_pin_and_tamper(script, tmp_path):
    _, digest = script._load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    spec = json.loads(script.DEFAULT_REGISTRATION.read_text(encoding="utf-8"))
    spec["model"]["alpha"] = 2.0
    altered = tmp_path / "altered.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script._load_registration(altered)


def test_v2_registration_is_default_and_pins_the_amended_trades(script):
    assert script.DEFAULT_REGISTRATION.name == (
        "copy_trade_sizing_model_preregistration_v2_2026-12-11.json"
    )
    spec, digest = script._load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    assert spec["supersedes"]["hash"] == script.V1_REGISTRATION_SHA256
    assert spec["inputs"]["stage1_trades_rows"] == 87404
    assert spec["inputs"]["stage1_trades_sha256"] == (
        "sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19"
    )


def test_v1_registration_stays_pinned_and_refuses_the_amended_rows(script, tmp_path):
    import polars as pl

    v1 = Path(config.ROOT) / "docs" / "copy_trade_sizing_model_preregistration_2026-12-07.json"
    spec, digest = script._load_registration(v1)
    assert digest == script.V1_REGISTRATION_SHA256
    assert spec["inputs"]["stage1_trades_rows"] == 85057
    rows = tmp_path / "trades.parquet"
    pl.DataFrame({"x": [1]}).write_parquet(rows)
    with pytest.raises(script.RunnerError, match="SHA-256"):
        script._load_rows(rows, spec)


def test_tampered_v2_registration_byte_is_rejected(script, tmp_path):
    text = script.DEFAULT_REGISTRATION.read_text(encoding="utf-8")
    altered_text = text.replace('"alpha": 1.0', '"alpha": 1.5', 1)
    assert altered_text != text
    altered = tmp_path / script.DEFAULT_REGISTRATION.name
    altered.write_text(altered_text, encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script._load_registration(altered)


def test_override_list_falls_back_to_base_for_unknown_keys(script):
    import polars as pl

    frame = pl.DataFrame(
        {
            "wallet": ["w1", "w2"],
            "token_id": [1, 2],
            "timestamp": [100, 200],
        }
    )
    values, missing = script._override_list(
        frame, {("w1", 1, 100): 0.03}, base_fraction=0.02
    )
    assert values == [0.03, 0.02]
    assert missing == 1


def test_note_only_rejects_a_foreign_artifact(script, tmp_path):
    foreign = tmp_path / "foreign.json"
    foreign.write_text(
        json.dumps({"schema": "copy_trade_sizing_model_v1", "registration_sha256": "sha256:" + "33" * 32}),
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


def _pin_cohort():
    """Deterministic cohort with ties, duplicate keys, empty tokens and edge timestamps."""
    import polars as pl

    from backend.data.copy_trade.model import PrintIndex

    rng = np.random.default_rng(20261211)
    print_rows = {"token_id": [], "timestamp": [], "exec_price": [], "cost_usd": []}
    for token in (1, 2, 3):
        for _ in range(240):
            # Seconds are drawn from a coarse grid so many prints share a second.
            print_rows["token_id"].append(token)
            print_rows["timestamp"].append(int(rng.integers(0, 40)) * 90)
            print_rows["exec_price"].append(round(float(rng.uniform(0.2, 0.8)), 3))
            print_rows["cost_usd"].append(round(float(rng.uniform(5.0, 400.0)), 2))
    prints = PrintIndex(pl.DataFrame(print_rows))

    signal_rows = {"wallet": [], "token_id": [], "timestamp": [], "signal_price": []}
    timestamps = [10, 90, 1800, 1800, 3600, 3600, 5400, 7200, 7200, 9000]
    for index in range(70):
        signal_rows["wallet"].append(("w1", "w2", "w3")[index % 3])
        # Token 4 has no prints at all: the empty-window branch.
        signal_rows["token_id"].append((1, 2, 3, 4)[int(rng.integers(0, 4))])
        signal_rows["timestamp"].append(timestamps[int(rng.integers(0, len(timestamps)))])
        signal_rows["signal_price"].append((0.3, 0.5, 0.5, 0.71)[int(rng.integers(0, 4))])
    # Same (token, second, price) for several wallets, plus the same second at a new price.
    for wallet in ("w1", "w2", "w3"):
        signal_rows["wallet"].append(wallet)
        signal_rows["token_id"].append(2)
        signal_rows["timestamp"].append(1800)
        signal_rows["signal_price"].append(0.5)
    signal_rows["wallet"].append("w2")
    signal_rows["token_id"].append(2)
    signal_rows["timestamp"].append(1800)
    signal_rows["signal_price"].append(0.45)
    signals = pl.DataFrame(signal_rows)
    return SimpleNamespace(signals=signals, prints=prints)


def _reference_sigma(cohort, window_seconds: int):
    """Uncached per-row reference: the pre-cache semantics of _sigma_by_signal."""
    from backend.data.copy_trade.volatility import VolatilitySpec, estimate_volatility

    spec = VolatilitySpec(
        horizon_seconds=900,
        window_seconds=int(window_seconds),
        ewma_lambda=0.94,
        order_flow_k=None,
        use_spread=False,
    )
    sigmas: dict = {}
    reasons: dict = {}
    for signal in cohort.signals.iter_rows(named=True):
        token_id = int(signal["token_id"])
        signal_ts = int(signal["timestamp"])
        times, prices, _ = cohort.prints.window_before(
            token_id, since_ts=signal_ts - int(window_seconds), until_ts=signal_ts
        )
        estimate = estimate_volatility(
            times=times,
            prices=prices,
            signal_ts=signal_ts,
            price=float(signal["signal_price"]),
            tau_seconds=None,
            spread=None,
            volume_usd=None,
            spec=spec,
        )
        key = (str(signal["wallet"]), token_id, signal_ts)
        if estimate.sigma_logit is not None and math.isfinite(estimate.sigma_logit):
            sigmas[key] = float(estimate.sigma_logit)
        reason = str(estimate.reason or "none")
        reasons[reason] = reasons.get(reason, 0) + 1
    return sigmas, reasons


@pytest.mark.parametrize("window_seconds", [3600, 1800])
def test_pin_sigma_by_signal_matches_uncached_reference(script, window_seconds):
    cohort = _pin_cohort()
    sigmas, reasons = script._sigma_by_signal(cohort, window_seconds=window_seconds)
    expected_sigmas, expected_reasons = _reference_sigma(cohort, window_seconds)
    # Exact equality: values, types, insertion (row) order and reason-key order.
    assert list(sigmas.items()) == list(expected_sigmas.items())
    assert all(type(value) is float for value in sigmas.values())
    assert list(reasons.items()) == list(expected_reasons.items())
    assert sum(reasons.values()) == cohort.signals.height


@pytest.mark.parametrize(
    ("window_seconds", "expected_keys", "expected_reasons"),
    [
        # Only measured sigmas enter the map: 49 distinct (wallet, token, second)
        # keys, of which 28 (3600 s) / 34 (1800 s) have insufficient history and
        # carry no sigma (None), so they are absent. The pre-None code kept those
        # as 0.0 and reported 49 keys.
        (3600, 21, {"insufficient_history": 43, "missing_tau": 31}),
        (1800, 15, {"insufficient_history": 51, "missing_tau": 23}),
    ],
)
def test_pin_sigma_by_signal_reason_tally_and_size_are_fixed(
    script, window_seconds, expected_keys, expected_reasons
):
    # Counts pinned on this fixture; the reason tally is unchanged by the None
    # contract, only the number of measured sigmas is.
    cohort = _pin_cohort()
    sigmas, reasons = script._sigma_by_signal(cohort, window_seconds=window_seconds)
    assert cohort.signals.height == 74
    assert len(sigmas) == expected_keys
    assert reasons == expected_reasons
