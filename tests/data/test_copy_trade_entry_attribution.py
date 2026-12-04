"""Offline tests for the entry-attribution runner.

Synthetic frames and hand-built rows only: no real tape, no ``var/`` access, no
network, no wall clock.  The engine test uses the real ``sltp.simulate`` on a
tiny in-process cohort, so the row assembly is exercised end to end.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import model, wallet_history
from backend.data.factors.preregistration import preregistration_hash

WALLET = "0x" + "22" * 20
TOKEN = 7
CONDITION = "condition-1"
HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_entry_attribution.py"
    spec = importlib.util.spec_from_file_location("htf_entry_attribution", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _spec(script) -> dict:
    return {
        "schema": script.REGISTRATION_SCHEMA,
        "delays_seconds": [0, 1, 5, 10, 15, 20, 30],
        "cohorts": {
            "B": {
                "label": "hindsight set, not a tradeable selector",
                "wallets": list(model.COHORT_B_WALLETS),
            }
        },
        "execution": {
            "profile": "conservative",
            "fill_model": "wallet_only",
            "sizing": "fixed_stake",
            "position_policy": "permanent",
            "fees": None,
            "fees_reason": "the tape has no fee column; net is excluding fees",
            "net_definition": "gross_pnl_usd - slippage_cost_usd",
        },
        "entry_price_bucket_edges": [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0],
        "wallet_roi_buckets": {
            "edges": [-1.0, 0.0, 0.1, 0.25, 1_000_000_000.0],
            "labels": ["negative", "0-10pct", "10-25pct", "ge25pct"],
            "insufficient": "insufficient_history",
        },
        "wallet_history": {
            "outcome_availability": "resolved_ts <= signal_ts",
            "window": "expanding from the wallet's first resolved lot; no fixed lookback",
            "min_settled_lots": 20,
            "shrink_lots": 20.0,
            "shrink_target": 0.0,
            "calibration_buckets": [0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
        },
        "deciles": {
            "count": 10,
            "assignment": "stable rank on finite values, ties by original index",
            "lowest": 1,
        },
        "entry_features": {
            "time_to_scheduled_end_reason": "no_scheduled_end_source",
        },
        "artifact": {"schema": script.ARTIFACT_SCHEMA},
        "missing_data": {
            "scheduled_match_end": "not available; time_to_scheduled_end_s stays null",
            "fees": "not available; fees_usd stays null",
            "unresolved_positions": "counted, excluded from PnL, never zeroed",
        },
    }


def _signal(**overrides) -> dict:
    row = {
        "wallet": WALLET,
        "token_id": TOKEN,
        "condition_id": CONDITION,
        "timestamp": 1_000,
        "signal_price": 0.40,
        "signal_cost_usd": 100.0,
        "decision_month": "2025-01",
        "token_settlement": 1.0,
    }
    row.update(overrides)
    return row


def _trade(**overrides) -> dict:
    row = {
        "wallet": WALLET,
        "token_id": TOKEN,
        "signal_ts": 1_000,
        "entry_ts": 1_001,
        "exit_ts": 1_500,
        "exit_kind": "sell",
        "raw_entry": 0.45,
        "shares": 1_000.0,
        "shares_sold": 1_000.0,
        "shares_settled": 0.0,
        "remainder_kind": None,
        "partial_exit": False,
        "_raw_proceeds": 500.0,
        "holding_seconds": 499,
    }
    row.update(overrides)
    return row


def _history(script, **overrides) -> wallet_history.WalletHistory:
    values = {
        "settled_lots": 25,
        "settlement_roi": 0.20,
        "settlement_roi_shrunk": 0.11,
        "brier": 0.10,
        "calibration_error": 0.05,
        "avg_holding_seconds": 600.0,
        "sell_count": 3,
        "sell_edge_per_share": 0.02,
        "insufficient_history": False,
    }
    values.update(overrides)
    return wallet_history.WalletHistory(**values)


def _row(**overrides) -> dict:
    row = {
        "cohort": "A",
        "delay_seconds": 0,
        "wallet": WALLET,
        "condition_id": CONDITION,
        "token_id": TOKEN,
        "signal_ts": 1_000,
        "exit_kind": "settlement",
        "league": "epl",
        "entry_price_bucket": "0.25-0.50",
        "wallet_roi_bucket": "10-25pct",
        "holding_seconds": 100,
        "net_pnl_excl_fees_usd": 1.0,
        "partial_exit": False,
        "wallet_leg_gross_usd": None,
        "settlement_leg_gross_usd": None,
        "deterioration_decile": 1,
        "logit_change": 0.1,
        "deterioration_bps": 100.0,
        "wallet_settlement_roi_shrunk": 0.1,
        "token_volume_60m_usd": 1_000.0,
        "wallet_settlement_roi": 0.2,
    }
    row.update(overrides)
    return row


def _build(script, *, signal=None, trade=None, pnl_row=None, history=None, volume=2_000.0):
    return script.build_trade_row(
        cohort_id="A",
        delay_seconds=0,
        signal=_signal() if signal is None else signal,
        trade=_trade() if trade is None else trade,
        pnl_row=pnl_row,
        history=_history(script) if history is None else history,
        league="epl",
        token_volume_60m_usd=volume,
        prior_buys_same_token=2,
        wallet_roi_buckets=_spec(script)["wallet_roi_buckets"],
    )


# ---------------------------------------------------------------------------
# Row assembly
# ---------------------------------------------------------------------------


def test_row_assembly_deterioration_sign_logit_and_buckets(script) -> None:
    pnl = {"fill_entry": 0.451, "closed": 1, "gross": 6.0, "slip": 1.0, "net": 5.0}
    row = _build(script, pnl_row=pnl)

    assert row["exit_kind"] == "wallet_sell"
    assert row["copy_entry_vwap"] == pytest.approx(0.451)
    assert row["copy_entry_raw_vwap"] == pytest.approx(0.45)
    assert row["deterioration_bps"] == pytest.approx(10_000 * (0.451 - 0.40) / 0.40)
    assert row["deterioration_bps"] > 0
    assert row["logit_change"] == pytest.approx(
        script.attribution.logit_change(0.451, 0.40)
    )
    assert row["entry_price_bucket"] == "0.25-0.50"
    assert row["wallet_roi_bucket"] == "10-25pct"
    assert row["entry_cost_usd"] == pytest.approx(1_000.0 * 0.451)
    assert row["signal_size_to_volume"] == pytest.approx(100.0 / 2_000.0)
    assert row["is_addition"] is True
    assert row["prior_buys_same_token"] == 2
    assert row["fees_usd"] is None
    assert row["time_to_scheduled_end_s"] is None
    assert row["time_to_scheduled_end_reason"] == "no_scheduled_end_source"
    assert row["gross_pnl_usd"] == 6.0
    assert row["slippage_cost_usd"] == 1.0
    assert row["net_pnl_excl_fees_usd"] == 5.0


def test_row_uses_profile_fill_when_engine_does_not_return_fill_entry(script) -> None:
    pnl = {"closed": 1, "gross": 6.0, "slip": 1.0, "net": 5.0}
    row = _build(script, pnl_row=pnl)
    # 0.45 * 10 bps = 0.00045, below the 0.001 minimum, so the fill is 0.451.
    assert row["copy_entry_vwap"] == pytest.approx(0.451)
    assert row["deterioration_bps"] > 0


def test_negative_deterioration_when_copy_pays_less_than_signal(script) -> None:
    pnl = {"fill_entry": 0.39, "closed": 1, "gross": 1.0, "slip": 0.5, "net": 0.5}
    row = _build(script, pnl_row=pnl)
    assert row["deterioration_bps"] < 0
    assert row["logit_change"] == pytest.approx(
        script.attribution.logit_change(0.39, 0.40)
    )


def test_unresolved_net_stays_null_but_entry_is_recorded(script) -> None:
    pnl = {"closed": 0, "entry": 0.0, "gross": 0.0, "slip": 0.0, "net": 0.0}
    trade = _trade(exit_kind="unresolved")
    row = _build(script, trade=trade, pnl_row=pnl)
    assert row["exit_kind"] == "unresolved"
    assert row["gross_pnl_usd"] is None
    assert row["slippage_cost_usd"] is None
    assert row["net_pnl_excl_fees_usd"] is None
    assert row["entry_cost_usd"] > 0
    assert row["fees_usd"] is None


@pytest.mark.parametrize(
    ("engine_kind", "expected"),
    [("sell", "wallet_sell"), ("wallet_sell", "wallet_sell"), ("settlement", "settlement")],
)
def test_exit_kind_mapping(script, engine_kind, expected) -> None:
    pnl = {"closed": 1, "gross": 1.0, "slip": 0.0, "net": 1.0}
    row = _build(script, trade=_trade(exit_kind=engine_kind), pnl_row=pnl)
    assert row["exit_kind"] == expected


def test_insufficient_history_bucket_and_beats_roi(script) -> None:
    history = _history(script, settled_lots=2, settlement_roi=None, insufficient_history=True)
    row = _build(script, history=history)
    assert row["wallet_roi_bucket"] == "insufficient_history"
    assert row["wallet_insufficient_history"] is True


def test_roi_bucket_edges(script) -> None:
    cases = [
        (-0.5, "negative"),
        (0.0, "0-10pct"),
        (0.1, "10-25pct"),
        (0.25, "ge25pct"),
    ]
    for roi, expected in cases:
        row = _build(
            script,
            history=_history(
                script, settlement_roi=roi, settlement_roi_shrunk=roi
            ),
        )
        assert row["wallet_roi_bucket"] == expected


def test_roi_bucket_uses_shrunk_metric_not_raw_roi(script) -> None:
    # High unshrunk ROI with a low shrunk ROI must land in the shrunk bucket.
    history = _history(script, settlement_roi=0.90, settlement_roi_shrunk=0.05)
    row = _build(script, history=history)
    assert row["wallet_roi_bucket"] == "0-10pct"
    assert row["wallet_settlement_roi"] == pytest.approx(0.90)
    assert row["wallet_settlement_roi_shrunk"] == pytest.approx(0.05)


# ---------------------------------------------------------------------------
# Deciles and tables
# ---------------------------------------------------------------------------


def test_decile_assignment_is_deterministic_and_skips_nulls(script) -> None:
    rows = [
        {"logit_change": 0.30, "deterioration_decile": None},
        {"logit_change": 0.10, "deterioration_decile": None},
        {"logit_change": None, "deterioration_decile": None},
        {"logit_change": 0.20, "deterioration_decile": None},
    ]
    script.assign_deterioration_deciles(rows)
    first = [row["deterioration_decile"] for row in rows]
    script.assign_deterioration_deciles(rows)
    assert [row["deterioration_decile"] for row in rows] == first
    assert first[2] is None
    assert first[1] < first[3] < first[0]
    assert first[1] == 1


def test_deterioration_deciles_include_median_columns(script) -> None:
    rows = [
        _row(logit_change=0.10, deterioration_bps=100.0, deterioration_decile=1),
        _row(logit_change=0.30, deterioration_bps=300.0, deterioration_decile=1),
        _row(logit_change=0.20, deterioration_bps=200.0, deterioration_decile=1),
        _row(logit_change=0.90, deterioration_bps=900.0, deterioration_decile=2),
        _row(logit_change=None, deterioration_bps=None, deterioration_decile=2),
    ]
    table = script.deterioration_deciles(rows)
    first = next(row for row in table if row["decile"] == 1)
    second = next(row for row in table if row["decile"] == 2)
    assert first["median_logit_change"] == pytest.approx(0.20)
    assert first["median_deterioration_bps"] == pytest.approx(200.0)
    # Medians use only finite values in the decile.
    assert second["median_logit_change"] == pytest.approx(0.90)
    assert second["median_deterioration_bps"] == pytest.approx(900.0)


def test_decile_settlement_win_rate_is_settlement_only(script) -> None:
    rows = [
        _row(exit_kind="settlement", net_pnl_excl_fees_usd=2.0),
        _row(exit_kind="settlement", net_pnl_excl_fees_usd=-1.0),
        _row(exit_kind="wallet_sell", net_pnl_excl_fees_usd=-5.0),
    ]
    table = script.deterioration_deciles(rows)
    first = next(row for row in table if row["decile"] == 1)
    empty = next(row for row in table if row["decile"] == 2)

    assert first["win_rate"] == pytest.approx(1.0 / 3.0)  # overall
    assert first["settlement_win_rate"] == pytest.approx(0.5)
    assert first["wallet_sell_win_rate"] == pytest.approx(0.0)
    # No row of that kind means "not available", never zero.
    assert empty["settlement_win_rate"] is None
    assert empty["wallet_sell_win_rate"] is None


def test_buckets_carry_per_exit_kind_win_rates(script) -> None:
    rows = [
        _row(
            exit_kind="settlement",
            entry_price_bucket="0.00-0.50",
            net_pnl_excl_fees_usd=1.0,
        ),
        _row(
            exit_kind="wallet_sell",
            entry_price_bucket="0.00-0.50",
            net_pnl_excl_fees_usd=-1.0,
        ),
    ]
    table = script.entry_price_buckets(rows, [0.0, 0.5, 1.0])
    bucket = table["buckets"][0]
    assert bucket["settlement_win_rate"] == pytest.approx(1.0)
    assert bucket["wallet_sell_win_rate"] == pytest.approx(0.0)

    history = script.wallet_history_buckets(rows)
    hit = next(row for row in history if row["n"] == 2)
    assert hit["settlement_win_rate"] == pytest.approx(1.0)
    assert hit["wallet_sell_win_rate"] == pytest.approx(0.0)
    missed = next(row for row in history if row["n"] == 0)
    assert missed["settlement_win_rate"] is None


def test_median_averages_two_middle_values(script) -> None:
    assert script._median([4.0, 1.0, 3.0, 2.0]) == pytest.approx(2.5)
    assert script._median([None, 10.0, 2.0, 6.0, float("nan")]) == pytest.approx(6.0)
    assert script._median([]) is None


def test_feature_availability_reports_wallet_sell_coverage(script) -> None:
    rows = [
        _row(
            wallet_sell_edge_per_share=0.02,
            wallet_avg_holding_seconds=60.0,
            wallet_sell_count=1,
        ),
        _row(
            wallet_sell_edge_per_share=None,
            wallet_avg_holding_seconds=None,
            wallet_sell_count=0,
        ),
    ]
    availability = script.feature_availability(rows)

    assert availability["wallet_sell_edge_per_share"] == {"non_null": 1, "total": 2}
    assert availability["wallet_avg_holding_seconds"] == {"non_null": 1, "total": 2}
    assert availability["wallet_sell_count"] == {"non_null": 2, "total": 2}


def test_exit_mix_counts_unresolved_without_pnl(script) -> None:
    rows = [
        _row(exit_kind="settlement", net_pnl_excl_fees_usd=3.0),
        _row(exit_kind="wallet_sell", net_pnl_excl_fees_usd=5.0),
        _row(exit_kind="unresolved", net_pnl_excl_fees_usd=None),
    ]
    mix = script.exit_mix(rows)
    assert mix["basis"] == "primary_exit_kind"
    assert mix["partial_exit_trades"] == 0
    assert mix["settlement"] == {"n": 1, "net_pnl_excl_fees_usd": 3.0}
    assert mix["wallet_sell"] == {"n": 1, "net_pnl_excl_fees_usd": 5.0}
    assert mix["unresolved"] == {"n": 1, "net_pnl_excl_fees_usd": None}


def test_partial_exit_legs_are_decomposed_and_recoverable(script) -> None:
    # 400 shares sold at 0.60 (proceeds 240), 600 settled at 1.00 (600);
    # raw entry 0.40, so wallet leg = 400*(0.60-0.40) = 80 and
    # settlement leg = 600*(1.00-0.40) = 360.
    trade = _trade(
        exit_kind="sell",
        raw_entry=0.40,
        shares=1_000.0,
        shares_sold=400.0,
        shares_settled=600.0,
        remainder_kind="settlement",
        partial_exit=True,
    )
    pnl = {"fill_entry": 0.401, "closed": 1, "gross": 440.0, "slip": 1.0, "net": 439.0}
    row = _build(script, trade=trade, pnl_row=pnl)
    assert row["exit_kind"] == "wallet_sell"
    assert row["shares_sold"] == pytest.approx(400.0)
    assert row["shares_settled"] == pytest.approx(600.0)
    assert row["remainder_kind"] == "settlement"
    assert row["partial_exit"] is True
    assert row["wallet_leg_gross_usd"] == pytest.approx(80.0)
    assert row["settlement_leg_gross_usd"] == pytest.approx(360.0)

    legs = script.exit_legs([row])
    assert legs["basis"] == "raw gross leg decomposition"
    assert legs["partial_exit_trades"] == 1
    assert legs["wallet_sell_leg"] == {"n_trades": 1, "gross_usd": pytest.approx(80.0)}
    assert legs["settlement_leg"] == {"n_trades": 1, "gross_usd": pytest.approx(360.0)}
    assert legs["unresolved_trades"] == 0


def test_partial_unresolved_remainder_is_counted_and_shares_summed(script) -> None:
    # Primary kind is wallet_sell; only the remainder is unresolved.
    trade = _trade(
        exit_kind="sell",
        raw_entry=0.40,
        shares=1_000.0,
        shares_sold=400.0,
        shares_settled=0.0,
        shares_unresolved=600.0,
        remainder_kind="unresolved",
        partial_exit=True,
    )
    pnl = {"fill_entry": 0.401, "closed": 1, "gross": 200.0, "slip": 1.0, "net": 199.0}
    row = _build(script, trade=trade, pnl_row=pnl)

    assert row["shares_unresolved"] == pytest.approx(600.0)
    legs = script.exit_legs([row])
    assert legs["unresolved_trades"] == 0
    assert legs["unresolved_remainder_trades"] == 1
    assert legs["unresolved_shares"] == pytest.approx(600.0)
    # A fully resolved row contributes nothing to the unresolved totals.
    plain = _build(script)
    plain_legs = script.exit_legs([plain])
    assert plain["shares_unresolved"] == pytest.approx(0.0)
    assert plain_legs["unresolved_remainder_trades"] == 0
    assert plain_legs["unresolved_shares"] == pytest.approx(0.0)


def test_unresolved_trade_has_no_decomposed_legs(script) -> None:
    trade = _trade(exit_kind="unresolved", shares_sold=0.0, shares_settled=0.0)
    row = _build(script, trade=trade, pnl_row={"closed": 0})
    assert row["wallet_leg_gross_usd"] is None
    assert row["settlement_leg_gross_usd"] is None
    assert script.exit_legs([row])["unresolved_trades"] == 1


def test_price_buckets_follow_registered_edges(script) -> None:
    rows = [
        _row(entry_price_bucket="0.10-0.25", net_pnl_excl_fees_usd=1.0),
        _row(entry_price_bucket="0.10-0.25", net_pnl_excl_fees_usd=2.0),
        _row(entry_price_bucket="0.50-0.75", net_pnl_excl_fees_usd=-1.0),
        _row(entry_price_bucket="unknown", net_pnl_excl_fees_usd=0.5),
    ]
    table = script.entry_price_buckets(rows, [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0])
    assert table["edges"] == [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]
    by_label = {row["bucket"]: row for row in table["buckets"]}
    assert by_label["0.10-0.25"]["n"] == 2
    assert by_label["0.10-0.25"]["total_net_usd"] == 3.0
    assert by_label["0.50-0.75"]["n"] == 1
    assert by_label["unknown"]["n"] == 1


def test_wallet_history_buckets_keep_frozen_order(script) -> None:
    rows = [
        _row(wallet_roi_bucket="ge25pct"),
        _row(wallet_roi_bucket="insufficient_history", wallet_settlement_roi=None),
    ]
    table = script.wallet_history_buckets(rows)
    assert [row["bucket"] for row in table] == list(script.WALLET_HISTORY_BUCKET_ORDER)
    by_label = {row["bucket"]: row for row in table}
    assert by_label["ge25pct"]["n"] == 1
    assert by_label["insufficient_history"]["n"] == 1


def test_league_table_top_plus_other(script) -> None:
    rows = [_row(league="epl") for _ in range(3)] + [_row(league="nba")]
    table = script.summarise_groups(rows, key="league", top=1)
    assert [row["league"] for row in table] == ["epl", "other"]
    assert table[0]["n"] == 3
    assert table[1]["n"] == 1


# ---------------------------------------------------------------------------
# Artifact and note
# ---------------------------------------------------------------------------


def test_settings_record_unavailable_scheduled_end(script) -> None:
    settings = script.build_settings(_spec(script))
    assert settings["time_to_scheduled_end_s"] is None
    assert settings["time_to_scheduled_end_reason"] == "no_scheduled_end_source"
    assert settings["fees"] is None
    assert settings["wallet_history"]["outcome_availability"] == "resolved_ts <= signal_ts"
    assert settings["token_volume_window"] == "signal_ts-3600 <= t < signal_ts"


def test_note_has_exactly_one_registration_hash_and_no_claim(script) -> None:
    rows = [_row(exit_kind="settlement", net_pnl_excl_fees_usd=2.0)]
    delay_block = {
        "delay_seconds": 0,
        "deterioration_deciles": script.deterioration_deciles(rows),
        "entry_price_buckets": script.entry_price_buckets(
            rows, [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]
        ),
        "wallet_history_buckets": script.wallet_history_buckets(rows),
        "by_league": script.summarise_groups(rows, key="league", top=10),
    }
    artifact = script.assemble_artifact(
        generated_from={
            "registration_sha256": "sha256:" + "a" * 64,
            "registration_path": "docs/registration.json",
            "code_version": "deadbeef",
            "factor_data_version": "sha256:" + "b" * 64,
            "event_frame_path": "var/events.parquet",
            "membership_path": "var/membership.json",
            "settlement_path": "var/settlement.parquet",
        },
        settings=script.build_settings(_spec(script)),
        cohorts={
            "A": {
                "label": "point-in-time",
                "hindsight": False,
                "signals_total": 1,
                "by_delay": [
                    {
                        "delay_seconds": 0,
                        "filled": 1,
                        "unresolved_n": 0,
                        "net_pnl_excl_fees_usd": 2.0,
                        "win_rate": 1.0,
                    }
                ],
                "delays": [delay_block],
            }
        },
        diagnostics={
            "rows_written": 1,
            "join_mismatches_total": 0,
            "fees": "not available",
            "time_to_scheduled_end": "not available",
        },
        method_notes=["descriptive only"],
    )
    note = script.render_note(artifact)
    assert len(HASH_TOKEN.findall(note)) == 1
    assert "not evidence of profitability" in note
    assert "hindsight" in note.lower()
    assert "fees" in note.lower()
    assert "scheduled" in note.lower()
    assert "profitable" not in note.lower()


def test_help_imports_without_touching_data(script) -> None:
    with pytest.raises(SystemExit) as error:
        script.main(["--help"])
    assert error.value.code == 0


# ---------------------------------------------------------------------------
# Trade-row order
# ---------------------------------------------------------------------------


def test_trade_rows_sort_and_columns(script) -> None:
    pnl = {"fill_entry": 0.451, "closed": 1, "gross": 1.0, "slip": 0.0, "net": 1.0}
    base = _build(script, pnl_row=pnl)
    rows = []
    for cohort, delay, ts, wallet, token in [
        ("B", 0, 1_000, WALLET, TOKEN),
        ("A", 5, 900, "0x" + "33" * 20, TOKEN + 2),
        ("A", 0, 1_000, WALLET, TOKEN),
        ("A", 0, 900, WALLET, TOKEN),
    ]:
        row = dict(base)
        row.update(
            cohort=cohort,
            delay_seconds=delay,
            signal_ts=ts,
            wallet=wallet,
            token_id=token,
        )
        rows.append(row)
    ordered = script.sort_trade_rows(rows)
    assert [
        (row["cohort"], row["delay_seconds"], row["signal_ts"], row["wallet"], row["token_id"])
        for row in ordered
    ] == [
        ("A", 0, 900, WALLET, TOKEN),
        ("A", 0, 1_000, WALLET, TOKEN),
        ("A", 5, 900, "0x" + "33" * 20, TOKEN + 2),
        ("B", 0, 1_000, WALLET, TOKEN),
    ]
    frame = script.trade_rows_frame(ordered)
    assert frame.columns == list(script.TRADE_COLUMNS)
    assert [row["signal_ts"] for row in frame.to_dicts()] == [900, 1_000, 900, 1_000]


# ---------------------------------------------------------------------------
# Join and point-in-time windows
# ---------------------------------------------------------------------------


def test_join_raises_on_mismatched_trade(script) -> None:
    signals = pl.DataFrame(
        {"wallet": [WALLET], "token_id": [TOKEN], "timestamp": [1_000]}
    )
    with pytest.raises(ValueError, match="join mismatch"):
        script.join_signal_trades(signals, [_trade(signal_ts=999)])


def test_count_prior_buys_excludes_same_second(script) -> None:
    index = {(WALLET, TOKEN): [900, 1_000, 1_000, 1_100]}
    assert script.count_prior_buys(index, WALLET, TOKEN, 1_000) == 1
    assert script.count_prior_buys(index, WALLET, TOKEN, 1_001) == 3
    assert script.count_prior_buys({}, WALLET, TOKEN, 1_000) == 0


def test_volume_window_is_half_open_at_signal_timestamp(script) -> None:
    prints = pl.DataFrame(
        {
            "token_id": [TOKEN, TOKEN, TOKEN, TOKEN],
            "timestamp": [100, 999, 1_000, 1_001],
            "exec_price": [0.4, 0.4, 0.4, 0.4],
            "cost_usd": [10.0, 10.0, 10.0, 10.0],
        }
    )
    index = script.model.PrintIndex(prints)
    times, _prices, notionals = index.window_before(
        TOKEN, since_ts=100, until_ts=1_000
    )
    assert list(times) == [100, 999]
    assert float(notionals.sum()) == pytest.approx(20.0)


def test_frozen_registration_hash_matches_canonical_json(script) -> None:
    spec, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert script.FROZEN_REGISTRATION_SHA256 == digest
    assert digest == "sha256:" + preregistration_hash(spec)


def test_registration_rejects_non_zero_shrink_target(script) -> None:
    spec, _digest = script.load_registration(script.DEFAULT_REGISTRATION)
    bad = json.loads(json.dumps(spec))
    bad["wallet_history"]["shrink_target"] = 0.5
    with pytest.raises(ValueError, match="shrink_target"):
        script.validate_registration(bad)


# ---------------------------------------------------------------------------
# Real engine on a tiny synthetic cohort
# ---------------------------------------------------------------------------


def test_by_delay_table_reports_per_exit_win_rates(script) -> None:
    rows = [
        _row(exit_kind="settlement", net_pnl_excl_fees_usd=2.0),
        _row(exit_kind="settlement", net_pnl_excl_fees_usd=-1.0),
        _row(exit_kind="wallet_sell", net_pnl_excl_fees_usd=-1.0),
    ]
    block = script.by_delay_table([(30, rows)])[0]
    assert block["delay_seconds"] == 30
    assert block["settlement_win_rate"] == 0.5
    assert block["wallet_sell_win_rate"] == 0.0
    assert block["win_rate"] == pytest.approx(1 / 3)


def test_run_delay_uses_real_engine_on_tiny_cohort(script) -> None:
    signals = pl.DataFrame(
        {
            "decision_month": ["2025-01"],
            "wallet": [WALLET],
            "condition_id": [CONDITION],
            "token_symbol": ["YES"],
            "condition_code": [0],
            "token_id": [TOKEN],
            "timestamp": [1_000],
            "signal_price": [0.40],
            "signal_cost_usd": [10_000.0],
            "yes_settlement": [1.0],
            "token_settlement": [1.0],
            "settlement_known": [True],
            "resolved_ts": [2_000],
            "window_end": [2_000],
        }
    )
    prints = pl.DataFrame(
        {
            "token_id": [TOKEN, TOKEN],
            "timestamp": [1_001, 1_501],
            "exec_price": [0.41, 0.42],
            "cost_usd": [5_000.0, 5_000.0],
        }
    )
    sells = pl.DataFrame(
        {
            "wallet": [WALLET],
            "token_id": [TOKEN],
            "timestamp": [1_500],
            "exec_price": [0.60],
            "cost_usd": [100.0],
        }
    )
    cohort = script.SLTP._Cohort(
        cohort_id="A",
        label="point-in-time",
        hindsight=False,
        signals=signals,
        buys=prints,
        sells=sells,
        wallets=[WALLET],
    )
    ledger = wallet_history.ExpandingWalletLedger(lots=[], sells=[])
    context = script.HistoryContext(
        ledger=ledger,
        prior_buys={},
        league_by_condition={CONDITION: "epl"},
        history_buys=0,
    )
    rows, counters, mismatches = script.run_delay(
        cohort,
        0,
        spec=_spec(script),
        history=context,
        unusable_buys=0,
        unusable_sells=0,
    )
    assert counters["filled"] == 1
    assert mismatches == 0
    assert len(rows) == 1
    row = rows[0]
    assert row["exit_kind"] in ("wallet_sell", "settlement")
    assert row["copy_entry_vwap"] > 0.40
    assert row["net_pnl_excl_fees_usd"] is not None
    assert row["wallet_insufficient_history"] is True
    assert row["wallet_roi_bucket"] == "insufficient_history"
    assert row["time_to_scheduled_end_s"] is None
    assert 1 <= row["deterioration_decile"] <= 10


# ---------------------------------------------------------------------------
# Byte determinism of the synthetic end-to-end path
# ---------------------------------------------------------------------------


def _tiny_cohort(script):
    signals = pl.DataFrame(
        {
            "decision_month": ["2025-01"],
            "wallet": [WALLET],
            "condition_id": [CONDITION],
            "token_symbol": ["YES"],
            "condition_code": [0],
            "token_id": [TOKEN],
            "timestamp": [1_000],
            "signal_price": [0.40],
            "signal_cost_usd": [10_000.0],
            "yes_settlement": [1.0],
            "token_settlement": [1.0],
            "settlement_known": [True],
            "resolved_ts": [2_000],
            "window_end": [2_000],
        }
    )
    prints = pl.DataFrame(
        {
            "token_id": [TOKEN, TOKEN],
            "timestamp": [1_001, 1_501],
            "exec_price": [0.41, 0.42],
            "cost_usd": [5_000.0, 5_000.0],
        }
    )
    sells = pl.DataFrame(
        {
            "wallet": [WALLET],
            "token_id": [TOKEN],
            "timestamp": [1_500],
            "exec_price": [0.60],
            "cost_usd": [100.0],
        }
    )
    return script.SLTP._Cohort(
        cohort_id="A",
        label="point-in-time",
        hindsight=False,
        signals=signals,
        buys=prints,
        sells=sells,
        wallets=[WALLET],
    )


def _write_synthetic_run(script, directory: Path) -> tuple[bytes, bytes, bytes]:
    directory.mkdir(parents=True, exist_ok=True)
    context = script.HistoryContext(
        ledger=wallet_history.ExpandingWalletLedger(lots=[], sells=[]),
        prior_buys={},
        league_by_condition={CONDITION: "epl"},
        history_buys=0,
    )
    spec = _spec(script)
    rows, counters, mismatches = script.run_delay(
        _tiny_cohort(script),
        0,
        spec=spec,
        history=context,
        unusable_buys=0,
        unusable_sells=0,
    )
    delay_block = script._delay_block(
        delay=0,
        rows=rows,
        counters=counters,
        unusable_buys=0,
        unusable_sells=0,
        join_mismatches=mismatches,
        spec=spec,
    )
    artifact = script._clean(
        script.assemble_artifact(
            generated_from={
                "registration_sha256": script.FROZEN_REGISTRATION_SHA256,
                "registration_path": "docs/registration.json",
                "code_version": "deadbeef",
                "factor_data_version": "sha256:" + "b" * 64,
                "event_frame_path": "var/events.parquet",
                "membership_path": "var/membership.json",
                "settlement_path": "var/settlement.parquet",
            },
            settings=script.build_settings(spec, delays=[0]),
            cohorts={
                "A": {
                    "id": "A",
                    "label": "point-in-time",
                    "hindsight": False,
                    "signals_total": 1,
                    "by_month": [],
                    "delays": [delay_block],
                    "by_delay": script.by_delay_table([(0, rows)]),
                }
            },
            diagnostics={
                "rows_written": len(rows),
                "join_mismatches_total": mismatches,
                "fees": "not available",
                "time_to_scheduled_end": "not available",
            },
            method_notes=["descriptive only"],
        )
    )
    output = directory / "artifact.json"
    trades = directory / "trades.parquet"
    note = directory / "note.md"
    script._atomic_write_json(output, artifact)
    script._atomic_write_parquet(
        trades, script.trade_rows_frame(script.sort_trade_rows(rows))
    )
    script._atomic_write_text(note, script.render_note(artifact))
    return output.read_bytes(), trades.read_bytes(), note.read_bytes()


def test_synthetic_run_is_byte_deterministic(script, tmp_path: Path) -> None:
    first = _write_synthetic_run(script, tmp_path / "first")
    second = _write_synthetic_run(script, tmp_path / "second")
    assert first[0] == second[0]  # artifact JSON
    assert first[1] == second[1]  # trades parquet
    assert first[2] == second[2]  # note markdown
