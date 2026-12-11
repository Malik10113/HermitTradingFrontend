"""Integration tests for sizing + stop/take copy-trade simulation.

Synthetic in-memory fixtures only: no ``var/``, no network.  The engine is
driven through the real :mod:`backend.data.copy_trade` indexes and the frozen
contracts, so a change to a leaf that breaks the wiring fails here.
"""

from __future__ import annotations

import importlib.util
import copy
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
    adaptive: list[sltp.AdaptiveSignal] | None = None,
    position_policy: str = "permanent",
    wallet_positions: list[float | None] | None = None,
    include_excursion: bool = True,
    collect_trades: bool = True,
    collect_wallet: bool = False,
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
        collect_trades=collect_trades,
        collect_wallet=collect_wallet,
        adaptive=adaptive,
        position_policy=position_policy,
        wallet_positions=wallet_positions,
        include_excursion=include_excursion,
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


# ---------------------------------------------------------------------------
# Baseline as a selection candidate
# ---------------------------------------------------------------------------


def _month_row(month: str, net: float, trades: int) -> dict[str, Any]:
    return {
        "month": month,
        "trades_closed": trades,
        "gross_pnl_usd": net,
        "slippage_cost_usd": 0.0,
        "fees_usd": None,
        "net_pnl_excl_fees_usd": net,
        "net_roi_on_bankroll": net / 100_000.0,
        "entry_cost_usd": 1_000.0,
        "cost_bps": 0.0,
        "turnover_x": 0.0,
        "position_usd_avg": 100.0,
        "holding_seconds_avg": 60.0,
        "exit_kinds": {
            "wallet_sell": 0,
            "stop_loss": 0,
            "take_profit": 0,
            "settlement": trades,
            "unresolved": 0,
        },
    }


def _selection_block(
    rows: dict[str, tuple[float, int]], *, stop: int | None, take: int | None
) -> dict[str, Any]:
    monthly = {profile: [] for profile in PROFILES}
    monthly["conservative"] = [
        _month_row(month, net, trades) for month, (net, trades) in rows.items()
    ]
    return {
        "stop_bps": stop,
        "take_bps": take,
        "profiles": {
            profile: {"net_pnl_excl_fees_usd": 0.0, "trades_closed": 0}
            for profile in PROFILES
        },
        "monthly": monthly,
        "counters": {},
    }


def test_selection_adds_the_wallet_only_baseline_candidate(script) -> None:
    pair_block = _selection_block(
        {"2025-01": (100.0, 100), "2025-02": (100.0, 100), "2025-03": (100.0, 100)},
        stop=500,
        take=500,
    )
    baseline = _selection_block(
        {"2025-01": (300.0, 200), "2025-02": (300.0, 200), "2025-03": (300.0, 200)},
        stop=None,
        take=None,
    )
    selection = script._select_for_group(
        pair_blocks={(500, 500): pair_block},
        baseline=baseline,
        method="rolling_1m",
    )
    assert [entry["pair"] for entry in selection["months"]] == [None, None, None]
    assert selection["pair_counts"] == {"none": 3}
    assert selection["totals"]["conservative"]["net_pnl_excl_fees_usd"] == pytest.approx(
        900.0
    )
    assert selection["totals"]["conservative"]["trades_closed"] == 600

    full = script._select_for_group(
        pair_blocks={(500, 500): pair_block},
        baseline=baseline,
        method="full_sample",
    )
    assert [entry["pair"] for entry in full["months"]] == [None, None, None]
    assert full["label"] == "in_sample_upper_bound_only"


def test_selection_applies_the_trade_minimum_to_the_baseline(script) -> None:
    pair_block = _selection_block(
        {"2025-01": (100.0, 100), "2025-02": (100.0, 100), "2025-03": (100.0, 100)},
        stop=500,
        take=500,
    )
    # The baseline has too few trades to qualify, so the pair must win every
    # month that has prior history.
    baseline = _selection_block(
        {"2025-01": (300.0, 5), "2025-02": (300.0, 5), "2025-03": (300.0, 5)},
        stop=None,
        take=None,
    )
    selection = script._select_for_group(
        pair_blocks={(500, 500): pair_block},
        baseline=baseline,
        method="rolling_1m",
    )
    pairs = [entry["pair"] for entry in selection["months"]]
    assert pairs[0] is None  # no prior month: the fallback path
    assert pairs[1:] == [
        {"stop_bps": 500, "take_bps": 500},
        {"stop_bps": 500, "take_bps": 500},
    ]
    # 300 from the first month's fallback plus 100 + 100 from the pair.
    assert selection["totals"]["conservative"]["net_pnl_excl_fees_usd"] == pytest.approx(
        500.0
    )


# ---------------------------------------------------------------------------
# Note rendering: reference delay, artifact size, invalid risk
# ---------------------------------------------------------------------------


def _note_sizing_block(script, mode: str, net: float, *, invalid_risk: int = 0):
    baseline = {
        "stop_bps": None,
        "take_bps": None,
        "fill_model": "wallet_only",
        "profiles": {
            profile: {"net_pnl_excl_fees_usd": net, "trades_closed": 10}
            for profile in PROFILES
        },
        "monthly": {profile: [] for profile in PROFILES},
        "counters": {"invalid_risk": invalid_risk},
    }
    fill_models = []
    for fill_model in ("trigger_limit", "first_fill_past"):
        pairs = [
            {
                "stop_bps": stop,
                "take_bps": take,
                "profiles": {
                    profile: {"net_pnl_excl_fees_usd": net, "trades_closed": 10}
                    for profile in PROFILES
                },
                "monthly": {profile: [] for profile in PROFILES},
                "counters": {},
            }
            for stop in script.STOP_BPS_GRID
            for take in script.TAKE_BPS_GRID
        ]
        monthly_row = _month_row("2025-01", net, 10)
        selection = {
            "method": "rolling_1m",
            "label": None,
            "months": [{"month": "2025-01", "pair": None}],
            "pair_counts": {"none": 1},
            "totals": {
                profile: {
                    "net_pnl_excl_fees_usd": net,
                    "trades_closed": 10,
                    "max_drawdown_usd": -1.0,
                }
                for profile in PROFILES
            },
            "monthly": {profile: [] for profile in PROFILES},
        }
        selection["monthly"]["conservative"] = [monthly_row]
        fill_models.append(
            {
                "fill_model": fill_model,
                "pairs": pairs,
                "selection": [selection],
            }
        )
    return {"mode": mode, "baseline": baseline, "fill_models": fill_models}


