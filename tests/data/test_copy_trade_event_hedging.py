"""Synthetic tests for the event-level hedge-state roll-up.

Every frame is built here; nothing reads the tape, the panel or ``var/``.  The
cases pin the rules the study depends on: the epsilon boundary, strict
same-second exclusion, sell clipping, an independent replay, unmapped
conditions and output shape.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from backend.data.copy_trade.event_hedging import (
    EVENT_INPUT_COLUMNS,
    OUTPUT_COLUMNS,
    SIGNAL_INPUT_COLUMNS,
    EventHedgeState,
    hedge_state,
    normalize_events,
    roll_up,
)
from backend.data.copy_trade.inventory import (
    SHARE_EPSILON,
    InventoryBook,
    event_from_row,
)

WALLET = "0x" + "ab" * 20
OTHER = "0x" + "cd" * 20
MATCH = "epl-2026-01-01-ars-che"
HOME = "0x" + "01" * 20
AWAY = "0x" + "02" * 20
DRAW = "0x" + "03" * 20
UNKNOWN_CONDITION = "0x" + "ff" * 20


def event_row(
    *,
    wallet: str | None = WALLET,
    condition_id: str = HOME,
    match_key: str | None = MATCH,
    leg: str | None = "home",
    timestamp: int | None = 0,
    log_index: int = 0,
    tx_fingerprint: int = 0,
    token_symbol: str = "YES",
    side: str = "BUY",
    shares: float = 1.0,
    price: float = 0.5,
    cost_usd: float | None = None,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "match_key": match_key,
        "leg": leg,
        "timestamp": timestamp,
        "log_index": log_index,
        "tx_fingerprint": tx_fingerprint,
        "token_symbol": token_symbol,
        "side": side,
        "shares": shares,
        "price": price,
        "cost_usd": shares * price if cost_usd is None else cost_usd,
    }


def event_frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(
            schema={
                "wallet": pl.Utf8,
                "condition_id": pl.Utf8,
                "match_key": pl.Utf8,
                "leg": pl.Utf8,
                "timestamp": pl.Int64,
                "log_index": pl.Int64,
                "tx_fingerprint": pl.UInt64,
                "token_symbol": pl.Utf8,
                "side": pl.Utf8,
                "shares": pl.Float64,
                "price": pl.Float64,
                "cost_usd": pl.Float64,
            }
        )
    return pl.DataFrame(rows, schema=list(EVENT_INPUT_COLUMNS), orient="row")


def signal_row(
    signal_row_id: int,
    *,
    wallet: str = WALLET,
    condition_id: str = HOME,
    timestamp: int = 100,
    token_symbol: str = "YES",
    price: float = 0.5,
    shares: float = 1.0,
    cost_usd: float = 0.5,
) -> dict[str, object]:
    return {
        "signal_row": signal_row_id,
        "wallet": wallet,
        "condition_id": condition_id,
        "timestamp": timestamp,
        "token_symbol": token_symbol,
        "price": price,
        "shares": shares,
        "cost_usd": cost_usd,
    }


def signal_frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(
            schema={
                "signal_row": pl.Int64,
                "wallet": pl.Utf8,
                "condition_id": pl.Utf8,
                "timestamp": pl.Int64,
                "token_symbol": pl.Utf8,
                "price": pl.Float64,
                "shares": pl.Float64,
                "cost_usd": pl.Float64,
            }
        )
    return pl.DataFrame(rows, schema=list(SIGNAL_INPUT_COLUMNS), orient="row")


def output_map(frame: pl.DataFrame) -> dict[int, dict[str, object]]:
    return {
        int(row["signal_row"]): row
        for row in frame.iter_rows(named=True)
    }


# ---------------------------------------------------------------------------
# hedge_state
# ---------------------------------------------------------------------------


def test_hedge_state_epsilon_boundary() -> None:
    empty = hedge_state({})
    assert empty == EventHedgeState(0, 0, 0, False, 0.0, 0.0)

    # min == 0 is not held; a balance at exactly epsilon is not held either.
    just_epsilon = hedge_state({"home": (SHARE_EPSILON, 0.0)})
    assert just_epsilon.legs_held == 0
    assert just_epsilon.yes_legs == 0
    assert just_epsilon.event_hedged is False
    assert just_epsilon.yes_share_total == pytest.approx(SHARE_EPSILON)

    # 0 < min < max on one leg: the leg is held, not yet an event hedge.
    both_sides = hedge_state({"home": (3.0, 7.0)})
    assert both_sides.legs_held == 1
    assert both_sides.yes_legs == 1
    assert both_sides.no_legs == 1
    assert both_sides.event_hedged is False
    assert both_sides.yes_share_total == pytest.approx(3.0)
    assert both_sides.no_share_total == pytest.approx(7.0)


def test_hedge_state_event_hedged_needs_yes_in_two_legs() -> None:
    hedged = hedge_state({"home": (4.0, 0.0), "away": (2.0, 0.0), "draw": (0.0, 0.0)})
    assert hedged == EventHedgeState(2, 2, 0, True, 6.0, 0.0)

    # NO in two legs is not cover for a YES position.
    no_only = hedge_state({"home": (0.0, 4.0), "away": (0.0, 2.0)})
    assert no_only.legs_held == 2
    assert no_only.no_legs == 2
    assert no_only.yes_legs == 0
    assert no_only.event_hedged is False


# ---------------------------------------------------------------------------
# normalize_events
# ---------------------------------------------------------------------------


def test_normalize_events_counts_drops_without_mutating_input() -> None:
    rows = [
        event_row(timestamp=1),
        event_row(wallet=None),
        event_row(match_key=None),
        event_row(leg=None),
        event_row(price=0.0),
        event_row(price=1.0),
        event_row(price=math.nan),
        event_row(shares=0.0),
        event_row(shares=math.inf),
        event_row(side="HOLD"),
        event_row(token_symbol="MAYBE"),
        event_row(timestamp=None),
    ]
    raw = event_frame(rows)
    before = raw.clone()

    normalized, counts = normalize_events(raw)

    assert raw.equals(before)
    assert counts == {
        "null_wallet": 1,
        "null_match_key": 2,
        "invalid_price": 3,
        "invalid_shares": 2,
        "invalid_side": 2,
        "invalid_timestamp": 1,
    }
    assert sum(counts.values()) == raw.height - normalized.height == 11
    assert normalized.height == 1
    assert normalized["timestamp"].to_list() == [1]
    assert normalized.columns == list(EVENT_INPUT_COLUMNS)
    assert normalized.schema["timestamp"] == pl.Int64
    assert normalized.schema["log_index"] == pl.Int64
    assert normalized.schema["tx_fingerprint"] == pl.UInt64
    for name in ("shares", "price", "cost_usd"):
        assert normalized.schema[name] == pl.Float64

    again, again_counts = normalize_events(raw)
    assert again_counts == counts
    assert again.equals(normalized)


def test_normalize_events_lowercases_wallet_and_casts() -> None:
    raw = event_frame([event_row(wallet=WALLET.upper(), timestamp=5, shares=2.5)])
    normalized, counts = normalize_events(raw)
    assert counts == {
        "null_wallet": 0,
        "null_match_key": 0,
        "invalid_price": 0,
        "invalid_shares": 0,
        "invalid_side": 0,
        "invalid_timestamp": 0,
    }
    assert normalized["wallet"].to_list() == [WALLET.lower()]


def test_normalize_events_requires_contract_columns() -> None:
    with pytest.raises(ValueError, match="missing column"):
        normalize_events(event_frame([event_row()]).drop("match_key"))


def test_numeric_fingerprint_order_beats_text_order() -> None:
    # Fingerprints 9 and 10 share a timestamp and log index.  Numerically 9
    # comes first, so the BUY builds ten shares and the SELL flattens them; a
    # text sort would put "10" before "9" and leave ten shares standing.
    events = event_frame(
        [
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=100,
                log_index=0,
                tx_fingerprint=9,
                shares=10.0,
            ),
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=100,
                log_index=0,
                tx_fingerprint=10,
                side="SELL",
                shares=10.0,
            ),
        ]
    )
    row = output_map(
        roll_up(signal_frame([signal_row(1, timestamp=200)]), events)
    )[1]

    assert row["pre_signal_events"] == 2
    assert row["yes_share_total"] == 0.0
    assert row["legs_held"] == 0


def test_null_timestamp_event_is_dropped_and_replay_continues() -> None:
    raw = event_frame(
        [
            event_row(timestamp=None),
            event_row(condition_id=HOME, leg="home", timestamp=10, shares=5.0),
        ]
    )
    normalized, counts = normalize_events(raw)
    assert counts["invalid_timestamp"] == 1
    assert normalized.height == 1

    row = output_map(
        roll_up(signal_frame([signal_row(1, timestamp=20)]), normalized)
    )[1]
    assert row["pre_signal_events"] == 1
    assert row["yes_share_total"] == pytest.approx(5.0)


def test_null_wallet_event_is_dropped_and_counted() -> None:
    raw = event_frame([event_row(wallet=None), event_row(timestamp=10)])
    normalized, counts = normalize_events(raw)
    assert counts["null_wallet"] == 1
    assert normalized.height == 1
    assert normalized["wallet"].to_list() == [WALLET]


def test_duplicate_condition_per_leg_raises() -> None:
    # Two distinct conditions claim (MATCH, home): the registered policy is
    # reject_run, so shares are never summed across the duplicate pair.
    events = event_frame(
        [
            event_row(condition_id=HOME, match_key=MATCH, leg="home"),
            event_row(condition_id=AWAY, match_key=MATCH, leg="home"),
        ]
    )
    with pytest.raises(ValueError, match="duplicate_condition_per_leg"):
        roll_up(signal_frame([signal_row(1)]), events)


def _own_fill_tie(price: float, shares: float, cost_usd: float) -> int:
    events = event_frame(
        [
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=100,
                log_index=0,
                price=0.5,
                shares=1.0,
                cost_usd=0.5,
            )
        ]
    )
    row = output_map(
        roll_up(
            signal_frame(
                [
                    signal_row(
                        1,
                        condition_id=HOME,
                        timestamp=100,
                        price=price,
                        shares=shares,
                        cost_usd=cost_usd,
                    )
                ]
            ),
            events,
        )
    )[1]
    return int(row["tied_events"])


def test_own_fill_price_tolerance_is_one_e_nine() -> None:
    # 5e-9 relative sits inside 1e-6 but outside the registered 1e-9 price
    # tolerance, so it must stay a tie.
    assert _own_fill_tie(0.5 * (1.0 + 5e-9), 1.0, 0.5) == 1
    assert _own_fill_tie(0.5 * (1.0 + 5e-10), 1.0, 0.5) == 0


def test_own_fill_size_tolerance_is_one_e_six() -> None:
    assert _own_fill_tie(0.5, 1.0 * (1.0 + 5e-7), 0.5) == 0
    assert _own_fill_tie(0.5, 1.0 * (1.0 + 2e-6), 0.5) == 1
    assert _own_fill_tie(0.5, 1.0, 0.5 * (1.0 + 5e-7)) == 0
    assert _own_fill_tie(0.5, 1.0, 0.5 * (1.0 + 2e-6)) == 1


# ---------------------------------------------------------------------------
# roll_up
# ---------------------------------------------------------------------------


def test_strict_tie_exclusion_counts_same_second_events() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=100, log_index=0),
            event_row(condition_id=AWAY, leg="away", timestamp=100, log_index=1),
        ]
    )
    signals = signal_frame(
        [
            signal_row(1, condition_id=HOME, timestamp=100),
            signal_row(2, condition_id=AWAY, timestamp=101),
        ]
    )
    out = output_map(roll_up(signals, events))

    tied = out[1]
    assert tied["pre_signal_events"] == 0
    # Its own HOME fill at ts 100 is the decision fill, not an ambiguity; the
    # AWAY event at the same second is a genuine tie.
    assert tied["tied_events"] == 1
    assert tied["yes_legs"] == 0
    assert tied["yes_share_total"] == 0.0
    assert tied["event_hedged"] is False

    after = out[2]
    assert after["pre_signal_events"] == 2
    assert after["tied_events"] == 0
    assert after["yes_legs"] == 2
    assert after["event_hedged"] is True
    assert after["match_key"] == MATCH


def test_signal_own_fill_is_not_a_tie() -> None:
    events = event_frame(
        [event_row(condition_id=HOME, leg="home", timestamp=100, log_index=0)]
    )
    row = output_map(
        roll_up(signal_frame([signal_row(1, condition_id=HOME, timestamp=100)]), events)
    )[1]

    assert row["tied_events"] == 0
    assert row["pre_signal_events"] == 0
    assert row["legs_held"] == 0


def test_different_market_fill_in_the_same_second_is_a_tie() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=100, log_index=0),
            event_row(condition_id=AWAY, leg="away", timestamp=100, log_index=1),
        ]
    )
    row = output_map(
        roll_up(signal_frame([signal_row(1, condition_id=HOME, timestamp=100)]), events)
    )[1]

    # The HOME fill is the signal's own; the AWAY fill at the same second is
    # another market in the same match and remains an ambiguity.
    assert row["tied_events"] == 1


def test_second_own_wallet_fill_in_the_same_second_is_a_tie() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=100, log_index=0),
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=100,
                log_index=1,
                price=0.6,
                shares=2.0,
                cost_usd=1.2,
            ),
        ]
    )
    row = output_map(
        roll_up(signal_frame([signal_row(1, condition_id=HOME, timestamp=100)]), events)
    )[1]

    assert row["tied_events"] == 1


def test_identical_economic_tuple_twice_subtracts_once() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=100, log_index=0),
            event_row(condition_id=HOME, leg="home", timestamp=100, log_index=1),
        ]
    )
    row = output_map(
        roll_up(signal_frame([signal_row(1, condition_id=HOME, timestamp=100)]), events)
    )[1]

    # Two events, one of which is the own fill: exactly one stays a tie.
    assert row["tied_events"] == 1


def test_no_matching_own_fill_leaves_all_same_second_events_tied() -> None:
    events = event_frame(
        [
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=100,
                log_index=0,
                price=0.4,
                shares=3.0,
                cost_usd=1.2,
            ),
            event_row(
                condition_id=AWAY,
                leg="away",
                timestamp=100,
                log_index=1,
                price=0.7,
                shares=2.0,
                cost_usd=1.4,
            ),
        ]
    )
    row = output_map(
        roll_up(
            signal_frame(
                [
                    signal_row(
                        1, condition_id=HOME, timestamp=100, shares=9.0, cost_usd=4.5
                    )
                ]
            ),
            events,
        )
    )[1]

    # No event carries the signal's economic tuple: nothing is fabricated.
    assert row["tied_events"] == 2
    assert row["pre_signal_events"] == 0


def test_own_fill_matches_with_float_tolerance() -> None:
    events = event_frame(
        [event_row(condition_id=HOME, leg="home", timestamp=100, log_index=0)]
    )
    jitter = 1e-13
    row = output_map(
        roll_up(
            signal_frame(
                [
                    signal_row(
                        1,
                        condition_id=HOME,
                        timestamp=100,
                        price=0.5 + jitter,
                        shares=1.0 + jitter,
                        cost_usd=0.5 + jitter,
                    )
                ]
            ),
            events,
        )
    )[1]

    assert row["tied_events"] == 0


def test_sell_larger_than_holding_clips_to_zero() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=10, shares=10.0),
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=20,
                side="SELL",
                shares=25.0,
                price=0.6,
            ),
        ]
    )
    signals = signal_frame([signal_row(1, timestamp=30)])
    row = output_map(roll_up(signals, events))[1]

    assert row["pre_signal_events"] == 2
    assert row["yes_share_total"] == 0.0
    assert row["no_share_total"] == 0.0
    assert row["legs_held"] == 0
    assert row["event_hedged"] is False


def test_roll_up_matches_naive_book_replay() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=10, shares=10.0),
            event_row(condition_id=HOME, leg="home", timestamp=12, shares=5.0),
            event_row(condition_id=AWAY, leg="away", timestamp=20, shares=4.0),
            event_row(
                condition_id=AWAY,
                leg="away",
                timestamp=30,
                token_symbol="NO",
                shares=8.0,
                price=0.4,
            ),
            event_row(
                condition_id=HOME,
                leg="home",
                timestamp=40,
                side="SELL",
                shares=3.0,
            ),
            event_row(condition_id=DRAW, leg="draw", timestamp=50, shares=2.0),
        ]
    )
    signals = signal_frame(
        [
            signal_row(1, condition_id=HOME, timestamp=11),
            signal_row(2, condition_id=AWAY, timestamp=35),
            signal_row(3, condition_id=DRAW, timestamp=60),
        ]
    )
    out = output_map(roll_up(signals, events))

    ordered = sorted(
        events.iter_rows(named=True),
        key=lambda row: (row["timestamp"], row["log_index"], row["tx_fingerprint"]),
    )

    def replay(cutoff: int) -> tuple[dict[str, tuple[float, float]], int]:
        books: dict[str, InventoryBook] = {}
        applied = 0
        for row in ordered:
            if row["timestamp"] >= cutoff:
                continue
            parsed = event_from_row(row)
            book = books.setdefault(
                parsed.condition_id,
                InventoryBook(wallet=parsed.wallet, condition_id=parsed.condition_id),
            )
            book.apply(parsed)
            applied += 1
        legs = {
            condition: (book.yes_shares, book.no_shares)
            for condition, book in books.items()
        }
        return legs, applied

    leg_of = {HOME: "home", AWAY: "away", DRAW: "draw"}
    for signal_row_id, cutoff in ((1, 11), (2, 35), (3, 60)):
        legs, applied = replay(cutoff)
        state = hedge_state(
            {leg_of[condition]: shares for condition, shares in legs.items()}
        )
        row = out[signal_row_id]
        assert row["pre_signal_events"] == applied
        assert row["legs_held"] == state.legs_held
        assert row["yes_legs"] == state.yes_legs
        assert row["no_legs"] == state.no_legs
        assert row["event_hedged"] == state.event_hedged
        assert row["yes_share_total"] == pytest.approx(state.yes_share_total)
        assert row["no_share_total"] == pytest.approx(state.no_share_total)

    # Signal 3 sees YES in home, away and draw: an event hedge.
    assert out[3]["event_hedged"] is True
    assert out[3]["yes_legs"] == 3
    # Signal 1 sees only the home leg built at ts 10.
    assert out[1]["yes_legs"] == 1
    assert out[1]["yes_share_total"] == pytest.approx(10.0)


def test_unmapped_condition_yields_nulls_and_zeros() -> None:
    events = event_frame([event_row(condition_id=HOME, timestamp=10)])
    signals = signal_frame(
        [signal_row(1, condition_id=UNKNOWN_CONDITION, timestamp=50)]
    )
    row = output_map(roll_up(signals, events))[1]

    assert row["signal_row"] == 1
    assert row["condition_id"] == UNKNOWN_CONDITION
    assert row["match_key"] is None
    assert row["leg"] is None
    assert row["legs_held"] == 0
    assert row["yes_legs"] == 0
    assert row["no_legs"] == 0
    assert row["event_hedged"] is False
    assert row["yes_share_total"] == 0.0
    assert row["no_share_total"] == 0.0
    assert row["pre_signal_events"] == 0
    assert row["tied_events"] == 0


def test_output_sorted_by_signal_row_when_timestamps_interleave() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=10),
            event_row(condition_id=AWAY, leg="away", timestamp=20),
        ]
    )
    # signal_row order disagrees with timestamp order on purpose.
    rows = [
        signal_row(7, condition_id=HOME, timestamp=30),
        signal_row(2, condition_id=AWAY, timestamp=15),
        signal_row(5, condition_id=HOME, timestamp=5),
    ]
    signals = signal_frame(rows)
    before = signals.clone()
    frame = roll_up(signals, events)

    assert frame["signal_row"].to_list() == [2, 5, 7]
    by_row = output_map(frame)
    assert by_row[5]["pre_signal_events"] == 0
    assert by_row[2]["pre_signal_events"] == 1
    assert by_row[7]["pre_signal_events"] == 2
    # The input frame is untouched: same rows, same order.
    assert signals.equals(before)
    assert signals["timestamp"].to_list() == [30, 15, 5]


def test_output_columns_and_dtypes() -> None:
    events = event_frame([event_row(timestamp=10)])
    frame = roll_up(signal_frame([signal_row(1, timestamp=20)]), events)

    assert frame.columns == list(OUTPUT_COLUMNS)
    assert frame.schema["signal_row"] == pl.Int64
    assert frame.schema["timestamp"] == pl.Int64
    assert frame.schema["legs_held"] == pl.Int64
    assert frame.schema["yes_legs"] == pl.Int64
    assert frame.schema["no_legs"] == pl.Int64
    assert frame.schema["pre_signal_events"] == pl.Int64
    assert frame.schema["tied_events"] == pl.Int64
    assert frame.schema["event_hedged"] == pl.Boolean
    assert frame.schema["yes_share_total"] == pl.Float64
    assert frame.schema["no_share_total"] == pl.Float64
    assert frame.schema["match_key"] == pl.Utf8
    assert frame.schema["leg"] == pl.Utf8


def test_empty_inputs_keep_shape() -> None:
    empty = roll_up(signal_frame([]), event_frame([]))
    assert empty.columns == list(OUTPUT_COLUMNS)
    assert empty.height == 0

    only_signals = roll_up(
        signal_frame([signal_row(1, timestamp=10)]), event_frame([])
    )
    assert only_signals.height == 1
    assert only_signals["match_key"].to_list() == [None]
    assert only_signals["event_hedged"].to_list() == [False]


def test_other_wallet_events_do_not_leak_in() -> None:
    events = event_frame(
        [
            event_row(wallet=WALLET, condition_id=HOME, leg="home", timestamp=10),
            event_row(wallet=OTHER, condition_id=AWAY, leg="away", timestamp=10),
        ]
    )
    row = output_map(roll_up(signal_frame([signal_row(1, timestamp=20)]), events))[1]
    assert row["pre_signal_events"] == 1
    assert row["yes_legs"] == 1
    assert row["event_hedged"] is False


def test_wallet_matching_is_case_insensitive() -> None:
    events = event_frame([event_row(wallet=WALLET.upper(), timestamp=10)])
    row = output_map(
        roll_up(signal_frame([signal_row(1, timestamp=20)]), events)
    )[1]
    assert row["pre_signal_events"] == 1


def test_mapped_condition_without_own_events_stays_zero() -> None:
    events = event_frame([event_row(wallet=WALLET, condition_id=HOME, timestamp=10)])
    row = output_map(
        roll_up(signal_frame([signal_row(1, wallet=OTHER, timestamp=50)]), events)
    )[1]
    # The condition is placed, but this wallet traded nothing in the match.
    assert row["match_key"] == MATCH
    assert row["leg"] == "home"
    assert row["pre_signal_events"] == 0
    assert row["tied_events"] == 0
    assert row["legs_held"] == 0
    assert row["event_hedged"] is False


def test_roll_up_does_not_mutate_events() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, leg="home", timestamp=10),
            event_row(condition_id=AWAY, leg="away", timestamp=20),
        ]
    )
    before = events.clone()
    roll_up(signal_frame([signal_row(1, timestamp=30)]), events)
    assert events.equals(before)


def test_duplicate_signal_row_raises() -> None:
    with pytest.raises(ValueError, match="unique"):
        roll_up(
            signal_frame([signal_row(1), signal_row(1)]),
            event_frame([event_row()]),
        )


def test_conflicting_condition_mapping_raises() -> None:
    events = event_frame(
        [
            event_row(condition_id=HOME, match_key=MATCH, leg="home"),
            event_row(condition_id=HOME, match_key=MATCH, leg="away"),
        ]
    )
    with pytest.raises(ValueError, match="more than one"):
        roll_up(signal_frame([signal_row(1)]), events)
