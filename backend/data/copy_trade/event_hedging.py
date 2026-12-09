"""Event-level hedge state at the moment a copy-trade signal fires.

A match has three mutually exclusive outcome legs (home, away, draw), one
condition each.  A wallet that holds YES in more than one of those legs of the
same match is *event hedged*: it has bought cover across the event rather than
one outcome.  This module measures that state causally -- only the wallet's own
fills strictly before the signal timestamp count -- and reports it per signal.

The computation is pure: no file or clock I/O, no mutation of its inputs and no
fabricated field.  A signal whose condition the event frame cannot place gets
``match_key = null`` and zero counts; the caller excludes and counts it.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import polars as pl

from backend.data.copy_trade.inventory import (
    SHARE_EPSILON,
    InventoryBook,
    event_from_row,
)

__all__ = [
    "EVENT_INPUT_COLUMNS",
    "OUTPUT_COLUMNS",
    "SIGNAL_INPUT_COLUMNS",
    "EventHedgeState",
    "hedge_state",
    "normalize_events",
    "roll_up",
]

#: Tape columns this module consumes, in the order the normalised frame carries.
EVENT_INPUT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "match_key",
    "leg",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "token_symbol",
    "side",
    "shares",
    "price",
    "cost_usd",
)

#: Signal columns this module consumes; ``signal_row`` is the row identity.
SIGNAL_INPUT_COLUMNS: tuple[str, ...] = (
    "signal_row",
    "wallet",
    "condition_id",
    "timestamp",
)

#: Frozen column order of :func:`roll_up`'s result.
OUTPUT_COLUMNS: tuple[str, ...] = (
    "signal_row",
    "wallet",
    "condition_id",
    "timestamp",
    "match_key",
    "leg",
    "legs_held",
    "yes_legs",
    "no_legs",
    "event_hedged",
    "yes_share_total",
    "no_share_total",
    "pre_signal_events",
    "tied_events",
)

#: Drop counters :func:`normalize_events` reports, in the order it applies them.
DROP_KEYS: tuple[str, ...] = (
    "null_match_key",
    "invalid_price",
    "invalid_shares",
    "invalid_side",
)

_ROW_FIELDS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "side",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "shares",
    "price",
    "cost_usd",
)

_EVENT_ORDER: tuple[str, ...] = (
    "wallet",
    "match_key",
    "timestamp",
    "log_index",
    "tx_fingerprint",
)

_OUTPUT_SCHEMA: tuple[tuple[str, pl.DataType], ...] = (
    ("signal_row", pl.Int64),
    ("wallet", pl.Utf8),
    ("condition_id", pl.Utf8),
    ("timestamp", pl.Int64),
    ("match_key", pl.Utf8),
    ("leg", pl.Utf8),
    ("legs_held", pl.Int64),
    ("yes_legs", pl.Int64),
    ("no_legs", pl.Int64),
    ("event_hedged", pl.Boolean),
    ("yes_share_total", pl.Float64),
    ("no_share_total", pl.Float64),
    ("pre_signal_events", pl.Int64),
    ("tied_events", pl.Int64),
)


@dataclass(frozen=True)
class EventHedgeState:
    """One wallet's hedge state across the legs of a single match."""

    legs_held: int
    yes_legs: int
    no_legs: int
    event_hedged: bool
    yes_share_total: float
    no_share_total: float


def _require_columns(
    frame: pl.DataFrame, columns: Sequence[str], what: str
) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{what} frame is missing column(s): {', '.join(missing)}")


