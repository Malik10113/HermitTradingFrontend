"""Hand-derived golden contract for the factor pipeline's semantic rules.

Every number in :data:`EXPECTED` was derived by hand from the rule, never read
back off the implementation: the entry documents what the pipeline must mean,
so a regression that changes the meaning fails a readable diff here before it
reaches an artifact.  The builders are plain Polars frames (plus one file
helper) so the ripple tests -- the store's causal as-of cut, the API's
point-in-time ranking and the leaderboard's named-file pin -- can source the
same instants and lifecycle edit instead of restating them.

This module imports no pytest: it is a data module, not a test module.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import polars as pl

# ---------------------------------------------------------------------------
# The instants (every one hand-derived from a calendar date)
# ---------------------------------------------------------------------------

#: An arbitrary epoch anchor before the fixture instants.
T0 = 1_700_000_000

#: 2025-03-01T00:00Z -- the scheduled event date of the football fixtures.
EVENT_DATE = 1_740_787_200
#: 2025-03-02T00:00Z -- ``event_date + 1 day``, the resolution floor.
EVENT_DATE_FLOOR_TS = 1_740_873_600
#: 2025-03-03T00:00Z -- the floor of a fixture played on 2025-03-02.
NEXT_DAY_FLOOR_TS = 1_740_960_000
#: 2025-03-02T12:00Z -- the API's point-in-time cutoff.
API_AS_OF_TS = 1_740_916_800
#: 2025-03-04T00:00Z -- a fixture postponed to 2025-03-04 (API fixture).
API_POSTPONED_RESOLVED_TS = 1_741_046_400
#: 2025-03-10T00:00Z -- the store's causal as-of cutoff.
STORE_AS_OF_TS = 1_741_564_800
#: 2025-03-11T00:00Z -- a fixture postponed to 2025-03-11 (store fixture).
POSTPONED_RESOLVED_TS = 1_741_651_200
#: Two observed ends that are floors, never preferences (2026-10-21/22 19:00Z).
LATE_END_TS = 1_792_609_200
LATER_END_TS = 1_792_695_600
#: 2025-06-15T00:00Z -- the leaderboard's shifted named-file ``end_date``.
LEADERBOARD_SHIFTED_END_TS = 1_749_945_600

#: The match key the three ripple paths postpone.
POSTPONED_MATCH_KEY = "bun-bay-bvb-2025-03-01"
#: The condition the leaderboard's named-file pin moves.
LEADERBOARD_CONDITION_ID = "cond-epl-home"


def utc(epoch_s: int) -> datetime:
    """Timezone-aware UTC datetime for an epoch second (never naive)."""
    return datetime.fromtimestamp(epoch_s, tz=timezone.utc)


def shifted_markets_end() -> datetime:
    """The leaderboard pin's shifted ``end_date`` as a UTC datetime."""
    return utc(LEADERBOARD_SHIFTED_END_TS)


def iso_z(epoch_s: int) -> str:
    """The wire form of an instant: ``2025-03-10T00:00:00Z``."""
    return utc(epoch_s).strftime("%Y-%m-%dT%H:%M:%SZ")


def with_postponed_end(
    lifecycle: pl.DataFrame, match_key: str, end_utc: datetime
) -> pl.DataFrame:
    """A lifecycle frame whose named fixture ends at ``end_utc``.

    The shared session lifecycle is never rewritten in place: the caller writes
    the returned frame to a private copy and points the configuration at it.
    """
    assert end_utc.tzinfo is not None, "postponed end must be timezone-aware"
    return lifecycle.with_columns(
        pl.when(pl.col("match_key") == match_key)
        .then(pl.lit(end_utc, dtype=lifecycle.schema["actual_end_utc"]))
        .otherwise(pl.col("actual_end_utc"))
        .alias("actual_end_utc")
    )


# ---------------------------------------------------------------------------
# Contract 1 -- the sequential clamp refuses a naked short
# ---------------------------------------------------------------------------


