"""Synthetic, offline tests for the on-chain ledger replay and reconciliation.

Every row is constructed here; nothing reads the network, ``var/`` or the
sibling data repository.  The fixtures pin the frozen contract of
``backend/data/copy_trade/onchain.py``: the activity row shape of the Data API
``/v2/activity`` feed, the ``/v2/positions/snapshot`` shape, the applied-type
signs, and the checkpoint cut at the UTC day end.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from backend.data.copy_trade import onchain
from backend.data.copy_trade.onchain import (
    ACTIVITY_COLUMNS,
    LEDGER_COLUMNS,
    SNAPSHOT_COLUMNS,
    SHARE_EPSILON,
    TOKEN_MAP_COLUMNS,
    balance_at,
    normalise_activity,
    normalise_snapshots,
    reconcile,
    replay_balances,
    tape_trades_frame,
)

WALLET = "0x" + "ab" * 20
OTHER_WALLET = "0x" + "cd" * 20
CONDITION = "0x" + "ef" * 20
TOKEN = "1234567890123456789012345678901234567890"

DAY = "2026-01-01"
DAY_END_TS = 1_767_311_999  # 2026-01-01T23:59:59Z
NEXT_DAY = "2026-01-02"
NEXT_DAY_START_TS = 1_767_312_000  # 2026-01-02T00:00:00Z


def activity_row(**overrides: object) -> dict[str, object]:
    """One feed row with the Data API's field names (``proxy_wallet``)."""

    row: dict[str, object] = {
        "proxy_wallet": WALLET,
        "timestamp": 100,
        "condition_id": CONDITION,
        "type": "TRADE",
        "token_id": TOKEN,
        "side": "BUY",
        "size": 1.0,
        "usdc_size": 0.5,
        "price": 0.5,
        "outcome_index": 0,
        "transaction_hash": "0x1",
        "event_slug": "some-event",
        "title": "Some title",
    }
    row.update(overrides)
    return row


def snapshot_row(**overrides: object) -> dict[str, object]:
    """One positions-snapshot row (wallet supplied by the fetch, not the API)."""

    row: dict[str, object] = {
        "wallet": WALLET,
        "asset": TOKEN,
        "condition_id": CONDITION,
        "outcome": "Yes",
        "size": 1.0,
        "avg_price": 0.5,
        "cost_basis": 0.5,
        "value": 0.5,
    }
    row.update(overrides)
    return row


def activity_frame(*rows: dict[str, object]) -> pl.DataFrame:
    return normalise_activity(list(rows))


def ledger_map(frame: pl.DataFrame) -> dict[tuple[str, str], dict[str, float]]:
    return {
        (row["wallet"], row["token_id"]): row
        for row in frame.iter_rows(named=True)
    }


# ---------------------------------------------------------------------------
# normalise_activity
# ---------------------------------------------------------------------------


def test_normalise_activity_renames_proxy_wallet_and_preserves_column_order() -> None:
    frame = normalise_activity([activity_row()])

    assert frame.columns == list(ACTIVITY_COLUMNS)
    assert frame["wallet"].to_list() == [WALLET]
    row = frame.row(0, named=True)
    assert row["timestamp"] == 100
    assert row["type"] == "TRADE"
    assert row["token_id"] == TOKEN
    assert row["side"] == "BUY"
    assert row["size"] == 1.0
    assert row["usdc_size"] == 0.5
    assert row["price"] == 0.5
    assert row["outcome_index"] == 0
    assert row["transaction_hash"] == "0x1"
    assert row["event_slug"] == "some-event"
    assert row["title"] == "Some title"
    assert frame.schema["timestamp"] == pl.Int64
    assert frame.schema["outcome_index"] == pl.Int32
    assert frame.schema["size"] == pl.Float64


def test_normalise_activity_keeps_empty_token_id_and_counts_conversion() -> None:
    frame = normalise_activity(
        [
            activity_row(
                type="CONVERSION",
                token_id="",
                side="",
                transaction_hash="0x2",
                title="",
                event_slug="",
            )
        ]
    )

    assert frame.height == 1
    row = frame.row(0, named=True)
    assert row["token_id"] == ""
    assert row["type"] == "CONVERSION"
    assert row["title"] == ""
    assert row["event_slug"] == ""