def _note_artifact(script, *, zero_net: float, thirty_net: float, mode: str = "fixed_stake"):
    return {
        "schema": "copy_trade_sizing_sltp_v1",
        "preregistration": {
            "path": "docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json",
            "hash": "sha256:" + "a" * 64,
        },
        "settings": {
            "delays": ["0s", "30s"],
            "upper_bound_delay_seconds": 0,
            "conservative_reference_delay_seconds": 30,
            "sizing_modes": [mode],
            "profiles": list(PROFILES),
        },
        "cohorts": {
            "A": {
                "id": "A",
                "label": "consistency cohort",
                "hindsight": False,
                "signals_total": 10,
                "signals_by_decision_month": {"2025-01": 10},
                "delays": [
                    {
                        "delay": "0s",
                        "delay_seconds": 0,
                        "sizing": [_note_sizing_block(script, mode, zero_net)],
                    },
                    {
                        "delay": "30s",
                        "delay_seconds": 30,
                        "sizing": [_note_sizing_block(script, mode, thirty_net)],
                    },
                ],
            }
        },
        "diagnostics": {},
        "provenance": {},
    }


def test_render_note_selection_table_uses_the_30s_reference(script) -> None:
    artifact = _note_artifact(script, zero_net=111.11, thirty_net=222.22)
    note = script.render_note(artifact)
    selection = note.split("### Selection at the conservative reference")[1]
    selection = selection.split("### Monthly path")[0]
    assert "222.22" in selection
    assert "111.11" not in selection
    # The 30 s table and the 30 s monthly path agree.
    monthly = note.split("### Monthly path")[1]
    assert "222.22" in monthly
    assert "111.11" not in monthly


def test_render_note_marks_wallet_only_risk_to_stop_not_applicable(script) -> None:
    artifact = _note_artifact(
        script, zero_net=0.0, thirty_net=0.0, mode="risk_to_stop"
    )
    for block in artifact["cohorts"]["A"]["delays"]:
        for sizing in block["sizing"]:
            sizing["baseline"]["counters"]["invalid_risk"] = 7
    note = script.render_note(artifact)
    assert "not applicable (no stop)" in note
    assert "invalid_risk" in note
    assert "7" in note
    assert "| none | 0.00 |" not in note


def test_render_note_includes_the_artifact_size_and_unresolved_line(script) -> None:
    artifact = _note_artifact(script, zero_net=1.0, thirty_net=2.0)
    note = script.render_note(artifact, artifact_bytes=12_345_678)
    assert "12,345,678 bytes" in note
    assert "Unresolved exits are counted separately" in note
    assert note.count("sha256:") == 1


# ---------------------------------------------------------------------------
# Unresolved exits release the stake without charging the bankroll
# ---------------------------------------------------------------------------


def test_unresolved_does_not_shrink_a_later_fixed_fraction_size() -> None:
    events = [
        _print(ts=1_001, price=0.50, cond="cond-1"),
        _print(ts=3_001, price=0.50, cond="cond-2"),
    ]
    signals = [
        _signal(
            ts=1_000,
            price=0.50,
            cond="cond-1",
            settlement=None,
            known=False,
            resolved_ts=2_000,
            window_end=2_500,
        ),
        _signal(
            ts=3_000,
            price=0.50,
            cond="cond-2",
            settlement=1.0,
            resolved_ts=5_000,
            wallet=OTHER,
        ),
    ]
    result = _run(events, signals, sizing=SizingSpec(mode="fixed_fraction"))
    first, second = result["trades"]
    assert first["exit_kind"] == "unresolved"
    assert second["bankroll_at_entry"] == pytest.approx(100_000.0, abs=1e-6)
    assert second["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    assert result["counters"]["unresolved"] == 1
    assert result["profiles"]["conservative"]["totals"]["trades_closed"] == 1


def test_unresolved_does_not_shrink_a_later_risk_to_stop_size() -> None:
    events = [
        _print(ts=1_001, price=0.50, cond="cond-1"),
        _print(ts=3_001, price=0.50, cond="cond-2"),
    ]
    signals = [
        _signal(
            ts=1_000,
            price=0.50,
            cond="cond-1",
            settlement=None,
            known=False,
            resolved_ts=2_000,
            window_end=2_500,
        ),
        _signal(
            ts=3_000,
            price=0.50,
            cond="cond-2",
            settlement=1.0,
            resolved_ts=5_000,
            wallet=OTHER,
        ),
    ]
    result = _run(
        events,
        signals,
        sizing=SizingSpec(mode="risk_to_stop", risk_fraction=0.005),
        exit_spec=ExitSpec(
            stop_bps=1_000, take_bps=None, fill_model="first_fill_past"
        ),
    )
    first, second = result["trades"]
    assert first["exit_kind"] == "unresolved"
    assert second["bankroll_at_entry"] == pytest.approx(100_000.0, abs=1e-6)
    assert second["entry_cost_usd"] == pytest.approx(5_000.0, abs=1e-6)


# ---------------------------------------------------------------------------
# Resting-limit fills and the evaluation window
# ---------------------------------------------------------------------------


def test_trigger_limit_stop_fills_at_the_stop_not_the_walked_vwap() -> None:
    events = [
        _print(ts=1_001, price=0.625, cost=100_000.0),
        _print(ts=1_010, price=0.50, cost=100.0),
        _print(ts=1_020, price=0.48, cost=100_000.0),
    ]
    signals = [_signal(ts=1_000, price=0.625, settlement=1.0, resolved_ts=5_000)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=2_000, take_bps=None, fill_model="trigger_limit"),
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "stop_loss"
    assert trade["stop_price"] == pytest.approx(0.50)
    assert _exit_price(result) == pytest.approx(0.50)


def test_trigger_limit_take_fills_at_the_take_not_the_walked_vwap() -> None:
    events = [
        _print(ts=1_001, price=0.636, cost=100_000.0),
        _print(ts=1_010, price=0.70, cost=100.0),
        _print(ts=1_020, price=0.72, cost=100_000.0),
    ]
    signals = [_signal(ts=1_000, price=0.636, settlement=1.0, resolved_ts=5_000)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=1_000, fill_model="trigger_limit"),
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "take_profit"
    assert trade["take_price"] == pytest.approx(0.6996)
    assert _exit_price(result) == pytest.approx(trade["take_price"])
    # The walked prints sit above the take level, so the fill is not the VWAP.
    assert _exit_price(result) < 0.71


def test_exit_walk_past_the_window_is_not_used() -> None:
    events = [
        _print(ts=1_001, price=0.60, cost=100_000.0),
        _print(ts=1_010, price=0.53, cost=100.0),
        _print(ts=1_600, price=0.53, cost=100_000.0),
    ]
    signals = [
        _signal(
            ts=1_000,
            price=0.60,
            settlement=0.0,
            resolved_ts=2_000,
            window_end=1_500,
        )
    ]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=1_000, take_bps=None, fill_model="first_fill_past"),
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    net = result["profiles"]["frictionless"]["_trade_rows"][0]["net"]
    assert net == pytest.approx(-trade["entry_cost_usd"], abs=1e-9)


# ---------------------------------------------------------------------------
# Adaptive levels, entry gates and position policy
# ---------------------------------------------------------------------------


