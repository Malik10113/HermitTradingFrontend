"""Synthetic tests for the Stage 2 wallet-inventory state machine.

Offline and data-free: every event is constructed here.  The study's accounting
rules are pinned, including the note's sequence where a complement purchase is a
hedge rather than an exit.
"""

from __future__ import annotations

import math

import pytest

from backend.data.copy_trade.inventory import (
    ACTIONS,
    BEHAVIOURS,
    SHARE_EPSILON,
    InventoryBook,
    InventoryEvent,
    InventoryState,
    behaviour_after,
    event_from_row,
    signal_side_holdings,
)

WALLET = "0x" + "ab" * 20
CONDITION = "0x" + "cd" * 20
SIGNAL = 1_000
WINDOW_END = 4_600


def make_event(
    *,
    side: str = "BUY",
    token: str = "YES",
    ts: int = 0,
    shares: float = 1.0,
    price: float = 0.5,
    wallet: str = WALLET,
    condition: str = CONDITION,
    log_index: int = 0,
    fingerprint: str = "0xdead",
) -> InventoryEvent:
    return InventoryEvent(
        wallet=wallet,
        condition_id=condition,
        token_symbol=token,
        side=side,
        timestamp=ts,
        log_index=log_index,
        tx_fingerprint=fingerprint,
        shares=shares,
        price=price,
        cost_usd=shares * price,
    )


def new_book() -> InventoryBook:
    return InventoryBook(wallet=WALLET, condition_id=CONDITION)


def apply(
    book: InventoryBook,
    *,
    side: str = "BUY",
    token: str = "YES",
    ts: int = 0,
    shares: float = 1.0,
    price: float = 0.5,
):
    return book.apply(
        make_event(side=side, token=token, ts=ts, shares=shares, price=price)
    )


def state_with(*, yes: float = 0.0, no: float = 0.0) -> InventoryState:
    book = new_book()
    book.yes_shares = yes
    book.no_shares = no
    book.yes_avg_cost = 0.5 if yes > 0 else None
    book.no_avg_cost = 0.5 if no > 0 else None
    return book.snapshot()


# --- the note's sequence -----------------------------------------------------


def test_note_sequence_hedges_instead_of_exiting() -> None:
    book = new_book()
    assert apply(book, shares=100, price=0.40, ts=1).action == "open_long"
    assert apply(book, shares=50, price=0.46, ts=2).action == "add_long"

    hedge = apply(book, side="BUY", token="NO", shares=100, price=0.55, ts=3)
    assert hedge.action == "hedge_long"
    # The NO purchase is not an exit: the 150 YES held stay in the book.
    assert hedge.yes_shares == pytest.approx(150.0)
    assert hedge.no_shares == pytest.approx(100.0)

    exit_ = apply(book, side="SELL", token="YES", shares=50, price=0.60, ts=4)
    assert exit_.action == "reduce_long"

    state = book.snapshot()
    assert state.yes_shares == pytest.approx(100.0)
    assert state.no_shares == pytest.approx(100.0)
    assert state.net_shares == pytest.approx(0.0)
    assert state.gross_shares == pytest.approx(200.0)
    assert state.hedge_ratio == pytest.approx(1.0)
    # YES average: (100*0.40 + 50*0.46) / 150 = 0.42; 50 sold at 0.60.
    assert state.yes_avg_cost == pytest.approx(0.42)
    assert state.no_avg_cost == pytest.approx(0.55)
    assert state.realized_pnl_usd == pytest.approx(50 * (0.60 - 0.42))
    assert state.trade_count == 4
    assert state.last_ts == 4


# --- average cost, realized PnL and closes ----------------------------------


def test_average_cost_and_realized_pnl_on_partial_sell() -> None:
    book = new_book()
    apply(book, shares=100, price=0.40)
    apply(book, shares=100, price=0.60)  # average 0.50
    change = apply(book, side="SELL", shares=50, price=0.70)

    assert change.action == "reduce_long"
    assert change.yes_shares == pytest.approx(150.0)
    assert change.realized_pnl_usd == pytest.approx(50 * (0.70 - 0.50))
    assert book.snapshot().yes_avg_cost == pytest.approx(0.50)