def hedge_state(
    legs: Mapping[str, tuple[float, float]],
    *,
    epsilon: float = SHARE_EPSILON,
) -> EventHedgeState:
    """Classify a match book given ``leg -> (yes_shares, no_shares)``.

    A leg is held when either side clears ``epsilon``.  ``event_hedged`` means
    YES is held in at least two distinct, mutually exclusive legs of the match:
    NO held in several legs is not event cover for a YES position, so it never
    sets the flag.
    """

    yes_legs = 0
    no_legs = 0
    legs_held = 0
    yes_parts: list[float] = []
    no_parts: list[float] = []
    for yes, no in legs.values():
        yes_value = float(yes)
        no_value = float(no)
        yes_parts.append(yes_value)
        no_parts.append(no_value)
        yes_held = yes_value > epsilon
        no_held = no_value > epsilon
        if yes_held:
            yes_legs += 1
        if no_held:
            no_legs += 1
        if yes_held or no_held:
            legs_held += 1
    return EventHedgeState(
        legs_held=legs_held,
        yes_legs=yes_legs,
        no_legs=no_legs,
        event_hedged=yes_legs >= 2,
        yes_share_total=math.fsum(yes_parts),
        no_share_total=math.fsum(no_parts),
    )


def _coerce_events(events: pl.DataFrame) -> pl.DataFrame:
    """Cast the contract columns to their canonical dtypes, dropping nothing."""

    return events.select(
        pl.col("wallet").cast(pl.Utf8).str.to_lowercase().alias("wallet"),
        pl.col("condition_id").cast(pl.Utf8).alias("condition_id"),
        pl.col("match_key").cast(pl.Utf8).alias("match_key"),
        pl.col("leg").cast(pl.Utf8).alias("leg"),
        pl.col("timestamp").cast(pl.Int64, strict=False).alias("timestamp"),
        pl.col("log_index").cast(pl.Int64, strict=False).alias("log_index"),
        pl.col("tx_fingerprint").cast(pl.Utf8).alias("tx_fingerprint"),
        pl.col("token_symbol").cast(pl.Utf8).alias("token_symbol"),
        pl.col("side").cast(pl.Utf8).alias("side"),
        pl.col("shares").cast(pl.Float64, strict=False).alias("shares"),
        pl.col("price").cast(pl.Float64, strict=False).alias("price"),
        pl.col("cost_usd").cast(pl.Float64, strict=False).alias("cost_usd"),
    )


def _valid_price() -> pl.Expr:
    """A usable probability: present, finite and strictly inside ``(0, 1)``."""

    price = pl.col("price")
    return (
        price.is_not_null()
        & price.is_finite()
        & (price > 0.0)
        & (price < 1.0)
    )


def _valid_shares() -> pl.Expr:
    """A usable size: present, finite and strictly positive."""

    shares = pl.col("shares")
    return shares.is_not_null() & shares.is_finite() & (shares > 0.0)


def _valid_side() -> pl.Expr:
    """A usable fill: ``side`` in BUY/SELL and ``token_symbol`` in YES/NO.

    Both fields name the direction of the position the row would move, and the
    inventory book accepts neither an unknown side nor an unknown token.  A row
    rejected here is counted in ``invalid_side`` and never repaired.
    """

    return (
        pl.col("side").is_in(["BUY", "SELL"])
        & pl.col("token_symbol").is_in(["YES", "NO"])
    )


def normalize_events(
    events: pl.DataFrame,
    *,
    epsilon: float = SHARE_EPSILON,
) -> tuple[pl.DataFrame, dict[str, int]]:
    """Validate and cast the event frame, dropping unusable rows.

    Drops are applied in :data:`DROP_KEYS` order and counted once: a row that
    fails ``price`` is not counted again for ``shares``, so the counts sum to
    the number of rows removed.  Nothing is imputed; a malformed row leaves the
    frame with a reason and no replacement value.

    ``epsilon`` is accepted for signature symmetry with :func:`hedge_state`;
    share validity uses the strict ``shares > 0`` rule of the inventory book.
    """

    del epsilon  # share validity is the book's strict positivity, not a tolerance
    _require_columns(events, EVENT_INPUT_COLUMNS, "events")
    frame = _coerce_events(events)
    counts = {key: 0 for key in DROP_KEYS}

    checks = (
        (
            "null_match_key",
            pl.col("match_key").is_not_null() & pl.col("leg").is_not_null(),
        ),
        ("invalid_price", _valid_price()),
        ("invalid_shares", _valid_shares()),
        ("invalid_side", _valid_side()),
    )
    for key, keep in checks:
        mask = keep.fill_null(False)
        counts[key] = frame.filter(~mask).height
        frame = frame.filter(mask)
    return frame, counts