def _run_with_prints(
    events: list[dict[str, Any]],
    signals: list[dict[str, Any]],
    adaptive: list[sltp.AdaptiveSignal] | None,
    *,
    position_policy: str = "permanent",
) -> tuple[dict[str, Any], model.PrintIndex]:
    signal_frame, prints, sells, paths = _build(events, signals)
    result = sltp.simulate(
        signals=signal_frame,
        prints=prints,
        sells=sells,
        price_paths=paths,
        sizing=SizingSpec(mode="fixed_stake"),
        exit_spec=ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only"),
        delay_s=0,
        collect_trades=True,
        adaptive=adaptive,
        position_policy=position_policy,
    )
    return result, prints


def test_adaptive_gate_skips_before_the_entry_walk_and_keeps_liquidity() -> None:
    events = [
        _print(ts=1_001, price=0.50, cond="cond-1"),
        _print(ts=2_001, price=0.50, cond="cond-2"),
    ]
    signals = [
        _signal(ts=1_000, cond="cond-1"),
        _signal(ts=2_000, cond="cond-2"),
    ]
    adaptive = [
        sltp.AdaptiveSignal(
            stop_distance=0.05, take_distance=0.10, skip_reason="chase"
        )
        for _ in signals
    ]
    result, prints = _run_with_prints(events, signals, adaptive)
    assert result["counters"]["skip_chase"] == len(signals)
    assert result["counters"]["filled"] == 0
    assert result["trades"] == []
    # The gate ran before ``prints.walk``: no print liquidity was consumed.
    assert sum(float(value) for value in prints.remaining) == pytest.approx(
        sum(float(value) for value in prints.notionals)
    )


def test_adaptive_levels_reanchor_from_the_entry_vwap() -> None:
    events = [_print(ts=1_001, price=0.60, cost=100_000.0)]
    signals = [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=5_000)]
    adaptive = [
        sltp.AdaptiveSignal(
            stop_distance=0.05,
            take_distance=0.10,
            sigma_price=0.04,
            trend_z=0.8,
            chase_z=-0.3,
        )
    ]
    result = _run(events, signals, adaptive=adaptive)
    trade = result["trades"][0]
    assert trade["raw_entry"] == pytest.approx(0.60)
    assert trade["stop_price"] == pytest.approx(0.55)
    assert trade["take_price"] == pytest.approx(0.70)
    assert trade["level_source"] == "adaptive"
    assert trade["sigma_price"] == pytest.approx(0.04)
    assert trade["trend_z"] == pytest.approx(0.8)
    assert trade["chase_z"] == pytest.approx(-0.3)


def test_adaptive_zero_stop_distance_is_invalid_levels() -> None:
    events = [_print(ts=1_001, price=0.50)]
    signals = [_signal(ts=1_000, price=0.50)]
    adaptive = [sltp.AdaptiveSignal(stop_distance=0.0, take_distance=0.10)]
    result = _run(events, signals, adaptive=adaptive)
    assert result["counters"]["invalid_levels"] == 1
    assert result["counters"]["filled"] == 0
    assert result["trades"] == []


def test_reentry_opens_only_after_the_position_closes() -> None:
    events = [
        _print(ts=1_001, price=0.50),
        _print(ts=3_001, price=0.50),
    ]
    signals = [
        _signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=2_000),
        _signal(ts=3_000, price=0.50, settlement=1.0, resolved_ts=5_000),
    ]
    adaptive = [
        sltp.AdaptiveSignal(stop_distance=0.05, take_distance=0.10)
        for _ in signals
    ]
    reentry = _run(events, signals, adaptive=adaptive, position_policy="reentry")
    permanent = _run(events, signals, adaptive=adaptive, position_policy="permanent")
    assert len(reentry["trades"]) == 2
    assert reentry["counters"]["filled"] == 2
    assert len(permanent["trades"]) == 1
    assert permanent["counters"]["duplicate_position"] == 1


def test_reentry_does_not_change_the_missed_close_count() -> None:
    """A key held once stays out of ``missed_close`` after the position closes."""

    events = [
        _print(ts=1_001, price=0.50),
        # A wallet sell after the position has already settled: the key was held,
        # so this is not a missed close under either position policy.
        _sell(ts=3_000, price=0.50),
    ]
    signals = [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=2_000)]

    reentry = _run(events, signals, position_policy="reentry")
    permanent = _run(events, signals, position_policy="permanent")

    assert reentry["counters"]["missed_close"] == permanent["counters"]["missed_close"]
    assert reentry["counters"]["missed_close"] == 0
    assert reentry["counters"]["filled"] == 1
    assert permanent["counters"]["filled"] == 1

    # Discriminating case: the first signal fills and settles before the second
    # signal, whose deadline has no print (so it is not a re-entry fill).  The
    # key was already held, so the sell is not a missed close.  A ``seen`` set
    # released on re-entry would no longer contain the key and would wrongly
    # count that sell; the historical ``ever_seen`` set keeps it out.  This
    # case fails on the pre-fix ``seen``-based code.
    reentry_events = [
        _print(ts=1_001, price=0.50),
        _sell(ts=3_000, price=0.50),
    ]
    reentry_signals = [
        _signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=2_000),
        _signal(ts=4_000, price=0.50, settlement=1.0, resolved_ts=5_000),
    ]

    result = _run(reentry_events, reentry_signals, position_policy="reentry")

    assert result["counters"]["filled"] == 1
    # The second signal has no print at its deadline, so it never re-enters.
    assert result["counters"]["missed"] == 1
    assert result["counters"]["missed_close"] == 0
    # Proof the old path diverges: once the first position closes under re-entry
    # the released ``seen`` set no longer holds the key, so the sell group would
    # count one missed close.  The fix passes the historical ``ever_seen`` set.
    _frame, _prints, sells, _paths = _build(reentry_events, reentry_signals)
    key = (reentry_signals[0]["wallet"], 0)
    assert sells.missed_close_count(set(), {key}) == 1


def test_adaptive_wallet_only_exits_on_the_wallet_sell() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=1_500, price=0.55),
        _print(ts=1_501, price=0.55, cost=100_000.0),
    ]
    signals = [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=5_000)]
    adaptive = [sltp.AdaptiveSignal(stop_distance=None, take_distance=None)]
    result = _run(events, signals, adaptive=adaptive)
    trade = result["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["stop_price"] is None
    assert trade["take_price"] is None
    assert trade["level_source"] == "adaptive"


def test_adaptive_length_must_match_the_signal_frame() -> None:
    events = [_print(ts=1_001, price=0.50)]
    signals = [_signal(ts=1_000)]
    adaptive = [
        sltp.AdaptiveSignal(stop_distance=0.05, take_distance=0.10),
        sltp.AdaptiveSignal(stop_distance=0.05, take_distance=0.10),
    ]
    with pytest.raises(ValueError, match="height"):
        _run(events, signals, adaptive=adaptive)


def test_unknown_position_policy_is_rejected() -> None:
    events = [_print(ts=1_001, price=0.50)]
    signals = [_signal(ts=1_000)]
    with pytest.raises(ValueError, match="position policy"):
        _run(events, signals, position_policy="pyramid")


# ---------------------------------------------------------------------------
# Stage 4 wallet exit policies
# ---------------------------------------------------------------------------

# The entry print fills the 1,000 USD fixed stake at 0.50, so the copy holds
# 2,000 shares; the wallet's next print is a 1,200-share (60 %) sell.
WALLET_SHARES = 2_000.0


def _reduction_events() -> list[dict[str, Any]]:
    return [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=1_010, price=0.50, cost=600.0),
        _print(ts=1_011, price=0.48, cost=100_000.0),
    ]