def test_full_close_resets_average_and_can_reopen() -> None:
    book = new_book()
    apply(book, shares=100, price=0.40)
    change = apply(book, side="SELL", shares=100, price=0.55)

    assert change.action == "close_long"
    state = book.snapshot()
    assert state.yes_shares == 0.0
    assert state.yes_avg_cost is None
    assert state.realized_pnl_usd == pytest.approx(100 * (0.55 - 0.40))

    reopened = apply(book, shares=10, price=0.30, ts=5)
    assert reopened.action == "open_long"
    assert book.snapshot().yes_avg_cost == pytest.approx(0.30)


def test_short_side_actions() -> None:
    book = new_book()
    assert apply(book, token="NO", shares=100, price=0.60).action == "open_short"
    assert apply(book, side="SELL", token="NO", shares=40, price=0.50).action == (
        "reduce_short"
    )
    change = apply(book, side="SELL", token="NO", shares=60, price=0.40)
    assert change.action == "close_short"
    state = book.snapshot()
    assert state.no_shares == 0.0
    assert state.no_avg_cost is None
    # 40 * (0.50-0.60) + 60 * (0.40-0.60)
    assert state.realized_pnl_usd == pytest.approx(-4.0 - 12.0)


# --- clipping and continuous sells ------------------------------------------


def test_unmatched_sell_is_counted_not_clamped_silently() -> None:
    book = new_book()
    apply(book, shares=10, price=0.50)
    change = apply(book, side="SELL", shares=15, price=0.60)

    assert change.action == "close_long"
    assert change.yes_shares == 0.0
    assert change.unmatched_sell_shares == pytest.approx(5.0)
    assert change.realized_pnl_usd == pytest.approx(10 * (0.60 - 0.50))
    assert book.snapshot().yes_shares == 0.0


def test_sell_with_no_holding_is_unmatched_only() -> None:
    book = new_book()
    change = apply(book, side="SELL", shares=7.5, price=0.30, ts=11)

    assert change.action == "unmatched_sell"
    assert change.unmatched_sell_shares == pytest.approx(7.5)
    state = book.snapshot()
    assert state.yes_shares == 0.0
    assert state.yes_avg_cost is None
    assert state.realized_pnl_usd == 0.0
    assert state.trade_count == 1
    assert state.last_ts == 11


def test_excess_after_partial_cover_is_unmatched() -> None:
    book = new_book()
    apply(book, shares=100, price=0.40)
    change = apply(book, side="SELL", shares=150, price=0.50)

    assert change.action == "close_long"
    assert change.unmatched_sell_shares == pytest.approx(50.0)
    assert change.yes_shares == 0.0


# --- hedge classification ---------------------------------------------------


def test_buy_yes_against_no_unwinds_hedge() -> None:
    book = new_book()
    apply(book, token="NO", shares=100, price=0.55)
    change = apply(book, shares=40, price=0.45)

    assert change.action == "unwind_hedge"
    assert change.yes_shares == pytest.approx(40.0)
    assert change.no_shares == pytest.approx(100.0)
    assert book.snapshot().yes_avg_cost == pytest.approx(0.45)


def test_buy_no_while_yes_held_is_always_hedge() -> None:
    book = new_book()
    apply(book, shares=100, price=0.40)
    first = apply(book, token="NO", shares=30, price=0.55)
    second = apply(book, token="NO", shares=20, price=0.60, ts=3)

    assert first.action == "hedge_long"
    assert second.action == "hedge_long"
    state = book.snapshot()
    assert state.no_shares == pytest.approx(50.0)
    assert state.no_avg_cost == pytest.approx((30 * 0.55 + 20 * 0.60) / 50)


def test_buy_yes_while_yes_held_is_add_even_with_no_held() -> None:
    book = new_book()
    apply(book, shares=100, price=0.40)
    apply(book, token="NO", shares=100, price=0.55)
    change = apply(book, shares=10, price=0.30)

    assert change.action == "add_long"
    assert change.no_shares == pytest.approx(100.0)


# --- snapshot ---------------------------------------------------------------


def test_snapshot_derived_fields() -> None:
    book = new_book()
    state = book.snapshot()
    assert state.net_shares == 0.0
    assert state.gross_shares == 0.0
    assert state.hedge_ratio is None

    book.yes_shares = 75.0
    book.no_shares = 25.0
    state = book.snapshot()
    assert state.net_shares == pytest.approx(50.0)
    assert state.gross_shares == pytest.approx(100.0)
    assert state.hedge_ratio == pytest.approx(1 / 3)


