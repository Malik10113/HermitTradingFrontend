"""Integration tests for the volatility/trend-aware copy-trade study.

Synthetic in-memory fixtures only: no ``var/`` reads, no network.  The study is
driven through the real :mod:`backend.data.copy_trade` indexes and the frozen
registration, so a change to a leaf that breaks the wiring fails here.
"""

from __future__ import annotations

import importlib.util
import json
import multiprocessing
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import model

HASH_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
WALLET = "0x" + "11" * 20
OTHER = "0x" + "22" * 20

EVENT_SCHEMA = {
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_symbol": pl.String,
    "side": pl.String,
    "timestamp": pl.Int64,
    "exec_price": pl.Float64,
    "cost_usd": pl.Float64,
    "yes_settlement": pl.Float64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "resolved_ts": pl.Int64,
}

SIGNAL_SCHEMA = {
    "decision_month": pl.String,
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_symbol": pl.String,
    "timestamp": pl.Int64,
    "signal_price": pl.Float64,
    "signal_cost_usd": pl.Float64,
    "yes_settlement": pl.Float64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "resolved_ts": pl.Int64,
    "window_end": pl.Int64,
}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_volatility_trend.py"
    spec = importlib.util.spec_from_file_location(
        "htf_copy_trade_volatility_trend", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # Register before exec so the fork pool can resolve the module-level worker
    # by its ``__module__`` name when the tasks are pickled.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(scope="module")
def frozen(script):
    return script.load_frozen_registration(script.DEFAULT_REGISTRATION)


@pytest.fixture(scope="module")
def fixed_registration(script):
    return script.FIXED.load_frozen_registration(script.FIXED.DEFAULT_REGISTRATION)


def _print(
    *,
    ts: int,
    price: float,
    cost: float = 100_000.0,
    token: str = "YES",
    cond: str = "cond-1",
    wallet: str = OTHER,
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": cond,
        "token_symbol": token,
        "side": "BUY",
        "timestamp": ts,
        "exec_price": price,
        "cost_usd": cost,
        "yes_settlement": 1.0,
        "token_settlement": 1.0,
        "settlement_known": True,
        "resolved_ts": None,
    }


def _sell(
    *,
    ts: int,
    price: float,
    cost: float = 100.0,
    token: str = "YES",
    cond: str = "cond-1",
    wallet: str = WALLET,
) -> dict[str, Any]:
    row = _print(ts=ts, price=price, cost=cost, token=token, cond=cond, wallet=wallet)
    row["side"] = "SELL"
    row["cost_usd"] = -abs(cost)
    return row


def _signal(
    *,
    ts: int,
    price: float = 0.5,
    cost: float = 100_000.0,
    token: str = "YES",
    cond: str = "cond-1",
    wallet: str = WALLET,
    window_end: int | None = None,
    settlement: float | None = 1.0,
    known: bool = True,
    resolved_ts: int | None = None,
    month: str = "2025-06",
) -> dict[str, Any]:
    return {
        "decision_month": month,
        "wallet": wallet,
        "condition_id": cond,
        "token_symbol": token,
        "timestamp": ts,
        "signal_price": price,
        "signal_cost_usd": cost,
        "yes_settlement": settlement,
        "token_settlement": settlement,
        "settlement_known": known,
        "resolved_ts": resolved_ts,
        "window_end": ts + 10_000 if window_end is None else window_end,
    }


def _prepare(
    events: list[dict[str, Any]], signals: list[dict[str, Any]]
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Return ``(signals, buys, sells, prepared_events)`` with token ids."""

    event_frame = pl.DataFrame(events, schema=EVENT_SCHEMA)
    signal_frame = pl.DataFrame(signals, schema=SIGNAL_SCHEMA)
    conditions = sorted(
        set(event_frame["condition_id"].to_list())
        | set(signal_frame["condition_id"].to_list())
    )
    prepared = model.add_token_ids(
        model.prepare_events(event_frame), condition_ids=conditions
    )
    mapping = {value: index for index, value in enumerate(conditions)}
    indexed = (
        signal_frame.with_columns(
            pl.col("condition_id")
            .replace_strict(mapping, default=-1, return_dtype=pl.Int32)
            .alias("condition_code"),
            pl.when(pl.col("token_symbol") == "NO")
            .then(1)
            .otherwise(0)
            .cast(pl.Int32)
            .alias("token_side"),
        )
        .with_columns(
            (pl.col("condition_code") * 2 + pl.col("token_side"))
            .cast(pl.Int32)
            .alias("token_id")
        )
        .sort("timestamp")
    )
    buys = prepared.filter(pl.col("side") == "BUY")
    sells = prepared.filter(pl.col("side") == "SELL")
    return indexed, buys, sells, prepared


def _behavior_frame(prepared: pl.DataFrame) -> pl.DataFrame:
    """The runner's behavior frame shape: raw tape columns, no token_id."""

    return prepared.select(list(EVENT_SCHEMA))


def _cohort(
    script,
    events: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    *,
    cohort_id: str = "A",
    label: str = "synthetic",
    hindsight: bool = False,
):
    indexed, buys, sells, _prepared = _prepare(events, signals)
    return script.FIXED._Cohort(
        cohort_id=cohort_id,
        label=label,
        hindsight=hindsight,
        signals=indexed,
        buys=buys,
        sells=sells,
        wallets=[WALLET],
    )


def _artifact(script, spec, digest, blocks, diagnostics, fixed_spec):
    return script.assemble_artifact(
        spec=spec,
        digest=digest,
        data={"fixture": True},
        settings=script.build_settings(spec, fixed_spec),
        cohorts=blocks,
        diagnostics=diagnostics,
    )


def _study(script, spec, cohort, prepared, fixed_spec, *, delays=(0, 5)):
    blocks, diagnostics = script.run_study(
        cohorts={"A": cohort},
        spec=spec,
        behavior_frame=prepared,
        actual_end={},
        delays=delays,
        sizing=script.FIXED.sizing_specs(fixed_spec),
    )
    return blocks, diagnostics


def _base_events() -> list[dict[str, Any]]:
    return [
        _print(ts=700, price=0.48),
        _print(ts=800, price=0.49),
        _print(ts=900, price=0.50),
        _print(ts=1_001, price=0.50),
        _print(ts=1_900, price=0.52),
        _print(ts=2_001, price=0.53),
    ]


def _base_signals() -> list[dict[str, Any]]:
    return [
        _signal(ts=1_000, price=0.50, resolved_ts=3_000),
        _signal(ts=2_000, price=0.53, resolved_ts=4_000),
    ]


# ---------------------------------------------------------------------------
# Matrix shape and determinism
# ---------------------------------------------------------------------------


def test_every_ablation_and_both_fill_models_are_present(script, frozen, fixed_registration):
    spec, digest = frozen
    events = _base_events()
    signals = _base_signals()
    indexed, buys, sells, prepared = _prepare(events, signals)
    cohort = script.FIXED._Cohort(
        cohort_id="A",
        label="synthetic",
        hindsight=False,
        signals=indexed,
        buys=buys,
        sells=sells,
        wallets=[WALLET],
    )
    blocks, diagnostics = _study(script, spec, cohort, prepared, fixed_registration[0])
    artifact = _artifact(script, spec, digest, blocks, diagnostics, fixed_registration[0])

    delay = artifact["cohorts"]["A"]["delays"][0]
    assert tuple(delay["ablations"]) == script.ABLATIONS
    full = delay["ablations"][script.FULL_GATES]["sizing"]
    for mode in script.SIZING_MODES:
        assert set(full[mode]["fill_models"]) == {"first_fill_past", "trigger_limit"}
    for name in script.ABLATIONS:
        if name == script.FULL_GATES:
            continue
        expected = (
            "wallet_only" if name == "wallet_only" else "first_fill_past"
        )
        for mode in script.SIZING_MODES:
            assert set(delay["ablations"][name]["sizing"][mode]["fill_models"]) == {
                expected
            }
    fixed = delay["ablations"]["fixed_grid"]
    assert fixed["label"] == script.FIXED_GRID_LABEL


def test_study_is_deterministic(script, frozen, fixed_registration):
    spec, digest = frozen
    events = _base_events()
    signals = _base_signals()
    first = _study(
        script, spec, _cohort(script, events, signals), _behavior_frame(_prepare(events, signals)[3]),
        fixed_registration[0],
    )
    second = _study(
        script, spec, _cohort(script, events, signals), _behavior_frame(_prepare(events, signals)[3]),
        fixed_registration[0],
    )
    assert first == second
    artifact = _artifact(
        script, spec, digest, first[0], first[1], fixed_registration[0]
    )
    json.dumps(artifact, sort_keys=True, allow_nan=False)


def test_note_carries_exactly_one_registration_hash(script, frozen, fixed_registration):
    spec, digest = frozen
    events = _base_events()
    signals = _base_signals()
    cohort = _cohort(script, events, signals)
    blocks, diagnostics = _study(
        script, spec, cohort, _behavior_frame(_prepare(events, signals)[3]), fixed_registration[0]
    )
    artifact = _artifact(script, spec, digest, blocks, diagnostics, fixed_registration[0])
    note = script.render_note(artifact)
    tokens = HASH_PATTERN.findall(note)
    assert tokens == [f"sha256:{digest}"]
    assert "profitability" in note.lower()


# ---------------------------------------------------------------------------
# Wallet behavior and gates
# ---------------------------------------------------------------------------


def test_wallet_sold_before_entry_skips_and_is_counted(script, frozen):
    spec, _digest = frozen
    events = [
        _print(ts=700, price=0.48),
        _print(ts=900, price=0.50),
        _print(ts=1_001, price=0.50),
        _sell(ts=1_005, price=0.51),
        _sell(ts=2_100, price=0.55),
    ]
    signals = [
        _signal(ts=1_000, price=0.50, resolved_ts=3_000),
        _signal(ts=2_000, price=0.50, resolved_ts=4_000),
    ]
    cohort = _cohort(script, events, signals)
    prepared = _behavior_frame(_prepare(events, signals)[3])
    features, _stats = script.build_features(cohort, actual_end={}, spec=spec)
    behavior = script.build_behavior_index(
        prepared,
        {str(row["condition_id"]): int(row["condition_code"])
         for row in cohort.signals.select("condition_id", "condition_code").unique().iter_rows(named=True)},
        wallets=[WALLET],
    )
    levels, summary = script.levels_for_delay(
        cohort, features, behavior, 10, spec=spec
    )
    # The 1005 sell lands inside the 10 s delay: the first signal is skipped.
    assert levels["full"][0].skip_reason == "wallet_sold_before_entry"
    assert summary["gate_counts"]["full"]["wallet_sold_before_entry"] == 1
    assert summary["kinds"]["sold_before_entry"] == 1
    # The 2100 sell is after the second signal's 2010 decision: never a filter.
    assert levels["full"][1].skip_reason != "wallet_sold_before_entry"
    assert summary["kinds"]["sold_after_entry"] == 1


def _chase_inputs(script, frozen, events, signals):
    spec, _digest = frozen
    cohort = _cohort(script, events, signals)
    prepared = _behavior_frame(_prepare(events, signals)[3])
    features, _stats = script.build_features(cohort, actual_end={}, spec=spec)
    behavior = script.build_behavior_index(
        prepared,
        {str(row["condition_id"]): int(row["condition_code"])
         for row in cohort.signals.select("condition_id", "condition_code").unique().iter_rows(named=True)},
        wallets=[WALLET],
    )
    return spec, cohort, features, behavior


def test_empty_chase_window_is_a_counted_skip_not_chase_zero(script, frozen):
    # Prints at 700 and 900 set sigma; the only later print (1_500) lies
    # outside the signal's (1_000, 1_010] delay window, so the chase is
    # unmeasurable.
    events = [
        _print(ts=700, price=0.48),
        _print(ts=900, price=0.50),
        _print(ts=1_500, price=0.52),
    ]
    signals = [_signal(ts=1_000, price=0.50, resolved_ts=3_000)]
    spec, cohort, features, behavior = _chase_inputs(script, frozen, events, signals)
    assert features[0]["sigma_price"] > 0.0

    levels, summary = script.levels_for_delay(cohort, features, behavior, 10, spec=spec)

    for name in ("chase", "full"):
        assert levels[name][0].skip_reason == "chase_unavailable"
        assert levels[name][0].chase_z is None
        assert summary["gate_counts"][name]["chase_unavailable"] == 1
    # The wallet-only gate set applies no chase gate and is unaffected.
    assert levels["wallet"][0].skip_reason is None
    assert levels["wallet"][0].chase_z is None
    assert "chase_unavailable" not in summary["gate_counts"]["wallet"]


def test_non_positive_sigma_makes_the_chase_unavailable(script, frozen):
    events = [
        _print(ts=700, price=0.48),
        _print(ts=900, price=0.50),
        _print(ts=1_001, price=0.52),
    ]
    signals = [_signal(ts=1_000, price=0.50, resolved_ts=3_000)]
    spec, cohort, features, behavior = _chase_inputs(script, frozen, events, signals)
    flat = [dict(feature, sigma_price=0.0) for feature in features]

    levels, summary = script.levels_for_delay(cohort, flat, behavior, 10, spec=spec)

    assert levels["chase"][0].skip_reason == "chase_unavailable"
    assert levels["full"][0].skip_reason == "chase_unavailable"
    assert levels["chase"][0].chase_z is None
    assert levels["wallet"][0].skip_reason is None


def test_wallet_buy_inside_delay_is_not_a_sell(script, frozen):
    spec, _digest = frozen
    events = [
        _print(ts=700, price=0.48),
        _print(ts=900, price=0.50),
        _print(ts=1_001, price=0.50),
        _print(ts=1_005, price=0.51, cost=50.0, wallet=WALLET),
    ]
    signals = [_signal(ts=1_000, price=0.50, resolved_ts=3_000)]
    cohort = _cohort(script, events, signals)
    prepared = _behavior_frame(_prepare(events, signals)[3])
    features, _stats = script.build_features(cohort, actual_end={}, spec=spec)
    behavior = script.build_behavior_index(
        prepared,
        {str(row["condition_id"]): int(row["condition_code"])
         for row in cohort.signals.select("condition_id", "condition_code").unique().iter_rows(named=True)},
        wallets=[WALLET],
    )
    levels, summary = script.levels_for_delay(cohort, features, behavior, 10, spec=spec)
    # A buy inside the delay is the wallet adding, never a sell before entry.
    assert levels["full"][0].skip_reason is None
    assert summary["kinds"]["sold_before_entry"] == 0
    assert summary["kinds"]["added_after_first_buy"] == 1


def test_future_sell_never_becomes_sold_before_entry(script, frozen):
    spec, _digest = frozen
    events = [
        _print(ts=1_001, price=0.50),
        _sell(ts=1_100, price=0.52, wallet=WALLET),
    ]
    signals = [_signal(ts=1_000, price=0.50, window_end=2_000, resolved_ts=3_000)]
    cohort = _cohort(script, events, signals)
    prepared = _behavior_frame(_prepare(events, signals)[3])
    features, _stats = script.build_features(cohort, actual_end={}, spec=spec)
    behavior = script.build_behavior_index(
        prepared,
        {str(row["condition_id"]): int(row["condition_code"])
         for row in cohort.signals.select("condition_id", "condition_code").unique().iter_rows(named=True)},
        wallets=[WALLET],
    )
    levels, summary = script.levels_for_delay(cohort, features, behavior, 10, spec=spec)
    assert levels["full"][0].skip_reason is None
    assert summary["kinds"]["sold_after_entry"] == 1
    assert summary["kinds"]["sold_before_entry"] == 0


def test_vol_threshold_is_trailing_30_days_and_excludes_same_day(script, frozen):
    spec, _digest = frozen
    # 2025-01-05 12:00Z and 2025-01-25 12:00Z: same decision month, 20 days apart.
    first = 1_736_078_400
    second = 1_737_806_400
    third = second + 3_600  # same UTC day as the second signal
    events = [
        _print(ts=first - 120, price=0.48),
        _print(ts=first - 60, price=0.50),
        _print(ts=second - 120, price=0.60),
        _print(ts=second - 60, price=0.70),
        _print(ts=third - 120, price=0.70),
        _print(ts=third - 60, price=0.71),
    ]
    signals = [
        _signal(ts=first, price=0.50, month="2025-01", resolved_ts=first + 60),
        _signal(ts=second, price=0.70, month="2025-01", resolved_ts=second + 60),
        _signal(ts=third, price=0.71, month="2025-01", resolved_ts=third + 60),
    ]
    cohort = _cohort(script, events, signals)
    features, stats = script.build_features(cohort, actual_end={}, spec=spec)

    assert features[0]["signal_ts"] == first
    assert features[0]["vol_threshold"] is None
    assert features[0]["vol_threshold_source"] == "insufficient_prior_days"
    # A same-month signal 20 days earlier is inside the trailing 30-day window.
    assert features[1]["vol_threshold"] == pytest.approx(features[0]["sigma_price"])
    assert features[1]["vol_threshold_source"] == "prior_30_days"
    # The third signal shares the second's UTC day, so only the first counts.
    assert features[2]["vol_threshold"] == pytest.approx(features[0]["sigma_price"])
    assert features[2]["vol_threshold"] != pytest.approx(features[1]["sigma_price"])
    assert stats["vol_threshold"] == {
        "prior_30_days": 2,
        "insufficient_prior_days": 1,
    }
    # No prior 30 days means no threshold, so the gate is disabled, not zero.
    assert (
        script.adaptive_spec(spec, vol_threshold=features[0]["vol_threshold"])
        .vol_percentile
        is None
    )


def test_vol_threshold_window_edges(script, frozen):
    spec, _digest = frozen
    first = 1_736_078_400
    day = 86_400
    for gap, expected in ((30 * day, "prior_30_days"), (31 * day, "insufficient_prior_days")):
        later = first + gap
        events = [
            _print(ts=first - 120, price=0.48),
            _print(ts=first - 60, price=0.50),
            _print(ts=later - 120, price=0.55),
            _print(ts=later - 60, price=0.60),
        ]
        signals = [
            _signal(ts=first, price=0.50, month="2025-01", resolved_ts=first + 60),
            _signal(ts=later, price=0.60, month="2025-02", resolved_ts=later + 60),
        ]
        cohort = _cohort(script, events, signals)
        features, _stats = script.build_features(cohort, actual_end={}, spec=spec)
        # The lower bound is inclusive at exactly 30 days and empty at 31.
        assert features[1]["vol_threshold_source"] == expected
        if expected == "prior_30_days":
            assert features[1]["vol_threshold"] == pytest.approx(
                features[0]["sigma_price"]
            )
        else:
            assert features[1]["vol_threshold"] is None


def test_vol_threshold_reads_the_registration_window_days(script):
    # Two signals two days apart.  Under a one-day window the earlier signal is
    # outside the trailing sample; under the frozen 30-day window it is inside.
    first = 1_736_078_400
    second = first + 2 * 86_400
    features = [
        {
            "signal_ts": first,
            "sigma_price": 0.31,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            "signal_ts": second,
            "sigma_price": 0.47,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
    ]
    one_day_spec = {
        "gates": {"vol_percentile": 0.9, "vol_percentile_window_days": 1}
    }
    thirty_day_spec = {
        "gates": {"vol_percentile": 0.9, "vol_percentile_window_days": 30}
    }

    one_day_features = [dict(feature) for feature in features]
    one_day_counts = script._attach_vol_thresholds(one_day_features, one_day_spec)
    assert one_day_features[1]["vol_threshold"] is None
    assert one_day_features[1]["vol_threshold_source"] == "insufficient_prior_days"
    assert one_day_counts == {"prior_1_days": 0, "insufficient_prior_days": 2}

    thirty_day_features = [dict(feature) for feature in features]
    thirty_day_counts = script._attach_vol_thresholds(
        thirty_day_features, thirty_day_spec
    )
    assert thirty_day_features[1]["vol_threshold"] == pytest.approx(0.31)
    assert thirty_day_features[1]["vol_threshold_source"] == "prior_30_days"
    assert thirty_day_counts == {"prior_30_days": 1, "insufficient_prior_days": 1}


def test_vol_threshold_is_computed_once_per_utc_day(script):
    # Three UTC days: day 0 seeds the window, day 1 holds two signals, day 2
    # follows.  Each signal's sigma is its price so the expectation is explicit.
    day = 86_400
    day0 = 1_736_035_200  # 2025-01-05 00:00Z, a UTC day boundary
    features = [
        {
            "signal_ts": day0 + 1_000,
            "sigma_price": 0.20,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            "signal_ts": day0 + day + 1_000,
            "sigma_price": 0.10,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            "signal_ts": day0 + day + 2_000,
            "sigma_price": 0.50,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            "signal_ts": day0 + 2 * day + 1_000,
            "sigma_price": 0.40,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
    ]
    spec = {"gates": {"vol_percentile": 0.9, "vol_percentile_window_days": 30}}
    counts = script._attach_vol_thresholds(features, spec)

    # Day 0 has no strictly earlier day.
    assert features[0]["vol_threshold"] is None
    assert features[0]["vol_threshold_source"] == "insufficient_prior_days"
    # Two signals in the same UTC day share one threshold: the 90th percentile
    # of the prior day's single sigma.
    assert features[1]["vol_threshold"] == pytest.approx(0.20)
    assert features[2]["vol_threshold"] == pytest.approx(0.20)
    assert features[1]["vol_threshold"] == features[2]["vol_threshold"]
    assert features[1]["vol_threshold_source"] == "prior_30_days"
    assert features[2]["vol_threshold_source"] == "prior_30_days"
    # The next day includes the prior day's sigmas: day 1's 0.50 lifts the 90th
    # percentile above day 0's 0.20.
    expected = float(np.percentile([0.20, 0.10, 0.50], 90.0))
    assert features[3]["vol_threshold"] == pytest.approx(expected)
    assert features[3]["vol_threshold"] > 0.20
    assert features[3]["vol_threshold_source"] == "prior_30_days"
    assert counts == {"prior_30_days": 3, "insufficient_prior_days": 1}


def test_vol_threshold_includes_the_full_nth_prior_day(script):
    # Frozen semantics: the 30-day window is aligned to UTC days, so all of day
    # D - N is in the sample and all of day D - N - 1 is out.
    day = 86_400
    sample_day = 1_736_035_200  # 2025-01-05 00:00Z, a UTC day boundary
    signal_day = sample_day + 30 * day
    features = [
        {
            # 23:59 on day D - N: included for a 00:00 signal on day D.
            "signal_ts": sample_day + day - 60,
            "sigma_price": 0.10,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            # 00:01 on day D - N - 1: one day outside the window, excluded.
            "signal_ts": sample_day - day + 60,
            "sigma_price": 0.90,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            # Exactly 00:00 on day D.
            "signal_ts": signal_day,
            "sigma_price": 0.50,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
    ]
    spec = {"gates": {"vol_percentile": 0.9, "vol_percentile_window_days": 30}}
    script._attach_vol_thresholds(features, spec)

    # The 23:59 sample alone seeds the window: a purely earlier day exists.
    assert features[2]["vol_threshold_source"] == "prior_30_days"
    assert features[2]["vol_threshold"] == pytest.approx(0.10)
    # Had the 00:01 sample on day D - N - 1 leaked in, the 90th percentile of
    # [0.10, 0.90] would be 0.82 instead.
    assert features[2]["vol_threshold"] != pytest.approx(0.82)


def test_same_day_signals_share_one_threshold(script):
    # One signal at 00:01 and one at 23:59 of the same UTC day.  A prior sample
    # at 00:01:30 on day D - N lies inside the earlier signal's per-signal
    # ``t - N days`` window but outside the later one's; the frozen day-aligned
    # code must give both signals the same threshold.
    day = 86_400
    sample_day = 1_736_035_200  # 2025-01-05 00:00Z
    signal_day = sample_day + 30 * day
    features = [
        {
            "signal_ts": sample_day + 90,  # 00:01:30 on day D - N
            "sigma_price": 0.40,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            "signal_ts": signal_day + 60,  # 00:01 on day D
            "sigma_price": 0.10,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
        {
            "signal_ts": signal_day + day - 60,  # 23:59 on day D
            "sigma_price": 0.20,
            "vol_threshold": None,
            "vol_threshold_source": "pending",
        },
    ]
    spec = {"gates": {"vol_percentile": 0.9, "vol_percentile_window_days": 30}}
    script._attach_vol_thresholds(features, spec)

    early, late = features[1], features[2]
    # A per-signal window would include the sample for 00:01 (>= 00:01 - 30
    # days) but drop it for 23:59 (< 23:59 - 30 days), yielding unequal values.
    assert early["vol_threshold"] == pytest.approx(0.40)
    assert late["vol_threshold"] == pytest.approx(0.40)
    assert early["vol_threshold"] == late["vol_threshold"]
    assert early["vol_threshold_source"] == late["vol_threshold_source"]
    assert early["vol_threshold_source"] == "prior_30_days"


def test_complement_buy_is_counted_and_never_a_filter(script, frozen):
    spec, _digest = frozen
    events = [
        _print(ts=700, price=0.48),
        _print(ts=900, price=0.50),
        _print(ts=1_001, price=0.50),
        # The wallet buys the complement (NO) inside the delay.
        _print(ts=1_005, price=0.45, token="NO", cost=50.0, wallet=WALLET),
    ]
    signals = [_signal(ts=1_000, price=0.50, window_end=1_500, resolved_ts=3_000)]
    cohort = _cohort(script, events, signals)
    prepared = _behavior_frame(_prepare(events, signals)[3])
    features, _stats = script.build_features(cohort, actual_end={}, spec=spec)
    behavior = script.build_behavior_index(
        prepared,
        {str(row["condition_id"]): int(row["condition_code"])
         for row in cohort.signals.select("condition_id", "condition_code").unique().iter_rows(named=True)},
        wallets=[WALLET],
    )
    levels, summary = script.levels_for_delay(cohort, features, behavior, 10, spec=spec)

    assert summary["kinds"]["complement_exit_unmodeled"] == 1
    assert summary["kinds"]["no_sell"] == 1
    assert levels["full"][0].skip_reason is None
    assert levels["wallet"][0].skip_reason is None


def test_trend_unavailable_is_recorded(script, frozen, fixed_registration):
    spec, _digest = frozen
    fixed_spec = fixed_registration[0]
    events = [
        # Two minute buckets but a flat price: sigma_logit is zero.
        _print(ts=700, price=0.40, cond="cond-1"),
        _print(ts=900, price=0.40, cond="cond-1"),
        # A single minute bucket is also unavailable.
        _print(ts=1_700, price=0.40, cond="cond-2"),
        _print(ts=1_710, price=0.60, cond="cond-2"),
    ]
    signals = [
        _signal(ts=1_000, price=0.40, cond="cond-1", resolved_ts=3_000),
        _signal(ts=2_000, price=0.60, cond="cond-2", resolved_ts=4_000),
    ]
    cohort = _cohort(script, events, signals)
    features, stats = script.build_features(cohort, actual_end={}, spec=spec)

    assert [feature["trend_available"] for feature in features] == [False, False]
    assert [feature["trend_z"] for feature in features] == [0.0, 0.0]
    assert stats["trend_unavailable"] == 2

    prepared = _behavior_frame(_prepare(events, signals)[3])
    blocks, diagnostics = _study(
        script, spec, cohort, prepared, fixed_spec, delays=(10,)
    )
    assert blocks["A"]["features"]["trend_unavailable"] == 2
    assert diagnostics["A"]["trend_unavailable"] == 2
    assert blocks["A"]["delays"][0]["delay_seconds"] == 10


def test_behavior_frame_applies_the_prepared_event_filter(script, tmp_path):
    frame = pl.DataFrame(
        [
            _print(ts=700, price=0.48, wallet=WALLET),
            {
                **_print(ts=701, price=0.48, wallet=WALLET),
                "exec_price": 0.0,
            },
            {**_print(ts=702, price=0.48, wallet=WALLET), "side": "MINT"},
            {
                **_print(ts=703, price=0.48, wallet=WALLET),
                "token_symbol": "MAYBE",
            },
            {**_print(ts=704, price=0.48, wallet=WALLET), "cost_usd": 0.0},
            {**_print(ts=705, price=0.48), "wallet": "0x" + "33" * 20},
        ],
        schema=EVENT_SCHEMA,
    ).with_columns(
        pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("actual_end_utc")
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)

    behaviour = script.load_behavior_frame(path, [WALLET])

    prepared = model.prepare_events(frame).filter(
        pl.col("wallet").is_in([WALLET])
    )
    assert sorted(behaviour["timestamp"].to_list()) == sorted(
        prepared["timestamp"].to_list()
    )
    assert behaviour.height == 1
    assert behaviour["timestamp"].to_list() == [700]
    assert "actual_end_utc" in behaviour.columns


# ---------------------------------------------------------------------------
# Feature leakage and position policy
# ---------------------------------------------------------------------------


def test_feature_estimate_ignores_prints_at_or_after_the_signal(script, frozen):
    spec, _digest = frozen
    signals = [_signal(ts=1_000, price=0.50, resolved_ts=3_000)]
    base_events = [_print(ts=700, price=0.48), _print(ts=900, price=0.50)]
    clean = _cohort(script, base_events, signals)
    leaky_events = [
        *base_events,
        _print(ts=1_000, price=0.90),
        _print(ts=1_005, price=0.95),
    ]
    leaky = _cohort(script, leaky_events, signals)
    clean_features, _ = script.build_features(clean, actual_end={}, spec=spec)
    leaky_features, _ = script.build_features(leaky, actual_end={}, spec=spec)
    assert clean_features[0]["sigma_price"] == leaky_features[0]["sigma_price"]
    assert clean_features[0]["trend_z"] == leaky_features[0]["trend_z"]
    assert clean_features[0]["estimate"].observations == 2


def test_reentry_fills_more_signals_than_permanent_policy(script, frozen):
    spec, _digest = frozen
    events = [
        _print(ts=700, price=0.48),
        _print(ts=900, price=0.50),
        _print(ts=1_001, price=0.50),
        _print(ts=1_051, price=0.51),
        _print(ts=1_101, price=0.55),
        _sell(ts=1_050, price=0.52),
        _sell(ts=1_150, price=0.56),
    ]
    signals = [
        _signal(ts=1_000, price=0.50, window_end=1_400, resolved_ts=3_000),
        _signal(ts=1_100, price=0.55, window_end=1_400, resolved_ts=4_000),
    ]
    cohort = _cohort(script, events, signals)
    from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec

    sizing = SizingSpec(mode="fixed_stake", fixed_stake_usd=100.0)
    exit_spec = ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only")
    results = {}
    for policy in ("permanent", "reentry"):
        cohort.prints.reset()
        results[policy] = script.sltp.simulate(
            signals=cohort.signal_frame,
            prints=cohort.prints,
            sells=cohort.sells,
            price_paths=cohort.paths,
            sizing=sizing,
            exit_spec=exit_spec,
            delay_s=0,
            position_policy=policy,
        )
    permanent = results["permanent"]["counters"]["filled"]
    reentry = results["reentry"]["counters"]["filled"]
    assert permanent == 1
    assert reentry == 2
    assert reentry > permanent


def test_worker_and_sequential_runs_are_identical(script, frozen, fixed_registration):
    if "fork" not in multiprocessing.get_all_start_methods():
        pytest.skip("fork start method is unavailable on this platform")
    spec, _digest = frozen
    delays = (0, 5, 10, 15)
    events = _base_events()
    signals = _base_signals()
    prepared = _behavior_frame(_prepare(events, signals)[3])
    sizing = script.FIXED.sizing_specs(fixed_registration[0])
    sequential = script.run_study(
        cohorts={"A": _cohort(script, events, signals)},
        spec=spec,
        behavior_frame=prepared,
        actual_end={},
        delays=delays,
        sizing=sizing,
        workers=1,
    )
    parallel = script.run_study(
        cohorts={"A": _cohort(script, events, signals)},
        spec=spec,
        behavior_frame=prepared,
        actual_end={},
        delays=delays,
        sizing=sizing,
        workers=2,
    )
    assert parallel == sequential
    assert [block["delay_seconds"] for block in parallel[0]["A"]["delays"]] == list(
        delays
    )


# ---------------------------------------------------------------------------
# Contract wording and provenance
# ---------------------------------------------------------------------------


def test_order_flow_is_disabled_by_registration_not_per_signal(
    script, frozen, fixed_registration
):
    spec, digest = frozen
    events = _base_events()
    signals = _base_signals()
    cohort = _cohort(script, events, signals)
    prepared = _behavior_frame(_prepare(events, signals)[3])
    blocks, diagnostics = _study(
        script, spec, cohort, prepared, fixed_registration[0], delays=(10,)
    )
    artifact = _artifact(
        script, spec, digest, blocks, diagnostics, fixed_registration[0]
    )

    assert (
        artifact["diagnostics"]["order_flow"]
        == "disabled_by_registration_missing_spread_source"
    )
    # The flag is top-level: no per-signal reason is invented.
    assert "order_flow" not in diagnostics["A"]
    note = script.render_note(artifact)
    assert (
        "the order-flow term is disabled by the registration because the tape "
        "has no bid-ask spread source; it is not evaluated per signal"
    ) in note
    assert "reason `missing_spread`" not in note
    assert any(
        "not evaluated per signal" in warning
        for warning in script._warnings(blocks)
    )


def test_provenance_paths_are_deterministic(script, tmp_path):
    assert script._display_path(script.ROOT / "docs" / "x.json") == "docs/x.json"
    recorded = script._relativise_provenance_paths(
        {
            "event_frame_path": str(tmp_path / "events.parquet"),
            "membership_path": str(tmp_path / "membership.json"),
            "panel_path": str(tmp_path / "panel.parquet"),
            "settlement_path": str(script.ROOT / "var" / "s.parquet"),
            "tape_path": "/worktree/run/tape.parquet",
        }
    )
    assert recorded["event_frame_path"] == "events.parquet"
    assert recorded["settlement_path"] == "var/s.parquet"
    # The fixed-grid ``validate_versions`` returns ``tape_path``; it must be
    # relativised by the same loop as every other dataset path.
    assert recorded["tape_path"] == "tape.parquet"
    for value in recorded.values():
        assert "/worktree/" not in value
        assert "/tmp/" not in value
        assert not value.startswith("/")


def _pin_threshold_features() -> list[dict[str, Any]]:
    """Deterministic, tie-heavy, unsorted features spanning ~75 UTC days."""

    base = 1_736_078_400
    features: list[dict[str, Any]] = []
    for index in range(640):
        day = (index * index * 13) % 75
        intraday = (index * 5417) % 86_400
        features.append(
            {
                "signal_ts": base + day * 86_400 + intraday,
                "sigma_price": ((index * 31) % 17) / 100.0,
                "vol_threshold": None,
                "vol_threshold_source": "pending",
            }
        )
    return features


def test_vol_threshold_outputs_are_pinned_before_optimising(script):
    # Pin of the base ``_attach_vol_thresholds`` output: every threshold value
    # (exact float repr), its source label, the per-config counts (key order
    # included) and the list order.  Generated from the base code.
    import hashlib

    runs = []
    for window_days, percentile in ((30, 0.9), (3, 0.5), (7, 0.0), (10, 1.0)):
        spec = {
            "gates": {
                "vol_percentile": percentile,
                "vol_percentile_window_days": window_days,
            }
        }
        features = _pin_threshold_features()
        counts = script._attach_vol_thresholds(features, spec)
        for feature in features:
            threshold = feature["vol_threshold"]
            assert threshold is None or isinstance(threshold, float)
        runs.append(
            {
                "counts": list(counts.items()),
                "rows": [
                    [
                        feature["signal_ts"],
                        feature["sigma_price"],
                        feature["vol_threshold"],
                        feature["vol_threshold_source"],
                    ]
                    for feature in features
                ],
            }
        )
    payload = json.dumps(runs, separators=(",", ":")).encode()
    digest = hashlib.sha256(payload).hexdigest()
    # The fixture must exercise both branches, or the pin proves little.
    assert any(row[2] is not None for run in runs for row in run["rows"])
    assert any(row[2] is None for run in runs for row in run["rows"])
    assert digest == "ab76cebcd790fd9954fca3460159a8a762d35ab6d845b05a4b563463fe6b9a4e"