def _reduction_signals(**overrides: Any) -> list[dict[str, Any]]:
    values: dict[str, Any] = {
        "ts": 1_000,
        "price": 0.50,
        "settlement": 1.0,
        "resolved_ts": 50_000,
    }
    values.update(overrides)
    return [_signal(**values)]


def _policy(
    policy: str,
    threshold: float | None = None,
    *,
    stop_bps: int | None = None,
    fill_model: str = "wallet_only",
) -> ExitSpec:
    return ExitSpec(
        stop_bps=stop_bps,
        take_bps=None,
        fill_model=fill_model,
        wallet_exit_policy=policy,
        wallet_reduction_threshold=threshold,
    )


def test_first_sell_policy_is_unchanged_by_wallet_positions() -> None:
    events = _reduction_events()
    signals = _reduction_signals()
    plain = _run(events, signals, exit_spec=_policy("first_sell"))
    with_position = _run(
        events,
        signals,
        exit_spec=_policy("first_sell"),
        wallet_positions=[WALLET_SHARES],
    )
    trade = with_position["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["shares_sold"] == pytest.approx(trade["shares"])
    assert trade["policy_partial"] is False
    assert trade["wallet_reduction_fraction"] is None
    assert trade["wallet_reduction_threshold"] is None
    assert trade["wallet_at_signal_shares"] == pytest.approx(WALLET_SHARES)
    assert plain["trades"][0]["wallet_at_signal_shares"] is None
    stripped = {
        key: value
        for key, value in trade.items()
        if key != "wallet_at_signal_shares"
    }
    plain_stripped = {
        key: value
        for key, value in plain["trades"][0].items()
        if key != "wallet_at_signal_shares"
    }
    assert stripped == plain_stripped


def test_reduction_full_at_half_exits_the_whole_position_at_the_crossing_sell() -> None:
    result = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("reduction_full", 0.5),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["exit_ts"] == 1_011
    assert trade["shares_sold"] == pytest.approx(trade["shares"])
    assert trade["shares_settled"] == 0.0
    assert trade["wallet_exit_policy"] == "reduction_full"
    assert trade["wallet_reduction_threshold"] == pytest.approx(0.5)
    assert trade["wallet_reduction_fraction"] == pytest.approx(0.6)
    assert trade["wallet_at_signal_shares"] == pytest.approx(WALLET_SHARES)
    assert trade["policy_partial"] is False


def test_reduction_proportional_at_half_sells_the_fraction_and_settles_the_rest() -> None:
    result = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("reduction_proportional", 0.5),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["shares_target"] == pytest.approx(0.6 * trade["shares"])
    assert trade["shares_sold"] == pytest.approx(0.6 * trade["shares"])
    assert trade["fill_shortfall_shares"] == pytest.approx(0.0)
    assert trade["liquidity_partial"] is False
    assert trade["shares_settled"] == pytest.approx(0.4 * trade["shares"])
    assert trade["shares_unresolved"] == 0.0
    assert trade["partial_exit"] is True
    assert trade["policy_partial"] is True
    assert trade["wallet_reduction_fraction"] == pytest.approx(0.6)
    # The remainder settles at 1.0; the sold 60 % leaves at the walk VWAP.
    net = result["profiles"]["frictionless"]["_trade_rows"][0]["net"]
    expected = (
        trade["shares_sold"] * 0.48
        + trade["shares_settled"] * 1.0
        - trade["entry_cost_usd"]
    )
    assert net == pytest.approx(expected, abs=1e-9)


def test_full_reduction_shortfall_is_liquidity_not_a_policy_remainder() -> None:
    # The exit print holds only 100 shares: a full-reduction policy intends
    # 2,000, so the walk falls 1,900 short.  That is a liquidity shortfall and
    # must never be counted as a designed proportional remainder.
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=1_010, price=0.50, cost=600.0),
        _print(ts=1_011, price=0.48, cost=48.0),
    ]
    result = _run(
        events,
        _reduction_signals(),
        exit_spec=_policy("reduction_full", 0.5),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["shares_target"] == pytest.approx(trade["shares"])
    assert trade["shares_sold"] == pytest.approx(100.0)
    assert trade["fill_shortfall_shares"] == pytest.approx(
        trade["shares"] - trade["shares_sold"]
    )
    assert trade["liquidity_partial"] is True
    assert trade["policy_partial"] is False


def test_proportional_shortfall_keeps_both_the_remainder_and_the_shortfall() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=1_010, price=0.50, cost=600.0),
        _print(ts=1_011, price=0.48, cost=48.0),
    ]
    result = _run(
        events,
        _reduction_signals(),
        exit_spec=_policy("reduction_proportional", 0.5),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["shares_target"] == pytest.approx(0.6 * trade["shares"])
    assert trade["shares_sold"] == pytest.approx(100.0)
    assert trade["fill_shortfall_shares"] == pytest.approx(0.6 * trade["shares"] - 100.0)
    assert trade["liquidity_partial"] is True
    assert trade["policy_partial"] is True


def test_reduction_fraction_survives_an_exit_walk_that_misses_the_window() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=1_010, price=0.50, cost=600.0),
        _print(ts=1_012, price=0.48, cost=100_000.0),
    ]
    result = _run(
        events,
        _reduction_signals(window_end=1_010),
        exit_spec=_policy("reduction_full", 0.5),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["sell_missed"] is True
    assert trade["shares_sold"] == 0.0
    # The trigger happened even though no print could fill it: the bucket
    # table must still see the 60 % reduction.
    assert trade["wallet_reduction_fraction"] == pytest.approx(0.6)
    assert trade["shares_target"] == pytest.approx(trade["shares"])
    assert trade["liquidity_partial"] is True
    assert trade["policy_partial"] is False


def test_reduction_full_at_one_with_only_sixty_percent_sold_holds_to_settlement() -> None:
    result = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("reduction_full", 1.0),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    assert trade["wallet_reduction_fraction"] is None
    assert trade["policy_partial"] is False


def test_hold_to_settlement_ignores_a_wallet_sell() -> None:
    result = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("hold_to_settlement"),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    assert trade["wallet_exit_policy"] == "hold_to_settlement"
    assert trade["wallet_reduction_fraction"] is None


def test_a_stop_before_the_reduction_still_wins() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _print(ts=1_005, price=0.44, cost=100_000.0),
        _sell(ts=1_010, price=0.50, cost=600.0),
        _print(ts=1_011, price=0.48, cost=100_000.0),
    ]
    result = _run(
        events,
        _reduction_signals(),
        exit_spec=_policy(
            "reduction_full", 0.5, stop_bps=1_000, fill_model="first_fill_past"
        ),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "stop_loss"
    assert trade["exit_ts"] == 1_005
    assert trade["wallet_reduction_fraction"] is None
    assert trade["policy_partial"] is False


def test_reduction_with_zero_signal_time_holding_holds_to_settlement() -> None:
    result = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("reduction_full", 0.5),
        wallet_positions=[0.0],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["wallet_at_signal_shares"] == 0.0
    assert trade["wallet_reduction_fraction"] is None


def test_reduction_ignores_a_sell_after_the_window() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=1_020, price=0.50, cost=600.0),
        _print(ts=1_021, price=0.48, cost=100_000.0),
    ]
    result = _run(
        events,
        _reduction_signals(window_end=1_015),
        exit_spec=_policy("reduction_full", 0.5),
        wallet_positions=[WALLET_SHARES],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0


def test_reduction_requires_wallet_positions() -> None:
    with pytest.raises(ValueError, match="wallet_positions"):
        _run(
            _reduction_events(),
            _reduction_signals(),
            exit_spec=_policy("reduction_full", 0.5),
        )


def test_reduction_runs_are_equal_and_inputs_unmutated() -> None:
    events = _reduction_events()
    signals = _reduction_signals()
    snapshot = copy.deepcopy((events, signals))
    signal_frame, prints, sells, paths = _build(events, signals)
    token_id = signal_frame.token_ids[0]
    signals_before = (
        list(signal_frame.timestamps),
        list(signal_frame.wallets),
        list(signal_frame.token_ids),
    )
    print_arrays = (prints.times.copy(), prints.prices.copy(), prints.notionals.copy())
    before = sells.sells_between(WALLET, token_id, after_ts=0, before_ts=10**12)
    kwargs = {
        "signals": signal_frame,
        "prints": prints,
        "sells": sells,
        "price_paths": paths,
        "sizing": SizingSpec(mode="fixed_stake"),
        "exit_spec": _policy("reduction_proportional", 0.5),
        "delay_s": 0,
        "collect_trades": True,
        "wallet_positions": [WALLET_SHARES],
    }
    first = sltp.simulate(**kwargs)
    prints.reset()
    second = sltp.simulate(**kwargs)
    after = sells.sells_between(WALLET, token_id, after_ts=0, before_ts=10**12)
    assert first == second
    assert before == after
    assert (events, signals) == snapshot
    assert (
        list(signal_frame.timestamps),
        list(signal_frame.wallets),
        list(signal_frame.token_ids),
    ) == signals_before
    assert (prints.times == print_arrays[0]).all()
    assert (prints.prices == print_arrays[1]).all()
    assert (prints.notionals == print_arrays[2]).all()


# ---------------------------------------------------------------------------
# Evaluation-only work: price paths and excursions
# ---------------------------------------------------------------------------


def _resolve_for_path_tests(
    *,
    exit_spec: ExitSpec,
    stop_price: float | None = None,
    take_price: float | None = None,
) -> dict[str, Any]:
    """Run one ``_resolve_exit`` against the reduction fixture at its entry."""

    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _print(ts=1_005, price=0.44, cost=100_000.0),
        _sell(ts=1_010, price=0.50, cost=600.0),
    ]
    signal_frame, prints, sells, paths = _build(events, _reduction_signals())
    return sltp._resolve_exit(
        wallet=WALLET,
        token_id=signal_frame.token_ids[0],
        shares=1_000.0,
        entry_fill_ts=1_001,
        entry_price=0.50,
        stop_price=stop_price,
        take_price=take_price,
        settlement_price=1.0,
        settlement_known=True,
        resolved_ts=50_000,
        window_end=11_000,
        delay_s=0,
        exit_spec=exit_spec,
        prints=prints,
        sells=sells,
        price_paths=paths,
        counters={},
    )


