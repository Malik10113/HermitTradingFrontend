"""Fixed-horizon forward snapshot targets on hand-computed fixtures.

Every number asserted here is derived by hand from the fixture rows; no real
``var/`` artifact, network call or sibling repository is touched.  The fixture
convention is the one the panel and the tape cache use: ``as_of_ts`` and
``timestamp`` are epoch seconds, ``resolved_ts`` is the resolution instant in
epoch seconds, and CLV is ``direction * (close_token_price - exec_price)``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import polars as pl
import pytest

from backend.data.factors.targets import (
    FORWARD_HORIZONS_DAYS,
    PRIMARY_HORIZON_DAYS,
    build_forward_snapshot_targets,
    snapshot_target_summary,
)

# 2023-11-14T22:13:20Z: an arbitrary fixed instant, never the wall clock.
T0 = 1_700_000_000
DAY = 86_400


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _after(days: int) -> int:
    return T0 + days * DAY


def _panel(rows: list[dict]) -> pl.DataFrame:
    """A panel slice with the real artifact's key columns plus a factor."""
    return pl.DataFrame(
        {
            "wallet": [row["wallet"] for row in rows],
            "as_of_ts": [row["as_of_ts"] for row in rows],
            "snapshot_utc": [_iso(row["as_of_ts"]) for row in rows],
            "rank": [row.get("rank", 1) for row in rows],
            "net_roi": [row.get("net_roi", 0.1) for row in rows],
        },
        schema={
            "wallet": pl.Utf8,
            "as_of_ts": pl.Int64,
            "snapshot_utc": pl.Utf8,
            "rank": pl.Int64,
            "net_roi": pl.Float64,
        },
    )


def _fill(**overrides) -> dict:
    """One tape row with the defaults a plain pre-kickoff football fill has."""
    row = {
        "wallet": "0xaaa",
        "condition_id": "0xc1",
        "token_symbol": "YES",
        "timestamp": _after(1),
        "side": "BUY",
        "exec_price": 0.5,
        "usd_amount": 100.0,
        "token_amount": 200.0,
        "close_token_price": 0.55,
        "clv": None,
        "token_settlement": 1.0,
        "resolved_ts": _after(2),
    }
    row.update(overrides)
    return row


def _tape_tail(wallet: str = "0xaaa") -> dict:
    """A fill far past every horizon: it only extends the observed tape."""
    return _fill(
        wallet=wallet,
        condition_id="0xtail",
        timestamp=_after(65),
        resolved_ts=_after(70),
        token_settlement=1.0,
    )


def _events(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "wallet": pl.Utf8,
            "condition_id": pl.Utf8,
            "token_symbol": pl.Utf8,
            "timestamp": pl.Int64,
            "side": pl.Utf8,
            "exec_price": pl.Float64,
            "usd_amount": pl.Float64,
            "token_amount": pl.Float64,
            "close_token_price": pl.Float64,
            "clv": pl.Float64,
            "token_settlement": pl.Float64,
            "resolved_ts": pl.Int64,
        },
        orient="row",
    )


def _target_columns(frame: pl.DataFrame, horizon: int) -> set[str]:
    return {
        f"forward_net_roi_{horizon}d",
        f"censored_{horizon}d",
    }


# ---------------------------------------------------------------------------
# (a) grid shape and panel pass-through
# ---------------------------------------------------------------------------


def test_one_row_per_wallet_and_snapshot_with_panel_columns_preserved() -> None:
    panel = _panel(
        [
            {"wallet": "0xaaa", "as_of_ts": T0, "rank": 3, "net_roi": 0.2},
            {"wallet": "0xaaa", "as_of_ts": _after(90), "rank": 4, "net_roi": 0.1},
            {"wallet": "0xbbb", "as_of_ts": T0, "rank": 7, "net_roi": -0.05},
            {"wallet": "0xbbb", "as_of_ts": _after(90), "rank": 2, "net_roi": 0.3},
        ]
    )
    events = _events(
        [
            _fill(wallet="0xaaa", timestamp=_after(5), resolved_ts=_after(6)),
            _fill(
                wallet="0xbbb",
                timestamp=_after(95),
                resolved_ts=_after(100),
                token_settlement=0.0,
            ),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)

    assert targets.height == panel.height
    # The panel's own columns come first, unchanged and in order.
    assert targets.columns[: panel.width] == panel.columns
    assert targets.select(panel.columns).equals(panel)
    # One row per (wallet, snapshot), no expansion into per-fill rows.
    pairs = targets.select(["wallet", "as_of_ts"]).rows()
    assert len(set(pairs)) == len(pairs) == 4
    assert _target_columns(targets, 7) <= set(targets.columns)
    assert _target_columns(targets, 60) <= set(targets.columns)
    for column in (
        "forward_clv_30d",
        "forward_max_drawdown_30d",
        "forward_notional_usd_30d",
        "n_forward_fills_30d",
    ):
        assert column in targets.columns


def test_snapshot_utc_only_panel_derives_its_window() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}]).drop("as_of_ts")
    events = _events(
        [_fill(timestamp=_after(1), resolved_ts=_after(2)), _tape_tail()]
    )

    targets = build_forward_snapshot_targets(panel, events)

    assert targets.height == 1
    assert targets["as_of_ts"][0] == T0
    # The snapshot at T0 sees one winning fill inside its 7-day window.
    assert targets["censored_7d"][0] is False
    assert targets["forward_net_roi_7d"][0] == pytest.approx(1.0)


