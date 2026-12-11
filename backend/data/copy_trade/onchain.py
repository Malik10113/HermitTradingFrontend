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
from typing import Any, Collection, Mapping, Sequence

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
    "TOKEN_MAP_COLUMNS",
    "TOKEN_MAP_SCHEMA",
    "balance_at",
    "normalise_activity",
    "normalise_snapshots",
    "reconcile",
    "replay_balances",
    "tape_trades_frame",
]

SHARE_EPSILON = 1e-9

ACTIVITY_SCHEMA = "copy_trade_onchain_activity_v1"
SNAPSHOT_SCHEMA = "copy_trade_onchain_snapshots_v1"
LEDGER_SCHEMA = "copy_trade_onchain_ledger_v1"
TOKEN_MAP_SCHEMA = "copy_trade_token_map_v1"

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

#: The bridge between a tape row (``condition_id`` + YES/NO ``token_symbol``)
#: and the decimal ERC-1155 ``token_id`` every activity row carries.
TOKEN_MAP_COLUMNS: tuple[str, ...] = (
    "condition_id",
    "token_id",
    "outcome_index",
    "outcome",
    "neg_risk",
)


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

TOKEN_MAP_DTYPES: dict[str, pl.DataType] = {
    "condition_id": pl.Utf8(),
    "token_id": pl.Utf8(),
    "outcome_index": pl.Int32(),
    "outcome": pl.Utf8(),
    "neg_risk": pl.Boolean(),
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


def _trade_side(value: Any) -> str | None:
    """``"BUY"`` or ``"SELL"`` (case-insensitive); ``None`` for any other side.

    A missing, empty or unrecognised side is not a direction, so the row moves
    no balance rather than being guessed into a sell.
    """

    if not isinstance(value, str):
        return None
    upper = value.upper()
    return upper if upper in {"BUY", "SELL"} else None


def _side_normal(frame: pl.DataFrame) -> pl.Series:
    """``_trade_side`` of every row's side as a Utf8 series (``None`` = unclassified).

    One call per distinct side value, not per row.
    """

    sides = frame.get_column("side").to_list()
    normal = {value: _trade_side(value) for value in set(sides)}
    return pl.Series("side", [normal[value] for value in sides], dtype=pl.Utf8)


def _balance_contributions(frame: pl.DataFrame) -> pl.DataFrame:
    """One row per balance-moving row: ``(wallet, token_id, timestamp, type, component, shares)``.

    Vectorised form of the row rule: the type must be in ``_COMPONENT``, the size
    finite, and a ``TRADE`` must carry a BUY or SELL side (``+`` / ``-``).
    ``MERGE`` and ``REDEEM`` subtract, ``SPLIT`` adds.  Tokens are not filtered.
    """

    base = frame.select(
        pl.col("wallet").cast(pl.Utf8).fill_null("None"),
        pl.col("token_id").cast(pl.Utf8),
        pl.col("timestamp"),
        pl.col("type").cast(pl.Utf8).fill_null("None"),
        pl.col("size").cast(pl.Float64),
    ).with_columns(side=_side_normal(frame))
    is_trade = pl.col("type") == "TRADE"
    shares = (
        pl.when(is_trade & (pl.col("side") == "BUY")).then(pl.col("size"))
        .when(is_trade & (pl.col("side") == "SELL")).then(-pl.col("size"))
        .when(pl.col("type") == "SPLIT").then(pl.col("size"))
        .when(pl.col("type").is_in(["MERGE", "REDEEM"])).then(-pl.col("size"))
    )
    component = (
        pl.when(is_trade).then(pl.lit("trade_shares"))
        .when(pl.col("type") == "SPLIT").then(pl.lit("split_shares"))
        .when(pl.col("type") == "MERGE").then(pl.lit("merge_shares"))
        .when(pl.col("type") == "REDEEM").then(pl.lit("redeem_shares"))
    )
    return (
        base.with_columns(component=component, shares=shares)
        .filter(
            pl.col("size").is_finite().fill_null(False)
            & pl.col("component").is_not_null()
            & pl.col("shares").is_not_null()
        )
        .select(["wallet", "token_id", "timestamp", "type", "component", "shares"])
    )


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


def _index_order(value: Any) -> int:
    """Sort key for ``outcome_index``; a malformed value sorts first, never raises."""

    if value is None:
        return -1
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _token_reference(
    token_map: pl.DataFrame | Sequence[Mapping[str, Any]] | Mapping[Any, Any],
    *,
    assets: Collection[str] | None = None,
) -> dict[tuple[str, str], tuple[str, int | None]]:
    """``(condition_id, YES|NO)`` -> ``(token_id, outcome_index)``.

    A condition can appear under more than one token module on the endpoint, so
    rows are ordered deterministically.  ``assets`` (the token ids a snapshot
    actually holds) breaks a tie in favour of the module the wallet holds;
    otherwise the lowest token id wins.  The ``(condition, outcome)`` and
    ``(condition, outcome_index)`` keys both resolve to the same token, and
    ``YES``/``NO`` are compared case-insensitively.
    """

    rows: Sequence[Mapping[str, Any]]
    if isinstance(token_map, pl.DataFrame):
        rows = token_map.to_dicts()
    elif isinstance(token_map, Mapping):
        reference: dict[tuple[str, str], tuple[str, int | None]] = {}
        for key in sorted(
            token_map, key=lambda item: (str(item[0]).lower(), str(item[1]).upper())
        ):
            condition = str(key[0]).strip().lower()
            symbol = str(key[1]).strip().upper()
            value = token_map[key]
            if isinstance(value, Mapping):
                token_id = _text(value.get("token_id")).strip()
                raw_index = value.get("outcome_index")
            elif isinstance(value, (tuple, list)):
                token_id = _text(value[0]).strip() if value else ""
                raw_index = value[1] if len(value) > 1 else None
            else:
                token_id = _text(value).strip()
                raw_index = None
            if not condition or not token_id:
                continue
            try:
                index = None if raw_index is None else int(raw_index)
            except (TypeError, ValueError):
                index = None
            reference.setdefault((condition, symbol), (token_id, index))
        return reference
    else:
        rows = token_map

    ordered = sorted(
        rows,
        key=lambda row: (
            _text(row.get("condition_id")).strip().lower(),
            _index_order(row.get("outcome_index")),
            _text(row.get("token_id")),
        ),
    )
    preferred = {str(value) for value in (assets or ())}
    candidates: dict[tuple[str, str], list[tuple[str, int | None]]] = {}
    for row in ordered:
        condition = _text(row.get("condition_id")).strip().lower()
        token_id = _text(row.get("token_id")).strip()
        if not condition or not token_id:
            continue
        outcome_index = row.get("outcome_index")
        index: int | None
        try:
            index = None if outcome_index is None else int(outcome_index)
        except (TypeError, ValueError):
            index = None
        keys = []
        outcome = _text(row.get("outcome")).strip().upper()
        if outcome:
            keys.append((condition, outcome))
        if index in (0, 1):
            keys.append((condition, "YES" if index == 0 else "NO"))
        for key in keys:
            candidates.setdefault(key, []).append((token_id, index))

    reference: dict[tuple[str, str], tuple[str, int | None]] = {}
    for key, options in candidates.items():
        held = [option for option in options if option[0] in preferred]
        reference[key] = held[0] if held else options[0]
    return reference


def _exact_int(value: Any, *, field: str, position: int) -> int | None:
    """An exact integer, or ``None`` for a missing value; fractional is a bug."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"tape[{position}] {field} must be an integer, got bool {value!r}")
    number = float(value)
    if not math.isfinite(number) or not number.is_integer():
        raise ValueError(f"tape[{position}] {field} must be an integer, got {value!r}")
    return int(number)


_TAPE_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "side",
    "timestamp",
    "exec_price",
    "cost_usd",
    "signed_tokens",
)


def tape_trades_frame(
    tape: pl.DataFrame,
    *,
    wallets: Sequence[str],
    token_map: pl.DataFrame | Sequence[Mapping[str, Any]],
    assets: Collection[str] | None = None,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Turn tape fills into canonical ``ACTIVITY_COLUMNS`` ``TRADE`` rows.

    The scoped ``/v2/activity`` fetch omits ``TRADE`` rows; the football tape
    supplies them.  A tape row names its outcome by ``token_symbol`` (``YES`` or
    ``NO``), so the decimal ERC-1155 ``token_id`` comes from ``token_map`` on
    ``(condition_id, token_symbol)``.  A row whose condition is absent from the
    map is **dropped and counted** -- never guessed.

    ``size`` is ``abs(signed_tokens)`` and falls back to
    ``abs(cost_usd / exec_price)`` when the signed size is missing or zero.
    ``side`` is stored verbatim; :func:`replay_balances` gives it the sign.

    Returns the frame (ordered by ``wallet, timestamp, token_id``) and a report
    ``{"rows", "unmapped_rows", "unmapped_conditions"}`` whose condition list is
    the first 20 unmapped conditions in sorted order.
    """

    wallet_list = tuple(dict.fromkeys(str(wallet) for wallet in wallets))
    reference = _token_reference(token_map, assets=assets)

    records: list[dict[str, Any]] = []
    unmapped_rows = 0
    unmapped_conditions: set[str] = set()

    if tape.height and wallet_list:
        missing = [column for column in _TAPE_COLUMNS if column not in tape.columns]
        if missing:
            raise ValueError(
                "tape is missing required column(s): " + ", ".join(missing)
            )
        scoped = tape.filter(
            pl.col("wallet").cast(pl.Utf8).is_in(list(wallet_list))
        )
        for position, row in enumerate(scoped.iter_rows(named=True)):
            condition = _text(row["condition_id"]).strip().lower()
            symbol = _text(row["token_symbol"]).strip().upper()
            found = reference.get((condition, symbol))
            if found is None:
                unmapped_rows += 1
                if condition:
                    unmapped_conditions.add(condition)
                continue
            token_id, outcome_index = found

            cost = _finite_or_none(row["cost_usd"])
            price = _finite_or_none(row["exec_price"])
            signed = _finite_or_none(row["signed_tokens"])
            if signed is not None and abs(signed) > 0:
                size: float | None = abs(signed)
            elif cost is not None and price not in (None, 0.0):
                size = abs(cost) / abs(price)
            else:
                size = None

            records.append(
                {
                    "wallet": _text(row["wallet"]),
                    "timestamp": _exact_int(
                        row["timestamp"], field="timestamp", position=position
                    ),
                    "type": "TRADE",
                    "condition_id": condition,
                    "token_id": token_id,
                    "side": _text(row["side"]),
                    "size": size,
                    "usdc_size": None if cost is None else abs(cost),
                    "price": price,
                    "outcome_index": outcome_index,
                    "transaction_hash": "",
                    "event_slug": "",
                    "title": "",
                }
            )

    frame = _frame(records, _ACTIVITY_DTYPES).select(ACTIVITY_COLUMNS)
    if frame.height:
        frame = frame.sort(
            ["wallet", "timestamp", "token_id"], nulls_last=True
        )
    report = {
        "rows": int(frame.height),
        "unmapped_rows": int(unmapped_rows),
        "unmapped_conditions": sorted(unmapped_conditions)[:20],
    }
    return frame, report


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

    ``TRADE`` adds ``size`` when ``side`` is ``BUY`` and subtracts it when
    ``side`` is ``SELL`` (case-insensitive).  A ``TRADE`` with any other side,
    including missing, empty or unknown, moves no balance; it is counted as
    unclassified by :func:`reconcile`.  ``SPLIT`` adds, ``MERGE`` and
    ``REDEEM`` subtract.  Every other type is ignored for the balance (it stays
    in the activity frame and is counted by :func:`reconcile`).  Rows without a
    ``token_id`` are ignored here.

    Returns ``LEDGER_COLUMNS`` rows with one row per wallet/token that ever had a
    non-zero balance under ``SHARE_EPSILON``.  ``shares`` is the signed total and
    the four component columns are its per-type contributions, so a residual can
    be attributed to the event type that caused it.
    """

    return _ledger_from_contributions(_balance_contributions(activity), until_ts=until_ts)


def _ledger_from_contributions(
    contributions: pl.DataFrame, *, until_ts: int | None
) -> pl.DataFrame:
    """Per-``(wallet, token_id)`` ledger from :func:`_balance_contributions` rows.

    Each component is the ``math.fsum`` of its group, so the result does not depend
    on row order; the fold ``fsum(components)`` is the same as before.
    """

    frame = contributions
    if until_ts is not None:
        frame = frame.filter(
            pl.col("timestamp").is_not_null() & (pl.col("timestamp") <= int(until_ts))
        )
    rows = (
        frame.filter(pl.col("token_id").is_not_null() & (pl.col("token_id") != ""))
        .select(["wallet", "token_id", "component", "shares"])
        .iter_rows()
    )
    buckets: dict[tuple[str, str], dict[str, list[float]]] = {}
    for wallet, token_id, component, shares_value in rows:
        per_type = buckets.get((wallet, token_id))
        if per_type is None:
            per_type = {name: [] for name in _COMPONENTS}
            buckets[(wallet, token_id)] = per_type
        per_type[component].append(shares_value)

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


def _partition_by_wallet(frame: pl.DataFrame) -> dict[str, pl.DataFrame]:
    """``wallet -> rows`` for one frame, keeping each wallet's rows in frame order."""

    parts: dict[str, pl.DataFrame] = {}
    for key, part in frame.partition_by("wallet", as_dict=True, maintain_order=True).items():
        wallet = key[0] if isinstance(key, tuple) else key
        parts[str(wallet)] = part
    return parts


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
            "unclassified_trade_rows": <int>,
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
    contributions = _balance_contributions(scoped)
    for day, cut in cuts.items():
        ledger_by_cut[cut] = _ledger_from_contributions(contributions, until_ts=cut).select(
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

    # One partition per frame, order-preserving: each (wallet, date) reads the same
    # rows, in the same order, as a per-pair ``filter`` would.
    ledger_parts: dict[int, dict[str, pl.DataFrame]] = {
        cut: _partition_by_wallet(frame) for cut, frame in ledger_by_cut.items()
    }
    snapshot_parts: dict[str, dict[str, pl.DataFrame]] = {
        day: _partition_by_wallet(frame) for day, frame in snapshots_by_date.items()
    }

    for wallet in wallet_list:
        for day in date_list:
            ledger = ledger_parts[cuts[day]].get(wallet)
            if ledger is None:
                ledger = ledger_by_cut[cuts[day]].head(0)
            snapshot = snapshot_parts[day].get(wallet)
            if snapshot is None:
                snapshot = snapshots_by_date[day].head(0)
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
    type_names = by_type_rows.get_column("type").cast(pl.Utf8).fill_null("None").to_list()
    sides_normal = _side_normal(by_type_rows).to_list()
    type_counts: dict[str, int] = {}
    for type_ in type_names:
        type_counts[type_] = type_counts.get(type_, 0) + 1
    unclassified_trade_rows = sum(
        1
        for type_, side in zip(type_names, sides_normal)
        if type_ == "TRADE" and side is None
    )
    shares_by_type = {
        type_: values
        for type_, values in _balance_contributions(by_type_rows)
        .group_by("type")
        .agg(pl.col("shares"))
        .iter_rows()
    }
    by_type = {
        type_: {
            "rows": type_counts[type_],
            "shares": math.fsum(shares_by_type.get(type_, [])),
        }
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
            "unclassified_trade_rows": unclassified_trade_rows,
        },
        "per_checkpoint": per_checkpoint,
        "worst_tokens": worst[:50],
    }
