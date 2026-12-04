"""Synthetic tests for the pre-decision wallet-behavior classifier."""

from __future__ import annotations

from types import SimpleNamespace

from backend.data.copy_trade.wallet_behavior import (
    WalletBehavior,
    classify_wallet_behavior,
)

WALLET = "0x" + "11" * 20
OTHER_WALLET = "0x" + "22" * 20
TOKEN = 1001
OTHER_TOKEN = 2002
COMPLEMENT = 3003

SIGNAL = 1_000
DECISION = 1_030
WINDOW_END = 4_600


def row(*, wallet: str = WALLET, token_id: int = TOKEN, timestamp: int, price: float = 0.5) -> dict:
    return {
        "wallet": wallet,
        "token_id": token_id,
        "timestamp": timestamp,
        "exec_price": price,
    }


def obj(*, wallet: str = WALLET, token_id: int = TOKEN, timestamp: int, price: float = 0.5):
    return SimpleNamespace(wallet=wallet, token_id=token_id, timestamp=timestamp, exec_price=price)


def first_buy(*, timestamp: int = SIGNAL) -> dict:
    return row(timestamp=timestamp, price=0.5)


def classify(buys=(), sells=(), *, complement=COMPLEMENT) -> WalletBehavior:
    return classify_wallet_behavior(
        buys=buys,
        sells=sells,
        wallet=WALLET,
        token_id=TOKEN,
        signal_ts=SIGNAL,
        decision_ts=DECISION,
        window_end=WINDOW_END,
        complement_token_id=complement,
    )


def test_sold_before_entry_at_delay_boundary() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[row(timestamp=DECISION, price=0.42)],
    )
    assert result.kind == "sold_before_entry"
    assert result.sell_ts == DECISION
    assert result.sell_price == 0.42
    assert result.reason is None


def test_sold_before_entry_picks_first_sell_in_delay() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[
            row(timestamp=SIGNAL + 10, price=0.48),
            row(timestamp=DECISION, price=0.40),
        ],
    )
    assert result.kind == "sold_before_entry"
    assert result.sell_ts == SIGNAL + 10
    assert result.sell_price == 0.48


def test_sold_after_entry_at_window_end() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[row(timestamp=WINDOW_END, price=0.61)],
    )
    assert result.kind == "sold_after_entry"
    assert result.sell_ts == WINDOW_END
    assert result.sell_price == 0.61


def test_sell_after_window_end_does_not_count() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[row(timestamp=WINDOW_END + 1, price=0.61)],
    )
    assert result.kind == "no_sell"
    assert result.sell_ts is None
    assert result.sell_price is None


def test_no_sell() -> None:
    result = classify(buys=[first_buy()], sells=[])
    assert result == WalletBehavior(
        kind="no_sell",
        sell_ts=None,
        sell_price=None,
        added_after_first_buy=False,
        reason=None,
    )


def test_empty_sequences_yield_no_sell() -> None:
    result = classify(buys=[], sells=[])
    assert result.kind == "no_sell"
    assert result.sell_ts is None
    assert result.sell_price is None


def test_complement_buy_is_reason_not_kind() -> None:
    result = classify(
        buys=[first_buy(), row(token_id=COMPLEMENT, timestamp=SIGNAL + 5, price=0.37)],
        sells=[],
    )
    assert result.kind == "no_sell"
    assert result.reason == "complement_exit_unmodeled"
    assert result.added_after_first_buy is False


def test_complement_buy_does_not_change_sold_after_entry() -> None:
    result = classify(
        buys=[first_buy(), row(token_id=COMPLEMENT, timestamp=SIGNAL + 5, price=0.37)],
        sells=[row(timestamp=DECISION + 1, price=0.60)],
    )
    assert result.kind == "sold_after_entry"
    assert result.sell_ts == DECISION + 1
    assert result.reason == "complement_exit_unmodeled"


def test_complement_sell_is_not_a_complement_exit() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[row(token_id=COMPLEMENT, timestamp=SIGNAL + 5, price=0.37)],
    )
    assert result.kind == "no_sell"
    assert result.reason is None


def test_complement_at_decision_is_ignored() -> None:
    result = classify(
        buys=[first_buy(), row(token_id=COMPLEMENT, timestamp=DECISION, price=0.37)],
        sells=[],
    )
    assert result.reason is None


def test_add_on_after_first_buy_before_decision() -> None:
    result = classify(
        buys=[
            first_buy(),
            row(timestamp=SIGNAL + 1, price=0.52),
            row(timestamp=DECISION - 1, price=0.55),
        ],
        sells=[],
    )
    assert result.added_after_first_buy is True
    assert result.kind == "no_sell"


def test_add_on_at_signal_or_decision_does_not_count() -> None:
    result = classify(
        buys=[
            first_buy(),
            row(timestamp=SIGNAL, price=0.50),
            row(timestamp=DECISION, price=0.55),
        ],
        sells=[],
    )
    assert result.added_after_first_buy is False


def test_other_wallet_and_other_token_sells_ignored() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[
            row(wallet=OTHER_WALLET, timestamp=SIGNAL + 5, price=0.40),
            row(token_id=OTHER_TOKEN, timestamp=SIGNAL + 6, price=0.40),
        ],
    )
    assert result.kind == "no_sell"
    assert result.sell_ts is None


def test_sell_at_or_before_signal_is_ignored() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[
            row(timestamp=SIGNAL - 1, price=0.35),
            row(timestamp=SIGNAL, price=0.36),
        ],
    )
    assert result.kind == "no_sell"


def test_future_sell_never_classified_as_before_entry() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[row(timestamp=DECISION + 1, price=0.44)],
    )
    assert result.kind == "sold_after_entry"
    assert result.kind != "sold_before_entry"


def test_before_entry_sell_wins_over_later_sell() -> None:
    result = classify(
        buys=[first_buy()],
        sells=[
            row(timestamp=DECISION + 5, price=0.70),
            row(timestamp=SIGNAL + 5, price=0.45),
        ],
    )
    assert result.kind == "sold_before_entry"
    assert result.sell_ts == SIGNAL + 5
    assert result.sell_price == 0.45


def test_attribute_rows_work() -> None:
    result = classify(
        buys=[obj(timestamp=SIGNAL, price=0.50), obj(timestamp=SIGNAL + 5, price=0.52)],
        sells=[obj(timestamp=DECISION + 1, price=0.65)],
    )
    assert result.kind == "sold_after_entry"
    assert result.sell_ts == DECISION + 1
    assert result.sell_price == 0.65
    assert result.added_after_first_buy is True


def test_mixed_mapping_and_attribute_rows() -> None:
    result = classify(
        buys=[first_buy(), obj(timestamp=SIGNAL + 5, price=0.52)],
        sells=[obj(token_id=OTHER_TOKEN, timestamp=SIGNAL + 6, price=0.1), row(timestamp=DECISION, price=0.41)],
    )
    assert result.kind == "sold_before_entry"
    assert result.sell_ts == DECISION
    assert result.sell_price == 0.41
    assert result.added_after_first_buy is True


def test_malformed_rows_are_ignored() -> None:
    result = classify(
        buys=[first_buy(), {"wallet": WALLET, "token_id": TOKEN, "timestamp": SIGNAL + 2}],
        sells=[{"wallet": WALLET, "token_id": TOKEN, "exec_price": 0.4}, row(timestamp=DECISION + 1, price=0.6)],
    )
    assert result.kind == "sold_after_entry"
    assert result.added_after_first_buy is False
