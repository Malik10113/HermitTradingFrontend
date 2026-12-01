"""Markouts and regime ROI on inline fixtures (no tape, no conftest edits)."""

from __future__ import annotations

import polars as pl
import pytest

from backend.data.microstructure.markouts import (
    MARKOUT_WINDOWS_S,
    SETTLEMENT_LABEL,
    compute_markouts,
    compute_markouts_from_tape,
    roi_by_regime,
)

_SCHEMA: dict[str, pl.DataType] = {
    "condition_id": pl.Utf8,
    "token_symbol": pl.Utf8,
    "role": pl.Utf8,
    "ts": pl.Int64,
    "exec_price": pl.Float64,
    "side": pl.Utf8,
    "token_settlement": pl.Float64,
}


def _row(
    *,
    condition_id: str = "m1",
    token_symbol: str = "YES",
    role: str = "taker",
    ts: int,
    exec_price: float,
    side: str = "BUY",
    token_settlement: float | None = None,
) -> dict:
    return {
        "condition_id": condition_id,
        "token_symbol": token_symbol,
        "role": role,
        "ts": ts,
        "exec_price": exec_price,
        "side": side,
        "token_settlement": token_settlement,
    }


def _events(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=_SCHEMA)


def test_contract_constants_are_frozen() -> None:
    assert MARKOUT_WINDOWS_S == (60, 300, 1800, 3600, 21600)
    assert SETTLEMENT_LABEL == "settlement"


def test_markout_uses_last_print_inside_window_and_nulls_when_empty() -> None:
    """(a) window is strictly forward, inclusive of its close, same token only."""
    events = _events(
        [
            # YES fill at 1000; a print in the same second must not mark it.
            _row(token_symbol="YES", ts=1000, exec_price=0.60),  # 0
            _row(token_symbol="YES", ts=1000, exec_price=0.99),  # 1
            _row(token_symbol="NO", ts=1005, exec_price=0.10),  # 2
            _row(token_symbol="YES", ts=1010, exec_price=0.45),  # 3
            _row(token_symbol="YES", ts=1060, exec_price=0.50),  # 4 closes 60s
            _row(token_symbol="YES", ts=1065, exec_price=0.70),  # 5 outside 60s
            _row(token_symbol="YES", ts=2000, exec_price=0.80),  # 6
            _row(token_symbol="NO", ts=2000, exec_price=0.40),  # 7 no later NO
        ]
    )
    marked = compute_markouts(events)

    got = marked["markout_60s"].to_list()
    # (1000, 1060] holds 0.45 then 0.50 — the last print, not the first.
    assert got[0] == pytest.approx(0.50)
    assert got[1] == pytest.approx(0.50)
    # (1010, 1070] holds 0.50 and 0.70.
    assert got[3] == pytest.approx(0.70)
    # A YES print never marks the NO token: (2000, 2060] has no NO print.
    assert got[7] is None
    # The YES row at 2000 does see the later YES print at 2005.
    assert got[6] is None
    assert marked["markout_300s"].to_list()[0] == pytest.approx(0.70)
    assert marked["markout_300s"].to_list()[7] is None
    assert set(marked.columns) == set(events.columns) | {
        f"markout_{window}s" for window in MARKOUT_WINDOWS_S
    } | {"markout_settlement"}


def test_window_close_is_inclusive_and_open_is_exclusive() -> None:
    """A print exactly at ts + w marks the fill; one at ts or ts + w + 1 does not."""
    events = _events(
        [
            _row(ts=0, exec_price=0.11),
            _row(ts=60, exec_price=0.22),  # exactly at ts + 60 → inside
            _row(ts=121, exec_price=0.33),  # beyond 60, inside 300
        ]
    )
    marked = compute_markouts(events, windows=(60,))

    assert marked["markout_60s"].to_list() == [pytest.approx(0.22), None, None]


def test_same_second_prints_use_the_last_row_in_tape_order() -> None:
    """Two prints in one second: the later row is the window's last print."""
    events = _events(
        [
            _row(ts=100, exec_price=0.40),
            _row(ts=130, exec_price=0.45),
            _row(ts=130, exec_price=0.55),
            _row(ts=130, exec_price=0.50),
        ]
    )
    marked = compute_markouts(events, windows=(60,))
    assert marked["markout_60s"].to_list()[0] == pytest.approx(0.50)


def test_markout_settlement_is_the_tokens_own_settlement_or_null() -> None:
    """(b) settlement markout = token_settlement, null when the result is unknown."""
    events = _events(
        [
            _row(token_symbol="YES", ts=10, exec_price=0.55, token_settlement=1.0),
            _row(token_symbol="NO", ts=10, exec_price=0.45, token_settlement=0.0),
            _row(token_symbol="YES", ts=20, exec_price=0.50, token_settlement=None),
        ]
    )
    marked = compute_markouts(events, windows=(60,))
    assert marked["markout_settlement"].to_list() == [1.0, 0.0, None]

    without = compute_markouts(
        events.drop("token_settlement"), windows=(60,), include_settlement=False
    )
    assert "markout_settlement" not in without.columns