def test_hold_to_settlement_does_not_build_a_price_path() -> None:
    original = sltp.PricePathIndex.path

    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a non-protective exit must not build a price path")

    sltp.PricePathIndex.path = _forbid  # type: ignore[method-assign]
    try:
        result = _resolve_for_path_tests(exit_spec=_policy("hold_to_settlement"))
    finally:
        sltp.PricePathIndex.path = original  # type: ignore[method-assign]

    assert result["exit_kind"] == "settlement"
    assert result["shares_sold"] == 0.0
    assert result["shares_settled"] == pytest.approx(1_000.0)
    assert result["sell_price"] is None
    assert result["exit_ts"] == 50_000


def test_protective_exit_still_builds_the_path() -> None:
    original = sltp.PricePathIndex.path
    calls: list[tuple[int, int, int]] = []

    def _record(
        self: sltp.PricePathIndex, token_id: int, *, after_ts: int, end_ts: int
    ) -> Any:
        calls.append((int(token_id), int(after_ts), int(end_ts)))
        return original(self, token_id, after_ts=after_ts, end_ts=end_ts)

    sltp.PricePathIndex.path = _record  # type: ignore[method-assign]
    try:
        result = _resolve_for_path_tests(
            exit_spec=_policy("hold_to_settlement", stop_bps=1_000,
                              fill_model="first_fill_past"),
            stop_price=0.45,
        )
    finally:
        sltp.PricePathIndex.path = original  # type: ignore[method-assign]

    assert calls == [(0, 1_001, 11_000)]
    assert result["exit_kind"] == "stop_loss"
    assert result["exit_ts"] == 1_005


def _without_excursion(result: dict[str, Any]) -> dict[str, Any]:
    """Copy a result with the excursion-only fields removed."""

    stripped = copy.deepcopy(result)
    for trade in stripped["trades"]:
        trade.pop("mfe_price", None)
        trade.pop("mae_price", None)
    for block in stripped["profiles"].values():
        block["totals"].pop("mfe_avg", None)
        block["totals"].pop("mae_avg", None)
    return stripped


def test_excursion_is_optional() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _print(ts=1_011, price=0.60, cost=100_000.0),
        _print(ts=1_012, price=0.40, cost=100_000.0),
    ]
    signals = _reduction_signals()
    default = _run(events, signals)
    skipped = _run(events, signals, include_excursion=False)

    trade = default["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["mfe_price"] == pytest.approx(0.60)
    assert trade["mae_price"] == pytest.approx(0.40)
    assert default["profiles"]["frictionless"]["totals"]["mfe_avg"] is not None

    skipped_trade = skipped["trades"][0]
    assert skipped_trade["mfe_price"] is None
    assert skipped_trade["mae_price"] is None
    totals = skipped["profiles"]["frictionless"]["totals"]
    assert totals["mfe_avg"] is None
    assert totals["mae_avg"] is None

    assert _without_excursion(skipped) == _without_excursion(default)


# ---------------------------------------------------------------------------
# Resolution bounds every exit search
# ---------------------------------------------------------------------------


def _wallet_exit_events(sell_ts: int) -> list[dict[str, Any]]:
    """Entry at 1,001, a wallet sell, and the buy print that fills it."""

    return [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=sell_ts, price=0.50, cost=600.0),
        _print(ts=sell_ts + 1, price=0.45, cost=90_000.0),
    ]