def test_every_action_name_is_reachable_and_exact() -> None:
    book = new_book()
    seen = {
        apply(book, shares=10, price=0.40).action,  # open_long
        apply(book, shares=5, price=0.50).action,  # add_long
        apply(book, side="SELL", shares=3, price=0.60).action,  # reduce_long
        apply(book, side="SELL", shares=12, price=0.60).action,  # close_long
        apply(book, token="NO", shares=10, price=0.60).action,  # open_short
        apply(book, token="NO", shares=5, price=0.50).action,  # add_short
        apply(book, side="SELL", token="NO", shares=3, price=0.40).action,
        apply(book, side="SELL", token="NO", shares=12, price=0.40).action,
        apply(book, token="NO", shares=10, price=0.60).action,  # open_short again
        apply(book, shares=5, price=0.40).action,  # unwind_hedge
        apply(book, side="SELL", token="YES", shares=5, price=0.50).action,
        apply(book, side="SELL", token="YES", shares=1, price=0.50).action,
    }

    hedged = new_book()
    apply(hedged, shares=10, price=0.40)
    seen.add(apply(hedged, token="NO", shares=5, price=0.60).action)  # hedge_long

    assert seen == set(ACTIONS)
    assert len(seen) == len(ACTIONS)


def test_deterministic_repeated_application() -> None:
    events = [
        make_event(shares=100, price=0.40, ts=1),
        make_event(token="NO", shares=40, price=0.55, ts=2),
        make_event(side="SELL", shares=25, price=0.60, ts=3),
        make_event(side="SELL", token="NO", shares=10, price=0.45, ts=4),
    ]
    first, second = new_book(), new_book()
    actions_a = [first.apply(event).action for event in events]
    actions_b = [second.apply(event).action for event in events]

    assert actions_a == actions_b
    assert first.snapshot() == second.snapshot()
    assert all(action in ACTIONS for action in actions_a)


# --- event_from_row ---------------------------------------------------------

BASE_ROW: dict[str, object] = {
    "wallet": WALLET,
    "condition_id": CONDITION,
    "token_symbol": "YES",
    "side": "BUY",
    "timestamp": 10,
    "log_index": 0,
    "tx_fingerprint": "0x1",
    "shares": 10.0,
    "price": 0.4,
    "cost_usd": 4.0,
}


def test_event_from_row_normalises_types() -> None:
    row = dict(BASE_ROW)
    row.update(
        timestamp=10.0,
        log_index="2",
        tx_fingerprint=12345,
        shares="10",
        price="0.4",
        cost_usd="4",
    )
    event = event_from_row(row)

    assert event.timestamp == 10 and isinstance(event.timestamp, int)
    assert event.log_index == 2 and isinstance(event.log_index, int)
    assert event.tx_fingerprint == "12345"
    assert event.shares == pytest.approx(10.0)
    assert event.price == pytest.approx(0.4)
    assert event.cost_usd == pytest.approx(4.0)
    assert event.wallet == WALLET
    assert event.condition_id == CONDITION
    assert event.token_symbol == "YES"
    assert event.side == "BUY"
    assert event_from_row(row) == event


INVALID_ROWS: list[tuple[str, dict[str, object]]] = [
    ("missing wallet", {**BASE_ROW, "wallet": None}),
    ("blank condition", {**BASE_ROW, "condition_id": "  "}),
    ("missing fingerprint", {**BASE_ROW, "tx_fingerprint": None}),
    ("bad token side", {**BASE_ROW, "token_symbol": "MAYBE"}),
    ("bad fill side", {**BASE_ROW, "side": "HOLD"}),
    ("missing side", {**BASE_ROW, "side": None}),
    ("zero shares", {**BASE_ROW, "shares": 0.0}),
    ("negative shares", {**BASE_ROW, "shares": -1.0}),
    ("nan shares", {**BASE_ROW, "shares": math.nan}),
    ("infinite shares", {**BASE_ROW, "shares": math.inf}),
    ("zero price", {**BASE_ROW, "price": 0.0}),
    ("unit price", {**BASE_ROW, "price": 1.0}),
    ("out-of-range price", {**BASE_ROW, "price": -0.1}),
    ("nan price", {**BASE_ROW, "price": math.nan}),
    ("nan cost", {**BASE_ROW, "cost_usd": math.nan}),
    ("infinite cost", {**BASE_ROW, "cost_usd": math.inf}),
    ("missing timestamp", {**BASE_ROW, "timestamp": None}),
    ("fractional timestamp", {**BASE_ROW, "timestamp": 1.5}),
    ("non-numeric timestamp", {**BASE_ROW, "timestamp": "soon"}),
    ("bool log index", {**BASE_ROW, "log_index": True}),
    ("missing field", {k: v for k, v in BASE_ROW.items() if k != "price"}),
]