def clamp_rows() -> pl.DataFrame:
    """BUY 100 tokens for 60 USD, then SELL 300 tokens for 90 USD, settle 0.

    Only the 100 tokens actually held can be sold: a third of the 90 USD
    proceeds prices them, so the loss is ``60 - 30 = 30`` -- never a fabricated
    short on the 200 tokens the wallet never owned.
    """
    return pl.DataFrame(
        {
            "wallet": ["0xclamp", "0xclamp"],
            "condition_id": ["cond-naked", "cond-naked"],
            "token_symbol": ["YES", "YES"],
            "timestamp": [T0, T0 + 60],
            "log_index": [0, 1],
            "transaction_hash": ["0xbuy", "0xsell"],
            "side": ["BUY", "SELL"],
            "usd_amount": [60.0, 90.0],
            "signed_tokens": [100.0, -300.0],
            "cost_usd": [60.0, -90.0],
            "exec_price": [0.6, 0.3],
            "token_settlement": [0.0, 0.0],
            "resolved_ts": [T0 + 86_400, T0 + 86_400],
        }
    )


# ---------------------------------------------------------------------------
# Contract 2 -- resolution is the latest of four lower bounds
# ---------------------------------------------------------------------------


def postponed_resolution_frames() -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Tape, lifecycle and markets frames for the five resolution cases.

    ``cond-floored``: the observed end predates ``event_date + 1 day`` and the
    published ``end_date`` predates it too, so the floor wins.
    ``cond-postponed-api`` / ``cond-postponed-store``: the stale ``event_date``
    keeps the floor at 2025-03-02, but the rescheduled ``end_date`` moves the
    instant to 2025-03-04 / 2025-03-11.
    ``cond-later-end``: two observed ends, the later is the floor that wins.
    ``cond-early-market``: an ``end_date`` published before the observed end
    can never pull the instant forward.
    ``cond-last-trade``: no observed end and an early ``end_date``; the last
    trade is the only bound, so it is the instant.
    """
    taperows = [
        ("cond-floored", "epl-a-2025-03-01", T0, EVENT_DATE_FLOOR_TS - 3_600),
        ("cond-postponed-api", "bun-b-2025-03-01", T0, EVENT_DATE_FLOOR_TS + 3_600),
        ("cond-postponed-store", "bun-c-2025-03-01", T0, EVENT_DATE_FLOOR_TS + 7_200),
        ("cond-later-end", "lal-d-2025-03-01", T0, EVENT_DATE_FLOOR_TS),
        ("cond-early-market", "fl1-e-2025-03-01", T0, EVENT_DATE_FLOOR_TS + 600),
        ("cond-last-trade", "epl-f-2025-03-01", T0, EVENT_DATE_FLOOR_TS + 900_000),
    ]
    tape = pl.DataFrame(
        {
            "condition_id": [row[0] for row in taperows],
            "match_key": [row[1] for row in taperows],
            "event_date": [date(2025, 3, 1)] * len(taperows),
            "timestamp": [row[3] for row in taperows],
        },
        schema_overrides={"event_date": pl.Date, "timestamp": pl.Int64},
    )
    lifecycle = pl.DataFrame(
        {
            "match_key": [
                "epl-a-2025-03-01",
                "bun-b-2025-03-01",
                "bun-c-2025-03-01",
                "lal-d-2025-03-01",
                "fl1-e-2025-03-01",
                "epl-f-2025-03-01",
            ],
            "actual_end_utc": [
                utc(EVENT_DATE_FLOOR_TS - 14_400),
                utc(EVENT_DATE_FLOOR_TS - 14_400),
                utc(EVENT_DATE_FLOOR_TS - 14_400),
                utc(LATE_END_TS),
                utc(LATE_END_TS),
                None,
            ],
        },
        schema_overrides={
            "actual_end_utc": pl.Datetime("us", "UTC"),
        },
    )
    # The markets table's ``end_date`` is naive in the registered source; the
    # builder stamps UTC before comparing.
    markets = pl.DataFrame(
        {
            "condition_id": [
                "cond-floored",
                "cond-postponed-api",
                "cond-postponed-store",
                "cond-later-end",
                "cond-early-market",
                "cond-last-trade",
            ],
            "end_date": [
                datetime(2025, 1, 1),
                datetime(2025, 3, 4),
                datetime(2025, 3, 11),
                utc(LATER_END_TS).replace(tzinfo=None),
                datetime(2025, 1, 1),
                datetime(2025, 1, 1),
            ],
        },
        schema_overrides={"end_date": pl.Datetime("us")},
    )
    return tape, lifecycle, markets


# ---------------------------------------------------------------------------
# Contract 3 -- half a settlement is not a settlement
# ---------------------------------------------------------------------------


def half_published_settlement_rows() -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Events, settlement map and resolution for three conditions.

    ``cond-closed`` publishes both sides; ``cond-open`` publishes neither;
    ``cond-half`` publishes YES only, so the NO token cannot be valued.
    """
    events = pl.DataFrame(
        {
            "condition_id": ["cond-closed", "cond-open", "cond-half"],
            "match_key": [
                "epl-closed-2025-03-01",
                "epl-open-2025-03-01",
                "epl-half-2025-03-01",
            ],
        }
    )
    settlement_map = pl.DataFrame(
        {
            "condition_id": ["cond-closed", "cond-open", "cond-half"],
            "yes_settlement": [1.0, None, 1.0],
            "no_settlement": [0.0, None, None],
            "settlement_both_sides": [True, False, False],
        },
        schema_overrides={
            "yes_settlement": pl.Float64,
            "no_settlement": pl.Float64,
            "settlement_both_sides": pl.Boolean,
        },
    )
    resolution = pl.DataFrame(
        {
            "condition_id": ["cond-closed", "cond-open", "cond-half"],
            "resolved_ts": [
                EVENT_DATE_FLOOR_TS,
                EVENT_DATE_FLOOR_TS,
                EVENT_DATE_FLOOR_TS,
            ],
        }
    ).with_columns(
        pl.from_epoch(pl.col("resolved_ts"), time_unit="s")
        .dt.replace_time_zone("UTC")
        .alias("resolved_ts_utc")
    )
    return events, settlement_map, resolution


