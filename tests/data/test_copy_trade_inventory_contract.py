"""Frozen contracts for the Stage 2 wallet-inventory study (skeleton smoke test).

Pins the public names, dataclass fields and signatures shared by the inventory
module, the registration and the diagnostic runner.  Behaviour lives in the
per-module tests; this file stays import-only and data-free.
"""

from __future__ import annotations

import inspect

from backend.data.copy_trade import inventory


def test_constants_and_names() -> None:
    assert inventory.SHARE_EPSILON == 1e-9
    assert inventory.TOKEN_SIDES == ("YES", "NO")
    assert set(inventory.ACTIONS) == {
        "open_long",
        "add_long",
        "reduce_long",
        "close_long",
        "unwind_hedge",
        "hedge_long",
        "add_short",
        "reduce_short",
        "close_short",
        "open_short",
        "unmatched_sell",
    }
    assert inventory.BEHAVIOURS == (
        "reversed",
        "closed",
        "reduced",
        "hedged",
        "added",
        "no_action",
    )


def test_event_and_state_fields() -> None:
    event = inventory.InventoryEvent(
        wallet="w",
        condition_id="c",
        token_symbol="YES",
        side="BUY",
        timestamp=10,
        log_index=0,
        tx_fingerprint="0x1",
        shares=100.0,
        price=0.4,
        cost_usd=40.0,
    )
    assert event.shares == 100.0

    state = inventory.InventoryState(
        wallet="w",
        condition_id="c",
        yes_shares=100.0,
        no_shares=0.0,
        yes_avg_cost=0.4,
        no_avg_cost=None,
        net_shares=100.0,
        gross_shares=100.0,
        hedge_ratio=None,
        realized_pnl_usd=0.0,
        trade_count=1,
        last_ts=10,
        unmatched_sell_shares=0.0,
    )
    assert state.net_shares == 100.0

    assert list(inventory.InventoryBook.__dataclass_fields__) == [
        "wallet",
        "condition_id",
        "yes_shares",
        "no_shares",
        "yes_avg_cost",
        "no_avg_cost",
        "realized_pnl_usd",
        "trade_count",
        "last_ts",
        "unmatched_sell_shares",
    ]
    assert list(inventory.InventoryChange.__dataclass_fields__) == [
        "event",
        "action",
        "yes_shares",
        "no_shares",
        "net_shares",
        "realized_pnl_usd",
        "unmatched_sell_shares",
    ]
    assert list(inventory.WalletBehaviour.__dataclass_fields__) == [
        "signal_ts",
        "window_end",
        "side",
        "same_side_at_signal",
        "same_side_added",
        "same_side_sold",
        "complement_bought",
        "complement_sold",
        "reduction_fraction",
        "first_reduction_ts",
        "first_reduction_fraction",
        "closed",
        "reduced",
        "added",
        "hedged",
        "reversed",
        "primary",
        "event_count",
    ]


def test_signatures() -> None:
    apply_params = list(inspect.signature(inventory.InventoryBook.apply).parameters)
    assert apply_params == ["self", "event", "spec"]
    assert list(inspect.signature(inventory.InventoryBook.snapshot).parameters) == [
        "self"
    ]
    assert list(inspect.signature(inventory.event_from_row).parameters) == ["row"]
    assert list(inspect.signature(inventory.behaviour_after).parameters) == [
        "signal_side",
        "at_signal",
        "signal_ts",
        "events",
        "window_end",
        "spec",
    ]