@pytest.mark.parametrize(("label", "row"), INVALID_ROWS, ids=[c[0] for c in INVALID_ROWS])
def test_event_from_row_rejects_invalid(label: str, row: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        event_from_row(row)


# --- behaviour_after --------------------------------------------------------


def behaviour(*, at_signal: InventoryState, side: str = "YES", events=()):
    return behaviour_after(
        signal_side=side,
        at_signal=at_signal,
        signal_ts=SIGNAL,
        events=list(events),
        window_end=WINDOW_END,
    )


def test_behaviour_no_action_without_events() -> None:
    result = behaviour(at_signal=state_with(yes=100))

    assert result.event_count == 0
    assert result.primary == "no_action"
    assert result.same_side_at_signal == pytest.approx(100.0)
    assert result.same_side_added == 0.0
    assert result.same_side_sold == 0.0
    assert not any(
        (
            result.closed,
            result.reduced,
            result.added,
            result.hedged,
            result.reversed,
        )
    )


def test_behaviour_complement_sell_is_not_a_same_side_reduction() -> None:
    # A sell of the complement is not a reduction of the signal side.
    events = [make_event(side="SELL", token="NO", shares=60, ts=SIGNAL + 5)]
    result = behaviour(at_signal=state_with(yes=100, no=10), events=events)

    assert result.complement_sold == pytest.approx(60.0)
    assert result.same_side_sold == 0.0
    assert result.reduced is False
    assert result.closed is False
    assert result.primary == "no_action"
    assert result.event_count == 1


@pytest.mark.parametrize(
    ("sold", "fraction", "closed", "primary"),
    [
        (25.0, 0.25, False, "reduced"),
        (50.0, 0.50, False, "reduced"),
        (100.0, 1.0, True, "closed"),
    ],
    ids=["25pct", "50pct", "100pct"],
)
def test_behaviour_reduction_levels(
    sold: float, fraction: float, closed: bool, primary: str
) -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[make_event(side="SELL", shares=sold, ts=SIGNAL + 10)],
    )

    assert result.same_side_sold == pytest.approx(sold)
    assert result.reduction_fraction == pytest.approx(fraction)
    assert result.closed is closed
    assert result.reduced is (not closed)
    assert result.primary == primary


def test_reduction_fraction_caps_sells_of_post_signal_adds() -> None:
    # 10 held at the signal, 100 added later, 100 sold: the original position
    # can only be 100% reduced even though the raw sold quantity is larger.
    result = behaviour(
        at_signal=state_with(yes=10),
        events=[
            make_event(shares=100, ts=SIGNAL + 10),
            make_event(side="SELL", shares=100, ts=SIGNAL + 20),
        ],
    )

    assert result.same_side_added == pytest.approx(100.0)
    assert result.same_side_sold == pytest.approx(100.0)
    assert result.reduction_fraction == pytest.approx(1.0)
    assert result.closed is False
    assert result.primary == "reduced"


def test_behaviour_add_is_not_a_reduction() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[make_event(shares=40, ts=SIGNAL + 10)],
    )

    assert result.same_side_added == pytest.approx(40.0)
    assert result.added is True
    assert result.reduced is False
    assert result.primary == "added"


def test_behaviour_complement_buy_is_hedge_not_exit() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[make_event(token="NO", shares=50, ts=SIGNAL + 10)],
    )

    assert result.complement_bought == pytest.approx(50.0)
    assert result.same_side_sold == 0.0
    assert result.hedged is True
    assert result.reduced is False
    assert result.primary == "hedged"


def test_behaviour_hedge_requires_no_same_side_sale() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[
            make_event(token="NO", shares=50, ts=SIGNAL + 10),
            make_event(side="SELL", shares=10, ts=SIGNAL + 20),
        ],
    )

    assert result.hedged is False
    assert result.reduced is True
    assert result.primary == "reduced"