def settlement_source_rows() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Results and markets rows behind the same three conditions.

    ``cond-closed`` is closed with both values; ``cond-open`` is open with no
    value; ``cond-half`` is closed with only the YES leg published.
    """
    base = {
        "market_type": "moneyline",
        "league": "epl",
        "event_date": datetime(2025, 3, 1).date(),
        "home_name": "Aaa FC",
        "away_name": "Bbb FC",
        "end_date": datetime(2025, 3, 1, 16, 30),
    }
    results = [
        {"market_id": "cond-closed", "selection_index": 0, "settlement_value": 1.0,
         "closed": True, **base},
        {"market_id": "cond-closed", "selection_index": 1, "settlement_value": 0.0,
         "closed": True, **base},
        {"market_id": "cond-open", "selection_index": 0, "settlement_value": None,
         "closed": False, **base},
        {"market_id": "cond-open", "selection_index": 1, "settlement_value": None,
         "closed": False, **base},
        {"market_id": "cond-half", "selection_index": 0, "settlement_value": 1.0,
         "closed": True, **base},
    ]
    markets = [
        {"id": "1", "condition_id": "cond-closed", "closed": 1,
         "updated_at": utc(EVENT_DATE_FLOOR_TS)},
        {"id": "2", "condition_id": "cond-open", "closed": 0, "updated_at": None},
        {"id": "3", "condition_id": "cond-half", "closed": 1,
         "updated_at": utc(EVENT_DATE_FLOOR_TS)},
    ]
    return results, markets


# ---------------------------------------------------------------------------
# Contract 4 -- no sell flow has no naked magnitude
# ---------------------------------------------------------------------------

_WINDOW_COLUMNS: dict[str, pl.DataType] = {
    "timestamp": pl.Int64,
    "_token_key": pl.Utf8,
    "_condition_key": pl.Utf8,
    "_position": pl.Float64,
    "_cash": pl.Float64,
    "_settlement": pl.Float64,
    "resolved_ts": pl.Int64,
    "_realised": pl.Float64,
    "_exposure": pl.Float64,
    "_eligible": pl.Boolean,
    "_naked": pl.Float64,
    "_naked_notional": pl.Float64,
    "_sold_notional": pl.Float64,
    "_fully_naked": pl.Boolean,
    "_closes": pl.Boolean,
}


def _ledger_row(
    *,
    timestamp: int,
    position: float,
    cash: float,
    exposure: float,
    realised: float = 0.0,
    naked: float = 0.0,
    sold: float = 0.0,
    closes: bool = False,
) -> dict[str, Any]:
    return {
        "timestamp": timestamp,
        "_token_key": "cond-window|YES",
        "_condition_key": "cond-window",
        "_position": position,
        "_cash": cash,
        "_settlement": 0.0,
        "resolved_ts": timestamp + 172_800,
        "_realised": realised,
        "_exposure": exposure,
        "_eligible": True,
        "_naked": naked,
        "_naked_notional": naked * 0.6,
        "_sold_notional": sold,
        "_fully_naked": False,
        "_closes": closes,
    }


def no_sell_window_events() -> pl.DataFrame:
    """Two BUYs and nothing else: a window that never sold anything."""
    rows = [
        _ledger_row(timestamp=T0 + 60, position=100.0, cash=40.0, exposure=40.0),
        _ledger_row(timestamp=T0 + 120, position=200.0, cash=100.0, exposure=60.0),
    ]
    return pl.DataFrame(rows, schema=_WINDOW_COLUMNS)


def matched_sell_window_events() -> pl.DataFrame:
    """The same two BUYs plus a 50-token sell that the inventory covered."""
    rows = [
        _ledger_row(timestamp=T0 + 60, position=100.0, cash=40.0, exposure=40.0),
        _ledger_row(timestamp=T0 + 120, position=200.0, cash=100.0, exposure=60.0),
        _ledger_row(
            timestamp=T0 + 180,
            position=150.0,
            cash=130.0,
            exposure=30.0,
            realised=5.0,
            sold=30.0,
            closes=True,
        ),
    ]
    return pl.DataFrame(rows, schema=_WINDOW_COLUMNS)


# ---------------------------------------------------------------------------
# Contract 6 -- inventory completeness never guesses a cause
# ---------------------------------------------------------------------------


def inventory_events() -> pl.DataFrame:
    """Three wallets: a pure seller, a covered slice and a buy-only wallet."""
    return pl.DataFrame(
        {
            "wallet": [
                "0xseller",
                "0xcovered",
                "0xcovered",
                "0xbuyer",
            ],
            "condition_id": [
                "cond-sold-only",
                "cond-covered",
                "cond-covered",
                "cond-bought-only",
            ],
            "token_symbol": ["YES", "YES", "YES", "YES"],
            "timestamp": [T0, T0, T0 + 60, T0],
            "log_index": [0, 0, 1, 0],
            "transaction_hash": ["0xsell", "0xbuy", "0xsell", "0xbuy"],
            "signed_tokens": [-100.0, 100.0, -40.0, 100.0],
            "exec_price": [0.5, 0.5, 0.5, 0.4],
        }
    )


# ---------------------------------------------------------------------------
# The hand-derived expectations
# ---------------------------------------------------------------------------

EXPECTED: dict[str, dict[str, Any]] = {
    # Contract 1: 100 held tokens sold for a third of 90 USD; settle 0.
    "clamp": {
        "effective_tokens": [100.0, -100.0],
        "effective_cost": [60.0, -30.0],
        "pnl_usd": -30.0,
        "notional_usd": 150.0,
        "token_pnl_usd": [-60.0, 30.0],
        "inventory_naked_tokens": 200.0,
        "inventory_naked_notional_usd": 60.0,
        "inventory_naked_share": 2.0 / 3.0,
        "inventory_n_no_buy_pairs": 0,
        "inventory_n_both_legs_naked_pairs": 1,
    },
    # Contract 2: the latest lower bound, per condition.
    "resolution": {
        "cond-floored": EVENT_DATE_FLOOR_TS,
        "cond-postponed-api": API_POSTPONED_RESOLVED_TS,
        "cond-postponed-store": POSTPONED_RESOLVED_TS,
        "cond-later-end": LATER_END_TS,
        "cond-early-market": LATE_END_TS,
        "cond-last-trade": EVENT_DATE_FLOOR_TS + 900_000,
        # The cutoff boundaries those instants create.
        "store_includes": EVENT_DATE_FLOOR_TS,
        "store_excludes": POSTPONED_RESOLVED_TS,
        "api_includes": EVENT_DATE_FLOOR_TS,
        "api_excludes": API_POSTPONED_RESOLVED_TS,
        "api_also_excludes": NEXT_DAY_FLOOR_TS,
    },
    # Contract 3: one settled, one open, one half-published.
    "settlement": {
        "settlement_known": {"cond-closed": True, "cond-open": False, "cond-half": False},
        "n_conditions": 3,
        "n_settled": 1,
        "n_unsettled": 2,
        "n_closed_but_unsettled": 1,
        "unsettled_condition_ids": ["cond-half", "cond-open"],
        "half_yes_settlement": 1.0,
        "half_no_settlement": None,
    },
    # Contract 4: nothing sold -> null magnitudes; a covered sell -> 0.0.
    "window": {
        "snapshot_ts": T0,
        "window_end": T0 + 86_400,
        "no_sell": {
            "pnl": 0.0,
            "notional": 100.0,
            "n_fills": 2,
            "n_naked_sells": 0,
            "naked_tokens": None,
            "naked_notional_usd": None,
            "naked_share": None,
            "n_fully_naked_sells": 0,
            "has_outcome": False,
        },
        "matched_sell": {
            "pnl": 5.0,
            "notional": 130.0,
            "n_fills": 3,
            "naked_tokens": 0.0,
            "naked_notional_usd": 0.0,
            "naked_share": 0.0,
        },
    },
    # Contract 5: the two causal cutoffs.
    "as_of": {
        "store_cutoff": STORE_AS_OF_TS,
        "api_cutoff": API_AS_OF_TS,
        "floored_ts": EVENT_DATE_FLOOR_TS,
        "next_day_floor_ts": NEXT_DAY_FLOOR_TS,
        "postponed_store_ts": POSTPONED_RESOLVED_TS,
        "postponed_api_ts": API_POSTPONED_RESOLVED_TS,
        "store_excludes_postponed": POSTPONED_RESOLVED_TS > STORE_AS_OF_TS,
        "api_excludes_next_day_floor": NEXT_DAY_FLOOR_TS > API_AS_OF_TS,
    },
    # Contract 6: 100 sold with no buy -> share 1.0; 40 covered -> 0.0;
    # a buy-only wallet has no sell to divide by -> null.
    "inventory": {
        "0xseller": {
            "buy_tokens": 0.0,
            "sell_tokens": 100.0,
            "naked_tokens": 100.0,
            "naked_notional_usd": 50.0,
            "naked_share": 1.0,
            "n_no_buy_pairs": 1,
            "n_both_legs_naked_pairs": 0,
        },
        "0xcovered": {
            "buy_tokens": 100.0,
            "sell_tokens": 40.0,
            "naked_tokens": 0.0,
            "naked_notional_usd": 0.0,
            "naked_share": 0.0,
            "n_no_buy_pairs": 0,
            "n_both_legs_naked_pairs": 0,
        },
        "0xbuyer": {
            "buy_tokens": 100.0,
            "sell_tokens": 0.0,
            "naked_tokens": 0.0,
            "naked_notional_usd": 0.0,
            "naked_share": None,
            "n_no_buy_pairs": 0,
            "n_both_legs_naked_pairs": 0,
        },
    },
    # Contract 7: the named-file pin moves the instant, the gate stays None.
    "leaderboard": {
        "condition_id": LEADERBOARD_CONDITION_ID,
        "floored_ts": EVENT_DATE_FLOOR_TS,
        "shifted_ts": LEADERBOARD_SHIFTED_END_TS,
        "named_file_gate": None,
    },
}
