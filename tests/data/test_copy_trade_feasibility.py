"""Copy-trade feasibility simulation: pure-model tests and frozen registration.

Every frame is synthetic.  No test reads the tape, the panel, the event cache or
the sibling data repository.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import model

FORBIDDEN_KEYS = {"verdict", "p_value", "pvalue", "reject", "significant"}
HASH_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
OTHER = "0x" + "11" * 20


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_feasibility.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_feasibility", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(autouse=True)
def _isolated_cache_root(tmp_path_factory, monkeypatch):
    """Keep every test's prepared-frame cache inside pytest's tmp tree."""

    root = tmp_path_factory.mktemp("copy_trade_cache") / "copy_trade"
    monkeypatch.setenv("HTF_COPY_TRADE_CACHE_ROOT", str(root))
    monkeypatch.delenv("HTF_COPY_TRADE_CACHE", raising=False)
    return root


def _epoch(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def _event(
    *,
    wallet: str,
    condition: str = "cond-1",
    token: str = "YES",
    side: str = "BUY",
    timestamp: int,
    price: float = 0.5,
    cost: float = 1_000.0,
    settlement: float | None = 1.0,
    known: bool = True,
    resolved: int | None = None,
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "side": side,
        "timestamp": timestamp,
        "exec_price": price,
        "cost_usd": cost if side == "BUY" else -cost,
        "yes_settlement": settlement,
        "token_settlement": settlement,
        "settlement_known": known,
        "resolved_ts": resolved,
    }


def _frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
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
        },
    )


def _prepared(rows: list[dict[str, Any]]) -> pl.DataFrame:
    frame = model.prepare_events(_frame(rows))
    return model.add_token_ids(
        frame, condition_ids=sorted(frame["condition_id"].unique().to_list())
    )


def _run(
    rows: list[dict[str, Any]],
    sells: list[dict[str, Any]] | None = None,
    *,
    delay: int | None = 0,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    combined = list(rows) + list(sells or [])
    buy_frame = _prepared([row for row in combined if row["side"] == "BUY"])
    sell_frame = _prepared([row for row in combined if row["side"] == "SELL"])
    signals = model.build_cohort_b_signals(buy_frame)
    result = model.simulate_fills(
        signals,
        prints=model.PrintIndex(buy_frame),
        sells=model.SellIndex(sell_frame),
        delay=delay,
    )
    counters = result.pop()["__counters__"] if result else {
        "filled": 0,
        "missed": 0,
        "unresolved": 0,
    }
    return result, counters


# ---------------------------------------------------------------------------
# Calendar, delays, formula
# ---------------------------------------------------------------------------


def test_decision_windows_match_experiment_c() -> None:
    windows = model.decision_windows(
        ["2025-04", "2025-05", "2025-06", "2026-05"], gap_overrides=model.GAP_OVERRIDES
    )
    assert windows["2025-04"] == (
        _epoch("2025-05-08T00:00:00Z"),
        _epoch("2025-07-01T00:00:00Z"),
    )
    assert windows["2025-05"] == (
        _epoch("2025-06-08T00:00:00Z"),
        _epoch("2025-10-01T00:00:00Z"),
    )
    assert windows["2026-05"] == (
        _epoch("2026-06-08T00:00:00Z"),
        _epoch("2026-10-01T00:00:00Z"),
    )


def test_delay_deadline_and_zero_delay_excludes_signal_fill() -> None:
    timestamp = 1_750_000_000
    assert model.delay_deadline(timestamp, 0) == timestamp
    assert model.delay_deadline(timestamp, 300) == timestamp + 300
    assert model.delay_deadline(timestamp, None) == ((timestamp // 60) + 1) * 60


def test_profiled_price_applies_slip_then_clamps() -> None:
    assert model.profiled_price(0.5, is_buy=True, slippage_bps=10, min_abs_slippage=0.001) == pytest.approx(0.501)
    assert model.profiled_price(0.5, is_buy=False, slippage_bps=10, min_abs_slippage=0.001) == pytest.approx(0.499)
    assert model.profiled_price(0.5, is_buy=True, slippage_bps=25, min_abs_slippage=0.002) == pytest.approx(0.502)
    assert model.profiled_price(0.9999, is_buy=True, slippage_bps=0, min_abs_slippage=0.0) == pytest.approx(0.999)
    assert model.profiled_price(0.0001, is_buy=False, slippage_bps=0, min_abs_slippage=0.0) == pytest.approx(0.001)
    with pytest.raises(ValueError):
        model.profiled_price(1.0, is_buy=True, slippage_bps=10, min_abs_slippage=0.001)


def test_profile_table_has_the_five_profiles_and_book_falls_back() -> None:
    assert model.PROFILES == (
        "Frictionless",
        "Optimistic",
        "Conservative",
        "Stress",
        "Book",
    )
    assert model.PROFILE_TABLE["Book"]["fallback"] == "Conservative"
    assert model.PROFILE_TABLE["Book"]["reason"] == "no_book_coverage"


# ---------------------------------------------------------------------------
# Cohort construction
# ---------------------------------------------------------------------------


def test_cohort_a_is_point_in_time_and_dedupes_overlapping_windows() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    timestamp = _epoch("2025-06-15T12:00:00Z")
    buys = _prepared([_event(wallet=wallet, timestamp=timestamp)])
    memberships = {"2025-04": [wallet], "2025-05": [wallet]}
    windows = model.decision_windows(memberships)
    signals = model.build_cohort_a_signals(
        buys, memberships=memberships, windows=windows
    )
    assert signals.height == 1
    assert signals["decision_month"].to_list() == ["2025-04"]


def test_cohort_a_excludes_a_fill_before_the_window_starts() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    buys = _prepared(
        [_event(wallet=wallet, timestamp=_epoch("2025-04-15T12:00:00Z"))]
    )
    memberships = {"2025-04": [wallet]}
    windows = model.decision_windows(memberships)
    signals = model.build_cohort_a_signals(
        buys, memberships=memberships, windows=windows
    )
    assert signals.height == 0


def test_cohort_b_window_is_end_exclusive() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    start = _epoch(model.COHORT_B_START_UTC)
    end = _epoch(model.COHORT_B_END_UTC)
    buys = _prepared(
        [
            _event(wallet=wallet, condition="a", timestamp=start),
            _event(wallet=wallet, condition="b", timestamp=end),
        ]
    )
    signals = model.build_cohort_b_signals(buys)
    assert signals.height == 1
    assert signals["condition_id"].to_list() == ["a"]


# ---------------------------------------------------------------------------
# Fill model, caps and exits
# ---------------------------------------------------------------------------


def test_no_print_is_a_miss_not_a_zero_fill() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [_event(wallet=wallet, timestamp=signal_ts, cost=50_000.0)]
    )
    assert trades == []
    assert counters["missed"] == 1
    assert counters["filled"] == 0


def test_copy_uses_the_next_print_not_the_signal_price() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, price=0.30, cost=50_000.0),
            _event(
                wallet=OTHER,
                timestamp=signal_ts + 1,
                price=0.55,
                cost=2_000.0,
            ),
        ]
    )
    assert counters["filled"] == 1
    assert trades[0]["raw_entry"] == pytest.approx(0.55)
    assert trades[0]["delay_move_bps"] == pytest.approx(
        10_000.0 * (0.55 - 0.30) / 0.30
    )


def test_capacity_capped_partial_fill_is_explicit() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, cost=100_000.0),
            _event(
                wallet=OTHER,
                timestamp=signal_ts + 1,
                price=0.5,
                cost=100.0,
            ),
        ]
    )
    assert counters["filled"] == 1
    assert counters["capacity_capped"] == 1
    assert counters["partial"] == 1
    assert trades[0]["capacity_capped"] is True
    assert trades[0]["entry_cost_usd"] == pytest.approx(100.0)


def test_one_position_per_token_skips_later_buys() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, condition="c", timestamp=signal_ts, cost=50_000.0),
            _event(
                wallet=OTHER,
                condition="c",
                timestamp=signal_ts + 1,
                price=0.5,
                cost=2_000.0,
            ),
            _event(wallet=wallet, condition="c", timestamp=signal_ts + 2, cost=50_000.0),
            _event(
                wallet=OTHER,
                condition="c",
                timestamp=signal_ts + 3,
                price=0.5,
                cost=2_000.0,
            ),
        ]
    )
    assert len(trades) == 1
    assert counters["duplicate_position"] == 1


def test_mirrored_sell_is_the_exit_and_a_sell_without_a_position_is_not_a_short() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    other = OTHER
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    sell_ts = signal_ts + 1_000
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, cost=50_000.0),
            _event(wallet=other, timestamp=signal_ts + 1, price=0.5, cost=2_000.0),
            _event(
                wallet=wallet,
                side="SELL",
                timestamp=sell_ts,
                price=0.7,
                cost=2_000.0,
            ),
            _event(wallet=other, timestamp=sell_ts + 1, price=0.7, cost=2_000.0),
        ]
    )
    assert counters["filled"] == 1
    assert trades[0]["exit_kind"] == "sell"
    assert trades[0]["raw_exit"] == pytest.approx(0.7)
    assert trades[0]["exit_ts"] == sell_ts + 1


def test_only_sells_never_open_a_position() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, side="SELL", timestamp=signal_ts, cost=2_000.0),
            _event(
                wallet=OTHER,
                timestamp=signal_ts + 1,
                price=0.5,
                cost=2_000.0,
            ),
        ]
    )
    assert trades == []
    assert counters["filled"] == 0


def test_settlement_is_used_when_the_wallet_never_sells() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(
                wallet=wallet,
                timestamp=signal_ts,
                cost=100_000.0,
                settlement=1.0,
                resolved=_epoch("2025-06-03T00:00:00Z"),
            ),
            _event(
                wallet=OTHER,
                timestamp=signal_ts + 1,
                price=0.5,
                cost=2_000.0,
            ),
        ]
    )
    assert counters["filled"] == 1
    assert trades[0]["exit_kind"] == "settlement"
    assert trades[0]["raw_exit"] == pytest.approx(1.0)


def test_unknown_settlement_is_unresolved_and_excluded_from_pnl() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(
                wallet=wallet,
                timestamp=signal_ts,
                cost=100_000.0,
                settlement=None,
                known=False,
            ),
            _event(
                wallet=OTHER,
                timestamp=signal_ts + 1,
                price=0.5,
                cost=2_000.0,
            ),
        ]
    )
    assert counters["unresolved"] == 1
    rows, slip, entry = model.apply_profile(trades, "Frictionless")
    assert rows[0]["net_pnl_excl_fees_usd"] is None
    assert slip == 0.0


def test_sell_between_signal_and_delayed_entry_does_not_close_first() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    sell_ts = signal_ts + 100
    entry_print_ts = signal_ts + 3_601
    early_exit_ts = sell_ts + 3_600 + 1
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, cost=50_000.0),
            _event(wallet=OTHER, timestamp=entry_print_ts, price=0.5, cost=2_000.0),
            _event(wallet=wallet, side="SELL", timestamp=sell_ts, price=0.8, cost=2_000.0),
            _event(wallet=OTHER, timestamp=early_exit_ts, price=0.9, cost=2_000.0),
        ],
        delay=3_600,
    )
    assert counters["filled"] == 1
    assert trades[0]["entry_ts"] >= entry_print_ts
    assert trades[0]["entry_ts"] > sell_ts
    assert trades[0]["entry_ts"] < early_exit_ts
    assert counters["exit_missed"] == 0
    assert trades[0]["exit_kind"] == "settlement"


def test_print_pool_depletes_and_resets() -> None:
    timestamp = _epoch("2025-06-01T12:00:00Z")
    prepared = _prepared(
        [_event(wallet=OTHER, condition="pool", timestamp=timestamp, price=0.5, cost=1_000.0)]
    )
    index = model.PrintIndex(prepared)
    token_id = int(prepared["token_id"][0])
    first = index.walk(token_id, start_ts=timestamp, target_usd=600.0, signal_ts=timestamp - 1)
    assert first is not None
    assert first[1] == pytest.approx(600.0)
    assert index.remaining[0] == pytest.approx(400.0)
    second = index.walk(token_id, start_ts=timestamp, target_usd=600.0, signal_ts=timestamp - 1)
    assert second is not None
    assert second[1] == pytest.approx(400.0)
    assert index.walk(token_id, start_ts=timestamp, target_usd=600.0, signal_ts=timestamp - 1) is None
    index.reset()
    assert index.remaining[0] == pytest.approx(1_000.0)
    sold = index.walk_shares(token_id, start_ts=timestamp, shares=1_000.0, signal_ts=timestamp - 1)
    assert sold is not None
    assert sold[1] == pytest.approx(1_000.0)
    assert index.remaining[0] == pytest.approx(500.0)


def test_walk_caps_at_ten_prints() -> None:
    timestamp = _epoch("2025-06-01T12:00:00Z")
    rows = [
        _event(
            wallet=OTHER,
            condition="many",
            timestamp=timestamp + index,
            price=0.5,
            cost=100.0,
        )
        for index in range(15)
    ]
    prepared = _prepared(rows)
    index = model.PrintIndex(prepared)
    token_id = int(prepared["token_id"][0])
    walked = index.walk(
        token_id, start_ts=timestamp, target_usd=2_000.0, signal_ts=timestamp - 1
    )
    assert walked is not None
    assert walked[3] == model.MAX_WALK_PRINTS == 10
    assert walked[1] == pytest.approx(1_000.0)


def test_run_cohort_resets_the_pool_between_delays(script, monkeypatch) -> None:
    timestamp = _epoch("2025-06-01T12:00:00Z")
    prepared = _prepared(
        [_event(wallet=OTHER, condition="reset", timestamp=timestamp, price=0.5, cost=1_000.0)]
    )
    prints = model.PrintIndex(prepared)
    captured: list[float] = []

    def spy(signals, *, prints, sells, delay):
        captured.append(float(prints.remaining[0]))
        prints.remaining[:] = 0.0
        return []

    monkeypatch.setattr(script.model, "simulate_fills", spy)
    signals = model.build_cohort_b_signals(
        _prepared([_event(wallet=model.COHORT_B_WALLETS[0], condition="reset", timestamp=timestamp, cost=1_000.0)])
    )
    script.run_cohort(
        cohort_id="B",
        label="test",
        hindsight=True,
        signals=signals,
        prints=prints,
        sells=prepared,
        wallets=[model.COHORT_B_WALLETS[0]],
    )
    assert captured == [1_000.0] * len(model.DELAYS)


def test_one_print_cannot_fill_two_signals() -> None:
    first = model.COHORT_B_WALLETS[0]
    second = model.COHORT_B_WALLETS[1]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=first, condition="shared", timestamp=signal_ts, cost=100_000.0),
            _event(wallet=second, condition="shared", timestamp=signal_ts, cost=100_000.0),
            _event(
                wallet=OTHER,
                condition="shared",
                timestamp=signal_ts + 1,
                price=0.5,
                cost=600.0,
            ),
        ]
    )
    assert counters["filled"] == 1
    assert counters["missed"] == 1
    assert counters["capacity_capped"] == 1
    assert trades[0]["entry_cost_usd"] == pytest.approx(600.0)


def test_sell_without_a_position_is_a_counted_missed_close() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    prepared = _prepared(
        [
            _event(wallet=wallet, side="SELL", condition="never-held", timestamp=signal_ts, cost=10.0),
            _event(wallet=wallet, side="SELL", condition="never-held", timestamp=signal_ts + 1, cost=10.0),
        ]
    )
    index = model.SellIndex(prepared)
    key = (wallet, int(prepared["token_id"][0]))
    assert index.missed_close_count(set()) == 2
    assert index.missed_close_count(set(), {key}) == 2
    assert index.missed_close_count({key}, {key}) == 0
    assert index.missed_close_count(set(), set()) == 0


def test_unfillable_mirrored_sell_is_recorded_and_held_to_settlement() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, cost=50_000.0, settlement=1.0),
            _event(wallet=OTHER, timestamp=signal_ts + 1, price=0.5, cost=2_000.0),
            _event(wallet=wallet, side="SELL", timestamp=signal_ts + 100, price=0.8, cost=2_000.0),
        ]
    )
    assert counters["filled"] == 1
    assert counters["exit_missed"] == 1
    assert trades[0]["exit_kind"] == "settlement"


def test_book_reports_its_conservative_fallback() -> None:
    counters = {
        "signals": 0,
        "filled": 0,
        "missed": 0,
        "duplicate_position": 0,
        "token_cap": 0,
        "market_cap": 0,
        "total_exposure_cap": 0,
        "cash": 0,
        "unresolved": 0,
        "capacity_capped": 0,
        "partial": 0,
        "exit_missed": 0,
        "exit_partial": 0,
        "max_positions": 0,
        "below_minimum": 0,
        "missed_close": 0,
    }
    summary = model.summarise_run(
        [], counters, delay=300, profile="Book", total_slippage_usd=0.0, total_entry_cost_usd=0.0
    )
    assert summary["effective_profile"] == "Conservative"
    assert summary["fallback_reason"] == "no_book_coverage"


def test_simulation_is_deterministic() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    buys = [
        _event(wallet=wallet, condition="a", timestamp=signal_ts, cost=50_000.0),
        _event(wallet=wallet, condition="b", timestamp=signal_ts + 10, cost=50_000.0),
        _event(
            wallet=OTHER,
            condition="a",
            timestamp=signal_ts + 1,
            price=0.5,
            cost=2_000.0,
        ),
        _event(
            wallet=OTHER,
            condition="b",
            timestamp=signal_ts + 11,
            price=0.6,
            cost=2_000.0,
        ),
    ]
    first, counters = _run(buys)
    second, counters_again = _run(buys)
    assert first == second
    assert counters == counters_again


# ---------------------------------------------------------------------------
# Metrics and gate
# ---------------------------------------------------------------------------


def test_monthly_table_books_by_exit_month_and_skips_unresolved() -> None:
    rows = [
        {"exit_ts": _epoch("2025-06-01T00:00:00Z"), "net_pnl_excl_fees_usd": 100.0, "gross_pnl_usd": 110.0, "slippage_cost_usd": 10.0},
        {"exit_ts": _epoch("2025-06-02T00:00:00Z"), "net_pnl_excl_fees_usd": -30.0, "gross_pnl_usd": -20.0, "slippage_cost_usd": 10.0},
        {"exit_ts": _epoch("2025-07-01T00:00:00Z"), "net_pnl_excl_fees_usd": None, "gross_pnl_usd": None, "slippage_cost_usd": None},
    ]
    monthly = model.monthly_table(rows)
    assert [row["month"] for row in monthly] == ["2025-06"]
    assert monthly[0]["trades_closed"] == 2
    assert monthly[0]["net_pnl_excl_fees_usd"] == pytest.approx(70.0)


def test_drawdown_reports_the_worst_peak_to_trough() -> None:
    rows = [
        {"exit_ts": 1, "wallet": "a", "net_pnl_excl_fees_usd": 100.0},
        {"exit_ts": 2, "wallet": "a", "net_pnl_excl_fees_usd": -250.0},
        {"exit_ts": 3, "wallet": "a", "net_pnl_excl_fees_usd": 50.0},
    ]
    dd = model.drawdown(rows)
    assert dd["max_drawdown_usd"] == pytest.approx(-250.0)
    assert dd["max_drawdown_pct_bankroll"] == pytest.approx(-0.0025)


def test_gate_labels() -> None:
    base = {
        "net_pnl_excl_fees_usd": 100.0,
        "capacity_capped_fraction": 0.1,
        "top_wallet_abs_share": 0.2,
        "top_month_abs_share": 0.2,
        "filled_signals": 40,
        "monthly": [{"month": f"2025-{month:02d}"} for month in range(1, 7)],
    }
    stress = {**base, "net_pnl_excl_fees_usd": 50.0}
    assert model.gate_for(conservative=base, stress=stress)["result"] == "feasible_under_assumptions"
    assert (
        model.gate_for(conservative={**base, "net_pnl_excl_fees_usd": -1.0}, stress=stress)["result"]
        == "not_feasible_under_assumptions"
    )
    assert (
        model.gate_for(conservative={**base, "filled_signals": 1}, stress=stress)["result"]
        == "inconclusive_insufficient_signals"
    )
    assert (
        model.gate_for(conservative={**base, "capacity_capped_fraction": 0.9}, stress=stress)["result"]
        == "inconclusive"
    )


# ---------------------------------------------------------------------------
# Frozen registration
# ---------------------------------------------------------------------------


def test_preregistration_schema_and_hash(script) -> None:
    path = Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
    spec, digest = script.load_preregistration(path)
    assert spec["schema"] == "copy_trade_feasibility_preregistration_v1"
    assert spec["id"] == "copy-trade-feasibility-2026-12-03-v2"
    assert spec["data"]["event_frame_expected_row_count"] == 15_582_910
    assert tuple(spec["cohorts"]["B"]["wallets"]) == model.COHORT_B_WALLETS
    assert len(digest) == 64


def test_note_carries_exactly_one_canonical_hash(script) -> None:
    path = Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
    _spec, digest = script.load_preregistration(path)
    note = (
        Path(config.ROOT) / "docs" / "COPY_TRADE_FEASIBILITY_PREREGISTRATION_V2_2026-12-03.md"
    ).read_text(encoding="utf-8")
    hashes = HASH_PATTERN.findall(note)
    assert hashes == [f"sha256:{digest}"]
    assert note.count("sha256:") == 1


def test_registration_has_no_verdict_shaped_keys(script) -> None:
    path = Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
    spec, _digest = script.load_preregistration(path)

    def keys(value: Any):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from keys(item)

    offending = sorted({key for key in keys(spec) if key.lower() in FORBIDDEN_KEYS})
    assert offending == []


# ---------------------------------------------------------------------------
# Data-version gates
# ---------------------------------------------------------------------------


def _version_fixture(tmp_path: Path, script):
    event = tmp_path / "events.parquet"
    pl.DataFrame({"x": [1]}).write_parquet(event)
    sidecar = event.with_name("events.meta.json")
    tape = tmp_path / "tape.parquet"
    pl.DataFrame({"x": [1, 2]}).write_parquet(tape)
    membership = tmp_path / "membership.json"
    membership.write_text(json.dumps({"data_version": "sha256:m"}), encoding="utf-8")
    panel = tmp_path / "panel.parquet"
    pl.DataFrame({"data_version": ["sha256:m"]}).write_parquet(panel)
    settlement = tmp_path / "settlement.parquet"
    settlement.write_bytes(b"x")
    base, _ = script.load_preregistration(
        Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
    )
    spec = copy.deepcopy(base)
    spec["data"]["event_frame_expected_data_version"] = "sha256:new"
    spec["data"]["event_frame_expected_row_count"] = 4
    spec["data"]["membership_artifact_data_version"] = "sha256:m"
    spec["data"]["panel_data_version"] = "sha256:m"
    return event, sidecar, tape, membership, panel, settlement, spec


def test_version_gate_accepts_matching_versions(tmp_path, script, monkeypatch) -> None:
    event, sidecar, tape, membership, panel, settlement, spec = _version_fixture(tmp_path, script)
    sidecar.write_text(json.dumps({"data_version": "sha256:new", "row_count": 4}), encoding="utf-8")
    monkeypatch.setattr(script, "factor_data_version", lambda: "sha256:new")
    monkeypatch.setattr(script.config, "SETTLEMENT_PATH", str(settlement))
    data = script.validate_versions(
        spec=spec,
        event_frame=event,
        membership_path=membership,
        panel_path=panel,
        tape_path=tape,
    )
    assert data["event_frame_row_count"] == 4
    assert data["membership_panel_match"] is True


def test_version_gate_rejects_a_stale_sidecar(tmp_path, script, monkeypatch) -> None:
    event, sidecar, tape, membership, panel, settlement, spec = _version_fixture(tmp_path, script)
    sidecar.write_text(json.dumps({"data_version": "sha256:old", "row_count": 4}), encoding="utf-8")
    monkeypatch.setattr(script, "factor_data_version", lambda: "sha256:new")
    monkeypatch.setattr(script.config, "SETTLEMENT_PATH", str(settlement))
    with pytest.raises(ValueError, match="stale"):
        script.validate_versions(
            spec=spec,
            event_frame=event,
            membership_path=membership,
            panel_path=panel,
            tape_path=tape,
        )


def test_version_gate_rejects_a_foreign_panel(tmp_path, script, monkeypatch) -> None:
    event, sidecar, tape, membership, panel, settlement, spec = _version_fixture(tmp_path, script)
    sidecar.write_text(json.dumps({"data_version": "sha256:new", "row_count": 4}), encoding="utf-8")
    pl.DataFrame({"data_version": ["sha256:other"]}).write_parquet(panel)
    monkeypatch.setattr(script, "factor_data_version", lambda: "sha256:new")
    monkeypatch.setattr(script.config, "SETTLEMENT_PATH", str(settlement))
    with pytest.raises(ValueError, match="panel data_version"):
        script.validate_versions(
            spec=spec,
            event_frame=event,
            membership_path=membership,
            panel_path=panel,
            tape_path=tape,
        )


def test_version_gate_rejects_missing_settlement(tmp_path, script, monkeypatch) -> None:
    event, sidecar, tape, membership, panel, settlement, spec = _version_fixture(tmp_path, script)
    sidecar.write_text(json.dumps({"data_version": "sha256:new", "row_count": 4}), encoding="utf-8")
    settlement.unlink()
    monkeypatch.setattr(script, "factor_data_version", lambda: "sha256:new")
    monkeypatch.setattr(script.config, "SETTLEMENT_PATH", str(settlement))
    with pytest.raises(ValueError, match="settlement dataset is missing"):
        script.validate_versions(
            spec=spec,
            event_frame=event,
            membership_path=membership,
            panel_path=panel,
            tape_path=tape,
        )


def test_load_events_counts_unusable_prints(tmp_path, script) -> None:
    wallet = model.COHORT_B_WALLETS[0]
    timestamp = _epoch("2025-06-01T12:00:00Z")
    frame = _frame(
        [
            _event(wallet=OTHER, condition="c1", timestamp=timestamp, cost=100.0),
            _event(wallet=OTHER, condition="c1", timestamp=timestamp + 1, price=0.0, cost=100.0),
            _event(wallet=wallet, condition="c1", side="SELL", timestamp=timestamp + 2, cost=50.0),
            _event(wallet=wallet, condition="c1", side="SELL", token="MAYBE", timestamp=timestamp + 3, cost=50.0),
        ]
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)
    buys, sells, conditions, unusable_buys, unusable_sells = script.load_events(
        event_frame=path, wallets=[wallet]
    )
    assert buys.height == 1
    assert sells.height == 1
    assert conditions == 1
    assert unusable_buys == 1
    assert unusable_sells == 1


def _single_scan_fixture(tmp_path) -> tuple[Path, str]:
    wallet = model.COHORT_B_WALLETS[0]
    timestamp = _epoch("2025-06-01T12:00:00Z")
    frame = _frame(
        [
            _event(wallet=OTHER, condition="c1", timestamp=timestamp, cost=100.0),
            _event(wallet=OTHER, condition="c1", timestamp=timestamp + 1, price=0.0, cost=100.0),
            _event(wallet=wallet, condition="c1", timestamp=timestamp + 2, cost=40.0),
            _event(wallet=wallet, condition="c1", side="SELL", timestamp=timestamp + 3, cost=50.0),
            _event(wallet=OTHER, condition="c2", side="SELL", timestamp=timestamp + 4, cost=60.0),
            _event(wallet=wallet, condition="c1", side="SELL", token="MAYBE", timestamp=timestamp + 5, cost=50.0),
            _event(wallet=wallet, condition="c3", timestamp=timestamp + 6, cost=30.0),
        ]
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)
    return path, wallet


def test_load_events_scans_the_parquet_once(tmp_path, script, monkeypatch) -> None:
    path, wallet = _single_scan_fixture(tmp_path)
    real_scan = pl.scan_parquet
    calls: list[Any] = []

    def counting_scan(*args, **kwargs):
        calls.append(args[0] if args else kwargs.get("source"))
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(pl, "scan_parquet", counting_scan)
    script.load_events(event_frame=path, wallets=[wallet])
    assert calls == [path]


def test_load_events_single_scan_matches_two_scan_reference(tmp_path, script) -> None:
    path, wallet = _single_scan_fixture(tmp_path)
    buys, sells, conditions, unusable_buys, unusable_sells = script.load_events(
        event_frame=path, wallets=[wallet]
    )

    columns = list(model.EVENT_COLUMNS)
    raw_buys = (
        pl.scan_parquet(path)
        .select(columns)
        .filter(pl.col("side") == "BUY")
        .collect()
    )
    raw_sells = (
        pl.scan_parquet(path)
        .select(columns)
        .filter((pl.col("side") == "SELL") & pl.col("wallet").is_in([wallet]))
        .collect()
    )
    reference_conditions = sorted(
        set(raw_buys["condition_id"].to_list())
        | set(raw_sells["condition_id"].to_list())
    )
    reference_buys = model.add_token_ids(
        model.prepare_events(raw_buys), condition_ids=reference_conditions
    )
    reference_sells = model.add_token_ids(
        model.prepare_events(raw_sells), condition_ids=reference_conditions
    )

    assert buys.equals(reference_buys)
    assert sells.equals(reference_sells)
    assert conditions == len(reference_conditions)
    assert unusable_buys == raw_buys.height - reference_buys.height
    assert unusable_sells == raw_sells.height - reference_sells.height


# ---------------------------------------------------------------------------
# Prepared-frame cache
# ---------------------------------------------------------------------------


def _counting_scan(monkeypatch) -> list[Any]:
    real_scan = pl.scan_parquet
    calls: list[Any] = []

    def counting_scan(*args, **kwargs):
        calls.append(args[0] if args else kwargs.get("source"))
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(pl, "scan_parquet", counting_scan)
    return calls


def _entry_dirs(root: Path) -> list[Path]:
    return sorted(path for path in root.glob("*/*") if path.is_dir())


def test_load_events_second_call_hits_the_cache(tmp_path, script, monkeypatch) -> None:
    path, wallet = _single_scan_fixture(tmp_path)
    calls = _counting_scan(monkeypatch)

    first = script.load_events(event_frame=path, wallets=[wallet])
    second = script.load_events(event_frame=path, wallets=[wallet])

    assert calls == [path]
    assert first[0].equals(second[0])
    assert first[1].equals(second[1])
    assert first[2:] == second[2:]


def test_load_events_cache_key_follows_wallets_and_file(tmp_path, script, monkeypatch) -> None:
    path, wallet = _single_scan_fixture(tmp_path)
    other = model.COHORT_B_WALLETS[1]
    root = Path(os.environ["HTF_COPY_TRADE_CACHE_ROOT"])
    calls = _counting_scan(monkeypatch)

    script.load_events(event_frame=path, wallets=[wallet])
    assert len(calls) == 1
    assert len(_entry_dirs(root)) == 1

    script.load_events(event_frame=path, wallets=[wallet])
    assert len(calls) == 1
    assert len(_entry_dirs(root)) == 1

    script.load_events(event_frame=path, wallets=[other])
    assert len(calls) == 2
    assert len(_entry_dirs(root)) == 2

    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    script.load_events(event_frame=path, wallets=[wallet])
    assert len(calls) == 3
    assert len(_entry_dirs(root)) == 3


def test_load_events_cache_disabled_by_env(tmp_path, script, monkeypatch) -> None:
    path, wallet = _single_scan_fixture(tmp_path)
    root = Path(os.environ["HTF_COPY_TRADE_CACHE_ROOT"])
    monkeypatch.setenv("HTF_COPY_TRADE_CACHE", "OFF")
    calls = _counting_scan(monkeypatch)

    script.load_events(event_frame=path, wallets=[wallet])
    script.load_events(event_frame=path, wallets=[wallet])

    assert len(calls) == 2
    assert list(root.glob("*/*")) == []


def test_load_events_survives_a_corrupt_entry(tmp_path, script, monkeypatch) -> None:
    path, wallet = _single_scan_fixture(tmp_path)
    root = Path(os.environ["HTF_COPY_TRADE_CACHE_ROOT"])
    calls = _counting_scan(monkeypatch)

    reference = script.load_events(event_frame=path, wallets=[wallet])
    entries = _entry_dirs(root)
    assert len(entries) == 1
    meta = entries[0] / "meta.json"
    meta.write_text('{"schema": "copy_trade_prepared', encoding="utf-8")

    result = script.load_events(event_frame=path, wallets=[wallet])

    assert len(calls) == 2
    assert result[0].equals(reference[0])
    assert result[1].equals(reference[1])
    assert result[2:] == reference[2:]
    assert json.loads(meta.read_text(encoding="utf-8"))["schema"] == "copy_trade_prepared_cache_v1"
    assert len(_entry_dirs(root)) == 1


def test_load_events_survives_an_unwritable_cache_root(tmp_path, script, monkeypatch) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("HTF_COPY_TRADE_CACHE_ROOT", str(blocker / "cache"))
    path, wallet = _single_scan_fixture(tmp_path)
    expected = script._compute_events(event_frame=path, wallets=[wallet])
    calls = _counting_scan(monkeypatch)

    result = script.load_events(event_frame=path, wallets=[wallet])

    assert len(calls) == 1
    assert result[0].equals(expected[0])
    assert result[1].equals(expected[1])
    assert result[2:] == expected[2:]


def test_load_events_cache_miss_still_validates(tmp_path, script, monkeypatch) -> None:
    timestamp = _epoch("2025-06-01T12:00:00Z")
    frame = _frame(
        [_event(wallet=OTHER, side="SELL", condition="c1", timestamp=timestamp, cost=10.0)]
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)
    _counting_scan(monkeypatch)

    with pytest.raises(ValueError, match="no BUY rows"):
        script.load_events(event_frame=path, wallets=[model.COHORT_B_WALLETS[0]])