def test_behaviour_first_reduction_fraction() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[
            make_event(side="SELL", shares=20, ts=SIGNAL + 10),
            make_event(side="SELL", shares=30, ts=SIGNAL + 20),
        ],
    )

    assert result.first_reduction_ts == SIGNAL + 10
    assert result.first_reduction_fraction == pytest.approx(0.20)
    assert result.reduction_fraction == pytest.approx(0.50)
    assert result.reduced is True


def test_behaviour_reversal_beats_close() -> None:
    # Long 100 YES, fully sold, then 200 NO bought: net flips to short.
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[
            make_event(side="SELL", shares=100, ts=SIGNAL + 10),
            make_event(token="NO", shares=200, ts=SIGNAL + 20),
        ],
    )

    assert result.closed is True
    assert result.reversed is True
    assert result.primary == "reversed"
    assert result.complement_bought == pytest.approx(200.0)


def test_behaviour_short_side_reversal() -> None:
    # Short 100 NO (net -100); cover 100 NO and buy 200 YES.
    result = behaviour(
        at_signal=state_with(no=100),
        side="NO",
        events=[
            make_event(side="SELL", token="NO", shares=100, ts=SIGNAL + 10),
            make_event(token="YES", shares=200, ts=SIGNAL + 20),
        ],
    )

    assert result.reversed is True
    assert result.primary == "reversed"


def test_behaviour_signal_timestamp_is_excluded() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[
            make_event(side="SELL", shares=100, ts=SIGNAL),
            make_event(side="SELL", shares=100, ts=SIGNAL - 1),
        ],
    )

    assert result.event_count == 0
    assert result.same_side_sold == 0.0
    assert result.primary == "no_action"


def test_behaviour_window_end_is_inclusive_and_later_events_excluded() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[
            make_event(side="SELL", shares=30, ts=WINDOW_END),
            make_event(side="SELL", shares=30, ts=WINDOW_END + 1),
        ],
    )

    assert result.event_count == 1
    assert result.same_side_sold == pytest.approx(30.0)
    after = result.same_side_at_signal + result.same_side_added - result.same_side_sold
    assert after == pytest.approx(70.0)


def test_oversized_sell_of_small_holding_is_closed_not_reversed() -> None:
    # The book clips a sell to the held shares, so the post-window side holding
    # is flat, not -15: closing a long is not a reversal.
    result = behaviour(
        at_signal=state_with(yes=10),
        events=[make_event(side="SELL", shares=25, ts=SIGNAL + 10)],
    )

    assert result.same_side_sold == pytest.approx(25.0)
    assert result.closed is True
    assert result.reduced is False
    assert result.reversed is False
    assert result.primary == "closed"


def test_sell_without_a_signal_side_holding_is_not_reduced() -> None:
    # No same-side holding at the signal: the sell cannot reduce it.
    result = behaviour(
        at_signal=state_with(yes=0),
        events=[make_event(side="SELL", shares=5, ts=SIGNAL + 10)],
    )

    assert result.same_side_at_signal == 0.0
    assert result.same_side_sold == pytest.approx(5.0)
    assert result.reduced is False
    assert result.closed is False
    assert result.primary == "no_action"


def test_complement_buy_can_reverse_a_long_without_a_sale() -> None:
    # Long 10 YES, buy 100 NO: the net flips short even with no YES sold.
    result = behaviour(
        at_signal=state_with(yes=10),
        events=[make_event(token="NO", shares=100, ts=SIGNAL + 10)],
    )

    assert result.same_side_sold == 0.0
    assert result.complement_bought == pytest.approx(100.0)
    assert result.hedged is True
    assert result.reversed is True
    assert result.primary == "reversed"


def test_reversal_beats_close_when_net_flips_on_a_clipped_sell() -> None:
    # Long 10 YES, buy 20 NO, sell 10 YES: the side is closed and the net goes
    # short, so the documented priority keeps ``reversed``.
    result = behaviour(
        at_signal=state_with(yes=10),
        events=[
            make_event(token="NO", shares=20, ts=SIGNAL + 10),
            make_event(side="SELL", shares=10, ts=SIGNAL + 20),
        ],
    )

    assert result.closed is True
    assert result.reversed is True
    assert result.primary == "reversed"


def test_behaviour_no_denominator_means_no_fraction() -> None:
    result = behaviour(
        at_signal=state_with(yes=0),
        events=[make_event(side="SELL", shares=5, ts=SIGNAL + 10)],
    )

    assert result.same_side_at_signal == 0.0
    assert result.reduction_fraction is None
    assert result.first_reduction_fraction is None
    assert result.first_reduction_ts == SIGNAL + 10
    assert result.primary == "no_action"