def test_normalise_activity_maps_missing_numerics_to_none_never_zero() -> None:
    frame = normalise_activity(
        [
            activity_row(
                size=None,
                usdc_size="",
                price="null",
                outcome_index="None",
            ),
            activity_row(timestamp=200, transaction_hash="0x3", size=2.0),
        ]
    )

    missing = frame.filter(pl.col("transaction_hash") == "0x1").row(0, named=True)
    assert missing["size"] is None
    assert missing["usdc_size"] is None
    assert missing["price"] is None
    assert missing["outcome_index"] is None
    assert missing["condition_id"] == CONDITION
    # A row that never carried the field at all is also null, not zero.
    absent = normalise_activity([{"proxy_wallet": WALLET, "type": "REWARD"}])
    assert absent.row(0, named=True)["size"] is None


def test_normalise_activity_drops_exact_duplicates_and_sorts() -> None:
    frame = normalise_activity(
        [
            activity_row(timestamp=300, transaction_hash="0x3"),
            activity_row(timestamp=100, transaction_hash="0x1"),
            activity_row(timestamp=100, transaction_hash="0x1"),
            activity_row(timestamp=200, transaction_hash="0x2"),
        ]
    )

    assert frame.height == 3
    assert frame["timestamp"].to_list() == [100, 200, 300]


def test_normalise_activity_requires_wallet_and_type() -> None:
    without_wallet = activity_row()
    without_wallet.pop("proxy_wallet")
    with pytest.raises(ValueError, match="wallet"):
        normalise_activity([without_wallet])

    without_type = activity_row()
    without_type.pop("type")
    with pytest.raises(ValueError, match="'type'"):
        normalise_activity([without_type])


def test_normalise_snapshots_sets_date_sorts_and_dedupes() -> None:
    frame = normalise_snapshots(
        [
            snapshot_row(asset="2", size="7", avg_price="0.25"),
            snapshot_row(asset="1"),
            snapshot_row(asset="1"),
        ],
        date=DAY,
    )

    assert frame.columns == list(SNAPSHOT_COLUMNS)
    assert frame["date"].to_list() == [DAY, DAY]
    assert frame["asset"].to_list() == ["1", "2"]
    assert frame["size"].to_list() == [1.0, 7.0]
    assert frame.schema["avg_price"] == pl.Float64


# ---------------------------------------------------------------------------
# replay_balances / balance_at
# ---------------------------------------------------------------------------


def test_replay_buy_and_sell_net_with_per_type_attribution() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=10.0, transaction_hash="0x1"),
        activity_row(timestamp=200, side="SELL", size=3.0, transaction_hash="0x2"),
        activity_row(timestamp=300, type="SPLIT", side="", size=4.0, transaction_hash="0x3"),
        activity_row(timestamp=400, type="MERGE", side="", size=2.0, transaction_hash="0x4"),
        activity_row(timestamp=500, type="REDEEM", side="", size=1.0, transaction_hash="0x5"),
    )

    ledger = replay_balances(activity)

    assert ledger.columns == list(LEDGER_COLUMNS)
    row = ledger.row(0, named=True)
    assert row["trade_shares"] == 7.0
    assert row["split_shares"] == 4.0
    assert row["merge_shares"] == -2.0
    assert row["redeem_shares"] == -1.0
    assert row["shares"] == 8.0


@pytest.mark.parametrize("side", [None, "", "HOLD"])
def test_replay_trade_with_unknown_side_moves_no_balance(side: str | None) -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=10.0, transaction_hash="0x1"),
        activity_row(timestamp=200, side=side, size=4.0, transaction_hash="0x2"),
    )

    ledger = replay_balances(activity)

    row = ledger.row(0, named=True)
    assert row["trade_shares"] == 10.0
    assert row["shares"] == 10.0


def test_replay_trade_side_is_case_insensitive() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="buy", size=10.0, transaction_hash="0x1"),
        activity_row(timestamp=200, side="Sell", size=3.0, transaction_hash="0x2"),
    )

    ledger = replay_balances(activity)

    assert ledger.row(0, named=True)["trade_shares"] == 7.0