def _condition_legs(events: pl.DataFrame) -> dict[str, tuple[str, str]]:
    """Map ``condition_id -> (match_key, leg)`` from the normalised events.

    One condition is one outcome leg of one match.  A condition that records
    two different pairs is a contract violation; it raises rather than picking
    a winner.
    """

    pairs = (
        events.select("condition_id", "match_key", "leg")
        .filter(
            pl.col("condition_id").is_not_null()
            & pl.col("match_key").is_not_null()
            & pl.col("leg").is_not_null()
        )
        .unique()
    )
    conflicting = (
        pairs.group_by("condition_id")
        .len()
        .filter(pl.col("len") > 1)
        .sort("condition_id")
    )
    if conflicting.height:
        example = conflicting["condition_id"][0]
        raise ValueError(
            "condition maps to more than one (match_key, leg) pair: "
            f"{example!r} ({conflicting.height} condition(s))"
        )
    return {
        condition_id: (match_key, leg)
        for condition_id, match_key, leg in pairs.iter_rows()
    }


#: Sorts before every real wallet, condition or match key (hex ``0x…`` or a
#: ``league-date-home-away`` slug), so a null key never matches a real one and
#: polars' nulls-first order matches :func:`_group_key`.
_GROUP_KEY_SENTINEL = "\x00"


def _group_key(
    wallet: str | None, match_key: str | None
) -> tuple[str, str]:
    """Ordering key for a ``(wallet, match_key)`` group; nulls sort first."""

    return (
        wallet if wallet is not None else _GROUP_KEY_SENTINEL,
        match_key if match_key is not None else _GROUP_KEY_SENTINEL,
    )


def _zero_row(
    signal_row: int,
    wallet: str | None,
    condition_id: str | None,
    timestamp: int | None,
    match_key: str | None,
    leg: str | None,
) -> tuple[object, ...]:
    """One output row that claims no hedge and applied no event."""

    return (
        signal_row,
        wallet,
        condition_id,
        timestamp,
        match_key,
        leg,
        0,
        0,
        0,
        False,
        0.0,
        0.0,
        0,
        0,
    )


