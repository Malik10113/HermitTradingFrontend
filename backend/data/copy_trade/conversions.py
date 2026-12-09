"""Attribute full-set NegRisk ``CONVERSION`` rows to deterministic YES/NO legs.

The activity feed records a NegRisk conversion as one ``CONVERSION`` row that
carries no ``token_id``: a wallet burns ``S`` NO shares on one outcome and is
minted ``S`` YES shares on every *other* outcome of the same event.  The row is
inert for the balance replay in
:mod:`backend.data.copy_trade.onchain` because its token is unknown.

This module supplies the missing bridge.  It resolves each ``CONVERSION`` row to
its event through the market structure (``event_slug`` first, the row's
``condition_id`` defensively), picks the burned NO token from the wallet's prior
balance — or from an explicit ``holdings`` frame — and rewrites the row as
ordinary ``TRADE`` rows: ``SELL`` the burned NO token, ``BUY`` the YES token of
every other outcome.  ``onchain.replay_balances`` can then consume the expanded
activity unchanged; ``APPLIED_TYPES`` is not touched.

A row is never guessed.  Zero or multiple candidate NO tokens, a missing
timestamp, an unknown event, or a partial (``usdc_size != 0``) row without a
unique exact holdings match stays ``CONVERSION`` and is reported as
``unattributed`` with a stable reason code.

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
    "attribution_summary",
    "build_event_map",
    "conversion_legs",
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
#: ``(wallet, token_id)`` with the wallet's positive share balance.
_HOLDING_COLUMNS: tuple[str, ...] = ("wallet", "token_id", "shares")

#: Reason codes for a conversion that could not be expanded.
_REASON_EVENT_UNRESOLVED = "event_unresolved"
_REASON_EVENT_AMBIGUOUS = "event_ambiguous"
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
    event ids); the row is resolved deterministically by sorting and keeping
    the first, never by trusting input order.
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

    map_ = map_.sort(["condition_id", "event_id", "event_slug"]).unique(
        subset=["condition_id"], keep="first", maintain_order=True
    )
    map_ = map_.with_columns(
        pl.len().over("event_id").cast(pl.Int64).alias("n_outcomes")
    )
    return map_.sort(["event_id", "condition_id"]).select(EVENT_MAP_COLUMNS)


def _event_index(
    event_map: pl.DataFrame,
) -> tuple[
    dict[str, _Outcome],
    dict[str, set[str]],
    dict[str, tuple[_Outcome, ...]],
]:
    """``condition -> outcome``, ``slug -> event ids``, ``event -> outcomes``."""

    by_condition: dict[str, _Outcome] = {}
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
        by_condition.setdefault(outcome.condition_id, outcome)
        by_event.setdefault(event_id, []).append(outcome)
        if outcome.event_slug:
            slug_events.setdefault(outcome.event_slug, set()).add(event_id)
    return (
        by_condition,
        slug_events,
        {
            event: tuple(sorted(items, key=lambda item: item.condition_id))
            for event, items in by_event.items()
        },
    )


# ---------------------------------------------------------------------------
# Holdings
# ---------------------------------------------------------------------------


def _holdings_index(holdings: pl.DataFrame) -> dict[str, dict[str, float]]:
    """``wallet -> token -> shares``; duplicate rows are summed exactly once."""

    _require_columns(holdings, _HOLDING_COLUMNS, label="holdings")
    buckets: dict[str, dict[str, list[float]]] = {}
    for row in holdings.select(list(_HOLDING_COLUMNS)).iter_rows(named=True):
        token = str(row["token_id"] or "")
        wallet = str(row["wallet"] or "")
        shares = row["shares"]
        if not wallet or not token or shares is None:
            continue
        number = float(shares)
        if not math.isfinite(number):
            continue
        buckets.setdefault(wallet, {}).setdefault(token, []).append(number)
    return {
        wallet: {token: math.fsum(values) for token, values in per_token.items()}
        for wallet, per_token in buckets.items()
    }


# ---------------------------------------------------------------------------
# Balance replay
# ---------------------------------------------------------------------------


def _applied_delta(row: Mapping[str, Any]) -> tuple[str, float] | None:
    """``(token_id, signed shares)`` for a balance-moving row, else ``None``.

    Mirrors ``onchain._signed_contribution``: ``TRADE`` signs by ``side``,
    ``SPLIT`` adds, ``MERGE``/``REDEEM`` subtract.  A ``CONVERSION`` row is not
    applied here — expanding it first is what makes it countable.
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
        number = number if str(row["side"] or "").upper() == "BUY" else -number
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
) -> list[_Resolution]:
    """Resolve every ``CONVERSION`` row, in canonical activity order."""

    _validate_activity(activity)
    _validate_event_map(event_map)

    by_condition, slug_events, by_event = _event_index(event_map)
    holdings_by_wallet = _holdings_index(holdings) if holdings is not None else None

    ordered = activity.with_row_index("__position").sort(
        ["wallet", "timestamp", "type", "transaction_hash", "token_id"],
        nulls_last=True,
    )
    rows_by_wallet: dict[str, list[dict[str, Any]]] = {}
    for row in ordered.iter_rows(named=True):
        rows_by_wallet.setdefault(str(row["wallet"]), []).append(row)

    resolutions: list[_Resolution] = []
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
        # conversion, same-timestamp rows included.
        balances: dict[str, list[float]] = {}
        pointer = 0
        wallet_holdings = (
            holdings_by_wallet.get(wallet, {}) if holdings_by_wallet is not None else None
        )

        for row in conversions:
            timestamp = row["timestamp"]
            size = _finite_size(row["size"])

            event_id = ""
            event_slug = ""
            reason = ""

            condition = str(row["condition_id"] or "")
            outcome = by_condition.get(condition)
            if outcome is not None:
                event_id = outcome.event_id
                event_slug = outcome.event_slug
            else:
                slug = str(row["event_slug"] or "")
                candidates = slug_events.get(slug) if slug else None
                if candidates and len(candidates) == 1:
                    event_id = next(iter(candidates))
                    event_slug = slug
                elif candidates:
                    reason = _REASON_EVENT_AMBIGUOUS
                else:
                    reason = _REASON_EVENT_UNRESOLVED

            if not event_id:
                resolutions.append(
                    _unattributed(
                        row, wallet, reason or _REASON_EVENT_UNRESOLVED, size
                    )
                )
                continue

            outcomes = by_event.get(event_id, ())
            if len(outcomes) < 2:
                resolutions.append(
                    _unattributed(row, wallet, _REASON_EVENT_SINGLE_OUTCOME, size)
                )
                continue

            if timestamp is None:
                resolutions.append(
                    _unattributed(row, wallet, _REASON_MISSING_TIMESTAMP, size)
                )
                continue
            if size is None or size <= SHARE_EPSILON:
                resolutions.append(
                    _unattributed(row, wallet, _REASON_INVALID_SIZE, size)
                )
                continue

            cut = int(timestamp)
            while pointer < len(moves) and moves[pointer][0] <= cut:
                _, token, delta = moves[pointer]
                balances.setdefault(token, []).append(delta)
                pointer += 1

            partial_usdc = _usdc_nonzero(row["usdc_size"])
            burned, reason = _pick_burned(
                wallet_holdings,
                balances,
                outcomes,
                size=size,
            )
            if burned is None:
                resolutions.append(_unattributed(row, wallet, reason, size))
                continue
            burned_outcome, balance = burned

            if partial_usdc:
                if wallet_holdings is None:
                    resolutions.append(
                        _unattributed(row, wallet, _REASON_USDC_NO_HOLDINGS, size)
                    )
                    continue
                if abs(balance - size) > _eps(size):
                    resolutions.append(
                        _unattributed(row, wallet, _REASON_USDC_NOT_EXACT, size)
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
            resolutions.append(
                _Resolution(
                    row_index=int(row["__position"]),
                    wallet=wallet,
                    timestamp=cut,
                    transaction_hash=str(row["transaction_hash"] or ""),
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
    return resolutions


def _unattributed(
    row: Mapping[str, Any], wallet: str, reason: str, size: float | None
) -> _Resolution:
    return _Resolution(
        row_index=int(row["__position"]),
        wallet=wallet,
        timestamp=None if row["timestamp"] is None else int(row["timestamp"]),
        transaction_hash=str(row["transaction_hash"] or ""),
        event_id="",
        event_slug="",
        burned_condition_id="",
        burned_token_id="",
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
) -> tuple[tuple[_Outcome, float] | None, str]:
    """The burned outcome, or ``(None, reason)``.  Never guesses."""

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

    if wallet_holdings is not None:
        covering = [
            (outcome, shares)
            for outcome, shares in positive
            if shares >= size - _eps(size)
        ]
        if len(covering) == 1:
            return covering[0], ""
        if len(covering) > 1:
            return None, _REASON_AMBIGUOUS_BALANCE
        if positive:
            return None, _REASON_INSUFFICIENT_BALANCE
        return None, _REASON_NO_BALANCE

    if len(positive) == 1:
        outcome, shares = positive[0]
        if shares + _eps(size) < size:
            return None, _REASON_INSUFFICIENT_BALANCE
        return (outcome, shares), ""
    if len(positive) > 1:
        return None, _REASON_AMBIGUOUS_BALANCE
    return None, _REASON_NO_BALANCE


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


def conversion_legs(
    activity: pl.DataFrame,
    event_map: pl.DataFrame,
    *,
    holdings: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """One row per attributed leg, one ``unattributed`` row per conversion."""

    return _leg_frame(_resolve(activity, event_map, holdings))


def expand_conversions(
    activity: pl.DataFrame,
    event_map: pl.DataFrame,
    *,
    holdings: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Rewrite attributed ``CONVERSION`` rows as ordinary ``TRADE`` rows.

    Returns ``(expanded_activity, legs)``.  An attributed conversion becomes one
    ``SELL`` of the burned NO token and one ``BUY`` of each other outcome's YES
    token, with the same wallet, timestamp, transaction hash, size and
    ``type="TRADE"``; the row keeps its position in the original order.  An
    unattributed conversion is left exactly as it was.  Column order and dtypes
    are preserved, so ``onchain.replay_balances`` consumes the result directly.
    """

    _validate_activity(activity)
    resolutions = _resolve(activity, event_map, holdings)
    by_row = {resolution.row_index: resolution for resolution in resolutions}

    records: list[dict[str, Any]] = []
    original_columns = list(activity.columns)
    for position, row in enumerate(activity.iter_rows(named=True)):
        resolution = by_row.get(position)
        if resolution is None or resolution.status != _ATTRIBUTED:
            records.append(dict(row))
            continue
        for leg in resolution.legs:
            record = dict(row)
            record["type"] = "TRADE"
            record["condition_id"] = leg.condition_id
            record["token_id"] = leg.token_id
            record["side"] = leg.side
            record["size"] = resolution.shares
            record["price"] = None
            record["outcome_index"] = None
            records.append(record)

    if records:
        expanded = pl.DataFrame(
            records, schema_overrides=dict(activity.schema)
        ).select(original_columns)
    else:
        expanded = pl.DataFrame(schema=dict(activity.schema))
    return expanded, _leg_frame(resolutions)


def attribution_summary(legs: pl.DataFrame) -> dict[str, object]:
    """Counts by status/reason plus conversion and share totals."""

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
    }
