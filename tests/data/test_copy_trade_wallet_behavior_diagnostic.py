"""Synthetic tests for the wallet-behavior diagnostic helpers.

No ``var/`` access, no network: every frame is built in-process and the script
is loaded the same way the other data tests load their runner.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config

WALLET = "0x" + "11" * 20
TOKEN = 101
COMPLEMENT = TOKEN ^ 1
SIGNAL = 1_000
DECISION = 1_030
WINDOW_END = 4_600


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_wallet_behavior_diagnostic.py"
    spec = importlib.util.spec_from_file_location(
        "htf_wallet_behavior_diagnostic", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _frame(rows: list[tuple[str, int, int, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [row[0] for row in rows],
            "token_id": [row[1] for row in rows],
            "timestamp": [row[2] for row in rows],
            "exec_price": [row[3] for row in rows],
        },
        schema={
            "wallet": pl.String,
            "token_id": pl.Int64,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
        },
    )


def _classify(
    script,
    *,
    buys: pl.DataFrame | None = None,
    sells: pl.DataFrame | None = None,
    token_id: int = TOKEN,
    decision: int = DECISION,
    window_end: int = WINDOW_END,
):
    empty = _frame([])
    return script.classify_rows(
        buys_index=script.index_by_wallet_token(buys if buys is not None else empty),
        sells_index=script.index_by_wallet_token(
            sells if sells is not None else empty
        ),
        wallet=WALLET,
        token_id=token_id,
        signal_ts=SIGNAL,
        decision_ts=decision,
        window_end=window_end,
        complement_token_id=token_id ^ 1,
    )


def test_one_signal_per_class_has_exact_counts_and_shares(script) -> None:
    sells = _frame(
        [
            (WALLET, 101, SIGNAL + 10, 0.41),  # sold before entry
            (WALLET, 103, DECISION + 70, 0.62),  # sold after entry
            # token 105: no sell
        ]
    )
    index = script.index_by_wallet_token(sells)
    behaviors = [
        script.classify_rows(
            buys_index={},
            sells_index=index,
            wallet=WALLET,
            token_id=token,
            signal_ts=SIGNAL,
            decision_ts=DECISION,
            window_end=WINDOW_END,
            complement_token_id=token ^ 1,
        )
        for token in (101, 103, 105)
    ]
    summary = script.summarise_behaviors(behaviors)
    assert summary["signals"] == 3
    assert summary["classes"]["sold_before_entry"] == {"count": 1, "share": 0.333333}
    assert summary["classes"]["sold_after_entry"] == {"count": 1, "share": 0.333333}
    assert summary["classes"]["no_sell"] == {"count": 1, "share": 0.333333}
    assert summary["complement_exit_unmodeled"] == 0
    assert summary["added_after_first_buy"] == 0


def test_complement_buy_before_decision_is_recorded_not_a_class(script) -> None:
    buys = _frame([(WALLET, COMPLEMENT, SIGNAL + 5, 0.45)])
    behavior = _classify(script, buys=buys)
    assert behavior.kind == "no_sell"
    assert behavior.reason == "complement_exit_unmodeled"
    summary = script.summarise_behaviors([behavior])
    assert summary["complement_exit_unmodeled"] == 1
    assert summary["classes"]["no_sell"]["count"] == 1


def test_add_on_after_first_buy_is_a_diagnostic_flag(script) -> None:
    buys = _frame([(WALLET, TOKEN, SIGNAL + 12, 0.52)])
    behavior = _classify(script, buys=buys)
    assert behavior.kind == "no_sell"
    assert behavior.added_after_first_buy is True
    assert script.summarise_behaviors([behavior])["added_after_first_buy"] == 1


def test_sell_after_window_end_never_changes_the_class(script) -> None:
    sells = _frame([(WALLET, TOKEN, WINDOW_END + 1, 0.70)])
    assert _classify(script, sells=sells).kind == "no_sell"


def test_sell_after_decision_is_after_entry_never_before(script) -> None:
    sells = _frame([(WALLET, TOKEN, DECISION + 1, 0.55)])
    behavior = _classify(script, sells=sells)
    assert behavior.kind == "sold_after_entry"
    assert behavior.sell_ts == DECISION + 1


def test_sell_at_window_end_is_after_entry(script) -> None:
    sells = _frame([(WALLET, TOKEN, WINDOW_END, 0.60)])
    assert _classify(script, sells=sells).kind == "sold_after_entry"


def test_filled_position_grouping_sums_net_and_gross(script) -> None:
    trades = [
        {"exit_kind": "settlement"},
        {"exit_kind": "wallet_sell"},
        {"exit_kind": "unresolved"},
    ]
    pnl = {
        0: {"net": -10.0, "gross": -8.0, "closed": 1},
        1: {"net": 5.0, "gross": 6.0, "closed": 1},
        2: {"net": 0.0, "gross": 0.0, "closed": 0},
    }
    groups = script.group_filled_positions(trades, pnl)
    assert groups["settlement"] == {
        "count": 1,
        "net_usd": -10.0,
        "gross_usd": -8.0,
    }
    assert groups["wallet_sell"] == {
        "count": 1,
        "net_usd": 5.0,
        "gross_usd": 6.0,
    }
    assert groups["unresolved"] == {
        "count": 1,
        "net_usd": None,
        "gross_usd": None,
    }
    total = sum(
        cell["net_usd"] for cell in groups.values() if cell["net_usd"] is not None
    )
    assert total == -5.0


def test_delay_move_mean_and_median_from_two_trades(script) -> None:
    trades = [{"delay_bps": 1_000.0}, {"delay_bps": -2_000.0}]
    stats = script.delay_move_stats(trades)
    assert stats["n"] == 2
    assert stats["mean_abs_fraction"] == pytest.approx(0.15)
    assert stats["median_abs_fraction"] == pytest.approx(0.15)


def test_artifact_helper_is_deterministic_and_json_safe(script) -> None:
    artifact: dict[str, Any] = script.assemble_artifact(
        data={"event_frame_row_count": 2},
        settings=script.build_settings(),
        cohorts={
            "A": {
                "id": "A",
                "label": "cohort",
                "hindsight": False,
                "signals_total": 1,
                "signals_by_decision_month": {"2026-01": 1},
                "delays": [
                    {
                        "delay": "30 s",
                        "delay_seconds": 30,
                        "signals": 1,
                        "classes": {
                            "sold_before_entry": {"count": 0, "share": 0.0},
                            "sold_after_entry": {"count": 1, "share": 1.0},
                            "no_sell": {"count": 0, "share": 0.0},
                        },
                        "complement_exit_unmodeled": 0,
                        "added_after_first_buy": 0,
                        "filled_positions": {
                            "settlement": {
                                "count": 0,
                                "net_usd": 0.0,
                                "gross_usd": 0.0,
                            },
                            "wallet_sell": {
                                "count": 1,
                                "net_usd": 1.5,
                                "gross_usd": 2.0,
                            },
                            "unresolved": {
                                "count": 0,
                                "net_usd": None,
                                "gross_usd": None,
                            },
                        },
                        "delay_move": {
                            "mean_abs_fraction": 0.2,
                            "median_abs_fraction": 0.2,
                            "n": 1,
                        },
                    }
                ],
            }
        },
        diagnostics={"fees": None},
    )
    first = json.dumps(artifact, sort_keys=True, indent=2, allow_nan=False)
    second = json.dumps(artifact, sort_keys=True, indent=2, allow_nan=False)
    assert first == second
    assert script.render_note(artifact) == script.render_note(artifact)


def test_note_has_no_per_trade_dump_and_no_registration_hash(script) -> None:
    artifact = script.assemble_artifact(
        data={},
        settings=script.build_settings(),
        cohorts={
            "A": {
                "id": "A",
                "label": "cohort",
                "hindsight": False,
                "signals_total": 2,
                "signals_by_decision_month": {},
                "delays": [
                    {
                        "delay": "30 s",
                        "delay_seconds": 30,
                        "signals": 2,
                        "classes": {
                            "sold_before_entry": {"count": 0, "share": 0.0},
                            "sold_after_entry": {"count": 1, "share": 0.5},
                            "no_sell": {"count": 1, "share": 0.5},
                        },
                        "complement_exit_unmodeled": 0,
                        "added_after_first_buy": 0,
                        "filled_positions": {
                            "settlement": {
                                "count": 1,
                                "net_usd": -1.0,
                                "gross_usd": -0.5,
                            },
                            "wallet_sell": {
                                "count": 0,
                                "net_usd": 0.0,
                                "gross_usd": 0.0,
                            },
                            "unresolved": {
                                "count": 0,
                                "net_usd": None,
                                "gross_usd": None,
                            },
                        },
                        "delay_move": {
                            "mean_abs_fraction": 0.1,
                            "median_abs_fraction": 0.0,
                            "n": 1,
                        },
                    }
                ],
            }
        },
        diagnostics={},
    )
    note = script.render_note(artifact)
    assert "sha256:" not in note.lower()
    assert "trade_index" not in note
    assert "0x" not in note
    assert "| 30 s |" in note


def test_provenance_paths_are_deterministic(script, tmp_path):
    assert script._display_path(script.ROOT / "docs" / "x.json") == "docs/x.json"
    recorded = {
        "event_frame_path": script._display_path(tmp_path / "events.parquet"),
        "membership_path": script._display_path(tmp_path / "membership.json"),
        "panel_path": script._display_path(tmp_path / "panel.parquet"),
        "settlement_path": script._display_path(script.ROOT / "var" / "s.parquet"),
    }
    assert recorded["event_frame_path"] == "events.parquet"
    assert recorded["settlement_path"] == "var/s.parquet"
    for value in recorded.values():
        assert "/worktree/" not in value
        assert "/tmp/" not in value
        assert not value.startswith("/")
