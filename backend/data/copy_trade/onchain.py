"""On-chain wallet ledger, reconstructed from Polymarket's public activity feed.

The tape records venue fills only.  A wallet's holdings also change through
splits, merges, redemptions and NegRisk conversions, all of which are visible in
Polymarket's Data API v2 ``/v2/activity`` feed with a ``transaction_hash``.  This
module turns that feed into per-token balances and reconciles them against the
end-of-day ``/v2/positions/snapshot`` checkpoints.

Deterministic: no I/O, no clock, no randomness.  The fetch is a separate script
(``scripts/fetch_wallet_inventory.py``) so tests never touch the network.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import polars as pl

__all__ = [
    "ACTIVITY_COLUMNS",
    "ACTIVITY_SCHEMA",
    "ACTIVITY_TYPES",
    "APPLIED_TYPES",
    "LEDGER_COLUMNS",
    "LEDGER_SCHEMA",
    "SNAPSHOT_COLUMNS",
    "SNAPSHOT_SCHEMA",
    "SHARE_EPSILON",
    "balance_at",
    "normalise_activity",
    "normalise_snapshots",
    "reconcile",
    "replay_balances",
]

SHARE_EPSILON = 1e-9

ACTIVITY_SCHEMA = "copy_trade_onchain_activity_v1"
SNAPSHOT_SCHEMA = "copy_trade_onchain_snapshots_v1"
LEDGER_SCHEMA = "copy_trade_onchain_ledger_v1"

#: Canonical activity columns, in storage order.  ``token_id`` is a decimal
#: ERC-1155 id as a string; ``size`` is outcome shares; ``usdc_size`` is the
#: USD leg of the row.  ``CONVERSION`` rows carry no ``token_id`` (they span
#: outcomes) and are reported, never applied to a token balance.
ACTIVITY_COLUMNS: tuple[str, ...] = (
    "wallet",
    "timestamp",
    "type",
    "condition_id",
    "token_id",
    "side",
    "size",
    "usdc_size",
    "price",
    "outcome_index",
    "transaction_hash",
    "event_slug",
    "title",
)

#: Canonical end-of-day snapshot columns.  ``asset`` is the ERC-1155 token id.
SNAPSHOT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "date",
    "asset",
    "condition_id",
    "outcome",
    "size",
    "avg_price",
    "cost_basis",
    "value",
)

#: Every activity type the feed can return.  Storage keeps the row; only
#: ``APPLIED_TYPES`` move a token balance.
ACTIVITY_TYPES: tuple[str, ...] = (
    "TRADE",
    "SPLIT",
    "MERGE",
    "REDEEM",
    "CONVERSION",
    "MIGRATION",
    "REWARD",
    "YIELD",
    "MAKER_REBATE",
    "TAKER_REBATE",
    "REFERRAL_REWARD",
    "DEPOSIT",
    "WITHDRAWAL",
    "DIRECTIONAL_SPLIT",
    "DIRECTIONAL_MERGE",
    "THRESHOLD_COMPOSE",
    "THRESHOLD_DECOMPOSE",
    "TIP",
)

#: Types whose ``size`` moves the token balance, and the sign of that move.
#: ``TRADE`` uses ``side`` instead of the type.  ``CONVERSION`` is not here: its
#: rows carry no token id, so v1 reports them as unattributed rather than
#: guessing which outcome token arrived.
APPLIED_TYPES: tuple[str, ...] = ("TRADE", "SPLIT", "MERGE", "REDEEM")

LEDGER_COLUMNS: tuple[str, ...] = ("wallet", "token_id", "shares", "trade_shares", "split_shares", "merge_shares", "redeem_shares")


@dataclass(frozen=True)
class LedgerBalance:
    """One ``(wallet, token_id)`` balance at a cut, with its provenance."""

    wallet: str
    token_id: str
    shares: float
    trade_shares: float
    split_shares: float
    merge_shares: float
    redeem_shares: float


def normalise_activity(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Canonicalise raw activity rows into ``ACTIVITY_COLUMNS``.

    Drops nothing that carries a size; sorts by
    ``(wallet, timestamp, type, transaction_hash, token_id)`` and removes exact
    duplicates so a re-fetch cannot double count.  Missing optional fields become
    ``None``; ``wallet`` and ``type`` are required.
    """

    raise NotImplementedError


def normalise_snapshots(rows: Sequence[Mapping[str, Any]], *, date: str) -> pl.DataFrame:
    """Canonicalise raw snapshot rows into ``SNAPSHOT_COLUMNS`` for ``date``."""

    raise NotImplementedError


def replay_balances(activity: pl.DataFrame, *, until_ts: int | None = None) -> pl.DataFrame:
    """Replay events into per-``(wallet, token_id)`` balances.

    ``TRADE`` adds ``size`` when ``side == "BUY"`` and subtracts it otherwise;
    ``SPLIT`` adds, ``MERGE`` and ``REDEEM`` subtract.  Every other type is
    ignored for the balance (it stays in the activity frame and is counted by
    :func:`reconcile`).  Rows without a ``token_id`` are ignored here.

    Returns ``LEDGER_COLUMNS`` rows with one row per wallet/token that ever had a
    non-zero balance under ``SHARE_EPSILON``.  ``shares`` is the signed total and
    the four component columns are its per-type contributions, so a residual can
    be attributed to the event type that caused it.
    """

    raise NotImplementedError


def balance_at(activity: pl.DataFrame, wallet: str, *, ts: int) -> pl.DataFrame:
    """Balances for ``wallet`` at ``ts`` (inclusive): the position it held then."""

    raise NotImplementedError


def reconcile(
    activity: pl.DataFrame,
    snapshots: pl.DataFrame,
    *,
    wallets: Sequence[str],
    dates: Sequence[str],
) -> dict[str, Any]:
    """Compare replayed balances with the snapshot checkpoints.

    For every ``(wallet, date)`` in the request, replay the activity up to the
    checkpoint cut (the snapshot's day end, ``date`` at 23:59:59 UTC) and compare
    against that day's snapshot row set.

    Returns a ``LEDGER_SCHEMA`` report::

        {
          "schema": LEDGER_SCHEMA,
          "wallets": <count>, "dates": <count>, "checkpoints": <count>,
          "summary": {
            "ledger_shares": <float>, "snapshot_shares": <float>,
            "abs_residual_shares": <float>, "signed_residual_shares": <float>,
            "matched_tokens": <int>, "ledger_only_tokens": <int>,
            "snapshot_only_tokens": <int>, "unexplained_fraction": <float|null>,
            "by_type": {<type>: {"rows": <int>, "shares": <float>}},
          },
          "per_checkpoint": [
            {"wallet": …, "date": …,
             "ledger_shares": …, "snapshot_shares": …,
             "abs_residual_shares": …, "signed_residual_shares": …,
             "ledger_only_tokens": …, "snapshot_only_tokens": …}
          ],
          "worst_tokens": [
            {"wallet": …, "date": …, "token_id": …, "condition_id": …,
             "ledger_shares": …, "snapshot_shares": …, "residual_shares": …}
          ],
        }

    ``unexplained_fraction`` is ``abs_residual_shares / max(snapshot_shares,
    SHARE_EPSILON)`` clamped to ``[0, None]``; it is ``None`` when the snapshot
    side is empty.  ``worst_tokens`` is the 50 largest absolute residuals.
    """

    raise NotImplementedError
