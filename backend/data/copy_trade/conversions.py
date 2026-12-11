"""Attribute full-set NegRisk ``CONVERSION`` rows to deterministic YES/NO legs.

The activity feed records a NegRisk conversion as one ``CONVERSION`` row that
carries no ``token_id``: a wallet burns ``S`` NO shares on one outcome and is
minted ``S`` YES shares on every *other* outcome of the same event.  The row is
inert for the balance replay in
:mod:`backend.data.copy_trade.onchain` because its token is unknown.

This module supplies the missing bridge.  It resolves each ``CONVERSION`` row to
its event through the market structure — the row's unique ``event_slug`` first,
its ``condition_id`` only as a fallback — picks the burned NO token from the
wallet's prior balance, or from an explicit cut-scoped ``holdings`` frame, and
rewrites the row as ordinary ``TRADE`` rows: ``SELL`` the burned NO token,
``BUY`` the YES token of every other outcome.  ``onchain.replay_balances`` can
then consume the expanded activity unchanged; ``APPLIED_TYPES`` is not touched.

A row is never guessed.  Zero or multiple candidate NO tokens, a missing
timestamp, an unknown event, a row whose slug and condition name different
events, or a partial (``usdc_size != 0``) row without a unique exact holdings
match stays ``CONVERSION`` and is reported as ``unattributed`` with a stable
reason code.  An ``unattributed`` record still carries the resolved event and,
when exactly one NO candidate was seen, that token, so the failure is
inspectable.

Near-identical ``CONVERSION`` rows (same wallet, transaction hash, event and
shares, differing only in a label) are booked once: the later row is dropped
before expansion and counted as ``duplicate_conversion_rows``.  A ``holdings``
frame must carry a ``timestamp`` column; only rows at or before a conversion's
timestamp may supply its burned leg, so an end-of-period snapshot cannot pick a
token the wallet acquired after the conversion.  Same-timestamp activity is
treated as prior to the conversion (inclusive ``<=``), matching
:func:`backend.data.copy_trade.onchain.balance_at`.

Deterministic: no I/O, no clock, no randomness.  Research only: no orders, no
venue credentials, no profitability claim.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

import polars as pl

from .onchain import ACTIVITY_COLUMNS, APPLIED_TYPES, SHARE_EPSILON

__all__ = [
    "ATTRIBUTION_SCHEMA",
    "CONVERSION_LEG_COLUMNS",
    "EVENT_MAP_COLUMNS",
    "ConversionPlan",
    "attribution_summary",
    "build_event_map",
    "conversion_legs",
    "conversion_plan",
    "expand_conversions",
]

#: One row per market/outcome inside an event.  ``token1`` is YES, ``token2``
#: is NO — the wire order, never the answer label.
EVENT_MAP_COLUMNS: tuple[str, ...] = (
    "event_id",
    "event_slug",
    "condition_id",
    "yes_token_id",
    "no_token_id",
    "n_outcomes",
)

#: One row per attributed leg, or one ``unattributed`` row per conversion.
CONVERSION_LEG_COLUMNS: tuple[str, ...] = (
    "wallet",
    "timestamp",
    "transaction_hash",
    "event_id",
    "event_slug",
    "burned_condition_id",
    "burned_token_id",
    "token_id",
    "side",
    "shares",
    "leg_role",
    "status",
    "reason",
)

ATTRIBUTION_SCHEMA = "copy_trade_conversion_attribution_v1"

_LEG_DTYPES: dict[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "timestamp": pl.Int64,
    "transaction_hash": pl.Utf8,
    "event_id": pl.Utf8,
    "event_slug": pl.Utf8,
    "burned_condition_id": pl.Utf8,
    "burned_token_id": pl.Utf8,
    "token_id": pl.Utf8,
    "side": pl.Utf8,
    "shares": pl.Float64,
    "leg_role": pl.Utf8,
    "status": pl.Utf8,
    "reason": pl.Utf8,
}

#: Reference frame a ``holdings`` argument must satisfy: one row per
#: ``(wallet, token_id, timestamp)`` with the wallet's share balance at that
#: timestamp.  ``timestamp`` is epoch seconds, same unit as activity.
_HOLDING_COLUMNS: tuple[str, ...] = ("wallet", "token_id", "shares", "timestamp")

#: Reason codes for a conversion that could not be expanded.
_REASON_EVENT_UNRESOLVED = "event_unresolved"
_REASON_EVENT_AMBIGUOUS = "event_ambiguous"
_REASON_EVENT_CONFLICT = "event_slug_condition_conflict"
_REASON_EVENT_SINGLE_OUTCOME = "event_single_outcome"
_REASON_MISSING_TIMESTAMP = "missing_timestamp"
_REASON_INVALID_SIZE = "invalid_size"
_REASON_NO_BALANCE = "no_no_balance"
_REASON_AMBIGUOUS_BALANCE = "ambiguous_no_balance"
_REASON_INSUFFICIENT_BALANCE = "insufficient_no_balance"
_REASON_USDC_NO_HOLDINGS = "usdc_nonzero_no_holdings"
_REASON_USDC_NOT_EXACT = "usdc_nonzero_not_exact"
#: An attributed row whose ``usdc_size`` was non-zero but whose unique holdings
#: candidate covered ``size`` exactly.  Kept visible rather than silently clean.
_REASON_USDC_FLAGGED = "usdc_nonzero_unique_exact_holdings"

_ATTRIBUTED = "attributed"
_UNATTRIBUTED = "unattributed"


@dataclass(frozen=True)
class _Outcome:
    event_id: str
    event_slug: str
    condition_id: str
    yes_token_id: str
    no_token_id: str


@dataclass(frozen=True)
class _Leg:
    condition_id: str
    token_id: str
    side: str
    role: str


@dataclass(frozen=True)
class _Resolution:
    """One ``CONVERSION`` row, attributed (with legs) or not."""

    row_index: int
    wallet: str
    timestamp: int | None
    transaction_hash: str
    event_id: str
    event_slug: str
    burned_condition_id: str
    burned_token_id: str
    shares: float | None
    status: str
    reason: str
    legs: tuple[_Leg, ...]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _missing(frame: pl.DataFrame, required: tuple[str, ...]) -> list[str]:
    present = set(frame.columns)
    return [column for column in required if column not in present]


def _require_columns(frame: pl.DataFrame, required: tuple[str, ...], *, label: str) -> None:
    missing = _missing(frame, required)
    if missing:
        raise ValueError(f"{label} is missing column(s): " + ", ".join(missing))


def _validate_activity(activity: pl.DataFrame) -> None:
    _require_columns(activity, ACTIVITY_COLUMNS, label="activity")


def _validate_event_map(event_map: pl.DataFrame) -> None:
    _require_columns(event_map, EVENT_MAP_COLUMNS, label="event map")


# ---------------------------------------------------------------------------
# Event map
# ---------------------------------------------------------------------------


def build_event_map(markets: pl.DataFrame) -> pl.DataFrame:
    """One row per market outcome, with ``token1`` as YES and ``token2`` as NO.

    ``n_outcomes`` is the number of distinct markets in the row's event.
    Duplicate condition ids exist upstream (one condition is listed under two
    event ids); one row per ``(event_id, condition_id)`` pair is kept, resolved
    deterministically by sorting, never by trusting input order.  Keeping both
    pairs is what lets a caller detect that a condition is shared by two events
    instead of silently collapsing it onto the first.
    """

    _require_columns(
        markets,
        ("condition_id", "token1", "token2", "event_id", "event_slug"),
        label="markets",
    )

    map_ = markets.select(
        pl.col("event_id").cast(pl.Utf8),
        pl.col("event_slug").cast(pl.Utf8).fill_null(""),
        pl.col("condition_id").cast(pl.Utf8),
        pl.col("token1").cast(pl.Utf8).alias("yes_token_id"),
        pl.col("token2").cast(pl.Utf8).alias("no_token_id"),
    ).filter(
        (pl.col("event_id") != "")
        & (pl.col("condition_id") != "")
        & (pl.col("yes_token_id") != "")
        & (pl.col("no_token_id") != "")
    )

    map_ = map_.sort(["event_id", "condition_id", "event_slug"]).unique(
        subset=["event_id", "condition_id"], keep="first", maintain_order=True
    )
    map_ = map_.with_columns(
        pl.len().over("event_id").cast(pl.Int64).alias("n_outcomes")
    )
    return map_.sort(["event_id", "condition_id"]).select(EVENT_MAP_COLUMNS)


def _event_index(
    event_map: pl.DataFrame,
) -> tuple[
    dict[str, tuple[_Outcome, ...]],
    dict[str, set[str]],
    dict[str, tuple[_Outcome, ...]],
]:
    """``condition -> outcomes``, ``slug -> event ids``, ``event -> outcomes``.

    A condition shared by two events appears under both, so a caller can see
    every event the condition names before choosing one.
    """

    by_condition: dict[str, list[_Outcome]] = {}
    slug_events: dict[str, set[str]] = {}
    by_event: dict[str, list[_Outcome]] = {}
    for row in event_map.iter_rows(named=True):
        event_id = str(row["event_id"])
        outcome = _Outcome(
            event_id=event_id,
            event_slug=str(row["event_slug"] or ""),
            condition_id=str(row["condition_id"]),
            yes_token_id=str(row["yes_token_id"]),
            no_token_id=str(row["no_token_id"]),
        )
        by_condition.setdefault(outcome.condition_id, []).append(outcome)
        by_event.setdefault(event_id, []).append(outcome)
        if outcome.event_slug:
            slug_events.setdefault(outcome.event_slug, set()).add(event_id)
    return (
        {
            condition: tuple(sorted(items, key=lambda item: item.event_id))
            for condition, items in by_condition.items()
        },
        slug_events,
        {
            event: tuple(sorted(items, key=lambda item: item.condition_id))
            for event, items in by_event.items()
        },
    )


# ---------------------------------------------------------------------------
# Holdings
# ---------------------------------------------------------------------------


def _holdings_index(
    holdings: pl.DataFrame,
) -> dict[str, dict[str, list[tuple[int, float]]]]:
    """``wallet -> token -> sorted [(timestamp, shares)]``, cut-scoped by caller.

    The frame must be timestamped: a wallet's balance is only knowable at a
    time, so an unscoped end-of-period snapshot is refused rather than used to
    pick a token the wallet held after the conversion.  Duplicate rows at the
    same timestamp are summed by :func:`_holdings_at`.
    """

    _require_columns(holdings, _HOLDING_COLUMNS, label="holdings")
    buckets: dict[str, dict[str, list[tuple[int, float]]]] = {}
    for row in holdings.select(list(_HOLDING_COLUMNS)).iter_rows(named=True):
        token = str(row["token_id"] or "")
        wallet = str(row["wallet"] or "")
        shares = row["shares"]
        timestamp = row["timestamp"]
        if not wallet or not token or shares is None or timestamp is None:
            continue
        number = float(shares)
        if not math.isfinite(number):
            continue
        buckets.setdefault(wallet, {}).setdefault(token, []).append(
            (int(timestamp), number)
        )
    for per_token in buckets.values():
        for series in per_token.values():
            series.sort(key=lambda item: item[0])
    return buckets


def _holdings_at(
    wallet_holdings: Mapping[str, list[tuple[int, float]]] | None,
    cut: int,
) -> dict[str, float] | None:
    """The wallet's balance per token from the latest row at or before ``cut``."""

    if wallet_holdings is None:
        return None
    balances: dict[str, float] = {}
    for token, series in wallet_holdings.items():
        eligible = [item for item in series if item[0] <= cut]
        if not eligible:
            continue
        latest = max(item[0] for item in eligible)
        balances[token] = math.fsum(
            shares for timestamp, shares in eligible if timestamp == latest
        )
    return balances


