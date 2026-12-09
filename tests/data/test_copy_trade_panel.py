"""Synthetic tests for the copy-trade event panel.

No ``var/`` access, no network: every frame is built in-process and the CLI is
exercised inside ``tmp_path``.  The fixtures are hand-computed so the forward
marks, capture walk and wallet state can be checked exactly.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import model, panel

WALLET_A = "0x" + "aa" * 20
WALLET_B = "0x" + "bb" * 20
WALLET_C = "0x" + "cc" * 20
CONDITION = "0x" + "01" * 32
OTHER_CONDITION = "0x" + "02" * 32

EVENT_SCHEMA = {
    "wallet": pl.String,
    "role": pl.String,
    "condition_id": pl.String,
    "league": pl.String,
    "timestamp": pl.Int64,
    "log_index": pl.Int64,
    "tx_fingerprint": pl.UInt64,
    "token_symbol": pl.String,
    "side": pl.String,
    "exec_price": pl.Float64,
    "signed_tokens": pl.Float64,
    "cost_usd": pl.Float64,
    "phase": pl.String,
    "time_to_kickoff_s": pl.Int64,
    "resolved_ts": pl.Int64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "yes_settlement": pl.Float64,
}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "build_copy_trade_panel.py"
    spec = importlib.util.spec_from_file_location("htf_build_copy_trade_panel", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _fill(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": WALLET_A,
        "role": "taker",
        "condition_id": CONDITION,
        "league": "epl",
        "timestamp": 1_700_000_000,
        "log_index": 0,
        "tx_fingerprint": 1,
        "token_symbol": "YES",
        "side": "BUY",
        "exec_price": 0.40,
        "signed_tokens": None,
        "cost_usd": 10.0,
        "phase": "pre_match",
        "time_to_kickoff_s": 3600,
        "resolved_ts": 1_700_100_000,
        "token_settlement": 1.0,
        "settlement_known": True,
        "yes_settlement": 1.0,
    }
    row.update(overrides)
    return row


def _events(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        {name: [row[name] for row in rows] for name in panel.EVENT_COLUMNS},
        schema=EVENT_SCHEMA,
        strict=True,
    )


def _prints(rows: list[tuple[int, int, float, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "token_id": [row[0] for row in rows],
            "timestamp": [row[1] for row in rows],
            "exec_price": [row[2] for row in rows],
            "cost_usd": [row[3] for row in rows],
        },
        schema={
            "token_id": pl.Int64,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
        },
    )


def _rows(rows: list[tuple[int, int, float, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "token_id": [row[0] for row in rows],
            "timestamp": [row[1] for row in rows],
            "exec_price": [row[2] for row in rows],
            "cost_usd": [row[3] for row in rows],
        },
        schema={
            "token_id": pl.Int64,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
        },
    )


# ---------------------------------------------------------------------------
# Forward marks
# ---------------------------------------------------------------------------


def test_forward_marks_boundaries_sign_and_nulls():
    prints = _prints(
        [
            (0, 90, 0.30, 10.0),
            (0, 100, 0.38, 10.0),
            (0, 100, 0.40, 10.0),
            (0, 105, 0.42, 10.0),
            (0, 110, 0.44, 10.0),
            (0, 400, 0.50, 10.0),
            (1, 50, 0.30, 10.0),
            (1, 100, 0.31, 10.0),
        ]
    )
    rows = _rows(
        [
            (0, 100, 0.40, 10.0),  # normal fill
            (0, 400, 0.50, 10.0),  # last print of the token
            (1, 100, 0.31, 10.0),  # only same-timestamp prints before the mark
            (9, 100, 0.40, 10.0),  # token with no prints at all
        ]
    )
    marks = panel.forward_marks(prints, rows)

    first = marks.row(0, named=True)
    # A print at exactly the fill timestamp is not a forward mark ...
    assert first["m0_ts"] == 105
    assert first["m0_price"] == pytest.approx(0.42)
    # ... while a print at exactly timestamp + h is included.
    assert first["mark_5s"] == pytest.approx(0.42)
    assert first["markout_bp_5s"] == pytest.approx(0.0)
    assert first["mark_15s"] == pytest.approx(0.44)
    assert first["markout_bp_15s"] == pytest.approx(500.0)
    assert first["mark_60s"] == pytest.approx(0.44)
    assert first["mark_300s"] == pytest.approx(0.50)
    assert first["markout_bp_300s"] == pytest.approx(
        10_000.0 * (0.50 - 0.42) / 0.40
    )

    last = marks.row(1, named=True)
    assert last["m0_price"] is None
    assert last["m0_ts"] is None
    assert last["mark_5s"] is None
    assert last["markout_bp_5s"] is None

    same_ts = marks.row(2, named=True)
    assert same_ts["m0_price"] is None
    assert same_ts["mark_5s"] is None

    missing = marks.row(3, named=True)
    assert all(
        missing[name] is None
        for name in ("m0_price", "m0_ts", *[f"mark_{h}s" for h in panel.MARK_HORIZONS])
    )


def test_markout_sign_follows_the_buy_direction():
    prints = _prints(
        [
            (0, 90, 0.40, 5.0),
            (0, 110, 0.60, 5.0),
            (0, 130, 0.80, 5.0),
            (1, 90, 0.60, 5.0),
            (1, 110, 0.50, 5.0),
            (1, 130, 0.35, 5.0),
        ]
    )
    rows = _rows([(0, 100, 0.40, 10.0), (1, 100, 0.60, 10.0)])
    marks = panel.forward_marks(prints, rows)
    rising = marks.row(0, named=True)
    falling = marks.row(1, named=True)

    assert rising["m0_price"] == pytest.approx(0.60)
    # A rising mark is a positive buy markout, a falling one negative.
    assert rising["mark_15s"] == pytest.approx(0.60)
    assert rising["markout_bp_15s"] == pytest.approx(0.0)
    assert rising["mark_30s"] == pytest.approx(0.80)
    assert rising["markout_bp_30s"] == pytest.approx(5_000.0)

    assert falling["m0_price"] == pytest.approx(0.50)
    assert falling["mark_30s"] == pytest.approx(0.35)
    assert falling["markout_bp_30s"] == pytest.approx(-2_500.0)


# ---------------------------------------------------------------------------
# Stateless capture walk
# ---------------------------------------------------------------------------


def test_stateless_walk_exact_vwap_and_shares():
    prints = _prints([(0, 100, 0.50, 4.0), (0, 100, 0.60, 6.0), (0, 200, 0.70, 10.0)])
    rows = _rows([(0, 100, 0.50, 12.0)])
    walked = panel.stateless_walk(prints, rows)

    expected_shares = 4.0 / 0.50 + 6.0 / 0.60 + 2.0 / 0.70
    row = walked.row(0, named=True)
    assert row["shares_0s"] == pytest.approx(expected_shares)
    assert row["vwap_0s"] == pytest.approx(12.0 / expected_shares)
    # The walk only starts at timestamp + delay: at 5 s the same-second prints
    # are behind it and it takes the single 200 s print.
    assert row["shares_5s"] == pytest.approx(10.0 / 0.70)
    assert row["vwap_5s"] == pytest.approx(0.70)
    # No eligible print at all -> null, never zero.
    empty = panel.stateless_walk(prints, _rows([(0, 500, 0.50, 12.0)])).row(0, named=True)
    assert empty["vwap_0s"] is None
    assert empty["shares_0s"] is None


def test_stateless_walk_is_repeatable():
    prints = _prints([(0, 100, 0.50, 4.0), (0, 100, 0.60, 6.0), (0, 200, 0.70, 10.0)])
    rows = _rows([(0, 100, 0.50, 12.0), (0, 150, 0.60, 7.0)])
    first = panel.stateless_walk(prints, rows)
    second = panel.stateless_walk(prints, rows)
    assert first.equals(second)


def test_stateless_walk_caps_at_ten_prints():
    prices = [0.05 + 0.01 * index for index in range(15)]
    prints = _prints([(2, 100, price, 1.0) for price in prices])
    rows = _rows([(2, 100, 0.05, 100.0)])
    row = panel.stateless_walk(prints, rows).row(0, named=True)

    expected_shares = sum(1.0 / price for price in prices[:10])
    assert row["shares_0s"] == pytest.approx(expected_shares)
    assert row["vwap_0s"] == pytest.approx(10.0 / expected_shares)


# ---------------------------------------------------------------------------
# Causal wallet state
# ---------------------------------------------------------------------------


def _state_frame(fills: list[tuple[str, int, float, str]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "fill_uid": list(range(len(fills))),
            "wallet": [fill[0] for fill in fills],
            "timestamp": [fill[1] for fill in fills],
            "cost_usd": [fill[2] for fill in fills],
            "role": [fill[3] for fill in fills],
        },
        schema={
            "fill_uid": pl.Int64,
            "wallet": pl.String,
            "timestamp": pl.Int64,
            "cost_usd": pl.Float64,
            "role": pl.String,
        },
    )


def test_wallet_state_is_causal_and_windowed():
    fills = [
        (WALLET_A, 1000, 100.0, "taker"),
        (WALLET_B, 1050, 999.0, "taker"),  # another wallet never leaks across
        (WALLET_A, 1030, 50.0, "taker"),
        (WALLET_A, 1100, 10.0, "taker"),
        (WALLET_A, 2000, 5.0, "taker"),
    ]
    state = panel.wallet_state_frame(_state_frame(fills))

    first = state.row(0, named=True)
    assert first["flow_60s_usd"] == pytest.approx(0.0)
    assert first["flow_300s_usd"] == pytest.approx(0.0)
    assert first["fills_60s"] == 0
    assert first["secs_since_prev_fill"] is None
    assert first["maker_share_trailing"] is None

    second = state.row(1, named=True)  # wallet B's own row, unaffected
    assert second["flow_60s_usd"] == pytest.approx(0.0)

    third = state.row(2, named=True)  # wallet A at 1030
    assert third["flow_60s_usd"] == pytest.approx(100.0)
    assert third["flow_300s_usd"] == pytest.approx(100.0)
    assert third["fills_60s"] == 1
    assert third["fills_300s"] == 1
    assert third["secs_since_prev_fill"] == 30

    fourth = state.row(3, named=True)  # wallet A at 1100
    assert fourth["flow_60s_usd"] == pytest.approx(0.0)  # 1030 is outside (1040, 1100)
    assert fourth["flow_300s_usd"] == pytest.approx(150.0)
    assert fourth["fills_60s"] == 0
    assert fourth["fills_300s"] == 2
    assert fourth["secs_since_prev_fill"] == 70

    fifth = state.row(4, named=True)  # wallet A at 2000
    assert fifth["flow_60s_usd"] == pytest.approx(0.0)
    assert fifth["flow_300s_usd"] == pytest.approx(0.0)
    assert fifth["secs_since_prev_fill"] == 900
    assert state["fills_60s"].dtype == pl.Int64
    assert state["flow_60s_usd"].dtype == pl.Float64


def test_maker_share_needs_ten_prior_fills_in_window():
    fill_rows = [(WALLET_A, index * 100, 1.0, "maker") for index in range(10)]
    fill_rows.append((WALLET_A, 1000, 1.0, "taker"))
    state = panel.wallet_state_frame(_state_frame(fill_rows))
    assert state.row(9, named=True)["maker_share_trailing"] is None  # only 9 prior
    assert state.row(10, named=True)["maker_share_trailing"] == pytest.approx(1.0)

    stale = [(WALLET_B, -40 * 86_400, 1.0, "maker")]
    stale += [(WALLET_B, index * 100, 1.0, "maker") for index in range(9)]
    stale.append((WALLET_B, 900, 1.0, "taker"))
    stale_state = panel.wallet_state_frame(_state_frame(stale))
    # Ten prior fills exist, but the 40-day-old one is outside the 30-day window.
    assert stale_state.row(10, named=True)["maker_share_trailing"] is None


# ---------------------------------------------------------------------------
# Panel schema
# ---------------------------------------------------------------------------


def _panel_fixture() -> pl.DataFrame:
    rows = [
        _fill(wallet=WALLET_A, timestamp=100, exec_price=0.40, log_index=1),
        _fill(wallet=WALLET_A, timestamp=130, exec_price=0.45, log_index=2),
        _fill(wallet=WALLET_A, timestamp=400, exec_price=0.50, log_index=3),
        _fill(wallet=WALLET_B, timestamp=110, exec_price=0.55, log_index=4),
        _fill(
            wallet=WALLET_B,
            timestamp=120,
            exec_price=0.30,
            token_symbol="NO",
            log_index=5,
        ),
        _fill(
            wallet=WALLET_C,
            timestamp=125,
            exec_price=0.60,
            log_index=6,
        ),
        _fill(
            wallet=WALLET_A,
            timestamp=140,
            exec_price=0.47,
            condition_id=OTHER_CONDITION,
            log_index=7,
            signed_tokens=-20.0,
        ),
        _fill(wallet=WALLET_A, timestamp=150, side="SELL", log_index=8),
    ]
    return _events(rows)


def test_panel_schema_order_dtypes_and_sorting():
    events = _panel_fixture()
    built = panel.build_panel(
        events, wallets=[WALLET_A, WALLET_B], condition_ids=sorted({CONDITION, OTHER_CONDITION})
    )

    assert list(built.columns) == list(panel.PANEL_COLUMNS)
    assert built.height == 6  # every cohort BUY fill, and the SELL is ignored
    schema = dict(built.schema)
    assert schema["timestamp"] == pl.Int64
    assert schema["resolved_ts"] == pl.Int64
    assert schema["time_to_kickoff_s"] == pl.Int64
    assert schema["token_id"] == pl.Int32
    assert schema["fills_60s"] == pl.Int64
    assert schema["fills_300s"] == pl.Int64
    assert schema["m0_ts"] == pl.Int64
    assert schema["exec_price"] == pl.Float64
    assert schema["shares"] == pl.Float64
    assert schema["settlement_known"] == pl.Boolean
    assert built["book_spread"].null_count() == built.height
    assert built["book_depth_ask10"].null_count() == built.height
    assert built["book_depth_bid10"].null_count() == built.height

    keys = built.select(["wallet", "timestamp", "token_id", "role"]).rows()
    assert keys == sorted(keys)

    # token_id follows model.add_token_ids over the sorted condition universe.
    assert set(built["token_id"].to_list()) == {0, 1, 2}
    coded = set(
        built.select(["token_id", "condition_id", "token_symbol"]).unique().rows()
    )
    assert coded == {(0, CONDITION, "YES"), (1, CONDITION, "NO"), (2, OTHER_CONDITION, "YES")}


def test_panel_shares_and_wallet_state():
    events = _panel_fixture()
    built = panel.build_panel(
        events, wallets=[WALLET_A, WALLET_B], condition_ids=[CONDITION, OTHER_CONDITION]
    )
    a_first = built.filter(
        (pl.col("wallet") == WALLET_A) & (pl.col("timestamp") == 100)
    ).row(0, named=True)
    assert a_first["shares"] == pytest.approx(10.0 / 0.40)
    assert a_first["flow_60s_usd"] == pytest.approx(0.0)
    assert a_first["secs_since_prev_fill"] is None

    a_second = built.filter(
        (pl.col("wallet") == WALLET_A) & (pl.col("timestamp") == 130)
    ).row(0, named=True)
    assert a_second["flow_60s_usd"] == pytest.approx(10.0)
    assert a_second["secs_since_prev_fill"] == 30

    no_row = built.filter(pl.col("token_symbol") == "NO").row(0, named=True)
    assert no_row["token_id"] == 1


def test_panel_drops_exact_duplicate_source_rows():
    events = _panel_fixture()
    duplicated = pl.concat([events, events.filter(pl.col("timestamp") == 100)])
    built = panel.build_panel(
        duplicated, wallets=[WALLET_A, WALLET_B], condition_ids=[CONDITION, OTHER_CONDITION]
    )
    assert built.height == 6
    key = ["wallet", "timestamp", "token_id", "role"]
    assert built.select(key).n_unique() == built.height


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _membership(path: Path, wallets: list[str]) -> Path:
    document = {
        "schema": "walkforward_consistency_v1",
        "memberships": {
            "consistency_primary": {"2025-04": wallets},
            "consistency_k10": {"2025-04": wallets[:1]},
        },
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_cli_writes_the_panel_and_reports_counts(tmp_path: Path, script, capsys):
    events = _events([_fill(wallet=WALLET_A, timestamp=100, log_index=1)])
    events_path = tmp_path / "events.parquet"
    events.write_parquet(events_path)
    membership = _membership(tmp_path / "membership.json", [WALLET_A])
    out = tmp_path / "research" / "copy_trade_panel.parquet"

    code = script.main(
        [
            "--events",
            str(events_path),
            "--membership",
            str(membership),
            "--out",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert out.is_file()
    assert f"rows=1 -> {out}" in captured.out
    assert captured.err == ""

    written = pl.read_parquet(out)
    assert list(written.columns) == list(panel.PANEL_COLUMNS)
    metadata = pl.read_parquet_metadata(out)
    assert metadata.get("schema") == panel.SCHEMA


def test_cli_dry_run_writes_nothing(tmp_path: Path, script, capsys):
    events = _events([_fill(wallet=WALLET_A, timestamp=100, log_index=1)])
    events_path = tmp_path / "events.parquet"
    events.write_parquet(events_path)
    membership = _membership(tmp_path / "membership.json", [WALLET_A])
    out = tmp_path / "research" / "copy_trade_panel.parquet"

    code = script.main(
        [
            "--events",
            str(events_path),
            "--membership",
            str(membership),
            "--out",
            str(out),
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert not out.exists()
    assert "dry run" in captured.out
    assert "rows=1" in captured.out


def test_cli_missing_events_exits_two(tmp_path: Path, script, capsys):
    membership = _membership(tmp_path / "membership.json", [WALLET_A])
    code = script.main(
        [
            "--events",
            str(tmp_path / "missing.parquet"),
            "--membership",
            str(membership),
            "--out",
            str(tmp_path / "out.parquet"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.startswith("build_copy_trade_panel:")
    assert "events" in captured.err
    assert not (tmp_path / "out.parquet").exists()


def test_cli_limit_wallets_is_deterministic(tmp_path: Path, script, capsys):
    first = sorted(set(model.COHORT_B_WALLETS) | {WALLET_A})[0]
    events = _events([_fill(wallet=first, timestamp=100, log_index=1)])
    events_path = tmp_path / "events.parquet"
    events.write_parquet(events_path)
    membership = _membership(tmp_path / "membership.json", [WALLET_A])
    out = tmp_path / "copy_trade_panel.parquet"

    code = script.main(
        [
            "--events",
            str(events_path),
            "--membership",
            str(membership),
            "--out",
            str(out),
            "--limit-wallets",
            "1",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "wallets=1 rows=1" in captured.out
    assert out.is_file()