def roll_up(
    signals: pl.DataFrame,
    events: pl.DataFrame,
    *,
    epsilon: float = SHARE_EPSILON,
) -> pl.DataFrame:
    """Attach the wallet's pre-signal match hedge state to every signal.

    ``events`` must already be normalised (see :func:`normalize_events`); it is
    re-cast, never re-filtered, so a raw frame's defects surface at
    ``event_from_row`` instead of vanishing here.

    Events are replayed per ``(wallet, match_key)`` through one
    :class:`InventoryBook` per condition in ``(timestamp, log_index,
    tx_fingerprint)`` order.  A signal sees exactly the events with
    ``timestamp < signal.timestamp``: an event in the same second is counted in
    ``tied_events`` and never applied.
    """

    _require_columns(signals, SIGNAL_INPUT_COLUMNS, "signals")
    _require_columns(events, EVENT_INPUT_COLUMNS, "events")

    row_type = signals.schema["signal_row"]
    if row_type == pl.Boolean or not row_type.is_integer():
        raise ValueError(
            f"signals frame signal_row must be an integer column, got {row_type}"
        )
    typed_signals = signals.select(
        pl.col("signal_row").cast(pl.Int64).alias("signal_row"),
        pl.col("wallet").cast(pl.Utf8).alias("wallet"),
        pl.col("condition_id").cast(pl.Utf8).alias("condition_id"),
        pl.col("timestamp").cast(pl.Int64, strict=False).alias("timestamp"),
    )
    if typed_signals["signal_row"].n_unique() != typed_signals.height:
        raise ValueError("signals frame signal_row must be unique")

    frame = _coerce_events(events)
    condition_leg = _condition_legs(frame)

    # Every signal starts with a zero row; a computable one overwrites it.
    results: dict[int, tuple[object, ...]] = {}
    work: list[tuple[str, str, int, int]] = []
    for wallet, condition_id, timestamp, signal_row in typed_signals.select(
        "wallet", "condition_id", "timestamp", "signal_row"
    ).iter_rows():
        mapped = condition_leg.get(condition_id)
        match_key = mapped[0] if mapped is not None else None
        leg = mapped[1] if mapped is not None else None
        results[signal_row] = _zero_row(
            signal_row, wallet, condition_id, timestamp, match_key, leg
        )
        if mapped is not None and wallet is not None and timestamp is not None:
            work.append((wallet.lower(), match_key, timestamp, signal_row))
    # One sweep over events and signals in the same order, so no per-group frame
    # exists: memory stays proportional to the inputs, not to a book table.
    work.sort()

    # Only a signal's own (wallet, match) can use that group's events, so the
    # replay frame is sliced first and the Python sweep never touches the rest
    # of the tape.
    group_keys: list[tuple[str, str]] = []
    for wallet, match_key, _timestamp, _signal_row in work:
        key = (wallet, match_key)
        if not group_keys or group_keys[-1] != key:
            group_keys.append(key)
    if group_keys:
        wanted = pl.DataFrame(
            {
                "wallet": [key[0] for key in group_keys],
                "match_key": [key[1] for key in group_keys],
            },
            schema={"wallet": pl.Utf8, "match_key": pl.Utf8},
        )
        frame = frame.join(wanted, on=["wallet", "match_key"], how="semi")

    ordered = frame.sort(list(_EVENT_ORDER), maintain_order=True, nulls_last=False)
    tie_counts = {
        (wallet, match_key, timestamp): count
        for wallet, match_key, timestamp, count in (
            ordered.group_by(["wallet", "match_key", "timestamp"])
            .len()
            .iter_rows()
        )
    }

    feeder = ordered.select([*_ROW_FIELDS, "match_key"]).iter_rows(named=True)
    pending = next(feeder, None)
    pending_key = (
        _group_key(pending["wallet"], pending["match_key"])
        if pending is not None
        else None
    )
    books: dict[str, InventoryBook] = {}
    current_key: tuple[str, str] | None = None
    applied = 0
    for wallet, match_key, timestamp, signal_row in work:
        key = (wallet, match_key)
        # Events from an earlier wallet/match can never apply to this signal.
        while pending is not None and pending_key < key:
            pending = next(feeder, None)
            if pending is not None:
                pending_key = _group_key(pending["wallet"], pending["match_key"])
        if current_key != key:
            books = {}
            applied = 0
            current_key = key
        while (
            pending is not None
            and pending_key == key
            and pending["timestamp"] is not None
            and pending["timestamp"] < timestamp
        ):
            event = event_from_row(pending)
            book = books.get(event.condition_id)
            if book is None:
                book = InventoryBook(
                    wallet=event.wallet, condition_id=event.condition_id
                )
                books[event.condition_id] = book
            book.apply(event)
            applied += 1
            pending = next(feeder, None)
            if pending is not None:
                pending_key = _group_key(pending["wallet"], pending["match_key"])

        legs = {
            condition_leg[condition_id][1]: (book.yes_shares, book.no_shares)
            for condition_id, book in books.items()
        }
        state = hedge_state(legs, epsilon=epsilon)
        base = results[signal_row]
        results[signal_row] = (
            base[0],
            base[1],
            base[2],
            base[3],
            base[4],
            base[5],
            int(state.legs_held),
            int(state.yes_legs),
            int(state.no_legs),
            bool(state.event_hedged),
            float(state.yes_share_total),
            float(state.no_share_total),
            int(applied),
            int(tie_counts.get((wallet, match_key, timestamp), 0)),
        )

    rows = [results[signal_row] for signal_row in sorted(results)]
    return pl.DataFrame(rows, schema=list(_OUTPUT_SCHEMA), orient="row")