def test_reconcile_counts_unclassified_trade_rows_without_signing_them() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=4.0, transaction_hash="0x1"),
        activity_row(timestamp=200, side=None, size=2.0, transaction_hash="0x2"),
        activity_row(timestamp=300, side="HOLD", size=1.0, transaction_hash="0x3"),
    )
    snapshots = normalise_snapshots([], date=DAY)

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY])

    summary = report["summary"]
    assert summary["by_type"]["TRADE"] == {"rows": 3, "shares": 4.0}
    assert summary["unclassified_trade_rows"] == 2


def test_replay_ignores_conversion_rows_for_balances() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=5.0, transaction_hash="0x1"),
        activity_row(
            timestamp=200,
            type="CONVERSION",
            token_id="",
            side="",
            size=5.0,
            transaction_hash="0x2",
        ),
    )

    ledger = replay_balances(activity)

    assert ledger.height == 1
    assert ledger.row(0, named=True)["shares"] == 5.0


def test_replay_until_ts_cuts_inclusively() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=1.0, transaction_hash="0x1"),
        activity_row(timestamp=200, side="BUY", size=2.0, transaction_hash="0x2"),
    )

    assert replay_balances(activity, until_ts=100).row(0, named=True)["shares"] == 1.0
    assert replay_balances(activity, until_ts=200).row(0, named=True)["shares"] == 3.0
    assert replay_balances(activity, until_ts=99).height == 0


def test_replay_drops_balances_within_share_epsilon() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=SHARE_EPSILON / 2.0)
    )

    ledger = replay_balances(activity)

    assert ledger.height == 0
    assert ledger.columns == list(LEDGER_COLUMNS)


def test_replay_fsum_accumulation_keeps_the_low_bit() -> None:
    # A naive running sum adds 1.0 into 1e16 (whose ulp is 2.0) and loses it:
    # 1e16 + 1 - 1e16 == 0.0.  The component must be the fsum, 1.0.
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=1e16, transaction_hash="0x1"),
        activity_row(timestamp=200, side="BUY", size=1.0, transaction_hash="0x2"),
        activity_row(timestamp=300, side="SELL", size=1e16, transaction_hash="0x3"),
    )

    row = replay_balances(activity).row(0, named=True)

    components = [
        row[name]
        for name in ("trade_shares", "split_shares", "merge_shares", "redeem_shares")
    ]
    assert row["trade_shares"] == 1.0
    assert row["shares"] == math.fsum(components)
    assert row["shares"] == 1.0


def test_balance_at_filters_wallet_and_timestamp() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=1.0, transaction_hash="0x1"),
        activity_row(
            timestamp=200,
            side="BUY",
            size=4.0,
            transaction_hash="0x2",
            proxy_wallet=OTHER_WALLET,
        ),
        activity_row(timestamp=300, side="BUY", size=2.0, transaction_hash="0x3"),
    )

    early = balance_at(activity, WALLET, ts=150)
    assert early["wallet"].to_list() == [WALLET]
    assert early.row(0, named=True)["shares"] == 1.0

    later = balance_at(activity, WALLET, ts=300)
    assert later.row(0, named=True)["shares"] == 3.0

    other = balance_at(activity, OTHER_WALLET, ts=300)
    assert other.height == 1
    assert other.row(0, named=True)["shares"] == 4.0


# ---------------------------------------------------------------------------
# reconcile
# ---------------------------------------------------------------------------


