"""Price-band / 0-30 second copy study: pure model, selection and registration."""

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
from backend.data.copy_trade import bands, model

HASH_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
OTHER = "0x" + "22" * 20
PROFILES = ("Frictionless", "Conservative", "Stress")


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_price_band.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_price_band", path)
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
        "resolved_ts": None,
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
    rows: list[dict[str, Any]], *, delay: int = 0, band: float | None = None
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    combined = list(rows)
    buys = _prepared([row for row in combined if row["side"] == "BUY"])
    sells = _prepared([row for row in combined if row["side"] == "SELL"])
    signals = model.build_cohort_b_signals(buys)
    result = model.simulate_fills(
        signals,
        prints=model.PrintIndex(buys),
        sells=model.SellIndex(sells),
        delay=delay,
        price_band=band,
    )
    counters = result.pop()["__counters__"] if result else {
        "filled": 0,
        "missed": 0,
        "exit_missed": 0,
    }
    return result, counters


# ---------------------------------------------------------------------------
# Price-band filtering
# ---------------------------------------------------------------------------


def test_band_delays_exclude_one_minute() -> None:
    assert model.BAND_DELAYS == (0, 1, 5, 10, 15, 20, 30)
    assert 60 not in model.BAND_DELAYS
    assert model.BAND_DELAY_LABELS[30] == "30s"


def test_entry_skips_out_of_band_print_and_takes_the_next_in_band_one() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, price=0.5, cost=100_000.0),
            _event(wallet=OTHER, timestamp=signal_ts + 1, price=0.60, cost=2_000.0),
            _event(wallet=OTHER, timestamp=signal_ts + 2, price=0.505, cost=2_000.0),
        ],
        band=0.01,
    )
    assert counters["filled"] == 1
    assert trades[0]["raw_entry"] == pytest.approx(0.505)


def test_entry_with_no_in_band_print_is_a_miss() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, price=0.5, cost=100_000.0),
            _event(wallet=OTHER, timestamp=signal_ts + 1, price=0.60, cost=2_000.0),
        ],
        band=0.01,
    )
    assert trades == []
    assert counters["missed"] == 1


def test_exit_skips_out_of_band_print_and_takes_the_next_in_band_one() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    sell_ts = signal_ts + 100
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, price=0.5, cost=100_000.0),
            _event(wallet=OTHER, timestamp=signal_ts + 1, price=0.5, cost=2_000.0),
            _event(wallet=wallet, side="SELL", timestamp=sell_ts, price=0.7, cost=2_000.0),
            _event(wallet=OTHER, timestamp=sell_ts + 1, price=0.8, cost=2_000.0),
            _event(wallet=OTHER, timestamp=sell_ts + 2, price=0.71, cost=2_000.0),
        ],
        band=0.02,
    )
    assert counters["filled"] == 1
    assert trades[0]["exit_kind"] == "sell"
    assert trades[0]["raw_exit"] == pytest.approx(0.71)


def test_exit_with_no_in_band_print_holds_to_settlement() -> None:
    wallet = model.COHORT_B_WALLETS[0]
    signal_ts = _epoch("2025-06-01T12:00:00Z")
    sell_ts = signal_ts + 100
    trades, counters = _run(
        [
            _event(wallet=wallet, timestamp=signal_ts, price=0.5, cost=100_000.0),
            _event(wallet=OTHER, timestamp=signal_ts + 1, price=0.5, cost=2_000.0),
            _event(wallet=wallet, side="SELL", timestamp=sell_ts, price=0.7, cost=2_000.0),
            _event(wallet=OTHER, timestamp=sell_ts + 1, price=0.8, cost=2_000.0),
        ],
        band=0.02,
    )
    assert counters["filled"] == 1
    assert counters["exit_missed"] == 1
    assert trades[0]["exit_kind"] == "settlement"


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _monthly(net: dict[str, dict[float | None, float]], count: int = 20):
    trades = {month: {band: count for band in values} for month, values in net.items()}
    return net, trades


def test_rolling_1m_uses_only_the_previous_month() -> None:
    net, trades = _monthly(
        {
            "2025-01": {None: 100.0, 0.01: 200.0},
            "2025-02": {None: 500.0, 0.01: -100.0},
            "2025-03": {None: -50.0, 0.01: 10.0},
        }
    )
    selection, path = bands.select_bands(net, trades, mode="rolling_1m")
    assert selection["2025-02"] == 0.01
    assert selection["2025-03"] is None
    assert path[1]["history"] == "2025-01"


def test_expanding_uses_all_prior_months() -> None:
    net, trades = _monthly(
        {
            "2025-01": {None: 100.0, 0.01: 200.0},
            "2025-02": {None: 500.0, 0.01: -100.0},
            "2025-03": {None: -50.0, 0.01: 10.0},
        }
    )
    selection, _path = bands.select_bands(net, trades, mode="expanding")
    assert selection["2025-02"] == 0.01
    assert selection["2025-03"] is None  # cumulative: none 600, 0.01 100


def test_full_sample_picks_one_band_for_every_month() -> None:
    net, trades = _monthly(
        {
            "2025-01": {None: 100.0, 0.01: 200.0},
            "2025-02": {None: 50.0, 0.01: 100.0},
            "2025-03": {None: -10.0, 0.01: 20.0},
        }
    )
    selection, _path = bands.select_bands(net, trades, mode="full_sample")
    assert set(selection.values()) == {0.01}


def test_selection_falls_back_to_no_filter_below_min_trades() -> None:
    net, trades = _monthly({"2025-01": {0.01: 100.0}, "2025-02": {0.01: 50.0}}, count=3)
    selection, _path = bands.select_bands(net, trades, mode="rolling_1m", min_trades=10)
    assert selection["2025-02"] is None


def test_summarise_selected_stitches_months_and_counts_bands() -> None:
    rows = {
        "2025-01": {None: [{"net_pnl_excl_fees_usd": 50.0, "gross_pnl_usd": 55.0, "slippage_cost_usd": 5.0, "entry_cost_usd_profiled": 100.0, "exit_ts": 1, "wallet": "a"}]},
        "2025-02": {0.01: [{"net_pnl_excl_fees_usd": -20.0, "gross_pnl_usd": -15.0, "slippage_cost_usd": 5.0, "entry_cost_usd_profiled": 100.0, "exit_ts": 2, "wallet": "b"}]},
    }
    summary = bands.summarise_selected(
        rows, {"2025-01": None, "2025-02": 0.01}, mode="rolling_1m", profile="Conservative"
    )
    assert summary["net_pnl_excl_fees_usd"] == pytest.approx(30.0)
    assert summary["trades_selected"] == 2
    assert summary["band_counts"] == {"none": 1, "0.0100": 1}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registration_hash_and_note(script) -> None:
    path = Path(config.ROOT) / "docs" / "copy_trade_price_band_preregistration_2026-12-04.json"
    spec, digest = script.load_preregistration(path)
    assert spec["schema"] == "copy_trade_price_band_preregistration_v1"
    assert spec["id"] == "copy-trade-price-band-2026-12-04"
    assert tuple(spec["delays"]["ladder_seconds"]) == model.BAND_DELAYS
    assert tuple(spec["price_band"]["thresholds"]) == model.PRICE_BANDS
    note = (
        Path(config.ROOT) / "docs" / "COPY_TRADE_PRICE_BAND_PREREGISTRATION_2026-12-04.md"
    ).read_text(encoding="utf-8")
    assert HASH_PATTERN.findall(note) == [f"sha256:{digest}"]
    assert note.count("sha256:") == 1