# ---------------------------------------------------------------------------
# Balance replay
# ---------------------------------------------------------------------------


def _trade_side_sign(side: Any) -> float | None:
    """``+1.0`` for ``BUY``, ``-1.0`` for ``SELL`` (case-insensitive), else ``None``.

    Mirrors ``onchain._trade_side``: a missing, empty or unknown side moves no
    balance and is never read as a sell.
    """

    if not isinstance(side, str):
        return None
    upper = side.upper()
    if upper == "BUY":
        return 1.0
    if upper == "SELL":
        return -1.0
    return None


def _applied_delta(row: Mapping[str, Any]) -> tuple[str, float] | None:
    """``(token_id, signed shares)`` for a balance-moving row, else ``None``.

    Mirrors ``onchain._signed_contribution``: ``TRADE`` signs by ``side`` (and
    contributes nothing for any side other than BUY/SELL), ``SPLIT`` adds,
    ``MERGE``/``REDEEM`` subtract.  A ``CONVERSION`` row is not applied here —
    expanding it first is what makes it countable.
    """

    type_ = str(row["type"])
    if type_ not in APPLIED_TYPES:
        return None
    token = str(row["token_id"] or "")
    size = row["size"]
    if not token or size is None:
        return None
    number = float(size)
    if not math.isfinite(number):
        return None
    if type_ == "TRADE":
        sign = _trade_side_sign(row["side"])
        if sign is None:
            return None
        number = sign * number
    elif type_ in {"MERGE", "REDEEM"}:
        number = -number
    return token, number