def test_reconcile_exact_match_has_zero_unexplained_fraction() -> None:
    activity = activity_frame(
        activity_row(timestamp=DAY_END_TS - 10, side="BUY", size=5.0)
    )
    snapshots = normalise_snapshots([snapshot_row(size=5.0)], date=DAY)

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY])

    summary = report["summary"]
    assert report["schema"] == "copy_trade_onchain_ledger_v1"
    assert (report["wallets"], report["dates"], report["checkpoints"]) == (1, 1, 1)
    assert summary["ledger_shares"] == 5.0
    assert summary["snapshot_shares"] == 5.0
    assert summary["abs_residual_shares"] == 0.0
    assert summary["signed_residual_shares"] == 0.0
    assert summary["matched_tokens"] == 1
    assert summary["ledger_only_tokens"] == 0
    assert summary["snapshot_only_tokens"] == 0
    assert summary["unexplained_fraction"] == 0.0
    assert report["worst_tokens"] == []

    checkpoint = report["per_checkpoint"][0]
    assert checkpoint == {
        "wallet": WALLET,
        "date": DAY,
        "ledger_shares": 5.0,
        "snapshot_shares": 5.0,
        "abs_residual_shares": 0.0,
        "signed_residual_shares": 0.0,
        "ledger_only_tokens": 0,
        "snapshot_only_tokens": 0,
    }


def test_reconcile_split_the_tape_never_saw_explains_the_shortfall() -> None:
    trades_only = activity_frame(
        activity_row(timestamp=DAY_END_TS - 10, side="BUY", size=5.0)
    )
    snapshots = normalise_snapshots([snapshot_row(size=10.0)], date=DAY)

    before = reconcile(trades_only, snapshots, wallets=[WALLET], dates=[DAY])
    assert before["summary"]["abs_residual_shares"] == 5.0
    assert before["summary"]["unexplained_fraction"] == 0.5

    with_split = activity_frame(
        activity_row(timestamp=DAY_END_TS - 10, side="BUY", size=5.0),
        activity_row(
            timestamp=DAY_END_TS - 5,
            type="SPLIT",
            side="",
            size=5.0,
            transaction_hash="0x2",
        ),
    )
    after = reconcile(with_split, snapshots, wallets=[WALLET], dates=[DAY])

    assert after["summary"]["abs_residual_shares"] == 0.0
    assert after["summary"]["unexplained_fraction"] == 0.0
    assert after["summary"]["by_type"]["SPLIT"] == {"rows": 1, "shares": 5.0}


def test_reconcile_ledger_only_token_is_counted_and_ranked() -> None:
    other_token = "999"
    activity = activity_frame(activity_row(timestamp=DAY_END_TS - 10, side="BUY", size=5.0))
    snapshots = normalise_snapshots(
        [snapshot_row(asset=other_token, condition_id="0x" + "33" * 20, size=3.0)],
        date=DAY,
    )

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY])

    summary = report["summary"]
    assert summary["ledger_only_tokens"] == 1
    assert summary["snapshot_only_tokens"] == 1
    ledger_only = next(row for row in report["worst_tokens"] if row["token_id"] == TOKEN)
    assert ledger_only["ledger_shares"] == 5.0
    assert ledger_only["snapshot_shares"] == 0.0
    assert ledger_only["residual_shares"] == 5.0
    assert ledger_only["condition_id"] == CONDITION


def test_reconcile_snapshot_only_token_is_counted() -> None:
    activity = activity_frame()
    snapshots = normalise_snapshots([snapshot_row(size=3.0)], date=DAY)

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY])

    summary = report["summary"]
    assert summary["ledger_only_tokens"] == 0
    assert summary["snapshot_only_tokens"] == 1
    assert summary["abs_residual_shares"] == 3.0
    assert summary["signed_residual_shares"] == -3.0
    assert summary["unexplained_fraction"] == 1.0


def test_reconcile_unexplained_fraction_is_none_when_snapshot_side_is_empty() -> None:
    activity = activity_frame(activity_row(timestamp=DAY_END_TS - 10, side="BUY", size=5.0))
    snapshots = normalise_snapshots([], date=DAY)

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY])

    assert report["summary"]["ledger_only_tokens"] == 1
    assert report["summary"]["snapshot_shares"] == 0.0
    assert report["summary"]["unexplained_fraction"] is None


def test_reconcile_worst_tokens_orders_by_abs_residual_then_token() -> None:
    tokens = {"1": 10.0, "2": 10.0, "3": 5.0}
    rows = [
        activity_row(
            timestamp=DAY_END_TS - 10,
            token_id=token,
            side="BUY",
            size=size,
            transaction_hash=f"0x{token}",
        )
        for token, size in tokens.items()
    ]
    activity = activity_frame(*rows)

    report = reconcile(activity, normalise_snapshots([], date=DAY), wallets=[WALLET], dates=[DAY])

    assert [row["token_id"] for row in report["worst_tokens"]] == ["1", "2", "3"]
    assert [row["residual_shares"] for row in report["worst_tokens"]] == [10.0, 10.0, 5.0]


