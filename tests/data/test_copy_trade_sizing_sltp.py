"""Integration tests for sizing + stop/take copy-trade simulation.

Synthetic in-memory fixtures only: no ``var/``, no network.  The engine is
driven through the real :mod:`backend.data.copy_trade` indexes and the frozen
contracts, so a change to a leaf that breaks the wiring fails here.
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import model, sltp
from backend.data.copy_trade.sltp_contracts import (
    PROFILES,
    ExitSpec,
    SizingSpec,
)

HASH_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
WALLET = "0x" + "11" * 20
OTHER = "0x" + "22" * 20
BASE = 1_000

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
    path = Path(config.ROOT) / "scripts" / "copy_trade_sizing_sltp.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_sizing_sltp", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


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


def _build(
    events: list[dict[str, Any]],
    signals: list[dict[str, Any]],
) -> tuple[sltp.SignalFrame, model.PrintIndex, model.SellIndex, sltp.PricePathIndex]:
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
    indexed = signal_frame.with_columns(
        pl.col("condition_id")
        .replace_strict(mapping, default=-1, return_dtype=pl.Int32)
        .alias("condition_code"),
        pl.when(pl.col("token_symbol") == "NO")
        .then(1)
        .otherwise(0)
        .cast(pl.Int32)
        .alias("token_side"),
    ).with_columns(
        (pl.col("condition_code") * 2 + pl.col("token_side")).cast(pl.Int32).alias(
            "token_id"
        )
    )
    indexed = indexed.sort("timestamp")
    buys = prepared.filter(pl.col("side") == "BUY")
    sells = prepared.filter(pl.col("side") == "SELL")
    prints = model.PrintIndex(buys)
    return (
        sltp.build_signal_frame(indexed),
        prints,
        model.SellIndex(sells),
        sltp.PricePathIndex(prints),
    )


def _run(
    events: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    *,
    sizing: SizingSpec | None = None,
    exit_spec: ExitSpec | None = None,
    delay: int = 0,
) -> dict[str, Any]:
    signal_frame, prints, sells, paths = _build(events, signals)
    return sltp.simulate(
        signals=signal_frame,
        prints=prints,
        sells=sells,
        price_paths=paths,
        sizing=sizing or SizingSpec(mode="fixed_stake"),
        exit_spec=exit_spec
        or ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only"),
        delay_s=delay,
        collect_trades=True,
    )


def _exit_price(result: dict[str, Any], trade_index: int = 0) -> float:
    """Recover the realised exit VWAP from the frictionless net."""

    trade = result["trades"][trade_index]
    net = result["profiles"]["frictionless"]["_trade_rows"][trade_index]["net"]
    price = (net + trade["entry_cost_usd"]) / trade["shares_sold"]
    return price


# ---------------------------------------------------------------------------
# Bankroll: closed PnL only
# ---------------------------------------------------------------------------


def test_closed_loss_shrinks_a_later_fixed_fraction_size() -> None:
    events = [
        _print(ts=1_001, price=0.5, token="YES", cond="cond-1"),
        _print(ts=3_001, price=0.5, token="NO", cond="cond-2"),
    ]
    signals = [
        _signal(ts=1_000, price=0.5, token="YES", cond="cond-1", settlement=0.0,
                resolved_ts=2_000),
        _signal(ts=3_000, price=0.5, token="NO", cond="cond-2", settlement=1.0,
                resolved_ts=5_000, wallet=OTHER),
    ]
    result = _run(events, signals, sizing=SizingSpec(mode="fixed_fraction"))
    first, second = result["trades"]
    assert first["exit_kind"] == "settlement"
    assert first["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    # Bankroll is 100,000 - 1,000 at the second signal.
    assert second["entry_cost_usd"] == pytest.approx(990.0, abs=1e-6)
    assert second["bankroll_at_entry"] == pytest.approx(99_000.0, abs=1e-6)


def test_open_winner_does_not_inflate_the_next_size() -> None:
    events = [
        _print(ts=1_001, price=0.5, token="YES", cond="cond-1"),
        _print(ts=3_001, price=0.5, token="NO", cond="cond-2"),
    ]
    signals = [
        # A winner that closes only after the second signal.
        _signal(ts=1_000, price=0.5, token="YES", cond="cond-1", settlement=1.0,
                resolved_ts=5_000),
        _signal(ts=3_000, price=0.5, token="NO", cond="cond-2", settlement=1.0,
                resolved_ts=6_000, wallet=OTHER),
    ]
    result = _run(events, signals, sizing=SizingSpec(mode="fixed_fraction"))
    second = result["trades"][1]
    assert second["bankroll_at_entry"] == pytest.approx(100_000.0, abs=1e-6)
    assert second["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)


# ---------------------------------------------------------------------------
# Caps and concurrency
# ---------------------------------------------------------------------------


def test_cap_classifier_names_every_cap() -> None:
    counters = {
        "token_cap": 0,
        "market_cap": 0,
        "total_exposure_cap": 0,
        "cash": 0,
        "below_minimum": 0,
        "capped": 0,
    }
    spec = SizingSpec(mode="fixed_stake")
    kwargs = dict(
        spec=spec, bankroll=100_000.0, open_cost=0.0, token_used=0.0,
        market_used=0.0, cash=100_000.0,
    )
    sltp._count_cap_skip(counters, **{**kwargs, "token_used": 5_000.0})
    sltp._count_cap_skip(counters, **{**kwargs, "market_used": 10_000.0})
    sltp._count_cap_skip(counters, **{**kwargs, "open_cost": 50_000.0})
    sltp._count_cap_skip(counters, **{**kwargs, "cash": 0.0})
    sltp._count_cap_skip(counters, **{**kwargs, "bankroll": 0.0})
    assert counters == {
        "token_cap": 1,
        "market_cap": 1,
        "total_exposure_cap": 1,
        "cash": 1,
        "below_minimum": 1,
        "capped": 0,
    }


def test_total_open_cost_cap_skips_the_position() -> None:
    # A $400 stake keeps the total open cost under the $50,000 cap; the 51st
    # position would exceed it.
    events: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    for index in range(51):
        cond = f"cond-{index:03d}"
        ts = 1_000 + index
        events.append(_print(ts=ts + 1, price=0.5, cond=cond))
        signals.append(_signal(ts=ts, price=0.5, cond=cond))
    result = _run(
        events,
        signals,
        sizing=SizingSpec(mode="fixed_stake", fixed_stake_usd=1_000.0),
    )
    counters = result["counters"]
    assert counters["filled"] == 50
    assert counters["total_exposure_cap"] == 1


def test_max_concurrent_positions_is_enforced() -> None:
    events: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    for index in range(101):
        cond = f"cond-{index:03d}"
        ts = 1_000 + index
        events.append(_print(ts=ts + 1, price=0.5, cond=cond))
        signals.append(_signal(ts=ts, price=0.5, cond=cond))
    result = _run(
        events,
        signals,
        sizing=SizingSpec(mode="fixed_stake", fixed_stake_usd=400.0),
    )
    counters = result["counters"]
    assert counters["filled"] == sltp.MAX_CONCURRENT_POSITIONS
    assert counters["max_positions"] == 1
    assert counters["peak_open_positions"] == sltp.MAX_CONCURRENT_POSITIONS


def test_one_position_per_wallet_token_and_no_pyramiding() -> None:
    events = [_print(ts=1_001, price=0.5)]
    signals = [_signal(ts=ts) for ts in (1_000, 1_100, 1_200)]
    result = _run(events, signals)
    assert result["counters"]["filled"] == 1
    assert result["counters"]["duplicate_position"] == 2
    assert len(result["trades"]) == 1


# ---------------------------------------------------------------------------
# Sizing validity
# ---------------------------------------------------------------------------


def test_risk_to_stop_without_a_stop_is_invalid_and_opens_nothing() -> None:
    events = [_print(ts=1_001, price=0.5)]
    signals = [_signal(ts=1_000), _signal(ts=2_000, cond="cond-2")]
    result = _run(events, signals, sizing=SizingSpec(mode="risk_to_stop"))
    assert result["trades"] == []
    assert result["counters"]["invalid_risk"] == 2
    assert result["counters"]["filled"] == 0


def test_risk_to_stop_sizes_from_the_signal_price_stop() -> None:
    events = [_print(ts=1_001, price=0.5)]
    signals = [_signal(ts=1_000, price=0.5)]
    result = _run(
        events,
        signals,
        sizing=SizingSpec(mode="risk_to_stop", risk_fraction=0.005),
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=None, fill_model="first_fill_past"),
    )
    trade = result["trades"][0]
    assert trade["entry_cost_usd"] > 0
    assert trade["risk_usd"] is not None and trade["risk_usd"] > 0


# ---------------------------------------------------------------------------
# Trigger scan boundaries and priority
# ---------------------------------------------------------------------------


def test_entry_print_and_earlier_prints_never_trigger() -> None:
    events = [
        # Before the signal: would hit the stop if a future path leaked.
        _print(ts=900, price=0.05),
        _print(ts=1_001, price=0.50),
        _print(ts=1_020, price=0.60),
        _print(ts=1_030, price=0.40),
    ]
    signals = [_signal(ts=1_000, price=0.50)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=None, fill_model="first_fill_past"),
    )
    trade = result["trades"][0]
    assert trade["entry_ts"] == 1_001
    assert trade["exit_kind"] == "stop_loss"
    assert trade["exit_ts"] == 1_030
    assert trade["stop_price"] == pytest.approx(0.45)


@pytest.mark.parametrize("token", ["YES", "NO"])
def test_stop_and_take_directions_for_yes_and_no_tokens(token: str) -> None:
    def scenario(direction: str) -> dict[str, Any]:
        events = [
            _print(ts=1_001, price=0.50, token=token),
            _print(
                ts=1_010,
                price=0.40 if direction == "down" else 0.60,
                token=token,
            ),
        ]
        signals = [_signal(ts=1_000, price=0.50, token=token)]
        return _run(
            events,
            signals,
            exit_spec=ExitSpec(
                stop_bps=1_000, take_bps=1_000, fill_model="first_fill_past"
            ),
        )

    assert scenario("down")["trades"][0]["exit_kind"] == "stop_loss"
    assert scenario("up")["trades"][0]["exit_kind"] == "take_profit"


def test_same_second_stop_beats_a_wallet_sell() -> None:
    events = [
        _print(ts=1_001, price=0.50),
        _print(ts=1_010, price=0.40),
        _sell(ts=1_010, price=0.40),
    ]
    signals = [_signal(ts=1_000, price=0.50)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=None, fill_model="first_fill_past"),
    )
    assert result["trades"][0]["exit_kind"] == "stop_loss"


def test_same_second_take_beats_a_wallet_sell() -> None:
    events = [
        _print(ts=1_001, price=0.50),
        _print(ts=1_010, price=0.60),
        _sell(ts=1_010, price=0.60),
    ]
    signals = [_signal(ts=1_000, price=0.50)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=1_000, fill_model="first_fill_past"),
    )
    assert result["trades"][0]["exit_kind"] == "take_profit"


def test_wallet_sell_before_the_entry_is_ignored() -> None:
    events = [
        _print(ts=1_001, price=0.50),
        _sell(ts=999, price=0.90),
    ]
    signals = [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=5_000)]
    result = _run(events, signals)
    assert result["trades"][0]["exit_kind"] == "settlement"


# ---------------------------------------------------------------------------
# Fill models
# ---------------------------------------------------------------------------


def test_trigger_limit_stop_gap_is_limit_unfilled_then_settlement() -> None:
    events = [
        _print(ts=1_001, price=0.60),
        _print(ts=1_010, price=0.50),
        _print(ts=1_020, price=0.49),
        _print(ts=1_030, price=0.48),
    ]
    signals = [_signal(ts=1_000, price=0.60, settlement=1.0, resolved_ts=5_000)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=None, fill_model="trigger_limit"),
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["limit_unfilled"] is True
    assert result["counters"]["limit_unfilled"] == 1
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])


def test_first_fill_past_fills_at_the_worse_stop_print() -> None:
    events = [
        _print(ts=1_001, price=0.60),
        _print(ts=1_010, price=0.50),
    ]
    signals = [_signal(ts=1_000, price=0.60)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=None, fill_model="first_fill_past"),
    )
    assert _exit_price(result) == pytest.approx(0.50)


def test_first_fill_past_take_claims_the_better_print() -> None:
    events = [
        _print(ts=1_001, price=0.60),
        _print(ts=1_010, price=0.70),
    ]
    signals = [_signal(ts=1_000, price=0.60)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=1_000, fill_model="first_fill_past"),
    )
    assert result["trades"][0]["exit_kind"] == "take_profit"
    assert _exit_price(result) == pytest.approx(0.70)


def test_trigger_limit_take_fills_at_the_take_not_the_gap() -> None:
    events = [
        _print(ts=1_001, price=0.60),
        _print(ts=1_010, price=0.70),
    ]
    signals = [_signal(ts=1_000, price=0.60)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=1_000, fill_model="trigger_limit"),
    )
    assert result["trades"][0]["exit_kind"] == "take_profit"
    assert _exit_price(result) == pytest.approx(0.60 * 1.10)


# ---------------------------------------------------------------------------
# Partial exits and settlement
# ---------------------------------------------------------------------------


def test_partial_exit_sells_what_fills_and_settles_the_rest() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=1_000.0),
        # Only 1 USD of liquidity at the take, so only a sliver fills.
        _print(ts=1_010, price=0.61, cost=1.0),
    ]
    signals = [_signal(ts=1_000, price=0.50, settlement=0.0, resolved_ts=5_000)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=2_000, fill_model="first_fill_past"),
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "take_profit"
    assert 0.0 < trade["shares_sold"] < trade["shares"]
    assert trade["shares_settled"] == pytest.approx(
        trade["shares"] - trade["shares_sold"]
    )
    assert trade["shares_unresolved"] == 0.0
    assert trade["partial_exit"] is True
    # Net is the sold shares at 0.61 plus the remainder at 0, minus entry cost.
    net = result["profiles"]["frictionless"]["_trade_rows"][0]["net"]
    expected = trade["shares_sold"] * 0.61 - trade["entry_cost_usd"]
    assert net == pytest.approx(expected, abs=1e-9)


def test_no_naked_short_and_no_complement_exit() -> None:
    events = [
        _print(ts=1_001, price=0.50, token="YES"),
        _print(ts=1_005, price=0.90, token="NO"),
        _sell(ts=1_010, price=0.55, token="YES"),
        _print(ts=1_011, price=0.55, token="YES", cost=100_000.0),
    ]
    signals = [_signal(ts=1_000, price=0.50, token="YES", settlement=1.0)]
    result = _run(events, signals)
    trade = result["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["exit_token_id"] == trade["token_id"]
    assert trade["shares_sold"] <= trade["shares"] + 1e-9


def test_null_settlement_is_unresolved_and_excluded_from_net() -> None:
    events = [_print(ts=1_001, price=0.50, cost=100.0)]
    signals = [_signal(ts=1_000, price=0.50, settlement=None, known=False)]
    result = _run(events, signals)
    trade = result["trades"][0]
    assert trade["exit_kind"] == "unresolved"
    assert trade["shares_unresolved"] == pytest.approx(trade["shares"])
    totals = result["profiles"]["conservative"]["totals"]
    assert totals["trades_closed"] == 0
    assert totals["net_pnl_excl_fees_usd"] == 0.0
    assert result["profiles"]["conservative"]["monthly"] == []
    assert result["counters"]["unresolved"] == 1


# ---------------------------------------------------------------------------
# Determinism and note
# ---------------------------------------------------------------------------


def test_simulate_is_deterministic() -> None:
    events = [
        _print(ts=1_001, price=0.50),
        _print(ts=1_010, price=0.40),
        _print(ts=2_001, price=0.50, cond="cond-2"),
        _sell(ts=2_010, price=0.52, cond="cond-2"),
        _print(ts=2_011, price=0.52, cond="cond-2"),
    ]
    signals = [
        _signal(ts=1_000, price=0.50, settlement=1.0),
        _signal(ts=2_000, price=0.50, cond="cond-2", settlement=1.0),
    ]
    first = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=2_000, fill_model="first_fill_past"),
    )
    second = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=2_000, fill_model="first_fill_past"),
    )
    assert first == second


def test_render_note_has_one_hash_and_the_required_labels(script) -> None:
    digest = "a" * 64
    artifact = {
        "schema": "copy_trade_sizing_sltp_v1",
        "preregistration": {
            "path": "docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json",
            "hash": f"sha256:{digest}",
        },
        "data": {},
        "settings": {
            "delays": ["0s", "30s"],
            "upper_bound_delay_seconds": 0,
            "conservative_reference_delay_seconds": 30,
            "sizing_modes": ["fixed_stake"],
            "profiles": list(PROFILES),
        },
        "cohorts": {
            "A": {
                "id": "A",
                "label": "consistency cohort",
                "hindsight": False,
                "signals_total": 0,
                "signals_by_decision_month": {},
                "delays": [],
            },
            "B": {
                "id": "B",
                "label": "hindsight set, not a tradeable selector",
                "hindsight": True,
                "signals_total": 0,
                "signals_by_decision_month": {},
                "delays": [],
            },
        },
        "diagnostics": {},
        "provenance": {},
    }
    note = script.render_note(artifact)
    assert note.count("sha256:") == 1
    assert HASH_PATTERN.findall(note) == [f"sha256:{digest}"]
    assert "in_sample_upper_bound_only" in note
    assert "hindsight set, not a tradeable selector" in note
    assert "0 s" in note and "30 s" in note
    assert "not a profitability" in note.lower()


def test_runner_assembles_and_renders_a_small_cohort(script, monkeypatch) -> None:
    """Exercise the real aggregation, selection and note path end to end."""

    events: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    for index in range(12):
        cond = f"cond-{index:02d}"
        ts = 1_000 + index * 10
        events.append(_print(ts=ts + 1, price=0.50, cond=cond))
        events.append(_print(ts=ts + 2, price=0.45, cond=cond))
        signals.append(_signal(ts=ts, price=0.50, cond=cond, settlement=1.0))
    signal_frame, prints, sells, _paths = _build(events, signals)
    event_frame = pl.DataFrame(events, schema=EVENT_SCHEMA)
    conditions = sorted(set(event_frame["condition_id"].to_list()))
    prepared = model.add_token_ids(
        model.prepare_events(event_frame), condition_ids=conditions
    )
    cohort = script._Cohort(
        cohort_id="A",
        label="synthetic cohort",
        hindsight=False,
        signals=pl.DataFrame(signals, schema=SIGNAL_SCHEMA).with_columns(
            pl.col("condition_id")
            .replace_strict(
                {value: index for index, value in enumerate(conditions)},
                default=-1,
                return_dtype=pl.Int32,
            )
            .alias("condition_code"),
            pl.when(pl.col("token_symbol") == "NO")
            .then(1)
            .otherwise(0)
            .cast(pl.Int32)
            .alias("token_side"),
        ).with_columns(
            (pl.col("condition_code") * 2 + pl.col("token_side"))
            .cast(pl.Int32)
            .alias("token_id")
        ),
        buys=prepared.filter(pl.col("side") == "BUY"),
        sells=prepared.filter(pl.col("side") == "SELL"),
        wallets=[WALLET],
    )
    assert cohort.prints is not None
    spec, digest = script.load_frozen_registration(script.DEFAULT_REGISTRATION)
    sizing = script.sizing_specs(spec)
    monkeypatch.setattr(script, "WORKERS", 1)
    block, diagnostics = script.run_cohort(cohort, spec=spec, sizing=sizing)
    script.attach_wallet_contributions(cohort, block, sizing=sizing)
    assert diagnostics
    assert block["delays"]
    artifact = script.assemble_artifact(
        spec=spec,
        digest=digest,
        data={},
        settings=script.build_settings(spec),
        cohorts={"A": block, "B": block},
        diagnostics=diagnostics,
    )
    note = script.render_note(artifact)
    assert note.count("sha256:") == 1
    assert "in_sample_upper_bound_only" in note
    assert "hindsight set, not a tradeable selector" in note
    json_ready = json.dumps(artifact, sort_keys=True, allow_nan=False)
    assert json_ready


def test_simulate_leaves_inputs_unmutated() -> None:
    events = [_print(ts=1_001, price=0.50), _print(ts=1_010, price=0.60)]
    signals = [_signal(ts=1_000, price=0.50)]
    _signal_frame, prints, _sells, _paths = _build(events, signals)
    before = prints.times.copy(), prints.prices.copy(), prints.notionals.copy()
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=1_000, fill_model="first_fill_past"),
    )
    assert result["trades"][0]["exit_kind"] == "take_profit"
    # ``simulate`` consumes the shared pool, but never rewrites the print arrays.
    assert (prints.times == before[0]).all()
    assert (prints.prices == before[1]).all()
    assert (prints.notionals == before[2]).all()
    assert math.isfinite(float(result["profiles"]["stress"]["totals"]["net_pnl_excl_fees_usd"]))