def test_maker_and_taker_rows_of_one_fill_both_get_markouts() -> None:
    """(c) the role split marks both sides of the same fill identically."""
    events = _events(
        [
            _row(role="taker", ts=100, exec_price=0.40),
            _row(role="maker", ts=100, exec_price=0.40),
            _row(role="taker", ts=130, exec_price=0.44),
        ]
    )
    marked = compute_markouts(events, windows=(60,))
    assert marked["role"].to_list() == ["taker", "maker", "taker"]
    assert marked["markout_60s"].to_list()[:2] == [pytest.approx(0.44)] * 2
    assert marked["markout_60s"].to_list()[2] is None


def test_markouts_accept_datetime_time_column() -> None:
    events = pl.DataFrame(
        {
            "condition_id": ["m1", "m1"],
            "token_symbol": ["YES", "YES"],
            "role": ["taker", "taker"],
            "exec_price": [0.40, 0.52],
            "token_settlement": [1.0, 1.0],
            "ts": pl.Series(
                ["2026-01-01T00:00:00Z", "2026-01-01T00:00:30Z"],
                dtype=pl.Datetime("us", "UTC"),
            ),
        }
    )
    marked = compute_markouts(events, windows=(60,))
    assert marked["markout_60s"].to_list() == [pytest.approx(0.52), None]


_ROI_SCHEMA: dict[str, pl.DataType] = {
    "condition_id": pl.Utf8,
    "token_symbol": pl.Utf8,
    "role": pl.Utf8,
    "phase": pl.Utf8,
    "exec_price": pl.Float64,
    "side": pl.Utf8,
    "token_amount": pl.Float64,
    "usd_amount": pl.Float64,
    "token_settlement": pl.Float64,
}


def _roi_row(
    *,
    role: str,
    token_symbol: str,
    phase: str,
    exec_price: float,
    side: str,
    token_amount: float,
    usd_amount: float,
    token_settlement: float | None,
) -> dict:
    return {
        "condition_id": "m1",
        "token_symbol": token_symbol,
        "role": role,
        "phase": phase,
        "exec_price": exec_price,
        "side": side,
        "token_amount": token_amount,
        "usd_amount": usd_amount,
        "token_settlement": token_settlement,
    }


def test_roi_by_regime_hand_computed_with_no_side_sign() -> None:
    """(d) notional-weighted ROI per (role, band, phase, token); NO settles on NO."""
    events = pl.DataFrame(
        [
            # taker YES in play, two fills in one band: +50 and -20 → net 30 on 70.
            _roi_row(
                role="taker",
                token_symbol="YES",
                phase="in_play",
                exec_price=0.50,
                side="BUY",
                token_amount=100.0,
                usd_amount=50.0,
                token_settlement=1.0,
            ),
            _roi_row(
                role="taker",
                token_symbol="YES",
                phase="in_play",
                exec_price=0.50,
                side="SELL",
                token_amount=40.0,
                usd_amount=20.0,
                token_settlement=1.0,
            ),
            # maker NO bought at 0.40, NO loses (settles 0): pnl = 0 - 40.
            _roi_row(
                role="maker",
                token_symbol="NO",
                phase="in_play",
                exec_price=0.40,
                side="BUY",
                token_amount=100.0,
                usd_amount=40.0,
                token_settlement=0.0,
            ),
            # same maker NO band, unresolved: notional counted, pnl not.
            _roi_row(
                role="maker",
                token_symbol="NO",
                phase="in_play",
                exec_price=0.40,
                side="BUY",
                token_amount=50.0,
                usd_amount=20.0,
                token_settlement=None,
            ),
            # pre-kickoff taker YES near certain, loses: -9.5 on 9.5.
            _roi_row(
                role="taker",
                token_symbol="YES",
                phase="pre_match",
                exec_price=0.95,
                side="BUY",
                token_amount=10.0,
                usd_amount=9.5,
                token_settlement=0.0,
            ),
            # tail bands.
            _roi_row(
                role="taker",
                token_symbol="YES",
                phase="pre_match",
                exec_price=0.04,
                side="BUY",
                token_amount=100.0,
                usd_amount=4.0,
                token_settlement=1.0,
            ),
            # a group with nothing resolved → roi null, not 0.
            _roi_row(
                role="maker",
                token_symbol="YES",
                phase="unknown",
                exec_price=0.97,
                side="BUY",
                token_amount=10.0,
                usd_amount=9.7,
                token_settlement=None,
            ),
        ],
        schema=_ROI_SCHEMA,
    )

    table = roi_by_regime(events)
    assert table.columns == [
        "role",
        "price_band",
        "phase",
        "token_symbol",
        "notional_usd",
        "pnl_usd",
        "roi",
        "n_fills",
        "n_unresolved",
    ]
    assert table.select("role", "price_band", "phase", "token_symbol").rows() == [
        ("maker", "(0.35,0.65]", "in_play", "NO"),
        ("maker", ">0.95", "unknown", "YES"),
        ("taker", "(0.35,0.65]", "in_play", "YES"),
        ("taker", "(0.70,0.95]", "pre_match", "YES"),
        ("taker", "<=0.05", "pre_match", "YES"),
    ]

    by_key = {
        (row["role"], row["price_band"], row["phase"], row["token_symbol"]): row
        for row in table.to_dicts()
    }

    in_play_yes = by_key[("taker", "(0.35,0.65]", "in_play", "YES")]
    assert in_play_yes["n_fills"] == 2
    assert in_play_yes["n_unresolved"] == 0
    assert in_play_yes["notional_usd"] == pytest.approx(70.0)
    assert in_play_yes["pnl_usd"] == pytest.approx(30.0)
    assert in_play_yes["roi"] == pytest.approx(30.0 / 70.0)

    maker_no = by_key[("maker", "(0.35,0.65]", "in_play", "NO")]
    assert maker_no["n_fills"] == 2
    assert maker_no["n_unresolved"] == 1
    assert maker_no["notional_usd"] == pytest.approx(60.0)
    assert maker_no["pnl_usd"] == pytest.approx(-40.0)
    assert maker_no["roi"] == pytest.approx(-40.0 / 60.0)

    pre_yes = by_key[("taker", "(0.70,0.95]", "pre_match", "YES")]
    assert pre_yes["pnl_usd"] == pytest.approx(-9.5)
    assert pre_yes["roi"] == pytest.approx(-1.0)

    tail = by_key[("taker", "<=0.05", "pre_match", "YES")]
    assert tail["pnl_usd"] == pytest.approx(96.0)
    assert tail["roi"] == pytest.approx(24.0)

    unresolved_only = by_key[("maker", ">0.95", "unknown", "YES")]
    assert unresolved_only["n_unresolved"] == 1
    assert unresolved_only["notional_usd"] == pytest.approx(9.7)
    assert unresolved_only["pnl_usd"] is None
    assert unresolved_only["roi"] is None


