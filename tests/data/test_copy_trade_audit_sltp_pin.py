"""Output pins for the sltp helpers touched by the copy-trade audit refactors.

Covers ``sltp._aggregate`` (both the grid and the per-trade-rows output path,
for every profile) and ``sltp._excursion``.  The inputs are generated from a
fixed seed inside the test, so there is no I/O, no network and no ``var/`` data.

The fixture is deliberately larger and more varied than the unit tests around
it: same-timestamp exits, ``None`` risk and excursion values, a zero bankroll,
a zero entry price, trades with no legs, several wallets and tokens, partial
exits (a sold leg plus a settled remainder), an unresolved leg before a closed
leg, and a ``__counters__`` row.

Expected values are SHA-256 digests of the outputs produced by the code as it
stood before the refactor.  ``repr`` keeps dict insertion order, the exact
float bits and the int/float/None/str types, so any change in value, dtype,
key order or row order fails the pin.  Explicit scalar asserts sit beside the
digests so a failure names the quantity that moved.
"""

from __future__ import annotations

import hashlib
import random

import polars as pl
import pytest

from backend.data.copy_trade import model, sltp

SEED = 20_261_211
EPOCH_2026 = 1_767_225_600
WALLETS = ("0xaa", "0xbb", "0xcc", "0xdd", "0xee")
TOKENS = (101, 102, 103, 104, 105, 106, 107)
SIZE_REASONS = ("capped", "token_cap", "below_minimum")
EXIT_KINDS = ("wallet_sell", "stop_loss", "take_profit", "settlement")
PROFILES = ("frictionless", "conservative", "stress")

GOLDEN_AGGREGATE_GRID = "ff37d8199e452616c1cacc66c785c3f629d947eb27f7a6e0a9e595c2e2a35c45"
GOLDEN_AGGREGATE_ROWS = "4ec88f6298e5d42d3b171f115a54e9d081ed97840afb5e397c77cf07c648c610"
GOLDEN_EXCURSION = "a06d8c6363e220f613dfbb9d05120f16b772e92708067cb639f4be454d9f83ca"


def _digest(value: object) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def _trades_and_legs(seed: int = SEED) -> tuple[list[dict], list[dict]]:
    rnd = random.Random(seed)
    exit_times = [EPOCH_2026 + k * 3_600 for k in range(0, 24 * 90, 7)]
    trades: list[dict] = []
    legs: list[dict] = []
    for index in range(48):
        exit_ts = rnd.choice(exit_times)
        entry_ts = exit_ts - rnd.randrange(60, 86_400)
        raw_entry = 0.0 if index == 7 else round(rnd.uniform(0.05, 0.95), 4)
        shares = float(rnd.randrange(50, 2_000))
        bankroll = 0.0 if index == 11 else 100_000.0
        kind = rnd.choice(EXIT_KINDS)
        if index % 9 == 4:
            kind = "unresolved"
        trade = {
            "trade_index": index,
            "wallet": rnd.choice(WALLETS),
            "token_id": rnd.choice(TOKENS),
            "entry_ts": entry_ts,
            "exit_ts": exit_ts,
            "raw_entry": raw_entry,
            "entry_cost_usd": shares * raw_entry,
            "bankroll_at_entry": bankroll,
            "risk_usd": None if index % 5 == 0 else round(rnd.uniform(5.0, 80.0), 2),
            "mfe_price": None if index % 6 == 1 else round(rnd.uniform(0.1, 0.99), 4),
            "mae_price": None if index % 4 == 2 else round(rnd.uniform(0.01, 0.9), 4),
            "size_reason": rnd.choice(SIZE_REASONS),
            "exit_kind": kind,
            "holding_seconds": float(exit_ts - entry_ts),
            "limit_unfilled": index % 7 == 3,
            "sell_missed": index % 11 == 5,
            "partial_exit": index % 8 == 6,
            "no_liquidity": False,
            "capacity_capped": index % 13 == 0,
        }
        trades.append(trade)
        if index in (0, 7):
            # Filled positions with no legs at all; trade 7 also has a zero
            # entry price, which the profile fold rejects, so it has no legs.
            continue

        raw_exit = round(rnd.uniform(0.0, 1.0), 4)
        base_leg = {
            "trade_index": index,
            "raw_entry": raw_entry,
            "exit_kind": kind,
            "shares": shares,
            "raw_exit": raw_exit,
        }
        if kind == "unresolved":
            legs.append({**base_leg, "exit_kind": "unresolved", "raw_exit": 0.0})
            if index == 20:
                # Unresolved leg first, then a closed leg on the same trade.
                legs.append({**base_leg, "exit_kind": "wallet_sell", "raw_exit": 0.6})
            continue
        if index % 8 == 6 and index % 2 == 0:
            # Partial exit: the sold leg plus a settled remainder leg.
            settled = float(rnd.randrange(1, int(shares)))
            settle_price = rnd.choice((0.0, 1.0, 0.5))
            legs.append(
                {
                    **base_leg,
                    "exit_kind": "sell",
                    "shares": shares - settled,
                    "settlement_price": settle_price,
                    "shares_settled": settled,
                }
            )
            legs.append(
                {
                    **base_leg,
                    "exit_kind": "settlement",
                    "shares": settled,
                    "raw_exit": settle_price,
                }
            )
            continue
        if index == 30:
            legs.append({"__counters__": {"seen": 1}, "trade_index": index})
        legs.append(base_leg)
    return trades, legs