def test_wallet_sell_at_resolution_is_not_an_exit() -> None:
    # The same print resolves one second earlier in the first run: a market
    # that has resolved cannot trade, so only the first run may exit.
    before = _run(
        _wallet_exit_events(5_000),
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=6_000)],
    )
    at = _run(
        _wallet_exit_events(5_000),
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=5_000)],
    )

    exited = before["trades"][0]
    assert exited["exit_kind"] == "wallet_sell"
    assert exited["shares_sold"] == pytest.approx(exited["shares"])
    assert exited["exit_ts"] == 5_001

    settled = at["trades"][0]
    assert settled["exit_kind"] == "settlement"
    assert settled["shares_sold"] == 0.0
    assert settled["shares_settled"] == pytest.approx(settled["shares"])
    assert settled["exit_ts"] == 5_000


def test_wallet_sell_after_resolution_is_not_an_exit() -> None:
    result = _run(
        _wallet_exit_events(6_001),
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=6_000)],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    assert trade["exit_ts"] == 6_000


def _wallet_exit_with_prints(
    sell_ts: int, fills: list[tuple[int, float, float]]
) -> list[dict[str, Any]]:
    """Entry at 1,001, a wallet sell at ``sell_ts`` and explicit filling prints."""

    return [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=sell_ts, price=0.50, cost=600.0),
        *(_print(ts=ts, price=price, cost=cost) for ts, price, cost in fills),
    ]


@pytest.mark.parametrize(
    ("sell_ts", "trigger_counted"),
    [(5_999, True), (6_000, False), (6_001, False)],
)
def test_wallet_sell_boundary_is_the_second_before_resolution(
    sell_ts: int, trigger_counted: bool
) -> None:
    # ``SellIndex.first_after`` is exclusive, so the bound handed to it must be
    # the resolution second itself: a sell one second earlier counts, one at or
    # after resolution does not.  A copy cannot fill inside ``(sell_ts,
    # resolved_ts - 1]`` when the sell sits one second before resolution, so the
    # boundary is visible as the trigger being counted (a missed exit) rather
    # than as a completed wallet sell.
    result = _run(
        _wallet_exit_with_prints(sell_ts, [(6_000, 0.45, 90_000.0)]),
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=6_000)],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["sell_missed"] is trigger_counted
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    assert trade["exit_ts"] == 6_000


def test_wallet_exit_fills_up_to_the_second_before_resolution() -> None:
    signal = [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=6_000)]

    filled = _run(_wallet_exit_with_prints(5_998, [(5_999, 0.45, 90_000.0)]), signal)
    trade = filled["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["shares_sold"] == pytest.approx(trade["shares"])
    assert trade["shares_settled"] == 0.0
    assert trade["exit_ts"] == 5_999
    assert _exit_price(filled) == pytest.approx(0.45)

    # A walk whose final print lands on the resolution second is not an exit:
    # the first print only covers part of the order, so the walk reaches 6,000.
    straddled = _run(
        _wallet_exit_with_prints(
            5_998, [(5_999, 0.45, 90.0), (6_000, 0.45, 90_000.0)]
        ),
        signal,
    )
    trade = straddled["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["sell_missed"] is True
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    assert trade["exit_ts"] == 6_000


def test_stop_trigger_after_resolution_is_not_used() -> None:
    events = [
        _print(ts=1_001, price=0.60, cost=100_000.0),
        # 0.50 crosses the 10 % stop (0.54) five seconds after resolution.
        _print(ts=6_005, price=0.50, cost=100_000.0),
    ]
    spec = ExitSpec(stop_bps=1_000, take_bps=None, fill_model="first_fill_past")
    unbounded = _run(events, [_signal(ts=1_000, price=0.60, resolved_ts=None)],
                     exit_spec=spec)
    bounded = _run(
        events,
        [_signal(ts=1_000, price=0.60, settlement=1.0, resolved_ts=6_000)],
        exit_spec=spec,
    )

    # Without a resolution stamp the window still bounds the search, so the
    # stop fires: the fixture really does contain a crossing print.
    assert unbounded["trades"][0]["exit_kind"] == "stop_loss"
    assert unbounded["trades"][0]["exit_ts"] == 6_005

    trade = bounded["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0
    assert trade["exit_ts"] == 6_000


def test_missing_resolution_keeps_the_window_behaviour() -> None:
    # ``resolved_ts=None`` must reproduce the window-bounded result exactly:
    # the sell sits well inside ``window_end`` (11,000), so it still exits.
    result = _run(
        _wallet_exit_events(5_000),
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=None)],
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["shares_sold"] == pytest.approx(trade["shares"])
    assert trade["shares_settled"] == 0.0
    assert trade["exit_ts"] == 5_001
    assert _exit_price(result) == pytest.approx(0.45)


def test_reduction_trigger_after_resolution_is_not_used() -> None:
    events = [
        _print(ts=1_001, price=0.50, cost=100_000.0),
        _sell(ts=6_001, price=0.50, cost=600.0),
        _print(ts=6_002, price=0.48, cost=100_000.0),
    ]
    spec = _policy("reduction_full", 0.5)
    unbounded = _run(
        events,
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=None)],
        exit_spec=spec,
        wallet_positions=[WALLET_SHARES],
    )
    bounded = _run(
        events,
        [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=6_000)],
        exit_spec=spec,
        wallet_positions=[WALLET_SHARES],
    )

    # The 60 % sell does qualify for the 50 % threshold inside the window.
    qualified = unbounded["trades"][0]
    assert qualified["exit_kind"] == "wallet_sell"
    assert qualified["wallet_reduction_fraction"] == pytest.approx(0.6)

    trade = bounded["trades"][0]
    assert trade["exit_kind"] == "settlement"
    assert trade["shares_sold"] == 0.0
    assert trade["shares_settled"] == pytest.approx(trade["shares"])
    assert trade["wallet_reduction_fraction"] is None
    assert trade["exit_ts"] == 6_000



# ---------------------------------------------------------------------------
# Aggregation: per-trade rows are opt-in
# ---------------------------------------------------------------------------