def test_reconcile_by_type_counts_every_type_and_zeroes_ignored_shares() -> None:
    activity = activity_frame(
        activity_row(timestamp=100, side="BUY", size=4.0, transaction_hash="0x1"),
        activity_row(timestamp=200, side="SELL", size=1.0, transaction_hash="0x2"),
        activity_row(timestamp=300, type="SPLIT", side="", size=2.0, transaction_hash="0x3"),
        activity_row(
            timestamp=400,
            type="CONVERSION",
            token_id="",
            side="",
            size=3.0,
            transaction_hash="0x4",
        ),
        activity_row(
            timestamp=500,
            type="REWARD",
            token_id="",
            side="",
            size=1.0,
            transaction_hash="0x5",
        ),
    )
    snapshots = normalise_snapshots([], date=DAY)

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY])

    by_type = report["summary"]["by_type"]
    assert by_type["TRADE"] == {"rows": 2, "shares": 3.0}
    assert by_type["SPLIT"] == {"rows": 1, "shares": 2.0}
    assert by_type["CONVERSION"] == {"rows": 1, "shares": 0.0}
    assert by_type["REWARD"] == {"rows": 1, "shares": 0.0}


def test_reconcile_cuts_at_the_utc_day_end_not_the_day_start() -> None:
    # The 23:59:59Z trade belongs to day one only; the midnight trade to day
    # two.  A day-start cut would either include both in day one or neither.
    activity = activity_frame(
        activity_row(
            timestamp=DAY_END_TS,
            side="BUY",
            size=5.0,
            transaction_hash="0x1",
        ),
        activity_row(
            timestamp=NEXT_DAY_START_TS,
            side="BUY",
            size=5.0,
            transaction_hash="0x2",
        ),
    )
    snapshots = pl.concat(
        [
            normalise_snapshots([snapshot_row(size=5.0)], date=DAY),
            normalise_snapshots([snapshot_row(size=10.0)], date=NEXT_DAY),
        ]
    ).sort(["wallet", "date", "asset"])

    report = reconcile(activity, snapshots, wallets=[WALLET], dates=[DAY, NEXT_DAY])

    by_date = {row["date"]: row for row in report["per_checkpoint"]}
    assert by_date[DAY]["ledger_shares"] == 5.0
    assert by_date[DAY]["abs_residual_shares"] == 0.0
    assert by_date[NEXT_DAY]["ledger_shares"] == 10.0
    assert by_date[NEXT_DAY]["abs_residual_shares"] == 0.0
    assert report["checkpoints"] == 2
    assert report["summary"]["matched_tokens"] == 2


# ---------------------------------------------------------------------------
# Tape-sourced trades
# ---------------------------------------------------------------------------

TAPE_CONDITION = "0x" + "11" * 20
TAPE_CONDITION_OTHER = "0x" + "22" * 20
TOKEN_YES = "1111111111111111111111111111111111111111"
TOKEN_NO = "2222222222222222222222222222222222222222"
TOKEN_YES_OTHER = "3333333333333333333333333333333333333333"


def token_map_frame(*rows: dict[str, object]) -> pl.DataFrame:
    base: dict[str, object] = {
        "condition_id": TAPE_CONDITION,
        "token_id": TOKEN_YES,
        "outcome_index": 0,
        "outcome": "Yes",
        "neg_risk": False,
    }
    records = []
    for row in rows:
        record = dict(base)
        record.update(row)
        records.append(record)
    if not records:
        records.append(base)
    return pl.DataFrame(records, schema_overrides={
        "condition_id": pl.Utf8,
        "token_id": pl.Utf8,
        "outcome_index": pl.Int32,
        "outcome": pl.Utf8,
        "neg_risk": pl.Boolean,
    })


