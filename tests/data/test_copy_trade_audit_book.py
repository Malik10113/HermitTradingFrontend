"""Book fallbacks are counted per priced fill, not asserted by the summary.

Every fixture here is a synthetic trade dict.  No test reads the tape, the
sibling repository or anything under ``var/``.
"""

from __future__ import annotations

from typing import Any

from backend.data.copy_trade import model

EXIT_TS = 1_700_000_000


def _trade(index: int, *, exit_kind: str = "sell") -> dict[str, Any]:
    return {
        "wallet": "0x" + "aa" * 20,
        "trade_index": index,
        "exit_ts": EXIT_TS + index,
        "raw_entry": 0.40,
        "shares": 100.0,
        "exit_kind": exit_kind,
        "raw_exit": 0.60,
    }


def _summary(trades: list[dict[str, Any]], profile: str) -> dict[str, Any]:
    rows, slip, entry = model.apply_profile(trades, profile)
    counters = {"signals": len(trades), "filled": len(rows)}
    return model.summarise_run(
        rows,
        counters,
        delay=None,
        profile=profile,
        total_slippage_usd=slip,
        total_entry_cost_usd=entry,
    )


def test_book_run_counts_every_priced_fill_as_a_fallback() -> None:
    trades = [_trade(0), _trade(1), _trade(2, exit_kind="unresolved")]

    summary = _summary(trades, "Book")

    assert summary["fallback_rate"] == 1.0
    assert summary["effective_profile"] == "Conservative"
    assert summary["fallback_reason"] == "no_book_coverage"
    assert summary["book_coverage_window"] is None
    assert summary["trades_closed"] == 2


def test_book_rows_carry_the_fallback_execution_source() -> None:
    rows, _slip, _entry = model.apply_profile([_trade(0)], "Book")

    assert [row["execution_source"] for row in rows] == ["conservative_fallback"]


def test_conservative_run_counts_no_fallbacks() -> None:
    trades = [_trade(0), _trade(1)]

    summary = _summary(trades, "Conservative")

    assert summary["fallback_rate"] == 0.0
    assert summary["effective_profile"] == "Conservative"
    assert summary["fallback_reason"] is None
    assert summary["book_coverage_window"] is None


def test_zero_priced_fills_give_not_available_not_zero() -> None:
    book = _summary([], "Book")
    conservative = _summary([], "Conservative")

    assert book["fallback_rate"] is None
    assert book["effective_profile"] == "Conservative"
    assert book["fallback_reason"] == "no_book_coverage"
    assert conservative["fallback_rate"] is None
    assert conservative["effective_profile"] == "Conservative"


def test_rows_without_an_execution_source_are_not_counted() -> None:
    row = {"net_pnl_excl_fees_usd": 1.0, "gross_pnl_usd": 1.0, "slippage_cost_usd": 0.0, "exit_ts": EXIT_TS, "wallet": "0x1"}

    summary = model.summarise_run(
        [row],
        {"signals": 1, "filled": 1},
        delay=None,
        profile="Book",
        total_slippage_usd=0.0,
        total_entry_cost_usd=0.0,
    )

    assert summary["fallback_rate"] is None
    assert summary["effective_profile"] == "Conservative"