def _aggregate_blocks(*, collect_trades: bool) -> dict:
    trades, legs = _trades_and_legs()
    return sltp._aggregate(
        trades=trades,
        legs=legs,
        profiles=PROFILES,
        collect_wallet=True,
        collect_trades=collect_trades,
    )


def test_aggregate_grid_path_output_is_pinned() -> None:
    blocks = _aggregate_blocks(collect_trades=False)

    assert list(blocks) == list(PROFILES)
    totals = blocks["conservative"]["totals"]
    assert totals["filled_positions"] == 48
    assert "_trade_rows" not in blocks["conservative"]
    assert _digest(blocks) == GOLDEN_AGGREGATE_GRID


def test_aggregate_rows_path_output_is_pinned() -> None:
    blocks = _aggregate_blocks(collect_trades=True)

    assert list(blocks) == list(PROFILES)
    rows = blocks["stress"]["_trade_rows"]
    assert 0 not in rows  # the no-leg trade has no profiled row
    assert _digest(blocks) == GOLDEN_AGGREGATE_ROWS


def test_aggregate_paths_agree_on_every_scalar_total() -> None:
    grid = _aggregate_blocks(collect_trades=False)
    rows = _aggregate_blocks(collect_trades=True)

    for profile in PROFILES:
        assert grid[profile]["totals"] == rows[profile]["totals"]
        assert grid[profile]["monthly"] == rows[profile]["monthly"]
        assert grid[profile]["wallet_month"] == rows[profile]["wallet_month"]


def test_aggregate_partial_exit_books_both_legs_on_one_trade() -> None:
    trades, legs = _trades_and_legs()
    partial = [leg for leg in legs if leg["trade_index"] == 6]

    assert {leg["exit_kind"] for leg in partial} == {"sell", "settlement"}
    rows = _aggregate_blocks(collect_trades=True)["frictionless"]["_trade_rows"]
    assert rows[6]["closed"] == 1


def _excursion_inputs() -> tuple[sltp.PricePathIndex, list[tuple[int, int, int, float]]]:
    frame = pl.DataFrame(
        {
            "token_id": [101, 101, 101, 101, 102, 102, 103],
            "timestamp": [
                EPOCH_2026,
                EPOCH_2026 + 60,
                EPOCH_2026 + 60,
                EPOCH_2026 + 900,
                EPOCH_2026 + 30,
                EPOCH_2026 + 3_000,
                EPOCH_2026 + 10,
            ],
            "exec_price": [0.40, 0.55, 0.35, 0.90, 0.20, 0.80, 0.50],
            "cost_usd": [10.0, 5.0, 7.0, 3.0, 2.0, 4.0, 1.0],
        }
    )
    paths = sltp.PricePathIndex(model.PrintIndex(frame))
    cases = [
        (101, EPOCH_2026 - 1, EPOCH_2026 + 1_000, 0.40),  # whole token history
        (101, EPOCH_2026 + 60, EPOCH_2026 + 900, 0.55),  # ties at the entry second
        (101, EPOCH_2026 + 900, EPOCH_2026 + 60, 0.90),  # exit before entry
        (101, EPOCH_2026 + 5_000, EPOCH_2026 + 6_000, 0.50),  # empty window
        (102, EPOCH_2026, EPOCH_2026 + 3_000, 0.20),
        (103, EPOCH_2026, EPOCH_2026 + 10, 0.50),  # window ends on a print
        (999, EPOCH_2026, EPOCH_2026 + 10, 0.50),  # unknown token
    ]
    return paths, cases


def test_excursion_output_is_pinned() -> None:
    paths, cases = _excursion_inputs()
    results = [
        sltp._excursion(paths, token, entry_ts, exit_ts, entry_price)
        for token, entry_ts, exit_ts, entry_price in cases
    ]

    assert results[6] == (None, None)
    assert results[3] == (None, None)
    assert results[0] == (0.9, 0.35)
    assert results[1] == (0.9, 0.9)
    assert _digest(results) == GOLDEN_EXCURSION


@pytest.mark.parametrize("profile", PROFILES)
def test_aggregate_profile_keys_are_stable(profile: str) -> None:
    blocks = _aggregate_blocks(collect_trades=False)
    totals = blocks[profile]["totals"]

    assert set(totals["exit_kinds"]) >= {"wallet_sell", "stop_loss", "take_profit", "settlement", "unresolved"}
    assert totals["closed_trades"] == totals["trades_closed"]