def _mixed_exit_events() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Three trades: a settlement, a wallet sell and an unresolved position."""

    events = [
        _print(ts=1_001, price=0.50, cond="cond-1"),
        _print(ts=2_001, price=0.40, cond="cond-2"),
        _sell(ts=2_010, price=0.42, cond="cond-2"),
        _print(ts=2_011, price=0.42, cond="cond-2"),
        _print(ts=3_001, price=0.30, cond="cond-3"),
    ]
    signals = [
        _signal(ts=1_000, price=0.50, cond="cond-1", settlement=1.0, resolved_ts=1_500),
        _signal(ts=2_000, price=0.40, cond="cond-2", settlement=0.6, resolved_ts=5_000),
        _signal(
            ts=3_000,
            price=0.30,
            cond="cond-3",
            settlement=None,
            known=False,
            month="2025-07",
        ),
    ]
    return events, signals


def test_aggregate_without_collect_trades_builds_no_rows() -> None:
    events, signals = _mixed_exit_events()
    collected = _run(events, signals)
    grid = _run(events, signals, collect_trades=False)

    assert "trades" not in grid
    for profile in PROFILES:
        block = grid["profiles"][profile]
        assert "_trade_rows" not in block
        assert list(block) == ["totals", "monthly", "wallet_month"]
        for key in ("totals", "monthly", "wallet_month"):
            assert block[key] == collected["profiles"][profile][key]
    assert grid["counters"] == collected["counters"]
    assert grid["counters"]["filled"] == 3


# Per-trade rows for ``_mixed_exit_events`` as the rows path emits them, one
# literal per profile.  Captured from the output before the fold was shared, so
# a change to any float (bits, not just value) or to the closed flag fails here.
_EXPECTED_TRADE_ROWS: dict[str, dict[int, dict[str, float]]] = {
    "frictionless": {
        0: {"net": 1000.0, "gross": 1000.0, "slip": 0.0, "entry": 1000.0, "closed": 1},
        1: {
            "net": 49.99999999999991,
            "gross": 49.99999999999991,
            "slip": 0.0,
            "entry": 1000.0,
            "closed": 1,
        },
        2: {"net": 0.0, "gross": 0.0, "slip": 0.0, "entry": 0.0, "closed": 0},
    },
    "conservative": {
        0: {
            "net": 998.0,
            "gross": 1000.0,
            "slip": 2.0000000000000018,
            "entry": 1002.0,
            "closed": 1,
        },
        1: {
            "net": 44.9999999999999,
            "gross": 49.99999999999991,
            "slip": 5.000000000000004,
            "entry": 1002.5000000000001,
            "closed": 1,
        },
        2: {"net": 0.0, "gross": 0.0, "slip": 0.0, "entry": 0.0, "closed": 0},
    },
    "stress": {
        0: {
            "net": 996.0,
            "gross": 1000.0,
            "slip": 4.0000000000000036,
            "entry": 1004.0,
            "closed": 1,
        },
        1: {
            "net": 39.9999999999999,
            "gross": 49.99999999999991,
            "slip": 10.000000000000009,
            "entry": 1005.0000000000001,
            "closed": 1,
        },
        2: {"net": 0.0, "gross": 0.0, "slip": 0.0, "entry": 0.0, "closed": 0},
    },
}


def test_collect_trades_rows_are_unchanged() -> None:
    events, signals = _mixed_exit_events()
    result = _run(events, signals)
    assert [trade["exit_kind"] for trade in result["trades"]] == [
        "settlement",
        "wallet_sell",
        "unresolved",
    ]

    for profile in PROFILES:
        rows = result["profiles"][profile]["_trade_rows"]
        assert rows == _EXPECTED_TRADE_ROWS[profile]
        for index, row in rows.items():
            # Exact bits, not approximate: the rows path is the audited output.
            for key, value in _EXPECTED_TRADE_ROWS[profile][index].items():
                assert math.copysign(1.0, row[key]) == math.copysign(1.0, value)
                assert type(row[key]) is type(value)

    # The conservative first trade, named, so a failure says which quantity moved.
    pinned = result["profiles"]["conservative"]["_trade_rows"][0]
    assert set(pinned) == {"net", "gross", "slip", "entry", "closed"}
    assert pinned["net"] == pytest.approx(998.0)
    assert pinned["gross"] == pytest.approx(1000.0)
    assert pinned["slip"] == pytest.approx(2.0)
    assert pinned["entry"] == pytest.approx(1002.0)
    assert pinned["closed"] == 1


def test_month_label_is_computed_once_per_trade(monkeypatch) -> None:
    events, signals = _mixed_exit_events()
    calls: list[int] = []
    real_label = model.month_label

    def counting(epoch_seconds: int) -> str:
        calls.append(int(epoch_seconds))
        return real_label(epoch_seconds)

    monkeypatch.setattr(model, "month_label", counting)
    result = _run(events, signals, collect_trades=False)

    filled = result["profiles"]["conservative"]["totals"]["filled_positions"]
    assert filled == 3
    assert len(calls) == filled


# ---------------------------------------------------------------------------
# One profile arithmetic, two consumers
# ---------------------------------------------------------------------------


def _trade_shape(
    kind: str,
    *,
    raw_entry: float = 0.42,
    shares: float = 120.0,
    raw_exit: float | None = 0.55,
) -> dict[str, Any]:
    """One raw leg in the shape ``apply_profile`` consumes."""

    return {
        "trade_index": 0,
        "wallet": WALLET,
        "token_id": 0,
        "raw_entry": raw_entry,
        "shares": shares,
        "exit_kind": kind,
        "raw_exit": raw_exit,
        "_private": "dropped from the row",
    }


_SHAPES: dict[str, dict[str, Any]] = {
    "sell": _trade_shape("sell"),
    "settlement": _trade_shape("settlement"),
    "unresolved": _trade_shape("unresolved", raw_exit=None),
    "unresolved_nan_exit": _trade_shape("unresolved", raw_exit=float("nan")),
    "zero_shares_sell": _trade_shape("sell", shares=0.0),
    "zero_shares_settlement": _trade_shape("settlement", shares=0.0),
}


@pytest.mark.parametrize("profile", model.PROFILES)
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_profile_values_match_apply_profile(profile: str, shape: str) -> None:
    trade = _SHAPES[shape]
    values = model.profile_values(trade, profile)
    rows, slip_total, entry_total = model.apply_profile([trade], profile)

    assert values is not None
    assert len(rows) == 1
    row = rows[0]
    # Exact equality: the grid path must reuse the identical floats, not a
    # re-derived approximation of them.
    assert values.fill_entry == row["fill_entry"]
    assert values.entry_cost_usd == row["entry_cost_usd_profiled"]
    assert values.fill_exit == row["exit_fill"]
    assert values.proceeds_usd == row["proceeds_usd"]
    assert values.gross_pnl_usd == row["gross_pnl_usd"]
    assert values.slippage_cost_usd == row["slippage_cost_usd"]
    assert values.net_pnl_excl_fees_usd == row["net_pnl_excl_fees_usd"]
    assert values.closed is (row["net_pnl_excl_fees_usd"] is not None)
    assert row["profile"] == profile
    assert "_private" not in row
    assert "closed" not in row
    if values.closed:
        assert slip_total == values.slippage_cost_usd
        assert entry_total == values.entry_cost_usd
    else:
        assert slip_total == 0.0
        assert entry_total == 0.0


def test_profile_values_rejects_unknown_profile() -> None:
    with pytest.raises(ValueError, match="unknown profile"):
        model.profile_values(_trade_shape("sell"), "Fractionless")
    with pytest.raises(ValueError, match="unknown profile"):
        model.apply_profile([], "Fractionless")

    assert model.profile_values({"__counters__": {"signals": 0}}, "Frictionless") is None


def test_grid_path_outputs_match_collected_without_row_dicts() -> None:
    events, signals = _mixed_exit_events()
    collected = _run(events, signals)
    grid = _run(events, signals, collect_trades=False)

    assert "trades" not in grid
    for profile in PROFILES:
        block = grid["profiles"][profile]
        assert list(block) == ["totals", "monthly", "wallet_month"]
        assert block["totals"] == collected["profiles"][profile]["totals"]
        assert block["monthly"] == collected["profiles"][profile]["monthly"]
        assert block["wallet_month"] == collected["profiles"][profile]["wallet_month"]


def _zero_share_sell_case() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One filled trade whose only leg sells zero shares below its entry.

    With no slippage the leg's gross is ``0.0 * (raw_exit - raw_entry)``, which
    is a negative zero.  The row bucket starts from ``0.0`` and so reports a
    positive zero; the fold must keep that sign on the rows path.
    """

    trade = {
        "trade_index": 0,
        "wallet": WALLET,
        "token_id": 1,
        "entry_ts": 1_767_225_600,
        "exit_ts": 1_767_229_200,
        "raw_entry": 0.42,
        "entry_cost_usd": 0.0,
        "bankroll_at_entry": 1_000.0,
        "risk_usd": None,
        "mfe_price": None,
        "mae_price": None,
        "size_reason": "capped",
        "exit_kind": "wallet_sell",
        "holding_seconds": 3_600.0,
        "limit_unfilled": False,
        "sell_missed": False,
        "partial_exit": False,
        "no_liquidity": False,
        "capacity_capped": False,
    }
    leg = {
        "trade_index": 0,
        "wallet": WALLET,
        "token_id": 1,
        "raw_entry": 0.42,
        "shares": 0.0,
        "exit_kind": "sell",
        "raw_exit": 0.30,
    }
    return [trade], [leg]