def tape_frame(*rows: dict[str, object]) -> pl.DataFrame:
    return pl.DataFrame(list(rows), schema_overrides={
        "wallet": pl.Utf8,
        "condition_id": pl.Utf8,
        "token_symbol": pl.Utf8,
        "side": pl.Utf8,
        "timestamp": pl.Int64,
        "exec_price": pl.Float64,
        "cost_usd": pl.Float64,
        "signed_tokens": pl.Float64,
    })


def tape_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "wallet": WALLET,
        "condition_id": TAPE_CONDITION,
        "token_symbol": "YES",
        "side": "BUY",
        "timestamp": 100,
        "exec_price": 0.4,
        "cost_usd": 2.0,
        "signed_tokens": 5.0,
    }
    row.update(overrides)
    return row


def test_tape_trades_map_yes_and_no_to_token_ids() -> None:
    token_map = token_map_frame(
        {"token_id": TOKEN_YES, "outcome_index": 0, "outcome": "Yes"},
        {
            "token_id": TOKEN_NO,
            "outcome_index": 1,
            "outcome": "No",
        },
    )
    tape = tape_frame(
        tape_row(timestamp=100, side="BUY", signed_tokens=5.0, cost_usd=2.0),
        tape_row(
            timestamp=200,
            token_symbol="NO",
            side="SELL",
            exec_price=0.6,
            cost_usd=1.8,
            signed_tokens=-3.0,
        ),
        tape_row(
            wallet=OTHER_WALLET,
            timestamp=300,
            signed_tokens=None,
            exec_price=0.5,
            cost_usd=1.0,
        ),
    )

    frame, report = tape_trades_frame(
        tape, wallets=[WALLET, OTHER_WALLET], token_map=token_map
    )

    assert frame.columns == list(ACTIVITY_COLUMNS)
    assert frame.height == 3
    assert frame["wallet"].to_list() == [WALLET, WALLET, OTHER_WALLET]
    assert frame["token_id"].to_list() == [TOKEN_YES, TOKEN_NO, TOKEN_YES]
    assert frame["type"].to_list() == ["TRADE", "TRADE", "TRADE"]
    assert frame["side"].to_list() == ["BUY", "SELL", "BUY"]
    # ``size`` is always the absolute share count; the side carries the sign.
    assert frame["size"].to_list() == pytest.approx([5.0, 3.0, 2.0])
    assert frame["usdc_size"].to_list() == pytest.approx([2.0, 1.8, 1.0])
    assert frame["price"].to_list() == pytest.approx([0.4, 0.6, 0.5])
    assert frame["outcome_index"].to_list() == [0, 1, 0]
    assert frame["timestamp"].to_list() == [100, 200, 300]
    assert frame["transaction_hash"].to_list() == ["", "", ""]
    assert frame["event_slug"].to_list() == ["", "", ""]
    assert frame["title"].to_list() == ["", "", ""]
    assert report == {"rows": 3, "unmapped_rows": 0, "unmapped_conditions": []}


def test_tape_trades_drop_unmapped_rows_and_never_guess() -> None:
    tape = tape_frame(
        tape_row(timestamp=100),
        tape_row(
            timestamp=200,
            condition_id=TAPE_CONDITION_OTHER,
            token_symbol="YES",
        ),
    )

    frame, report = tape_trades_frame(
        tape,
        wallets=[WALLET],
        token_map=token_map_frame(),
    )

    assert frame.height == 1
    assert frame["token_id"].to_list() == [TOKEN_YES]
    assert report["rows"] == 1
    assert report["unmapped_rows"] == 1
    assert report["unmapped_conditions"] == [TAPE_CONDITION_OTHER]


def test_tape_trades_unmapped_condition_list_is_sorted_and_capped_at_twenty() -> None:
    rows = [
        tape_row(
            timestamp=index,
            condition_id=f"0x{index:040x}",
            token_symbol="YES",
        )
        for index in range(25)
    ]

    frame, report = tape_trades_frame(
        tape_frame(*rows),
        wallets=[WALLET],
        token_map=token_map_frame(),
    )

    assert frame.height == 0
    assert report["rows"] == 0
    assert report["unmapped_rows"] == 25
    conditions = report["unmapped_conditions"]
    assert len(conditions) == 20
    assert conditions == sorted(conditions)
    assert conditions[0] == f"0x{0:040x}"


