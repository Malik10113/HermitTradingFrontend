"""Audit regression tests for the copy-trade event panel (copy-trade audit A14).

Synthetic, in-process frames only: no ``var/`` access, no network.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.copy_trade import panel

WALLET_A = "0x" + "aa" * 20
CONDITION = "0x" + "01" * 32

EVENT_SCHEMA = {
    "wallet": pl.String,
    "role": pl.String,
    "condition_id": pl.String,
    "league": pl.String,
    "timestamp": pl.Int64,
    "log_index": pl.Int64,
    "tx_fingerprint": pl.UInt64,
    "token_symbol": pl.String,
    "side": pl.String,
    "exec_price": pl.Float64,
    "signed_tokens": pl.Float64,
    "cost_usd": pl.Float64,
    "phase": pl.String,
    "time_to_kickoff_s": pl.Int64,
    "resolved_ts": pl.Int64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "yes_settlement": pl.Float64,
}


def _fill(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": WALLET_A,
        "role": "taker",
        "condition_id": CONDITION,
        "league": "epl",
        "timestamp": 1_700_000_000,
        "log_index": 0,
        "tx_fingerprint": 1,
        "token_symbol": "YES",
        "side": "BUY",
        "exec_price": 0.40,
        "signed_tokens": None,
        "cost_usd": 10.0,
        "phase": "pre_match",
        "time_to_kickoff_s": 3600,
        "resolved_ts": 1_700_100_000,
        "token_settlement": 1.0,
        "settlement_known": True,
        "yes_settlement": 1.0,
    }
    row.update(overrides)
    return row


def _events(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        {name: [row[name] for row in rows] for name in panel.EVENT_COLUMNS},
        schema=EVENT_SCHEMA,
        strict=True,
    )


def _state_at(built: pl.DataFrame, timestamp: int) -> dict[str, Any]:
    matched = built.filter(pl.col("timestamp") == timestamp)
    assert matched.height == 1
    return matched.row(0, named=True)


def test_wallet_state_ignores_an_exact_duplicate_source_row():
    # Three distinct BUY fills by one wallet. The 1020 s fill's 60 s window
    # holds the 1000 s and 1010 s fills; a duplicated 1010 s row must not
    # inflate its flow or count.
    first = _fill(timestamp=1_000, log_index=0, tx_fingerprint=1, cost_usd=10.0)
    second = _fill(timestamp=1_010, log_index=1, tx_fingerprint=2, cost_usd=5.0)
    third = _fill(timestamp=1_020, log_index=2, tx_fingerprint=3, cost_usd=3.0)
    kwargs = {"wallets": [WALLET_A], "condition_ids": [CONDITION]}

    clean = panel.build_panel(_events([first, second, third]), **kwargs)
    duplicated = panel.build_panel(_events([first, second, second, third]), **kwargs)

    clean_row = _state_at(clean, 1_020)
    dup_row = _state_at(duplicated, 1_020)
    assert clean_row["flow_60s_usd"] == 15.0
    assert clean_row["fills_60s"] == 2
    assert dup_row["flow_60s_usd"] == clean_row["flow_60s_usd"]
    assert dup_row["fills_60s"] == clean_row["fills_60s"]


def test_unmapped_condition_on_a_non_cohort_buy_is_refused_not_kept():
    # WALLET_B is outside the cohort, but its BUY row still feeds wallet state.
    # A null condition maps to code -1; the cohort path raises on that, and the
    # wallet-state path must apply the same rule instead of keeping token_id -1.
    wallet_b = "0x" + "bb" * 20
    cohort_fill = _fill(timestamp=1_000, log_index=0, tx_fingerprint=1)
    stray = _fill(
        wallet=wallet_b, timestamp=1_010, log_index=1, tx_fingerprint=2, condition_id=None
    )
    events = _events([cohort_fill, stray])
    kwargs = {"wallets": [WALLET_A], "condition_ids": [CONDITION]}

    try:
        panel.build_panel(events, **kwargs)
    except ValueError as exc:
        assert "outside the token mapping" in str(exc)
    else:
        raise AssertionError("expected the unmapped non-cohort BUY to be refused")

    # Without the stray row the same cohort still builds.
    built = panel.build_panel(_events([cohort_fill]), **kwargs)
    assert built.height == 1
