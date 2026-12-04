"""Expanding-window wallet history for the copy-trade entry study (skeleton).

Every metric for a wallet at signal time ``t`` uses only lots whose outcome was
available strictly before ``t``: ``resolved_ts <= t``.  The window is expanding
(no fixed lookback) and there is no full-sample fit.  Settlement ROI marks buy
lots to settlement; the sell edge is reported separately so a wallet's exits are
never silently blended into a hold-to-settlement number.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

#: Pre-registered calibration/performance buckets for wallet entry prices.
HISTORY_PRICE_BUCKETS: tuple[float, ...] = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


@dataclass(frozen=True)
class HistorySpec:
    """Frozen expanding-window parameters."""

    min_settled_lots: int = 20
    shrink_lots: float = 20.0
    price_buckets: tuple[float, ...] = HISTORY_PRICE_BUCKETS
    #: ``None`` is an expanding window from the first resolved lot.
    window_seconds: int | None = None


@dataclass(frozen=True)
class WalletLot:
    """One wallet BUY lot, marked to settlement."""

    wallet: str
    resolved_ts: int
    cost_usd: float
    price: float
    outcome: float
    league: str
    condition_id: str
    token_id: int
    holding_seconds: int | None


@dataclass(frozen=True)
class WalletSell:
    """One wallet SELL observation, marked against the token's settlement value."""

    wallet: str
    resolved_ts: int
    shares: float
    price: float
    outcome: float
    condition_id: str


@dataclass(frozen=True)
class WalletHistory:
    """Point-in-time wallet score.  ``None`` means "not available", never zero."""

    settled_lots: int
    settlement_roi: float | None
    settlement_roi_shrunk: float | None
    brier: float | None
    calibration_error: float | None
    avg_holding_seconds: float | None
    sell_count: int
    sell_edge_per_share: float | None
    insufficient_history: bool


def build_lots(*, buys: Any, sells: Any) -> tuple[list[WalletLot], list[WalletSell]]:
    """Normalise event frames into realised buy lots and sell observations.

    ``buys`` must carry ``wallet, token_id, condition_id, league, timestamp,
    exec_price, cost_usd, token_settlement, settlement_known, resolved_ts``.
    ``sells`` must carry ``wallet, condition_id, timestamp, exec_price,
    cost_usd, token_settlement, settlement_known, resolved_ts``.
    """

    raise NotImplementedError("wallet_history.build_lots")


class ExpandingWalletLedger:
    """Cumulative per-wallet ledger queried at an as-of timestamp."""

    def __init__(
        self,
        *,
        lots: Sequence[WalletLot],
        sells: Sequence[WalletSell],
        spec: HistorySpec = HistorySpec(),
    ) -> None:
        raise NotImplementedError("wallet_history.ExpandingWalletLedger.__init__")

    def history(self, wallet: str, as_of_ts: int) -> WalletHistory:
        """Wallet history from lots with ``resolved_ts <= as_of_ts``."""

        raise NotImplementedError("wallet_history.ExpandingWalletLedger.history")