def test_tape_trades_order_is_deterministic_and_scoped_to_wallets() -> None:
    tape = tape_frame(
        tape_row(timestamp=300, wallet=OTHER_WALLET),
        tape_row(timestamp=200),
        tape_row(timestamp=100),
    )

    first, report = tape_trades_frame(
        tape, wallets=[WALLET, OTHER_WALLET], token_map=token_map_frame()
    )
    second, _ = tape_trades_frame(
        tape, wallets=[WALLET, OTHER_WALLET], token_map=token_map_frame()
    )

    assert first.equals(second)
    assert first["timestamp"].to_list() == [100, 200, 300]
    assert report["rows"] == 3

    scoped, scoped_report = tape_trades_frame(
        tape, wallets=[WALLET], token_map=token_map_frame()
    )
    assert scoped["wallet"].to_list() == [WALLET, WALLET]
    assert scoped_report["rows"] == 2


def test_tape_trades_no_wallets_emits_an_empty_canonical_frame() -> None:
    frame, report = tape_trades_frame(
        tape_frame(tape_row()), wallets=[], token_map=token_map_frame()
    )

    assert frame.columns == list(ACTIVITY_COLUMNS)
    assert frame.height == 0
    assert report == {"rows": 0, "unmapped_rows": 0, "unmapped_conditions": []}


def test_tape_trades_missing_column_is_named() -> None:
    tape = tape_frame(tape_row()).drop("signed_tokens")

    with pytest.raises(ValueError, match="signed_tokens"):
        tape_trades_frame(tape, wallets=[WALLET], token_map=token_map_frame())


def test_token_reference_prefers_the_held_module():
    """Two modules can list the same (condition, outcome); the held asset wins."""

    token_map = pl.DataFrame(
        {
            "condition_id": ["0xabc", "0xabc", "0xabc", "0xabc"],
            "token_id": ["111", "222", "111", "222"],
            "outcome_index": [0, 0, 1, 1],
            "outcome": ["Yes", "Yes", "No", "No"],
            "neg_risk": [False, False, False, False],
        }
    )
    plain = onchain._token_reference(token_map)
    assert plain[("0xabc", "YES")][0] == "111"
    preferred = onchain._token_reference(token_map, assets={"222"})
    assert preferred[("0xabc", "YES")][0] == "222"
    assert preferred[("0xabc", "NO")][0] == "222"


# ---------------------------------------------------------------------------
# Pin: replay / reconcile outputs on a larger deterministic fixture.
#
# Written before the C3 speed-up.  The digests cover values, dtypes, row order
# and column order of every output, so an optimisation that changes any of them
# fails here.  The fixture is seeded and built in this file only.
# ---------------------------------------------------------------------------

import hashlib
import json
import random

_PIN_WALLETS = tuple("0x" + f"{i:02x}" * 20 for i in range(1, 8))
_PIN_TOKENS = tuple(str(10**12 + i) for i in range(9))
_PIN_CONDITIONS = tuple("0x" + f"{i:02x}" * 32 for i in range(1, 5))
_PIN_DATES = ("2026-01-01", "2026-01-02", "2026-01-03", "2026-01-05")
_PIN_START = 1_767_225_600  # 2026-01-01T00:00:00Z
_PIN_SIDES = ("BUY", "SELL", "buy", "sell", "", None, "HOLD")
_PIN_TYPES = ("TRADE",) * 6 + ("SPLIT", "MERGE", "REDEEM", "CONVERSION", "REWARD")


def _pin_size(rng: random.Random) -> float | None:
    roll = rng.random()
    if roll < 0.04:
        return None
    if roll < 0.06:
        return float("nan")
    if roll < 0.07:
        return 0.0
    if roll < 0.075:
        return float("inf")
    return round(rng.uniform(0.01, 20.0), 3)