def _eps(size: float) -> float:
    return SHARE_EPSILON * max(1.0, abs(size))


def _finite_size(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _usdc_nonzero(value: Any) -> bool:
    if value is None:
        return False
    number = float(value)
    return math.isfinite(number) and abs(number) > SHARE_EPSILON


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def _resolve(
    activity: pl.DataFrame,
    event_map: pl.DataFrame,
    holdings: pl.DataFrame | None,
) -> tuple[list[_Resolution], int, set[int]]:
    """Resolve every ``CONVERSION`` row, in canonical activity order.

    Returns the resolutions, the number of duplicate conversion rows recognised
    by ``(wallet, transaction_hash, event_id, shares)`` and the activity
    positions dropped as duplicates, so the activity books one leg set per
    conversion.
    """

    _validate_activity(activity)
    _validate_event_map(event_map)

    by_condition, slug_events, by_event = _event_index(event_map)
    holdings_by_wallet = _holdings_index(holdings) if holdings is not None else None

    ordered = activity.with_row_index("__position").sort(
        ["wallet", "timestamp", "type", "transaction_hash", "token_id"],
        nulls_last=True,
    )
    # Only a wallet that holds a CONVERSION row can produce a resolution, so the
    # other wallets are never materialised.  Each kept row carries just the
    # columns read below.
    wallet_key = pl.col("wallet").cast(pl.Utf8).fill_null("None")
    conversion_wallets = (
        ordered.filter(pl.col("type") == "CONVERSION")
        .select(wallet_key.alias("__wallet"))
        .get_column("__wallet")
        .unique()
        .to_list()
    )
    ordered = ordered.filter(wallet_key.is_in(conversion_wallets)).select(
        [
            "__position",
            "wallet",
            "timestamp",
            "type",
            "transaction_hash",
            "token_id",
            "side",
            "size",
            "usdc_size",
            "event_slug",
            "condition_id",
        ]
    )
    rows_by_wallet: dict[str, list[dict[str, Any]]] = {}
    for row in ordered.iter_rows(named=True):
        rows_by_wallet.setdefault(str(row["wallet"]), []).append(row)

    resolutions: list[_Resolution] = []
    duplicate_rows = 0
    dropped_positions: set[int] = set()
    for wallet in sorted(rows_by_wallet):
        moves: list[tuple[int, str, float]] = []
        conversions: list[dict[str, Any]] = []
        for row in rows_by_wallet[wallet]:
            if str(row["type"]) == "CONVERSION":
                conversions.append(row)
                continue
            delta = _applied_delta(row)
            if delta is None or row["timestamp"] is None:
                continue
            moves.append((int(row["timestamp"]), delta[0], delta[1]))

        # Deltas are appended in canonical order (already timestamp-ascending),
        # so a single forward pointer exposes the balance just before each
        # conversion, same-timestamp rows included (inclusive `<=`).
        balances: dict[str, list[float]] = {}
        pointer = 0
        wallet_holdings = (
            holdings_by_wallet.get(wallet, {}) if holdings_by_wallet is not None else None
        )
        seen: set[tuple[str, str, str, float]] = set()

        for row in conversions:
            timestamp = row["timestamp"]
            size = _finite_size(row["size"])

            event_id, event_slug, reason = _resolve_event(
                row, by_condition, slug_events
            )
            if not event_id:
                resolutions.append(_unattributed(row, wallet, reason, size))
                continue

            outcomes = by_event.get(event_id, ())
            if len(outcomes) < 2:
                resolutions.append(
                    _unattributed(
                        row,
                        wallet,
                        _REASON_EVENT_SINGLE_OUTCOME,
                        size,
                        event_id=event_id,
                        event_slug=event_slug,
                    )
                )
                continue

            if timestamp is None:
                resolutions.append(
                    _unattributed(
                        row,
                        wallet,
                        _REASON_MISSING_TIMESTAMP,
                        size,
                        event_id=event_id,
                        event_slug=event_slug,
                    )
                )
                continue
            if size is None or size <= SHARE_EPSILON:
                resolutions.append(
                    _unattributed(
                        row,
                        wallet,
                        _REASON_INVALID_SIZE,
                        size,
                        event_id=event_id,
                        event_slug=event_slug,
                    )
                )
                continue

            transaction_hash = str(row["transaction_hash"] or "")
            if transaction_hash:
                key = (wallet, transaction_hash, event_id, size)
                if key in seen:
                    # A re-fetched / re-titled duplicate of a row already
                    # resolved: never book its legs twice.
                    duplicate_rows += 1
                    dropped_positions.add(int(row["__position"]))
                    continue
                seen.add(key)

            cut = int(timestamp)
            while pointer < len(moves) and moves[pointer][0] <= cut:
                _, token, delta = moves[pointer]
                balances.setdefault(token, []).append(delta)
                pointer += 1

            scoped_holdings = _holdings_at(wallet_holdings, cut)
            partial_usdc = _usdc_nonzero(row["usdc_size"])
            burned, reason, candidate = _pick_burned(
                scoped_holdings,
                balances,
                outcomes,
                size=size,
            )
            if burned is None:
                resolutions.append(
                    _unattributed(
                        row,
                        wallet,
                        reason,
                        size,
                        event_id=event_id,
                        event_slug=event_slug,
                        burned_outcome=candidate,
                    )
                )
                continue
            burned_outcome, balance = burned

            if partial_usdc:
                if scoped_holdings is None:
                    resolutions.append(
                        _unattributed(
                            row,
                            wallet,
                            _REASON_USDC_NO_HOLDINGS,
                            size,
                            event_id=event_id,
                            event_slug=event_slug,
                            burned_outcome=burned_outcome,
                        )
                    )
                    continue
                if abs(balance - size) > _eps(size):
                    resolutions.append(
                        _unattributed(
                            row,
                            wallet,
                            _REASON_USDC_NOT_EXACT,
                            size,
                            event_id=event_id,
                            event_slug=event_slug,
                            burned_outcome=burned_outcome,
                        )
                    )
                    continue

            legs = (
                _Leg(
                    burned_outcome.condition_id,
                    burned_outcome.no_token_id,
                    "SELL",
                    "burn_no",
                ),
                *tuple(
                    _Leg(outcome.condition_id, outcome.yes_token_id, "BUY", "mint_yes")
                    for outcome in outcomes
                    if outcome.condition_id != burned_outcome.condition_id
                ),
            )
            if scoped_holdings is None:
                # Replay mode: the burn consumes the NO shares, so a later
                # conversion cannot be attributed against them again.
                balances.setdefault(burned_outcome.no_token_id, []).append(-float(size))
            resolutions.append(
                _Resolution(
                    row_index=int(row["__position"]),
                    wallet=wallet,
                    timestamp=cut,
                    transaction_hash=transaction_hash,
                    event_id=event_id,
                    event_slug=event_slug,
                    burned_condition_id=burned_outcome.condition_id,
                    burned_token_id=burned_outcome.no_token_id,
                    shares=size,
                    status=_ATTRIBUTED,
                    reason=_REASON_USDC_FLAGGED if partial_usdc else "",
                    legs=legs,
                )
            )

    resolutions.sort(key=lambda item: item.row_index)
    return resolutions, duplicate_rows, dropped_positions


def _resolve_event(
    row: Mapping[str, Any],
    by_condition: Mapping[str, tuple[_Outcome, ...]],
    slug_events: Mapping[str, set[str]],
) -> tuple[str, str, str]:
    """``(event_id, event_slug, reason)``; empty ids mean unresolved.

    The row's ``event_slug`` wins when it names exactly one event.
    ``condition_id`` is a fallback only when the slug is absent, unknown or
    names several events, and only when the condition itself names one event.
    When the slug and the condition resolve to disjoint events the row is
    refused: attributing it to either would be a guess.
    """

    slug = str(row["event_slug"] or "")
    condition = str(row["condition_id"] or "")
    slug_ids = set(slug_events.get(slug, set())) if slug else set()
    condition_outcomes = by_condition.get(condition, ()) if condition else ()
    condition_ids = {outcome.event_id for outcome in condition_outcomes}

    if slug_ids and condition_ids and slug_ids.isdisjoint(condition_ids):
        return "", "", _REASON_EVENT_CONFLICT

    if len(slug_ids) == 1:
        return next(iter(slug_ids)), slug, ""
    if len(condition_ids) == 1:
        outcome = condition_outcomes[0]
        return outcome.event_id, outcome.event_slug or slug, ""
    if slug_ids or condition_ids:
        return "", "", _REASON_EVENT_AMBIGUOUS
    return "", "", _REASON_EVENT_UNRESOLVED


def _unattributed(
    row: Mapping[str, Any],
    wallet: str,
    reason: str,
    size: float | None,
    *,
    event_id: str = "",
    event_slug: str = "",
    burned_outcome: _Outcome | None = None,
) -> _Resolution:
    return _Resolution(
        row_index=int(row["__position"]),
        wallet=wallet,
        timestamp=None if row["timestamp"] is None else int(row["timestamp"]),
        transaction_hash=str(row["transaction_hash"] or ""),
        event_id=event_id,
        event_slug=event_slug,
        burned_condition_id=(
            "" if burned_outcome is None else burned_outcome.condition_id
        ),
        burned_token_id="" if burned_outcome is None else burned_outcome.no_token_id,
        shares=size,
        status=_UNATTRIBUTED,
        reason=reason,
        legs=(),
    )


def _pick_burned(
    wallet_holdings: Mapping[str, float] | None,
    balances: Mapping[str, list[float]],
    outcomes: tuple[_Outcome, ...],
    *,
    size: float,
) -> tuple[tuple[_Outcome, float] | None, str, _Outcome | None]:
    """``(burned, reason, candidate)``; the candidate is the lone NO token seen.

    ``candidate`` is set only when exactly one NO token had a positive balance
    and was rejected (usually insufficient); it lets an unattributed record
    name the token it considered without claiming it was burned.
    """

    def balance(token: str) -> float:
        if wallet_holdings is not None:
            return float(wallet_holdings.get(token, 0.0))
        values = balances.get(token)
        return math.fsum(values) if values else 0.0

    positive = [
        (outcome, balance(outcome.no_token_id))
        for outcome in outcomes
        if balance(outcome.no_token_id) > SHARE_EPSILON
    ]
    candidate = positive[0][0] if len(positive) == 1 else None

    if wallet_holdings is not None:
        covering = [
            (outcome, shares)
            for outcome, shares in positive
            if shares >= size - _eps(size)
        ]
        if len(covering) == 1:
            return covering[0], "", None
        if len(covering) > 1:
            return None, _REASON_AMBIGUOUS_BALANCE, None
        if positive:
            return None, _REASON_INSUFFICIENT_BALANCE, candidate
        return None, _REASON_NO_BALANCE, None

    if len(positive) == 1:
        outcome, shares = positive[0]
        if shares + _eps(size) < size:
            return None, _REASON_INSUFFICIENT_BALANCE, outcome
        return (outcome, shares), "", None
    if len(positive) > 1:
        return None, _REASON_AMBIGUOUS_BALANCE, None
    return None, _REASON_NO_BALANCE, None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _leg_records(resolution: _Resolution) -> list[dict[str, Any]]:
    if resolution.status == _UNATTRIBUTED:
        return [
            {
                "wallet": resolution.wallet,
                "timestamp": resolution.timestamp,
                "transaction_hash": resolution.transaction_hash,
                "event_id": resolution.event_id,
                "event_slug": resolution.event_slug,
                "burned_condition_id": resolution.burned_condition_id,
                "burned_token_id": resolution.burned_token_id,
                "token_id": "",
                "side": "",
                "shares": resolution.shares,
                "leg_role": "",
                "status": resolution.status,
                "reason": resolution.reason,
            }
        ]
    return [
        {
            "wallet": resolution.wallet,
            "timestamp": resolution.timestamp,
            "transaction_hash": resolution.transaction_hash,
            "event_id": resolution.event_id,
            "event_slug": resolution.event_slug,
            "burned_condition_id": resolution.burned_condition_id,
            "burned_token_id": resolution.burned_token_id,
            "token_id": leg.token_id,
            "side": leg.side,
            "shares": resolution.shares,
            "leg_role": leg.role,
            "status": resolution.status,
            "reason": resolution.reason,
        }
        for leg in resolution.legs
    ]


def _leg_frame(resolutions: list[_Resolution]) -> pl.DataFrame:
    records = [record for resolution in resolutions for record in _leg_records(resolution)]
    if not records:
        return pl.DataFrame(schema=_LEG_DTYPES)
    frame = pl.DataFrame(records, schema_overrides=_LEG_DTYPES)
    return frame.select(CONVERSION_LEG_COLUMNS)


@dataclass(frozen=True)
class ConversionPlan:
    """One resolution pass: the expanded activity, its legs and the skips."""

    expanded: pl.DataFrame
    legs: pl.DataFrame
    duplicate_conversion_rows: int


def _expand_frame(
    activity: pl.DataFrame,
    resolutions: list[_Resolution],
    dropped_positions: set[int],
) -> pl.DataFrame:
    """Rewrite attributed ``CONVERSION`` rows as ordinary ``TRADE`` rows.

    An attributed conversion becomes one ``SELL`` of the burned NO token and one
    ``BUY`` of each other outcome's YES token, with the same wallet, timestamp,
    transaction hash, size and ``type="TRADE"``; the legs keep the row's
    position in the original order.  An unattributed conversion is left exactly
    as it was; a duplicate row is removed.  Column order and dtypes are
    preserved, so ``onchain.replay_balances`` consumes the result directly.
    """

    schema = dict(activity.schema)
    columns = list(activity.columns)
    indexed = activity.with_row_index("__pos")
    attributed = [r for r in resolutions if r.status == _ATTRIBUTED]

    kept = indexed
    if dropped_positions:
        kept = kept.filter(~pl.col("__pos").is_in(sorted(dropped_positions)))
    if attributed:
        kept = kept.filter(
            ~pl.col("__pos").is_in(sorted(r.row_index for r in attributed))
        )
    base = kept.select(["__pos", *columns]).with_columns(
        __sub=pl.lit(0, dtype=pl.Int64)
    )
    if not attributed:
        return base.select(columns)

    leg_records = [
        {
            "__pos": resolution.row_index,
            "__sub": sub,
            "leg_condition_id": leg.condition_id,
            "leg_token_id": leg.token_id,
            "leg_side": leg.side,
            "leg_size": resolution.shares,
        }
        for resolution in attributed
        for sub, leg in enumerate(resolution.legs)
    ]
    leg_schema = {
        "__pos": pl.UInt32,
        "__sub": pl.Int64,
        "leg_condition_id": pl.Utf8,
        "leg_token_id": pl.Utf8,
        "leg_side": pl.Utf8,
        "leg_size": pl.Float64,
    }
    leg_frame = pl.DataFrame(leg_records, schema=leg_schema)
    legs = (
        leg_frame.join(indexed.select(["__pos", *columns]), on="__pos", how="inner")
        .with_columns(
            type=pl.lit("TRADE").cast(schema["type"]),
            condition_id=pl.col("leg_condition_id").cast(schema["condition_id"]),
            token_id=pl.col("leg_token_id").cast(schema["token_id"]),
            side=pl.col("leg_side").cast(schema["side"]),
            size=pl.col("leg_size").cast(schema["size"]),
            price=pl.lit(None).cast(schema["price"]),
            outcome_index=pl.lit(None).cast(schema["outcome_index"]),
        )
        .select(["__pos", "__sub", *columns])
    )
    combined = pl.concat([base.select(["__pos", "__sub", *columns]), legs], how="vertical")
    return combined.sort(["__pos", "__sub"]).select(columns)


def conversion_plan(
    activity: pl.DataFrame,
    event_map: pl.DataFrame,
    *,
    holdings: pl.DataFrame | None = None,
) -> ConversionPlan:
    """Resolve once; return the expanded activity, the legs and the skip count."""

    _validate_activity(activity)
    resolutions, duplicate_rows, dropped = _resolve(activity, event_map, holdings)
    return ConversionPlan(
        expanded=_expand_frame(activity, resolutions, dropped),
        legs=_leg_frame(resolutions),
        duplicate_conversion_rows=duplicate_rows,
    )


def conversion_legs(
    activity: pl.DataFrame,
    event_map: pl.DataFrame,
    *,
    holdings: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """One row per attributed leg, one ``unattributed`` row per conversion."""

    return conversion_plan(activity, event_map, holdings=holdings).legs


def expand_conversions(
    activity: pl.DataFrame,
    event_map: pl.DataFrame,
    *,
    holdings: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """``(expanded_activity, legs)``; see :func:`conversion_plan`."""

    plan = conversion_plan(activity, event_map, holdings=holdings)
    return plan.expanded, plan.legs


def attribution_summary(
    legs: pl.DataFrame, *, duplicate_conversion_rows: int = 0
) -> dict[str, object]:
    """Counts by status/reason plus conversion and share totals.

    ``legs`` is the deduped output of the resolution pass, so one conversion
    counts once and one leg set books once.  ``duplicate_conversion_rows`` is
    the number of near-identical rows dropped before expansion; it is reported
    rather than folded into ``n_conversions``.
    """

    _require_columns(
        legs, ("leg_role", "status", "reason", "shares"), label="conversion legs"
    )
    if legs.height == 0:
        return {
            "by_status": {_ATTRIBUTED: 0, _UNATTRIBUTED: 0},
            "by_reason": {},
            "n_conversions": 0,
            "n_attributed": 0,
            "n_unattributed": 0,
            "n_mint_legs": 0,
            "shares_attributed": 0.0,
            "shares_unattributed": 0.0,
            "duplicate_conversion_rows": int(duplicate_conversion_rows),
        }

    # One representative row per conversion: an attributed conversion emits
    # several legs but must count once.
    keyed = legs.unique(
        subset=[
            "wallet",
            "timestamp",
            "transaction_hash",
            "shares",
            "burned_condition_id",
            "status",
        ],
        keep="first",
        maintain_order=True,
    )

    by_status: dict[str, int] = {_ATTRIBUTED: 0, _UNATTRIBUTED: 0}
    for row in keyed.select(["status"]).iter_rows(named=True):
        status = str(row["status"])
        by_status[status] = by_status.get(status, 0) + 1

    reason_counts: dict[str, int] = {}
    for row in keyed.select(["reason"]).iter_rows(named=True):
        reason = str(row["reason"] or "")
        if not reason:
            continue
        reason_counts[reason] = reason_counts.get(reason, 0) + 1

    attributed = keyed.filter(pl.col("status") == _ATTRIBUTED)
    unattributed = keyed.filter(pl.col("status") == _UNATTRIBUTED)
    n_mint_legs = legs.filter(
        (pl.col("status") == _ATTRIBUTED) & (pl.col("leg_role") == "mint_yes")
    ).height

    return {
        "by_status": by_status,
        "by_reason": dict(sorted(reason_counts.items())),
        "n_conversions": attributed.height + unattributed.height,
        "n_attributed": attributed.height,
        "n_unattributed": unattributed.height,
        "n_mint_legs": int(n_mint_legs),
        "shares_attributed": math.fsum(
            float(value) for value in attributed["shares"].drop_nulls().to_list()
        ),
        "shares_unattributed": math.fsum(
            float(value) for value in unattributed["shares"].drop_nulls().to_list()
        ),
        "duplicate_conversion_rows": int(duplicate_conversion_rows),
    }