def test_empty_panel_yields_no_rows_but_the_target_columns() -> None:
    panel = _panel([])
    events = _events([_fill()])

    targets = build_forward_snapshot_targets(panel, events)

    assert targets.height == 0
    assert "forward_net_roi_30d" in targets.columns
    assert targets["censored_30d"].dtype == pl.Boolean


# ---------------------------------------------------------------------------
# (b) hand-computed 30-day ROI
# ---------------------------------------------------------------------------


def _roi_fixture() -> tuple[pl.DataFrame, pl.DataFrame]:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # Before the snapshot: never counted, whatever it resolves to.
            _fill(
                condition_id="0xpre",
                timestamp=T0 - 5 * DAY,
                resolved_ts=_after(2),
                token_settlement=1.0,
            ),
            # In the window and resolves inside it: 200 tokens bought at 0.40
            # for 100 USD, settling at 1 => realised PnL +150.
            _fill(
                condition_id="0xa",
                timestamp=_after(5),
                exec_price=0.40,
                usd_amount=100.0,
                token_amount=250.0,
                token_settlement=1.0,
                resolved_ts=_after(6),
                close_token_price=0.45,
            ),
            # In the window but resolves after it: PnL is not realised by day
            # 30, so the 30-day target skips both its PnL and its notional.
            _fill(
                condition_id="0xb",
                timestamp=_after(8),
                exec_price=0.60,
                usd_amount=60.0,
                token_amount=100.0,
                token_settlement=0.0,
                resolved_ts=_after(40),
                close_token_price=0.50,
            ),
            # Extends the observed tape past the 60-day window.
            _fill(
                condition_id="0xlate",
                timestamp=_after(65),
                resolved_ts=_after(70),
                token_settlement=1.0,
            ),
        ]
    )
    return panel, events


def test_thirty_day_roi_is_hand_computed_from_realised_fills() -> None:
    panel, events = _roi_fixture()

    targets = build_forward_snapshot_targets(panel, events)

    row = targets.row(0, named=True)
    # Only 0xa realises inside (T0, T0 + 30d]; 0xb is held and unresolved at
    # the window end, so it adds exposure but no PnL.
    assert row["censored_30d"] is False
    assert row["n_forward_fills_30d"] == 2
    assert row["n_unresolved_30d"] == 1
    assert row["forward_notional_usd_30d"] == pytest.approx(160.0)
    assert row["forward_net_roi_30d"] == pytest.approx(150.0 / 160.0)

    # By day 60 both fills have settled: (+150 - 60) / (100 + 60).
    assert row["censored_60d"] is False
    assert row["n_unresolved_60d"] == 0
    assert row["forward_net_roi_60d"] == pytest.approx(90.0 / 160.0)

    # Seven days covers only the first fill as well.
    assert row["censored_7d"] is False
    assert row["forward_net_roi_7d"] == pytest.approx(150.0 / 100.0)


def test_window_with_no_realised_fill_reports_null_not_zero() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # Traded inside the window but not resolved until day 40: the
            # outcome is not knowable, so it is unresolved, not censoring.
            _fill(timestamp=_after(3), resolved_ts=_after(40)),
            _fill(timestamp=_after(70), resolved_ts=_after(80)),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)

    row = targets.row(0, named=True)
    assert row["censored_30d"] is False
    assert row["n_unresolved_30d"] == 1
    assert row["forward_net_roi_30d"] is None
    # The exposure was taken, so it stays in the base even though nothing is
    # realised yet; the null ROI is what says the outcome is unknown.
    assert row["forward_notional_usd_30d"] == pytest.approx(100.0)
    assert row["n_forward_fills_30d"] == 1
    assert row["n_naked_sells_30d"] == 0