def test_roi_by_regime_prefers_explicit_signed_flow_columns() -> None:
    events = pl.DataFrame(
        [
            {
                "role": "taker",
                "token_symbol": "YES",
                "phase": "in_play",
                "exec_price": 0.30,
                "signed_tokens": 100.0,
                "cost_usd": 30.0,
                "token_settlement": 1.0,
            }
        ]
    )
    row = roi_by_regime(events).to_dicts()[0]
    assert row["pnl_usd"] == pytest.approx(70.0)
    assert row["roi"] == pytest.approx(70.0 / 30.0)
    assert row["price_band"] == "(0.05,0.30]"


def test_roi_by_regime_empty_frame_returns_empty_table() -> None:
    events = pl.DataFrame(schema=_ROI_SCHEMA)
    table = roi_by_regime(events)
    assert table.height == 0
    assert table.columns[:4] == ["role", "price_band", "phase", "token_symbol"]


def test_streaming_matches_in_memory_across_batches(tmp_path) -> None:
    """(e) a 2+-batch parquet streams to exactly the in-memory markouts."""
    rows = [
        _row(condition_id="m1", token_symbol="YES", ts=1000, exec_price=0.60),
        _row(condition_id="m1", token_symbol="YES", ts=1030, exec_price=0.55),
        _row(condition_id="m1", token_symbol="YES", ts=1090, exec_price=0.52),
        _row(condition_id="m1", token_symbol="NO", ts=1100, exec_price=0.48),
        _row(condition_id="m1", token_symbol="NO", ts=1400, exec_price=0.44),
        _row(condition_id="m2", token_symbol="YES", ts=900, exec_price=0.20),
        _row(condition_id="m2", token_symbol="YES", ts=1200, exec_price=0.25),
        _row(condition_id="m2", token_symbol="YES", ts=40000, exec_price=0.90),
    ]
    path = tmp_path / "tape.parquet"
    pl.DataFrame(rows, schema=_SCHEMA).write_parquet(path)

    streamed = compute_markouts_from_tape(path, batch_rows=2)
    in_memory = compute_markouts(pl.read_parquet(path))

    assert streamed.height == in_memory.height
    assert streamed.columns == in_memory.columns
    assert streamed.equals(in_memory)
    # The cross-batch windows really were populated (rows 0-2 sit in batch 1,
    # their prints land in batch 2+).
    assert streamed["markout_300s"].to_list()[:3] == [
        pytest.approx(0.52),
        pytest.approx(0.52),
        None,
    ]


def test_streaming_one_row_per_batch_still_marks_forward_prints(tmp_path) -> None:
    rows = [
        _row(condition_id="m1", ts=1000, exec_price=0.30),
        _row(condition_id="m1", ts=1010, exec_price=0.35),
        _row(condition_id="m1", ts=1020, exec_price=0.40),
    ]
    path = tmp_path / "tape.parquet"
    pl.DataFrame(rows, schema=_SCHEMA).write_parquet(path)

    streamed = compute_markouts_from_tape(path, batch_rows=1, windows=(60,))
    assert streamed["markout_60s"].to_list() == [
        pytest.approx(0.40),
        pytest.approx(0.40),
        None,
    ]


def test_streaming_missing_tape_raises(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        compute_markouts_from_tape(tmp_path / "absent.parquet")
