"""Copy-trade feasibility simulation: pure-model tests and frozen registration.

Every frame is synthetic.  No test reads the tape, the panel, the event cache or
the sibling data repository.
"""

from __future__ import annotations

import importlib.util
import json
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
    path = Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_2026-12-03.json"
    spec, digest = script.load_preregistration(path)
    assert spec["schema"] == "copy_trade_feasibility_preregistration_v1"
    assert spec["id"] == "copy-trade-feasibility-2026-12-03"
    assert spec["data"]["event_frame_expected_row_count"] == 15_582_910
    assert tuple(spec["cohorts"]["B"]["wallets"]) == model.COHORT_B_WALLETS
    assert len(digest) == 64


def test_note_carries_exactly_one_canonical_hash(script) -> None:
    path = Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_2026-12-03.json"
    _spec, digest = script.load_preregistration(path)
    note = (
        Path(config.ROOT) / "docs" / "COPY_TRADE_FEASIBILITY_PREREGISTRATION_2026-12-03.md"
    ).read_text(encoding="utf-8")
    hashes = HASH_PATTERN.findall(note)
    assert hashes == [f"sha256:{digest}"]
    assert note.count("sha256:") == 1


def test_registration_has_no_verdict_shaped_keys(script) -> None:
    path = Path(config.ROOT) / "docs" / "copy_trade_feasibility_preregistration_2026-12-03.json"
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