def test_behaviour_side_and_primary_domains() -> None:
    result = behaviour(
        at_signal=state_with(yes=100),
        events=[make_event(side="SELL", shares=10, ts=SIGNAL + 10)],
    )
    assert result.side in ("YES", "NO")
    assert result.primary in BEHAVIOURS
    assert result.window_end == WINDOW_END
    assert result.signal_ts == SIGNAL


def test_behaviour_rejects_unknown_side() -> None:
    with pytest.raises(ValueError):
        behaviour(at_signal=state_with(yes=1), side="MAYBE")


# --- signal-time same-side holdings -----------------------------------------


def make_signal(
    *,
    token: str = "YES",
    ts: int = SIGNAL,
    wallet: str = WALLET,
    condition: str = CONDITION,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "timestamp": ts,
    }


def test_signal_holdings_include_a_same_second_event() -> None:
    signals = [make_signal(ts=SIGNAL)]
    events = {
        (WALLET, CONDITION): [
            make_event(side="BUY", token="YES", ts=SIGNAL, shares=25.0)
        ]
    }
    holdings = signal_side_holdings(signals, events)
    assert holdings == {0: pytest.approx(25.0)}


def test_signal_holdings_complement_buy_is_not_a_same_side_holding() -> None:
    signals = [make_signal(token="YES")]
    events = {
        (WALLET, CONDITION): [
            make_event(side="BUY", token="NO", ts=SIGNAL - 1, shares=40.0)
        ]
    }
    holdings = signal_side_holdings(signals, events)
    assert holdings[0] == 0.0


def test_signal_holdings_reads_the_signalled_side_of_the_book() -> None:
    signals = [make_signal(token="YES"), make_signal(token="NO")]
    events = {
        (WALLET, CONDITION): [
            make_event(side="BUY", token="YES", ts=10, shares=100.0),
            make_event(side="BUY", token="NO", ts=20, shares=30.0),
        ]
    }
    holdings = signal_side_holdings(signals, events)
    assert holdings[0] == pytest.approx(100.0)
    assert holdings[1] == pytest.approx(30.0)


def test_signal_holdings_two_signals_advance_one_book_monotonically() -> None:
    # The later signal is first in the sequence: the helper must group and sort
    # rather than rewind a book.
    signals = [make_signal(ts=2_000), make_signal(ts=1_000)]
    events = {
        (WALLET, CONDITION): [
            make_event(side="BUY", token="YES", ts=500, shares=100.0),
            make_event(side="BUY", token="YES", ts=1_500, shares=50.0),
        ]
    }
    holdings = signal_side_holdings(signals, events)
    assert holdings[1] == pytest.approx(100.0)
    assert holdings[0] == pytest.approx(150.0)


def test_signal_holdings_flat_book_is_zero_not_none() -> None:
    signals = [make_signal()]
    holdings = signal_side_holdings(signals, {})
    assert holdings == {0: 0.0}
    assert holdings[0] is not None


def test_signal_holdings_ignores_events_after_the_signal() -> None:
    signals = [make_signal(ts=SIGNAL)]
    events = {
        (WALLET, CONDITION): [
            make_event(side="BUY", token="YES", ts=SIGNAL + 1, shares=100.0)
        ]
    }
    assert signal_side_holdings(signals, events)[0] == 0.0


def test_signal_holdings_separates_wallets_and_conditions() -> None:
    other_wallet = "0x" + "ef" * 20
    other_condition = "0x" + "12" * 20
    signals = [
        make_signal(ts=100),
        make_signal(ts=100, wallet=other_wallet),
        make_signal(ts=100, condition=other_condition),
    ]
    events = {
        (WALLET, CONDITION): [
            make_event(side="BUY", token="YES", ts=50, shares=70.0)
        ],
        (other_wallet, CONDITION): [
            make_event(
                side="BUY", token="YES", ts=50, shares=5.0, wallet=other_wallet
            )
        ],
        (WALLET, other_condition): [
            make_event(
                side="BUY", token="YES", ts=50, shares=9.0, condition=other_condition
            )
        ],
    }
    holdings = signal_side_holdings(signals, events)
    assert holdings == {
        0: pytest.approx(70.0),
        1: pytest.approx(5.0),
        2: pytest.approx(9.0),
    }
