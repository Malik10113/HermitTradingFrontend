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

import math
from dataclasses import dataclass
from datetime import date as _calendar_date
from datetime import datetime, time, timezone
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


_ACTIVITY_DTYPES: dict[str, pl.DataType] = {
    "wallet": pl.Utf8(),
    "timestamp": pl.Int64(),
    "type": pl.Utf8(),
    "condition_id": pl.Utf8(),
    "token_id": pl.Utf8(),
    "side": pl.Utf8(),
    "size": pl.Float64(),
    "usdc_size": pl.Float64(),
    "price": pl.Float64(),
    "outcome_index": pl.Int32(),
    "transaction_hash": pl.Utf8(),
    "event_slug": pl.Utf8(),
    "title": pl.Utf8(),
}

_SNAPSHOT_DTYPES: dict[str, pl.DataType] = {
    "wallet": pl.Utf8(),
    "date": pl.Utf8(),
    "asset": pl.Utf8(),
    "condition_id": pl.Utf8(),
    "outcome": pl.Utf8(),
    "size": pl.Float64(),
    "avg_price": pl.Float64(),
    "cost_basis": pl.Float64(),
    "value": pl.Float64(),
}

_LEDGER_DTYPES: dict[str, pl.DataType] = {
    "wallet": pl.Utf8(),
    "token_id": pl.Utf8(),
    "shares": pl.Float64(),
    "trade_shares": pl.Float64(),
    "split_shares": pl.Float64(),
    "merge_shares": pl.Float64(),
    "redeem_shares": pl.Float64(),
}

#: String spellings of "no value" seen in JSON feeds; all become ``None`` for
#: numerics and ``""`` for text.
_NULL_TEXT: frozenset[str] = frozenset({"", "null", "none", "nan", "n/a"})

_LEDGER_KEY: tuple[str, ...] = ("wallet", "token_id")

#: Component column of each applied type; ``TRADE`` keeps its sign per row.
_COMPONENT: dict[str, str] = {
    "TRADE": "trade_shares",
    "SPLIT": "split_shares",
    "MERGE": "merge_shares",
    "REDEEM": "redeem_shares",
}

_COMPONENTS: tuple[str, ...] = ("trade_shares", "split_shares", "merge_shares", "redeem_shares")


def _text(value: Any) -> str:
    """Feed text, or ``""`` when the field is absent/``null``."""

    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return str(value)


