"""Wallet-behavior classification for a copy-trade signal, frozen as a contract.

Only the followed wallet's own trades taken **strictly before** the copy
decision classify the signal. A wallet sell that lands after the copy has
entered is an exit the copy can mirror, never a reason to filter the signal;
only a sell inside the entry delay can make a signal unreachable.

An exit through the complement token is recorded (``reason`` set to
``complement_exit_unmodeled``) but is not modelled as an exit here: the copy
still holds the position to settlement.

The body is implemented by a later atom; this module only fixes the public
signature every consumer imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class WalletBehavior:
    kind: str  # sold_before_entry | sold_after_entry | no_sell
    sell_ts: int | None
    sell_price: float | None
    added_after_first_buy: bool
    reason: str | None  # complement_exit_unmodeled | None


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
    raise NotImplementedError