# ---------------------------------------------------------------------------
# (c) censoring
# ---------------------------------------------------------------------------


def test_censored_horizon_is_null_while_a_shorter_one_stays_usable() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # Settles at day 3: the 7-day target is realised and observed.
            _fill(timestamp=_after(1), resolved_ts=_after(3), token_settlement=1.0),
            # Last instant the frame knows about.
            _fill(timestamp=_after(10), resolved_ts=_after(10), token_settlement=0.0),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)

    row = targets.row(0, named=True)
    assert row["censored_7d"] is False
    assert row["forward_net_roi_7d"] == pytest.approx(1.0)

    assert row["censored_30d"] is True
    assert row["forward_net_roi_30d"] is None
    assert row["forward_clv_30d"] is None
    assert row["forward_max_drawdown_30d"] is None
    assert row["forward_notional_usd_30d"] is None
    assert row["n_forward_fills_30d"] is None

    assert row["censored_60d"] is True
    assert row["forward_net_roi_60d"] is None


def test_window_ending_exactly_on_the_last_known_instant_is_not_censored() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [_fill(timestamp=_after(1), resolved_ts=_after(7), token_settlement=1.0)]
    )

    targets = build_forward_snapshot_targets(panel, events)

    row = targets.row(0, named=True)
    assert row["censored_7d"] is False
    assert row["forward_net_roi_7d"] == pytest.approx(1.0)
    assert row["censored_30d"] is True


# ---------------------------------------------------------------------------
# (d) CLV, per the compute.py convention
# ---------------------------------------------------------------------------


def test_clv_is_notional_weighted_and_direction_signed() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # BUY at 0.40, closing price 0.50 => +0.10 on 100 USD.
            _fill(
                condition_id="0xa",
                timestamp=_after(1),
                side="BUY",
                exec_price=0.40,
                usd_amount=100.0,
                token_amount=250.0,
                close_token_price=0.50,
                resolved_ts=_after(4),
            ),
            # SELL at 0.60, closing price 0.55 => +0.05 on 300 USD.
            _fill(
                condition_id="0xb",
                timestamp=_after(2),
                side="SELL",
                exec_price=0.60,
                usd_amount=300.0,
                token_amount=500.0,
                close_token_price=0.55,
                resolved_ts=_after(5),
            ),
            _tape_tail(),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)

    row = targets.row(0, named=True)
    expected = (100.0 * 0.10 + 300.0 * 0.05) / 400.0
    assert row["forward_clv_30d"] == pytest.approx(expected)
    assert expected == pytest.approx(0.0625)


# ---------------------------------------------------------------------------
# (e) drawdown
# ---------------------------------------------------------------------------


def _drawdown_fixture(path: list[tuple[float, float, str, float]]) -> pl.DataFrame:
    """Fills producing the requested per-fill PnL increments."""
    rows = []
    for index, (pnl, notional, side, price) in enumerate(path):
        tokens = notional / price
        # pnl = direction * (settlement - price) * tokens
        settlement = price + pnl / tokens if side == "BUY" else price - pnl / tokens
        rows.append(
            _fill(
                condition_id=f"0xc{index}",
                timestamp=_after(index + 1),
                side=side,
                exec_price=price,
                usd_amount=notional,
                token_amount=tokens,
                token_settlement=settlement,
                resolved_ts=_after(index + 2),
            )
        )
    rows.append(_tape_tail())
    return _events(rows)