def _pin_activity_frame(seed: int = 20261211, n: int = 400) -> pl.DataFrame:
    rng = random.Random(seed)
    rows: list[dict[str, object]] = []
    for _ in range(n):
        timestamp = None if rng.random() < 0.03 else _PIN_START + 3600 * rng.randint(0, 96)
        token_roll = rng.random()
        if token_roll < 0.03:
            token: str | None = None
        elif token_roll < 0.06:
            token = ""
        else:
            token = rng.choice(_PIN_TOKENS)
        rows.append(
            {
                "proxy_wallet": rng.choice(_PIN_WALLETS[:6]),
                "timestamp": timestamp,
                "type": rng.choice(_PIN_TYPES),
                "condition_id": rng.choice(_PIN_CONDITIONS),
                "token_id": token,
                "side": rng.choice(_PIN_SIDES),
                "size": _pin_size(rng),
                "usdc_size": rng.choice((0.0, 1.5, None)),
                "price": rng.choice((0.25, 0.5, None)),
                "outcome_index": rng.choice((0, 1, None)),
                "transaction_hash": f"0x{rng.randint(0, 40):02x}",
                "event_slug": rng.choice(("ev-a", "ev-b", "")),
                "title": "t",
            }
        )
    return normalise_activity(rows)


def _pin_snapshot_frame(seed: int = 20261212) -> pl.DataFrame:
    rng = random.Random(seed)
    frames = []
    for day in _PIN_DATES:
        rows = []
        for wallet in _PIN_WALLETS:
            for token in rng.sample(_PIN_TOKENS, k=rng.randint(0, 4)):
                rows.append(
                    snapshot_row(
                        wallet=wallet,
                        asset=token,
                        condition_id=rng.choice(_PIN_CONDITIONS),
                        size=round(rng.uniform(-1.0, 25.0), 3),
                    )
                )
        frames.append(normalise_snapshots(rows, date=day))
    return pl.concat(frames, how="vertical")


def _canonical(value: object) -> object:
    """Lossless JSON-able form: floats by hex (sign, NaN and inf included)."""

    if isinstance(value, pl.DataFrame):
        return {
            "columns": value.columns,
            "dtypes": [str(dtype) for dtype in value.dtypes],
            "rows": [[_canonical(cell) for cell in row] for row in value.rows()],
        }
    if isinstance(value, dict):
        return [[str(key), _canonical(item)] for key, item in value.items()]
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, float):
        return ["float", value.hex()]
    return [type(value).__name__, repr(value)]


def _digest(value: object) -> str:
    text = json.dumps(_canonical(value), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


_PIN_REPLAY_DIGESTS: dict[str, str] = {
    "replay_all": "0762081be5ca1dabe8916f16be6740d09db24f16256346b1e94a5206ee90d58d",
    "replay_cut": "db7097a2d3693d6cfec906473d7df07f1a74024edb69f65d4efb1dcf31e6ef06",
    "balance_at": "4b4767b6d1fb5b6ce2aee2d3683cf74f71985ebaadd3b9297ac94f7a675fd52a",
    "reconcile": "a4a6397e12cfe4e5b186c983899fbbb7ed2feed3d03d59b9166ee2bc3de8bec6",
}


def _pin_observed() -> dict[str, object]:
    activity = _pin_activity_frame()
    snapshots = _pin_snapshot_frame()
    return {
        "replay_all": replay_balances(activity),
        "replay_cut": replay_balances(activity, until_ts=_PIN_START + 2 * 86_400 - 1),
        "balance_at": balance_at(activity, _PIN_WALLETS[1], ts=_PIN_START + 86_400),
        "reconcile": reconcile(
            activity, snapshots, wallets=_PIN_WALLETS, dates=_PIN_DATES
        ),
    }


def test_pin_fixture_has_ties_nulls_and_empty_groups() -> None:
    activity = _pin_activity_frame()
    assert activity.height > 300
    assert activity["timestamp"].null_count() > 0
    assert (activity["token_id"] == "").sum() > 0
    assert activity["size"].null_count() > 0
    assert activity["timestamp"].is_duplicated().sum() > 0
    assert _PIN_WALLETS[6] not in set(activity["wallet"].to_list())


def test_pin_replay_and_reconcile_outputs_are_unchanged() -> None:
    observed = {name: _digest(value) for name, value in _pin_observed().items()}
    assert observed == _PIN_REPLAY_DIGESTS