def _number(value: Any, *, field: str, position: int) -> float | None:
    """A finite-or-infinite float, or ``None`` for a missing/null numeric."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"activity[{position}] {field} must be numeric, got bool {value!r}")
    if isinstance(value, str):
        text = value.strip()
        if text.lower() in _NULL_TEXT:
            return None
        try:
            number = float(text)
        except ValueError:
            raise ValueError(
                f"activity[{position}] {field} must be numeric, got {value!r}"
            ) from None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        raise ValueError(
            f"activity[{position}] {field} must be numeric, got "
            f"{type(value).__name__} {value!r}"
        )
    if math.isnan(number):
        return None
    return number


def _integer(value: Any, *, field: str, position: int) -> int | None:
    """An exact integer; a fractional or infinite value is a bug, not a truncation."""

    number = _number(value, field=field, position=position)
    if number is None:
        return None
    if not math.isfinite(number) or not number.is_integer():
        raise ValueError(
            f"activity[{position}] {field} must be an integer, got {value!r}"
        )
    return int(number)


def _require(row: Mapping[str, Any], field: str, position: int, *, aliases: Sequence[str]) -> Any:
    """The first present alias of ``field``; a missing field is a hard error."""

    for key in aliases:
        if key in row:
            return row[key]
    raise ValueError(f"activity[{position}] is missing required field {field!r}")


def _activity_records(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for position, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"activity[{position}] must be a mapping, got {type(row).__name__}"
            )
        wallet = _require(row, "wallet", position, aliases=("wallet", "proxy_wallet"))
        type_ = _require(row, "type", position, aliases=("type",))
        records.append(
            {
                "wallet": _text(wallet),
                "timestamp": _integer(row.get("timestamp"), field="timestamp", position=position),
                "type": _text(type_),
                "condition_id": _text(row.get("condition_id")),
                "token_id": _text(row.get("token_id")),
                "side": _text(row.get("side")),
                "size": _number(row.get("size"), field="size", position=position),
                "usdc_size": _number(row.get("usdc_size"), field="usdc_size", position=position),
                "price": _number(row.get("price"), field="price", position=position),
                "outcome_index": _integer(
                    row.get("outcome_index"), field="outcome_index", position=position
                ),
                "transaction_hash": _text(row.get("transaction_hash")),
                "event_slug": _text(row.get("event_slug")),
                "title": _text(row.get("title")),
            }
        )
    return records


def _frame(records: Sequence[Mapping[str, Any]], dtypes: dict[str, pl.DataType]) -> pl.DataFrame:
    if records:
        return pl.DataFrame([dict(record) for record in records], schema_overrides=dtypes)
    return pl.DataFrame(schema=dtypes)


def _finite_or_none(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"expected a finite float, got bool {value!r}")
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _signed_contribution(row: Mapping[str, Any]) -> tuple[str, float] | None:
    """``(component, signed shares)`` for a balance-moving row, else ``None``."""

    type_ = str(row["type"])
    component = _COMPONENT.get(type_)
    if component is None:
        return None
    size = _finite_or_none(row["size"])
    if size is None:
        return None
    if type_ == "TRADE":
        size = size if str(row["side"]).upper() == "BUY" else -size
    elif type_ in {"MERGE", "REDEEM"}:
        size = -size
    return component, size


def _date_cut_ts(value: str) -> int:
    """Epoch seconds of ``value`` at 23:59:59 UTC (the snapshot's day end)."""

    day = _calendar_date.fromisoformat(str(value))
    midnight = datetime.combine(day, time(0, 0), tzinfo=timezone.utc)
    return int(midnight.timestamp()) + 86_400 - 1


def normalise_activity(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Canonicalise raw activity rows into ``ACTIVITY_COLUMNS``.

    Drops nothing that carries a size; sorts by
    ``(wallet, timestamp, type, transaction_hash, token_id)`` and removes exact
    duplicates so a re-fetch cannot double count.  Missing optional fields become
    ``None``; ``wallet`` and ``type`` are required.
    """

    frame = _frame(_activity_records(rows), _ACTIVITY_DTYPES)
    return frame.sort(
        ["wallet", "timestamp", "type", "transaction_hash", "token_id"],
        nulls_last=True,
    ).unique(subset=list(ACTIVITY_COLUMNS), keep="first", maintain_order=True)


def normalise_snapshots(rows: Sequence[Mapping[str, Any]], *, date: str) -> pl.DataFrame:
    """Canonicalise raw snapshot rows into ``SNAPSHOT_COLUMNS`` for ``date``."""

    day = str(date)
    _date_cut_ts(day)  # reject a malformed date before it reaches a cut
    records: list[dict[str, Any]] = []
    for position, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"snapshot[{position}] must be a mapping, got {type(row).__name__}"
            )
        wallet = row.get("wallet", row.get("proxy_wallet"))
        asset = row.get("asset", row.get("token_id"))
        records.append(
            {
                "wallet": _text(wallet),
                "date": day,
                "asset": _text(asset),
                "condition_id": _text(row.get("condition_id")),
                "outcome": _text(row.get("outcome")),
                "size": _number(row.get("size"), field="size", position=position),
                "avg_price": _number(row.get("avg_price"), field="avg_price", position=position),
                "cost_basis": _number(
                    row.get("cost_basis"), field="cost_basis", position=position
                ),
                "value": _number(row.get("value"), field="value", position=position),
            }
        )
    frame = _frame(records, _SNAPSHOT_DTYPES)
    return frame.sort(["wallet", "asset"]).unique(
        subset=list(SNAPSHOT_COLUMNS), keep="first", maintain_order=True
    )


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

    frame = activity
    if until_ts is not None:
        frame = frame.filter(
            pl.col("timestamp").is_not_null() & (pl.col("timestamp") <= int(until_ts))
        )

    # Accumulate each component as a list and fold with ``math.fsum``: a running
    # ``+`` would let a cancellation lose the low bit, and the residual is
    # supposed to be numerically meaningful.
    buckets: dict[tuple[str, str], dict[str, list[float]]] = {}
    columns = ("wallet", "token_id", "type", "side", "size")
    for row in frame.select(columns).iter_rows(named=True):
        token_id = row["token_id"]
        if token_id is None or token_id == "":
            continue
        contribution = _signed_contribution(row)
        if contribution is None:
            continue
        component, shares = contribution
        key = (str(row["wallet"]), str(token_id))
        per_type = buckets.setdefault(key, {name: [] for name in _COMPONENTS})
        per_type[component].append(shares)

    records: list[dict[str, Any]] = []
    for (wallet, token_id), per_type in buckets.items():
        components = {name: math.fsum(per_type[name]) for name in _COMPONENTS}
        shares = math.fsum(components[name] for name in _COMPONENTS)
        if abs(shares) <= SHARE_EPSILON:
            continue
        records.append(
            {
                "wallet": wallet,
                "token_id": token_id,
                "shares": shares,
                "trade_shares": components["trade_shares"],
                "split_shares": components["split_shares"],
                "merge_shares": components["merge_shares"],
                "redeem_shares": components["redeem_shares"],
            }
        )

    out = _frame(records, _LEDGER_DTYPES)
    return out.sort(list(_LEDGER_KEY))


def balance_at(activity: pl.DataFrame, wallet: str, *, ts: int) -> pl.DataFrame:
    """Balances for ``wallet`` at ``ts`` (inclusive): the position it held then."""

    cut = activity.filter(
        (pl.col("wallet") == str(wallet))
        & pl.col("timestamp").is_not_null()
        & (pl.col("timestamp") <= int(ts))
    )
    ledger = replay_balances(cut)
    return ledger.filter(pl.col("wallet") == str(wallet))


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

    wallet_list = tuple(dict.fromkeys(str(wallet) for wallet in wallets))
    date_list = tuple(dict.fromkeys(str(day) for day in dates))
    cuts = {day: _date_cut_ts(day) for day in date_list}
    last_cut = max(cuts.values()) if cuts else None

    scoped = activity
    if wallet_list:
        scoped = scoped.filter(pl.col("wallet").is_in(wallet_list))
    else:
        scoped = scoped.head(0)

    # A token's condition id is intrinsic, so either side may name it; the
    # snapshot is authoritative when both know the token.
    token_condition: dict[str, str] = {}
    for row in scoped.select(["token_id", "condition_id"]).iter_rows(named=True):
        token = row["token_id"]
        if token and token not in token_condition:
            token_condition[token] = row["condition_id"] or ""
    for row in snapshots.select(["asset", "condition_id"]).iter_rows(named=True):
        token = row["asset"]
        if token:
            token_condition[token] = row["condition_id"] or token_condition.get(token, "")

    ledger_by_cut: dict[int, pl.DataFrame] = {}
    snapshots_by_date: dict[str, pl.DataFrame] = {}
    for day, cut in cuts.items():
        ledger_by_cut[cut] = replay_balances(scoped, until_ts=cut).select(
            ["wallet", "token_id", "shares"]
        )
        snapshots_by_date[day] = snapshots.filter(pl.col("date") == day).select(
            [
                "wallet",
                pl.col("asset").alias("token_id"),
                pl.col("size").alias("snapshot_shares"),
                pl.col("condition_id").alias("snapshot_condition_id"),
            ]
        )

    per_checkpoint: list[dict[str, Any]] = []
    worst: list[dict[str, Any]] = []
    totals_ledger: list[float] = []
    totals_snapshot: list[float] = []
    totals_abs_residual: list[float] = []
    totals_signed_residual: list[float] = []
    matched_tokens = 0
    ledger_only_tokens = 0
    snapshot_only_tokens = 0
    snapshot_rows = 0

    for wallet in wallet_list:
        for day in date_list:
            ledger = ledger_by_cut[cuts[day]].filter(pl.col("wallet") == wallet)
            snapshot = snapshots_by_date[day].filter(pl.col("wallet") == wallet)
            merged = ledger.join(snapshot, on=["wallet", "token_id"], how="full")

            checkpoint_ledger: list[float] = []
            checkpoint_snapshot: list[float] = []
            checkpoint_abs: list[float] = []
            checkpoint_signed: list[float] = []
            checkpoint_ledger_only = 0
            checkpoint_snapshot_only = 0

            for row in merged.iter_rows(named=True):
                ledger_shares = row["shares"]
                snapshot_shares = row["snapshot_shares"]
                has_ledger = ledger_shares is not None
                has_snapshot = snapshot_shares is not None
                if has_ledger:
                    checkpoint_ledger.append(float(ledger_shares))
                else:
                    ledger_shares = 0.0
                if has_snapshot:
                    checkpoint_snapshot.append(float(snapshot_shares))
                    snapshot_rows += 1
                else:
                    snapshot_shares = 0.0

                if has_ledger and has_snapshot:
                    if abs(ledger_shares) > 0.0 or abs(snapshot_shares) > 0.0:
                        matched_tokens += 1
                elif has_ledger:
                    checkpoint_ledger_only += 1
                    ledger_only_tokens += 1
                else:
                    checkpoint_snapshot_only += 1
                    snapshot_only_tokens += 1

                residual = float(ledger_shares) - float(snapshot_shares)
                checkpoint_signed.append(residual)
                checkpoint_abs.append(abs(residual))
                if residual != 0.0:
                    token = row["token_id"] or ""
                    condition = row["snapshot_condition_id"]
                    if not condition:
                        condition = token_condition.get(token, "")
                    worst.append(
                        {
                            "wallet": wallet,
                            "date": day,
                            "token_id": token,
                            "condition_id": condition,
                            "ledger_shares": float(ledger_shares),
                            "snapshot_shares": float(snapshot_shares),
                            "residual_shares": residual,
                        }
                    )

            checkpoint = {
                "wallet": wallet,
                "date": day,
                "ledger_shares": math.fsum(checkpoint_ledger),
                "snapshot_shares": math.fsum(checkpoint_snapshot),
                "abs_residual_shares": math.fsum(checkpoint_abs),
                "signed_residual_shares": math.fsum(checkpoint_signed),
                "ledger_only_tokens": checkpoint_ledger_only,
                "snapshot_only_tokens": checkpoint_snapshot_only,
            }
            per_checkpoint.append(checkpoint)
            totals_ledger.append(checkpoint["ledger_shares"])
            totals_snapshot.append(checkpoint["snapshot_shares"])
            totals_abs_residual.append(checkpoint["abs_residual_shares"])
            totals_signed_residual.append(checkpoint["signed_residual_shares"])

    by_type_rows = scoped
    if last_cut is not None:
        by_type_rows = by_type_rows.filter(
            pl.col("timestamp").is_not_null() & (pl.col("timestamp") <= last_cut)
        )
    type_counts: dict[str, int] = {}
    type_shares: dict[str, list[float]] = {}
    for row in by_type_rows.select(["type", "side", "size"]).iter_rows(named=True):
        type_ = str(row["type"])
        type_counts[type_] = type_counts.get(type_, 0) + 1
        type_shares.setdefault(type_, [])
        contribution = _signed_contribution(row)
        if contribution is not None:
            type_shares[type_].append(contribution[1])
    by_type = {
        type_: {"rows": type_counts[type_], "shares": math.fsum(type_shares[type_])}
        for type_ in sorted(type_counts)
    }

    total_ledger = math.fsum(totals_ledger)
    total_snapshot = math.fsum(totals_snapshot)
    total_abs_residual = math.fsum(totals_abs_residual)
    total_signed_residual = math.fsum(totals_signed_residual)
    if snapshot_rows == 0:
        unexplained_fraction: float | None = None
    else:
        unexplained_fraction = max(
            0.0, total_abs_residual / max(total_snapshot, SHARE_EPSILON)
        )

    worst.sort(
        key=lambda item: (
            -abs(item["residual_shares"]),
            item["wallet"],
            item["date"],
            item["token_id"],
        )
    )

    return {
        "schema": LEDGER_SCHEMA,
        "wallets": len(wallet_list),
        "dates": len(date_list),
        "checkpoints": len(wallet_list) * len(date_list),
        "summary": {
            "ledger_shares": total_ledger,
            "snapshot_shares": total_snapshot,
            "abs_residual_shares": total_abs_residual,
            "signed_residual_shares": total_signed_residual,
            "matched_tokens": matched_tokens,
            "ledger_only_tokens": ledger_only_tokens,
            "snapshot_only_tokens": snapshot_only_tokens,
            "unexplained_fraction": unexplained_fraction,
            "by_type": by_type,
        },
        "per_checkpoint": per_checkpoint,
        "worst_tokens": worst[:50],
    }