def test_drawdown_is_the_largest_peak_to_trough_of_the_pnl_path() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    # Per-fill PnL +10, -4, +2 => cumulative 10, 6, 8 => trough 4 below peak.
    events = _drawdown_fixture(
        [(10.0, 90.0, "BUY", 0.9), (-4.0, 14.0, "BUY", 0.7), (2.0, 6.0, "BUY", 0.6)]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    notional = 90.0 + 14.0 + 6.0
    assert row["forward_notional_usd_30d"] == pytest.approx(notional)
    assert row["forward_max_drawdown_30d"] == pytest.approx(4.0 / notional)
    assert row["n_naked_sells_30d"] == 0


def test_monotonic_pnl_path_has_zero_drawdown() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _drawdown_fixture([(10.0, 90.0, "BUY", 0.9), (2.0, 6.0, "BUY", 0.6)])

    targets = build_forward_snapshot_targets(panel, events)

    assert targets["forward_max_drawdown_30d"][0] == 0.0


# ---------------------------------------------------------------------------
# (e2) position clamp: no fabricated short profit
# ---------------------------------------------------------------------------


def test_naked_sell_books_no_fabricated_profit() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    # The reviewer's case: 500 tokens sold at 0.60 that were never held, with
    # the token settling at 0.  The naive formula books +300 on the sale.
    events = _events(
        [
            _fill(
                side="SELL",
                exec_price=0.60,
                usd_amount=300.0,
                token_amount=500.0,
                token_settlement=0.0,
                resolved_ts=_after(2),
            ),
            _tape_tail(),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    assert row["n_naked_sells_30d"] == 1
    assert row["n_forward_fills_30d"] == 0
    assert row["forward_notional_usd_30d"] == pytest.approx(0.0)
    # Nothing was realised, and certainly not +1.0 on a 300 USD "sale".
    assert row["forward_net_roi_30d"] is None
    assert row["forward_max_drawdown_30d"] is None
    # The magnitude is reported instead of hidden: 500 tokens at 0.60 are
    # naked, the whole sell is, and no other sell dilutes the share.
    assert row["naked_tokens_30d"] == pytest.approx(500.0)
    assert row["naked_notional_usd_30d"] == pytest.approx(500.0 * 0.60)
    assert row["naked_share_30d"] == pytest.approx(1.0)
    assert row["n_fully_naked_sells_30d"] == 1
    # A fully naked sell has no exposure, so the ROI stays null, not -0.
    assert row["forward_notional_usd_30d"] == 0.0


def test_oversized_sell_only_realises_the_matched_part() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # 200 tokens bought at 0.50 for 100 USD ...
            _fill(
                timestamp=_after(1),
                exec_price=0.50,
                usd_amount=100.0,
                token_amount=200.0,
                token_settlement=1.0,
                resolved_ts=_after(9),
            ),
            # ... then an oversized 500-token sell at 0.60 for 300 USD.
            _fill(
                timestamp=_after(2),
                side="SELL",
                exec_price=0.60,
                usd_amount=300.0,
                token_amount=500.0,
                token_settlement=1.0,
                resolved_ts=_after(9),
            ),
            _tape_tail(),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    # Only the 200 held tokens close: +0.10 * 200 = +20, on 100 USD of buy
    # exposure plus the 120 USD matched exit.
    assert row["n_naked_sells_30d"] == 1
    assert row["forward_notional_usd_30d"] == pytest.approx(220.0)
    assert row["forward_net_roi_30d"] == pytest.approx(20.0 / 220.0)
    # 300 of the 500 sold tokens never existed in the ledger; the sell is
    # partial, not fully naked, and 300 * 0.60 of 500 * 0.60 is naked.
    assert row["naked_tokens_30d"] == pytest.approx(300.0)
    assert row["naked_notional_usd_30d"] == pytest.approx(180.0)
    assert row["naked_share_30d"] == pytest.approx(180.0 / 300.0)
    assert row["n_fully_naked_sells_30d"] == 0


def test_matched_sells_report_a_zero_share_and_zero_naked_notional() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # 200 tokens bought at 0.50, then exactly 200 sold at 0.60: every
            # token found inventory, so the share is 0.0 rather than null.
            _fill(
                timestamp=_after(1),
                exec_price=0.50,
                usd_amount=100.0,
                token_amount=200.0,
                token_settlement=1.0,
                resolved_ts=_after(9),
            ),
            _fill(
                timestamp=_after(2),
                side="SELL",
                exec_price=0.60,
                usd_amount=120.0,
                token_amount=200.0,
                token_settlement=1.0,
                resolved_ts=_after(9),
            ),
            _tape_tail(),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    assert row["n_naked_sells_30d"] == 0
    assert row["naked_tokens_30d"] == pytest.approx(0.0)
    assert row["naked_notional_usd_30d"] == pytest.approx(0.0)
    assert row["naked_share_30d"] == pytest.approx(0.0)
    assert row["n_fully_naked_sells_30d"] == 0


def test_window_with_no_sells_reports_null_naked_magnitudes_and_share() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # A buy-only window: nothing was sold, so there is no naked token
            # count, no naked USD and no sell base to divide by.  All three are
            # null, never a zero that would read as "every sell matched".
            _fill(timestamp=_after(3), resolved_ts=_after(40)),
            _fill(timestamp=_after(70), resolved_ts=_after(80)),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    assert row["censored_30d"] is False
    assert row["n_naked_sells_30d"] == 0
    assert row["naked_tokens_30d"] is None
    assert row["naked_notional_usd_30d"] is None
    assert row["naked_share_30d"] is None
    assert row["n_fully_naked_sells_30d"] == 0


def test_position_opened_before_the_snapshot_realises_its_round_trip() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # Bought before the snapshot: the entry price is known at snapshot
            # time, so the round trip is point-in-time safe.
            _fill(
                timestamp=T0 - 2 * DAY,
                exec_price=0.50,
                usd_amount=100.0,
                token_amount=200.0,
                token_settlement=1.0,
                resolved_ts=_after(9),
            ),
            # Closed inside the window at 0.80, for 160 USD of exit notional.
            _fill(
                timestamp=_after(5),
                side="SELL",
                exec_price=0.80,
                usd_amount=160.0,
                token_amount=200.0,
                token_settlement=1.0,
                resolved_ts=_after(9),
            ),
            _tape_tail(),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    assert row["censored_30d"] is False
    assert row["n_naked_sells_30d"] == 0
    assert row["n_forward_fills_30d"] == 1
    assert row["forward_notional_usd_30d"] == pytest.approx(160.0)
    # (exit - entry) * tokens = (0.80 - 0.50) * 200 = +60.
    assert row["forward_net_roi_30d"] == pytest.approx(60.0 / 160.0)


# ---------------------------------------------------------------------------
# (e3) unresolved is not censored
# ---------------------------------------------------------------------------


def test_traded_but_unresolved_market_is_not_censoring() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events(
        [
            # Traded on day 2 and never resolved: the tape is observed past the
            # 30-day window (the tail), but this outcome is not knowable.
            _fill(timestamp=_after(2), resolved_ts=None),
            _tape_tail(),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    assert row["censored_30d"] is False
    assert row["n_unresolved_30d"] == 1
    assert row["n_forward_fills_30d"] == 1
    assert row["forward_notional_usd_30d"] == pytest.approx(100.0)
    assert row["forward_net_roi_30d"] is None
    # Censoring is about the window, so the shorter horizon reports the same.
    assert row["censored_7d"] is False
    assert row["n_unresolved_7d"] == 1


def test_drawdown_is_null_when_the_window_has_no_notional() -> None:
    panel = _panel(
        [
            {"wallet": "0xaaa", "as_of_ts": T0},
            {"wallet": "0xbbb", "as_of_ts": T0},
        ]
    )
    events = _events(
        [
            # 0xaaa only sells tokens it never held: no exposure at all.
            _fill(
                wallet="0xaaa",
                side="SELL",
                exec_price=0.60,
                usd_amount=300.0,
                token_amount=500.0,
                token_settlement=0.0,
                resolved_ts=_after(2),
            ),
            # 0xbbb simply does not trade inside the window.
            _fill(wallet="0xbbb", timestamp=_after(40), resolved_ts=_after(41)),
            _tape_tail(wallet="0xbbb"),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)

    by_wallet = {row["wallet"]: row for row in targets.iter_rows(named=True)}
    for wallet in ("0xaaa", "0xbbb"):
        assert by_wallet[wallet]["forward_notional_usd_30d"] == pytest.approx(0.0)
        assert by_wallet[wallet]["forward_max_drawdown_30d"] is None
        assert by_wallet[wallet]["forward_net_roi_30d"] is None


# ---------------------------------------------------------------------------
# (e4) timestamp dtypes
# ---------------------------------------------------------------------------


def _as_utc_datetime(events: pl.DataFrame, *columns: str) -> pl.DataFrame:
    return events.with_columns(
        [
            (pl.col(name).cast(pl.Int64) * 1_000_000)
            .cast(pl.Datetime("us"))
            .dt.replace_time_zone("UTC")
            .alias(name)
            for name in columns
        ]
    )


def test_timezone_aware_datetime_columns_are_accepted() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _as_utc_datetime(
        _events([_fill(timestamp=_after(1), resolved_ts=_after(2)), _tape_tail()]),
        "timestamp",
        "resolved_ts",
    )

    targets = build_forward_snapshot_targets(panel, events)
    row = targets.row(0, named=True)

    # Epoch seconds, not the microsecond physical value: the fill stays inside
    # the window and the tape stays observed far past the 30-day horizon.
    assert row["censored_30d"] is False
    assert row["forward_net_roi_7d"] == pytest.approx(1.0)
    assert row["forward_net_roi_30d"] == pytest.approx(1.0)


def test_naive_datetime_timestamp_is_rejected_by_name() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events([_fill(), _tape_tail()]).with_columns(
        (pl.col("timestamp").cast(pl.Int64) * 1_000_000)
        .cast(pl.Datetime("us"))
        .alias("timestamp")
    )

    with pytest.raises(ValueError, match="timestamp"):
        build_forward_snapshot_targets(panel, events)


def test_non_temporal_timestamp_dtype_is_rejected_by_name() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events([_fill(), _tape_tail()]).with_columns(
        pl.col("timestamp").cast(pl.Float64)
    )

    with pytest.raises(ValueError, match="timestamp"):
        build_forward_snapshot_targets(panel, events)


# ---------------------------------------------------------------------------
# (f) summary
# ---------------------------------------------------------------------------


def test_summary_counts_nulls_and_censored_separately() -> None:
    # 0xaaa: one usable row with a realised ROI.
    # 0xbbb: one usable row with nothing realised (null ROI).
    # 0xccc: one row whose 30-day window runs past the observed tape.
    panel = _panel(
        [
            {"wallet": "0xaaa", "as_of_ts": T0},
            {"wallet": "0xbbb", "as_of_ts": T0},
            {"wallet": "0xccc", "as_of_ts": _after(100)},
        ]
    )
    events = _events(
        [
            _fill(wallet="0xaaa", timestamp=_after(1), resolved_ts=_after(2)),
            # 0xbbb trades only after the 30-day window closes.
            _fill(wallet="0xbbb", timestamp=_after(40), resolved_ts=_after(41)),
            _fill(wallet="0xaaa", timestamp=_after(120), resolved_ts=_after(121)),
        ]
    )

    targets = build_forward_snapshot_targets(panel, events)
    summary = snapshot_target_summary(targets)

    assert summary.height == 3
    assert summary["horizon_d"].to_list() == [7, 30, 60]
    primary = summary.filter(pl.col("horizon_d") == PRIMARY_HORIZON_DAYS).row(
        0, named=True
    )
    assert primary["n_rows"] == 3
    assert primary["n_usable"] == 2
    assert primary["n_null_roi"] == 1
    # Only 0xaaa's +100 PnL on 100 USD notional is realised.
    assert primary["mean_roi"] == pytest.approx(1.0)
    assert primary["median_roi"] == pytest.approx(1.0)
    # Every fill in this fixture is a buy, so the horizon has no sell base:
    # the artifact-level magnitude and share are both null, never 0.0.
    assert primary["naked_notional_usd"] is None
    assert primary["naked_share"] is None

    seventy = summary.filter(pl.col("horizon_d") == 7).row(0, named=True)
    assert seventy["n_rows"] == 3
    assert seventy["n_usable"] == 3
    assert seventy["n_null_roi"] == 2


def test_summary_rejects_an_empty_frame() -> None:
    with pytest.raises(ValueError):
        snapshot_target_summary(pl.DataFrame({"wallet": ["0xaaa"]}))


# ---------------------------------------------------------------------------
# contract guards
# ---------------------------------------------------------------------------


def test_horizon_contract_constants() -> None:
    assert FORWARD_HORIZONS_DAYS == (7, 30, 60)
    assert PRIMARY_HORIZON_DAYS == 30


def test_custom_horizon_omits_the_primary_diagnostics() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events([_fill(timestamp=_after(1), resolved_ts=_after(2))])

    targets = build_forward_snapshot_targets(panel, events, horizons=(14,))

    assert "forward_net_roi_14d" in targets.columns
    assert "censored_14d" in targets.columns
    assert "forward_clv_30d" not in targets.columns
    for horizon in FORWARD_HORIZONS_DAYS:
        assert f"forward_net_roi_{horizon}d" not in targets.columns


def test_invalid_horizons_are_rejected() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events([_fill()])

    with pytest.raises(ValueError):
        build_forward_snapshot_targets(panel, events, horizons=())
    with pytest.raises(ValueError):
        build_forward_snapshot_targets(panel, events, horizons=(0,))


def test_missing_event_columns_are_named() -> None:
    panel = _panel([{"wallet": "0xaaa", "as_of_ts": T0}])
    events = _events([_fill()]).drop("resolved_ts")

    with pytest.raises(ValueError, match="resolved"):
        build_forward_snapshot_targets(panel, events)