def test_zero_net_sign_matches_between_rows_and_grid_paths() -> None:
    trades, legs = _zero_share_sell_case()
    rows = sltp._aggregate(
        trades=trades,
        legs=legs,
        profiles=("frictionless",),
        collect_wallet=False,
        collect_trades=True,
    )
    grid = sltp._aggregate(
        trades=trades,
        legs=legs,
        profiles=("frictionless",),
        collect_wallet=False,
        collect_trades=False,
    )

    row = rows["frictionless"]["_trade_rows"][0]
    assert row["net"] == 0.0
    assert math.copysign(1.0, row["net"]) == 1.0
    assert math.copysign(1.0, row["gross"]) == 1.0
    assert row["closed"] == 1
    assert rows["frictionless"]["totals"] == grid["frictionless"]["totals"]
    assert rows["frictionless"]["monthly"] == grid["frictionless"]["monthly"]


@pytest.mark.parametrize("collect_wallet", [False, True])
def test_grid_and_collected_aggregates_stay_equal(collect_wallet: bool) -> None:
    # A settlement, a wallet sell and an unresolved position.
    events, signals = _mixed_exit_events()
    collected = _run(events, signals, collect_wallet=collect_wallet)
    grid = _run(events, signals, collect_trades=False, collect_wallet=collect_wallet)

    assert collected["counters"] == grid["counters"]
    assert grid["counters"]["filled"] == 3
    for profile in PROFILES:
        collected_block = collected["profiles"][profile]
        grid_block = grid["profiles"][profile]
        assert grid_block["totals"] == collected_block["totals"]
        assert grid_block["monthly"] == collected_block["monthly"]
        assert grid_block["wallet_month"] == collected_block["wallet_month"]
        assert "_trade_rows" not in grid_block

    # A partial exit books a sell leg and a settlement leg on one trade, so the
    # fold must add them in leg order exactly like the row buckets.
    partial = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("reduction_proportional", 0.5),
        wallet_positions=[WALLET_SHARES],
        collect_wallet=collect_wallet,
    )
    partial_grid = _run(
        _reduction_events(),
        _reduction_signals(),
        exit_spec=_policy("reduction_proportional", 0.5),
        wallet_positions=[WALLET_SHARES],
        collect_trades=False,
        collect_wallet=collect_wallet,
    )
    assert partial["trades"][0]["shares_sold"] > 0.0
    assert partial["trades"][0]["shares_settled"] > 0.0
    for profile in PROFILES:
        for key in ("totals", "monthly", "wallet_month"):
            assert (
                partial_grid["profiles"][profile][key]
                == partial["profiles"][profile][key]
            )


def test_partial_exit_remainder_stamps_resolution() -> None:
    # Same partial take as ``test_partial_exit_sells_what_fills_and_settles_the_rest``,
    # but the market resolves at 3,000, before the 11,000 window end.  The unsold
    # remainder settles at resolution, not at the end of the window.
    events = [
        _print(ts=1_001, price=0.50, cost=1_000.0),
        _print(ts=1_010, price=0.61, cost=1.0),
    ]
    signals = [_signal(ts=1_000, price=0.50, settlement=0.0, resolved_ts=3_000)]
    result = _run(
        events,
        signals,
        exit_spec=ExitSpec(stop_bps=None, take_bps=2_000, fill_model="first_fill_past"),
    )
    trade = result["trades"][0]
    assert trade["exit_kind"] == "take_profit"
    assert trade["partial_exit"] is True
    assert trade["shares_settled"] == pytest.approx(
        trade["shares"] - trade["shares_sold"]
    )
    assert trade["exit_ts"] == max(1_010, 3_000)
    assert trade["exit_ts"] != 11_000


def test_rejected_wallet_sell_walk_leaves_the_print_pool_unchanged() -> None:
    # The wallet sell at 5,998 fills part of the order at 5,999, then the rest
    # only at 6,000, the resolution second.  The walk is rejected, so the notional
    # it consumed must be handed back to the shared print pool.
    events = _wallet_exit_with_prints(
        5_998, [(5_999, 0.45, 90.0), (6_000, 0.45, 90_000.0)]
    )
    signal_frame, prints, sells, paths = _build(
        events, [_signal(ts=1_000, price=0.50, settlement=1.0, resolved_ts=6_000)]
    )
    result = sltp.simulate(
        signals=signal_frame,
        prints=prints,
        sells=sells,
        price_paths=paths,
        sizing=SizingSpec(mode="fixed_stake"),
        exit_spec=ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only"),
        delay_s=0,
        collect_trades=True,
    )
    trade = result["trades"][0]
    assert trade["sell_missed"] is True
    assert trade["shares_sold"] == 0.0
    # The entry only draws on the 1,001 print, so every print from 5,999 onward
    # must still hold its full notional after the rejected exit walk.
    exit_window = [
        (remaining, notional)
        for remaining, notional, ts in zip(
            prints.remaining.tolist(), prints.notionals.tolist(), prints.times.tolist()
        )
        if ts >= 5_999
    ]
    assert exit_window
    assert all(remaining == notional for remaining, notional in exit_window)
