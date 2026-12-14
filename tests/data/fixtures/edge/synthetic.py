"""Synthetic fixture for the edge programme (orchestrator-owned, frozen).

Two matches, three wallets, maker and taker fills, a goal (and a VAR-overturned
goal), a stale book, and an unresolved token.  Every builder returns frames in
the **raw input** shapes (trader_tape_events, match_lifecycle, ESPN
match_events, orderbooks_compact) so loaders can be tested end to end through
``write_inputs(tmp_path)``.

Layout of ``write_inputs(root)``::

    root/trader_tape_events.parquet
    root/match_lifecycle.parquet
    root/match_events.parquet
    root/fixture_map.parquet
    root/orderbooks_compact/year_month=2026-02/league=epl/data_0.parquet
    root/book_token_map.parquet     # [condition_id, token_symbol, book_token_id, book_side]

Facts tests may rely on (all UTC epoch seconds):

* M1 = ``epl-ars-che-2026-02-07`` (league epl), kickoff ``K1`` = 2026-02-07T15:00:00Z,
  end ``K1 + 6300``.  Conditions: ``c_home`` (leg home, YES settles 1), ``c_away``
  (leg away, YES settles 0), ``c_draw`` (leg draw, **unresolved**).
  ESPN: home goal at ``K1 + 1200``; away goal at ``K1 + 2400`` overturned by VAR
  (``deleted-after-review``) at ``K1 + 2520``; red card (away) at ``K1 + 3000``.
  Book snapshots for ``c_home`` YES: fresh at ``K1 - 120`` and ``K1 + 1190``; the last
  snapshot is at ``K1 + 1300`` so queries after ``K1 + 1360`` are **stale**.
* M2 = ``lal-bar-rma-2025-11-15`` (league lal), kickoff ``K2`` = 2025-11-15T20:00:00Z,
  end ``K2 + 6400``; condition ``c2_home`` (YES settles 0).  No book, no ESPN events.
* Wallets: ``w_skill`` (taker BUYs of winners), ``w_maker`` (maker side of every fill),
  ``w_bidir`` (buys and sells the same token: bidirectional share 1.0).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

M1 = "epl-ars-che-2026-02-07"
M2 = "lal-bar-rma-2025-11-15"
K1 = int(datetime(2026, 2, 7, 15, 0, tzinfo=timezone.utc).timestamp())
K2 = int(datetime(2025, 11, 15, 20, 0, tzinfo=timezone.utc).timestamp())
END1 = K1 + 6300
END2 = K2 + 6400
RESOLVED1 = END1 + 3600
RESOLVED2 = END2 + 3600

CONDITIONS = {
    # condition_id: (match_key, league, leg, yes_settlement or None)
    "c_home": (M1, "epl", "home", 1.0),
    "c_away": (M1, "epl", "away", 0.0),
    "c_draw": (M1, "epl", "draw", None),
    "c2_home": (M2, "lal", "home", 0.0),
}
WALLETS = ("w_skill", "w_maker", "w_bidir")

# (ts, condition_id, token_symbol, taker_wallet, taker_side, price, shares)
# The maker row is the mirror: w_maker, opposite side, same token and price.
_FILLS = [
    (K1 - 3000, "c_home", "YES", "w_skill", "BUY", 0.50, 20.0),
    (K1 - 1800, "c_home", "YES", "w_bidir", "BUY", 0.51, 10.0),
    (K1 - 1700, "c_home", "YES", "w_bidir", "SELL", 0.52, 10.0),
    (K1 - 600, "c_away", "NO", "w_skill", "BUY", 0.62, 15.0),
    (K1 + 1100, "c_home", "YES", "w_skill", "BUY", 0.55, 18.0),
    (K1 + 1210, "c_home", "YES", "w_bidir", "BUY", 0.70, 10.0),   # +0.15 move after the goal
    (K1 + 1260, "c_home", "YES", "w_bidir", "SELL", 0.71, 10.0),
    (K1 + 2000, "c_draw", "YES", "w_skill", "BUY", 0.20, 25.0),   # unresolved token
    (K1 + 4000, "c_away", "YES", "w_bidir", "BUY", 0.15, 30.0),
    (K2 - 900, "c2_home", "NO", "w_skill", "BUY", 0.45, 22.0),
    (K2 + 600, "c2_home", "YES", "w_bidir", "BUY", 0.56, 12.0),
    (K2 + 700, "c2_home", "YES", "w_bidir", "SELL", 0.57, 12.0),
]

_OPP = {"BUY": "SELL", "SELL": "BUY"}


def _settlement(condition_id: str, token_symbol: str) -> float | None:
    yes = CONDITIONS[condition_id][3]
    if yes is None:
        return None
    return yes if token_symbol == "YES" else 1.0 - yes


def tape_events() -> pl.DataFrame:
    """trader_tape_events-shaped rows (two per fill: taker and maker)."""

    rows = []
    for i, (ts, cid, sym, taker, side, price, shares) in enumerate(_FILLS):
        match_key, league, leg, _ = CONDITIONS[cid]
        settle = _settlement(cid, sym)
        kickoff, end = (K1, END1) if match_key == M1 else (K2, END2)
        resolved = (RESOLVED1 if match_key == M1 else RESOLVED2) if settle is not None else None
        price_yes = price if sym == "YES" else 1.0 - price
        phase = "pre_match" if ts < kickoff else ("in_play" if ts < end else "post_match")
        for role, wallet, wside in (("taker", taker, side), ("maker", "w_maker", _OPP[side])):
            signed = shares if wside == "BUY" else -shares
            rows.append(
                {
                    "wallet": wallet,
                    "role": role,
                    "condition_id": cid,
                    "match_key": match_key,
                    "leg": leg,
                    "league": league,
                    "timestamp": ts,
                    "log_index": i,
                    "tx_fingerprint": 1000 + i,
                    "token_symbol": sym,
                    "side": wside,
                    "exec_price": price,
                    "signed_tokens": signed,
                    "cost_usd": price * shares,
                    "usd_amount": price * shares,
                    "token_amount": shares,
                    "price_yes": price_yes,
                    "phase": phase,
                    "time_to_kickoff_s": kickoff - ts,
                    "actual_kickoff_utc": datetime.fromtimestamp(kickoff, timezone.utc),
                    "actual_end_utc": datetime.fromtimestamp(end, timezone.utc),
                    "token_settlement": settle,
                    "settlement_known": settle is not None,
                    "resolved_ts": resolved,
                }
            )
    return pl.DataFrame(
        rows,
        schema={
            "wallet": pl.Utf8, "role": pl.Utf8, "condition_id": pl.Utf8, "match_key": pl.Utf8,
            "leg": pl.Utf8, "league": pl.Utf8, "timestamp": pl.Int64, "log_index": pl.Int32,
            "tx_fingerprint": pl.UInt64, "token_symbol": pl.Utf8, "side": pl.Utf8,
            "exec_price": pl.Float64, "signed_tokens": pl.Float64, "cost_usd": pl.Float64,
            "usd_amount": pl.Float64, "token_amount": pl.Float64, "price_yes": pl.Float64,
            "phase": pl.Utf8, "time_to_kickoff_s": pl.Int64,
            "actual_kickoff_utc": pl.Datetime("us", "UTC"), "actual_end_utc": pl.Datetime("us", "UTC"),
            "token_settlement": pl.Float64, "settlement_known": pl.Boolean, "resolved_ts": pl.Int64,
        },
    )


def lifecycle() -> pl.DataFrame:
    """match_lifecycle rows for M1 and M2 (a third tape-free match is absent on purpose)."""

    return pl.DataFrame(
        {
            "match_key": [M1, M2],
            "actual_kickoff_utc": [datetime.fromtimestamp(K1, timezone.utc), datetime.fromtimestamp(K2, timezone.utc)],
            "actual_end_utc": [datetime.fromtimestamp(END1, timezone.utc), datetime.fromtimestamp(END2, timezone.utc)],
            "source": ["espn_keyevents", "espn_keyevents"],
            "precision": ["observed", "observed"],
            "lifecycle_version": ["fixture", "fixture"],
        },
        schema_overrides={
            "actual_kickoff_utc": pl.Datetime("us", "UTC"),
            "actual_end_utc": pl.Datetime("us", "UTC"),
        },
    )


def espn_events() -> pl.DataFrame:
    """ESPN match_events rows for M1 only (M2 has no coverage)."""

    def ev(seq, ts, cls, etype, is_home, hs, as_):
        return {
            "match_key": M1, "league": "epl", "match_id": "espn-1", "espn_event_id": "espn-1",
            "event_id": f"e{seq}", "sequence": seq, "event_class": cls, "event_type": etype,
            "event_text": etype, "period": 1 if ts < K1 + 2700 else 2, "minute": (ts - K1) // 60,
            "added_minute": 0, "clock_seconds": float(ts - K1),
            "wallclock_utc": datetime.fromtimestamp(ts, timezone.utc),
            "publication_bound_utc": datetime.fromtimestamp(ts, timezone.utc),
            "is_home": is_home, "team": "ars" if is_home else "che", "player": "p",
            "home_score": hs, "away_score": as_,
            "kickoff_utc": datetime.fromtimestamp(K1, timezone.utc), "source": "fixture",
            "publication_latency_s": 0,
        }

    rows = [
        ev(1, K1, "lifecycle", "kickoff", True, 0, 0),
        ev(2, K1 + 1200, "score", "goal", True, 1, 0),
        ev(3, K1 + 2400, "score", "goal", False, 1, 1),
        ev(4, K1 + 2520, "review", "deleted-after-review", False, 1, 0),
        ev(5, K1 + 3000, "discipline", "red-card", False, 1, 0),
    ]
    return pl.DataFrame(rows).with_columns(
        pl.col("wallclock_utc").cast(pl.Datetime("us", "UTC")),
        pl.col("publication_bound_utc").cast(pl.Datetime("us", "UTC")),
        pl.col("kickoff_utc").cast(pl.Datetime("us", "UTC")),
    )


def fixture_map() -> pl.DataFrame:
    return pl.DataFrame({"match_key": [M1], "match_id": ["espn-1"], "espn_event_id": ["espn-1"]})


def book_token_map() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "condition_id": ["c_home", "c_home"],
            "token_symbol": ["YES", "NO"],
            "book_token_id": ["tok_c_home_yes", "tok_c_home_no"],
            "book_side": ["token1", "token2"],
        }
    )


def _levels(levels: list[tuple[float, float]]) -> str:
    return json.dumps([{"price": str(p), "size": str(s)} for p, s in levels])


def orderbooks() -> pl.DataFrame:
    """orderbooks_compact rows for c_home YES (token1).

    Level arrays follow the store's ordering: bids ascending and asks
    descending, so the **best level is last**.
    """

    snaps = [
        # ts, bids (best last), asks (best last)
        (K1 - 120, [(0.47, 100.0), (0.48, 50.0), (0.49, 5.0)], [(0.53, 100.0), (0.52, 10.0), (0.51, 4.0)]),
        (K1 + 1190, [(0.52, 100.0), (0.54, 20.0)], [(0.60, 200.0), (0.58, 8.0), (0.57, 5.0)]),
        (K1 + 1300, [(0.68, 50.0), (0.69, 10.0)], [(0.73, 100.0), (0.72, 10.0)]),
    ]
    rows = []
    for ts, bids, asks in snaps:
        rows.append(
            {
                "token_id": "tok_c_home_yes", "condition_id": "c_home", "market_id": "mk1",
                "market_slug": "ars-che-home", "market_type": "moneyline", "event_date": "2026-02-07",
                "side": "token1", "timestamp_ms": ts * 1000, "indexed_at_ms": ts * 1000 + 5,
                "tick_size": 0.01, "book_hash": f"h{ts}", "best_bid": bids[-1][0], "best_ask": asks[-1][0],
                "bid_depth": sum(s for _, s in bids), "ask_depth": sum(s for _, s in asks),
                "n_bid_levels": len(bids), "n_ask_levels": len(asks),
                "bids": _levels(bids), "asks": _levels(asks),
            }
        )
    return pl.DataFrame(rows)


def write_inputs(root: Path) -> dict[str, Path]:
    """Write every raw input under ``root`` and return the paths."""

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    paths = {
        "events": root / "trader_tape_events.parquet",
        "lifecycle": root / "match_lifecycle.parquet",
        "match_events": root / "match_events.parquet",
        "fixture_map": root / "fixture_map.parquet",
        "books_dir": root / "orderbooks_compact",
        "book_token_map": root / "book_token_map.parquet",
    }
    tape_events().write_parquet(paths["events"])
    lifecycle().write_parquet(paths["lifecycle"])
    espn_events().write_parquet(paths["match_events"])
    fixture_map().write_parquet(paths["fixture_map"])
    book_token_map().write_parquet(paths["book_token_map"])
    part = paths["books_dir"] / "year_month=2026-02" / "league=epl"
    part.mkdir(parents=True, exist_ok=True)
    orderbooks().write_parquet(part / "data_0.parquet")
    return paths
