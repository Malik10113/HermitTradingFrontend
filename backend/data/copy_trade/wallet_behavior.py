"""Wallet-behavior classification for a copy-trade signal, frozen as a contract.

Only the followed wallet's own trades taken **strictly before** the copy
decision classify the signal. A wallet sell that lands after the copy has
entered is an exit the copy can mirror, never a reason to filter the signal;
only a sell inside the entry delay can make a signal unreachable.

An exit through the complement token is recorded (``reason`` set to
``complement_exit_unmodeled``) but is not modelled as an exit here: the copy
still holds the position to settlement.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Sequence

_MISSING = object()


@dataclass(frozen=True)
class WalletBehavior:
    kind: str  # sold_before_entry | sold_after_entry | no_sell
    sell_ts: int | None
    sell_price: float | None
    added_after_first_buy: bool
    reason: str | None  # complement_exit_unmodeled | None


def _field(row: object, name: str) -> object:
    """Read ``name`` from a mapping row or an attribute row, or ``_MISSING``."""

    if isinstance(row, Mapping):
        return row[name] if name in row else _MISSING
    return getattr(row, name, _MISSING)


def _normalise(row: object) -> tuple[str, int, int, float] | None:
    """Return ``(wallet, token_id, timestamp, exec_price)`` or ``None``.

    Malformed rows (missing fields, bad types) are ignored rather than
    guessed at: a missing price is not a zero price.
    """

    wallet = _field(row, "wallet")
    token_id = _field(row, "token_id")
    timestamp = _field(row, "timestamp")
    exec_price = _field(row, "exec_price")
    values = (wallet, token_id, timestamp, exec_price)
    if any(value is _MISSING or value is None for value in values):
        return None
    try:
        return str(wallet), int(token_id), int(timestamp), float(exec_price)
    except (TypeError, ValueError):
        return None


def _same_instrument_buys(
    buys: Sequence[object],
    *,
    wallet: str,
    token_id: int,
    after_ts: int,
    before_ts: int,
) -> bool:
    """True if ``wallet`` bought ``token_id`` with ``after_ts < t < before_ts``."""

    for row in buys:
        parsed = _normalise(row)
        if parsed is None:
            continue
        row_wallet, row_token, timestamp, _price = parsed
        if row_wallet != wallet or row_token != token_id:
            continue
        if after_ts < timestamp < before_ts:
            return True
    return False


def classify_wallet_behavior(
    *,
    buys: Sequence[object],
    sells: Sequence[object],
    wallet: str,
    token_id: int,
    signal_ts: int,
    decision_ts: int,
    window_end: int,
    complement_token_id: int | None,
) -> WalletBehavior:
    target_wallet = str(wallet)
    target_token = int(token_id)
    signal = int(signal_ts)
    decision = int(decision_ts)
    window = int(window_end)
    complement = None if complement_token_id is None else int(complement_token_id)

    same_token_sells: list[tuple[int, float]] = []
    for row in sells:
        parsed = _normalise(row)
        if parsed is None:
            continue
        row_wallet, row_token, timestamp, exec_price = parsed
        if row_wallet != target_wallet or row_token != target_token:
            continue
        same_token_sells.append((timestamp, exec_price))

    # Deterministic order: timestamp first, then price for ties.
    same_token_sells.sort()

    before_entry = next(
        (entry for entry in same_token_sells if signal < entry[0] <= decision),
        None,
    )
    if before_entry is not None:
        kind = "sold_before_entry"
        sell_ts: int | None = before_entry[0]
        sell_price: float | None = before_entry[1]
    else:
        after_entry = next(
            (entry for entry in same_token_sells if decision < entry[0] <= window),
            None,
        )
        if after_entry is not None:
            kind = "sold_after_entry"
            sell_ts = after_entry[0]
            sell_price = after_entry[1]
        else:
            kind = "no_sell"
            sell_ts = None
            sell_price = None

    added_after_first_buy = _same_instrument_buys(
        buys,
        wallet=target_wallet,
        token_id=target_token,
        after_ts=signal,
        before_ts=decision,
    )

    reason = None
    if complement is not None and _same_instrument_buys(
        buys,
        wallet=target_wallet,
        token_id=complement,
        after_ts=signal,
        before_ts=decision,
    ):
        reason = "complement_exit_unmodeled"

    return WalletBehavior(
        kind=kind,
        sell_ts=sell_ts,
        sell_price=sell_price,
        added_after_first_buy=added_after_first_buy,
        reason=reason,
    )
