"""Offline tests for the wallet-inventory diagnostic runner.

Synthetic frames and hand-built rows only: no real tape, no ``var/`` access, no
network, no wall clock.  The engine test uses the real ``sltp.simulate`` on a
tiny in-process cohort, so row assembly is exercised end to end.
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
from backend.data.copy_trade.inventory import InventoryEvent

WALLET = "0x" + "22" * 20
TOKEN = 7
CONDITION = "condition-1"
HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_wallet_inventory.py"
    spec = importlib.util.spec_from_file_location("htf_wallet_inventory", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(scope="module")
def spec(script):
    loaded, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    return loaded


def _row(**overrides) -> dict:
    row = {
        "cohort": "A",
        "delay_seconds": 0,
        "wallet": WALLET,
        "condition_id": CONDITION,
        "token_id": TOKEN,
        "signal_ts": 1_000,
        "exit_kind": "settlement",
        "holding_seconds": 100,
        "net_pnl_excl_fees_usd": 1.0,
        "gross_pnl_usd": 1.0,
        "slippage_cost_usd": 0.0,
        "fees_usd": None,
        "yes_shares": 100.0,
        "no_shares": 0.0,
        "net_shares": 100.0,
        "gross_shares": 100.0,
        "hedge_ratio": None,
        "realized_pnl_usd": 0.0,
        "unmatched_sell_shares": 0.0,
        "same_side_at_signal": 100.0,
        "same_side_added": 0.0,
        "same_side_sold": 0.0,
        "complement_bought": 0.0,
        "complement_sold": 0.0,
        "reduction_fraction": 0.0,
        "first_reduction_ts": None,
        "first_reduction_fraction": None,
        "closed": False,
        "reduced": False,
        "added": False,
        "hedged": False,
        "reversed": False,
        "behaviour_primary": "no_action",
        "behaviour_event_count": 0,
        "reduction_bucket": "no_reduction",
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_validate_registration_rejects_mutated_copy(script, spec) -> None:
    mutated = json.loads(json.dumps(spec))
    mutated["schema"] = "copy_trade_wallet_inventory_preregistration_v2"
    with pytest.raises(ValueError, match="schema"):
        script.validate_registration(mutated)

    mutated = json.loads(json.dumps(spec))
    mutated["delays_seconds"] = [1, 2, 3]
    with pytest.raises(ValueError, match="delay"):
        script.validate_registration(mutated)

    mutated = json.loads(json.dumps(spec))
    mutated["cohorts"]["B"]["label"] = "tradeable selector"
    with pytest.raises(ValueError, match="Cohort B label"):
        script.validate_registration(mutated)


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------


def test_reduction_bucket_boundaries(script, spec) -> None:
    buckets = spec["reduction_buckets"]

    def bucket(value):
        return script.reduction_bucket(
            value,
            edges=buckets["edges"],
            labels=buckets["labels"],
            unavailable=buckets["unavailable"],
        )

    assert bucket(None) == "no_signal_side_holding"
    assert bucket(0.0) == "no_reduction"
    assert bucket(0.0000009) == "no_reduction"
    assert bucket(0.000001) == "0-25pct"
    assert bucket(0.249999) == "0-25pct"
    assert bucket(0.25) == "25-50pct"
    assert bucket(0.499999) == "25-50pct"
    assert bucket(0.5) == "50-99pct"
    assert bucket(0.989999) == "50-99pct"
    assert bucket(0.99) == "100pct_or_more"
    assert bucket(1.0) == "100pct_or_more"
    assert bucket(2.5) == "100pct_or_more"


def test_net_and_hedge_bucket_classification(script) -> None:
    assert script.net_bucket(5.0) == "net_long"
    assert script.net_bucket(0.0) == "net_flat"
    assert script.net_bucket(-5.0) == "net_short"

    assert script.hedge_bucket(None) == "no_hedge"
    assert script.hedge_bucket(0.5) == "partial_hedge"
    assert script.hedge_bucket(0.999) == "partial_hedge"
    assert script.hedge_bucket(1.0) == "full_hedge"


def test_inventory_at_signal_splits_net_and_hedge(script) -> None:
    rows = [
        _row(net_shares=10.0, hedge_ratio=None),
        _row(net_shares=0.0, hedge_ratio=0.5),
        _row(net_shares=-10.0, hedge_ratio=1.0),
    ]
    table = script.inventory_at_signal(rows)
    net = {entry["bucket"]: entry["n"] for entry in table["net_buckets"]}
    hedge = {entry["bucket"]: entry["n"] for entry in table["hedge_buckets"]}
    assert net == {"net_long": 1, "net_flat": 1, "net_short": 1}
    assert hedge == {"no_hedge": 1, "partial_hedge": 1, "full_hedge": 1}


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def test_behaviour_mix_includes_all_six_classes_with_zero_fills(script) -> None:
    mix = script.behaviour_mix([])
    assert [entry["behaviour_primary"] for entry in mix] == list(
        script.BEHAVIOUR_ORDER
    )
    assert all(entry["count"] == 0 for entry in mix)
    assert all(entry["share"] is None for entry in mix)

    filled = script.behaviour_mix(
        [_row(behaviour_primary="reduced"), _row(behaviour_primary="no_action")]
    )
    shares = {entry["behaviour_primary"]: entry["share"] for entry in filled}
    assert shares["reduced"] == pytest.approx(0.5)
    assert shares["no_action"] == pytest.approx(0.5)
    assert shares["closed"] == pytest.approx(0.0)


def test_pnl_by_behaviour_excludes_unresolved_from_pnl(script) -> None:
    rows = [
        _row(
            behaviour_primary="reduced",
            exit_kind="wallet_sell",
            net_pnl_excl_fees_usd=5.0,
        ),
        _row(
            behaviour_primary="reduced",
            exit_kind="unresolved",
            net_pnl_excl_fees_usd=None,
        ),
        _row(
            behaviour_primary="no_action",
            exit_kind="settlement",
            net_pnl_excl_fees_usd=2.0,
        ),
    ]
    table = {entry["behaviour_primary"]: entry for entry in script.pnl_by_behaviour(rows)}
    reduced = table["reduced"]
    assert reduced["n"] == 2
    assert reduced["unresolved_n"] == 1
    assert reduced["wallet_sell_n"] == 1
    assert reduced["total_net_usd"] == pytest.approx(5.0)
    assert reduced["mean_same_side_at_signal"] == pytest.approx(100.0)
    assert reduced["mean_reduction_fraction"] == pytest.approx(0.0)
    assert table["no_action"]["total_net_usd"] == pytest.approx(2.0)


def test_reduction_bucket_table_excludes_unresolved_from_pnl(script, spec) -> None:
    rows = [
        _row(
            behaviour_primary="reduced",
            reduction_bucket="50-99pct",
            exit_kind="wallet_sell",
            net_pnl_excl_fees_usd=5.0,
        ),
        _row(
            behaviour_primary="reduced",
            reduction_bucket="50-99pct",
            exit_kind="unresolved",
            net_pnl_excl_fees_usd=None,
        ),
        _row(
            behaviour_primary="no_action",
            reduction_bucket="no_signal_side_holding",
            reduction_fraction=None,
            exit_kind="settlement",
            net_pnl_excl_fees_usd=2.0,
        ),
    ]
    table = {
        entry["bucket"]: entry
        for entry in script.reduction_bucket_table(rows, spec["reduction_buckets"])
    }
    assert table["50-99pct"]["n"] == 2
    assert table["50-99pct"]["unresolved_n"] == 1
    assert table["50-99pct"]["total_net_usd"] == pytest.approx(5.0)
    assert table["no_signal_side_holding"]["n"] == 1
    assert table["no_signal_side_holding"]["total_net_usd"] == pytest.approx(2.0)
    assert "no_reduction" in table and "100pct_or_more" in table


def test_by_delay_and_unmatched_sells(script) -> None:
    rows = [
        _row(behaviour_primary="reduced", unmatched_sell_shares=3.0),
        _row(behaviour_primary="closed", unmatched_sell_shares=0.0),
    ]
    block = script.by_delay_table([(30, rows)])[0]
    assert block["delay_seconds"] == 30
    assert block["filled"] == 2
    assert block["behaviour_mix_counts"]["reduced"] == 1
    assert block["behaviour_mix_counts"]["closed"] == 1
    assert block["closed_share"] == pytest.approx(0.5)

    unmatched = script.unmatched_sells(rows)
    assert unmatched["count"] == 1
    assert unmatched["shares"] == pytest.approx(3.0)


# ---------------------------------------------------------------------------
# Settings and note
# ---------------------------------------------------------------------------


def test_settings_state_complement_and_same_second_rules(script, spec) -> None:
    settings = script.build_settings(spec)
    inventory = settings["inventory"]
    assert inventory["complement_policy"] == (
        "a complement purchase is a hedge and never an exit"
    )
    assert inventory["complement_is_hedge"] is True
    assert "timestamp <= signal_ts" in inventory["same_second"]
    assert "signal_ts < timestamp <= window_end" in inventory["same_second"]
    assert settings["behaviour"]["primary_priority"] == list(
        script.BEHAVIOUR_ORDER
    )
    assert settings["reduction_buckets"]["unavailable"] == (
        "no_signal_side_holding"
    )
    assert settings["execution"]["fees"] is None


def _minimal_artifact(script, spec, rows=None) -> dict:
    rows = [] if rows is None else rows
    delay_block = script._delay_block(
        delay=0,
        rows=rows,
        counters={"filled": len(rows)},
        join_mismatches=0,
        inventory_diagnostics={"event_rows": 0},
        spec=spec,
    )
    return script.assemble_artifact(
        generated_from={
            "code_version": "deadbeef",
            "factor_data_version": "sha256:" + "b" * 64,
            "event_frame_path": "var/events.parquet",
            "membership_path": "var/membership.json",
            "registration_path": "docs/registration.json",
            "registration_sha256": "sha256:" + "a" * 64,
        },
        settings=script.build_settings(spec),
        cohorts={
            "A": {
                "id": "A",
                "label": "point-in-time",
                "hindsight": False,
                "signals_total": len(rows),
                "by_month": {},
                "delays": [delay_block],
                "by_delay": script.by_delay_table([(0, rows)]),
            }
        },
        diagnostics={
            "rows_written": len(rows),
            "join_mismatches_total": 0,
            "fees": "not available",
        },
        method_notes=["descriptive only"],
    )


def test_note_has_exactly_one_hash_and_no_profitability_claim(script, spec) -> None:
    artifact = _minimal_artifact(
        script, spec, [_row(behaviour_primary="reduced", exit_kind="wallet_sell")]
    )
    note = script.render_note(script._clean(artifact))
    assert len(HASH_TOKEN.findall(note)) == 1
    assert "sha256:" + "a" * 64 in note
    assert "not evidence of profitability" in note
    assert "profitable" not in note.lower()
    assert "hindsight" in note.lower()
    assert "fees" in note.lower()
    assert "hedge" in note.lower()
    assert "reduction" in note.lower()


def test_note_labels_cohort_b_as_hindsight(script, spec) -> None:
    artifact = _minimal_artifact(script, spec)
    block = json.loads(json.dumps(artifact["cohorts"]["A"]))
    block.update(id="B", label="hindsight basket", hindsight=True)
    artifact["cohorts"]["B"] = block

    note = script.render_note(script._clean(artifact))

    assert f"## Cohort B — {script.COHORT_B_LABEL}" in note
    assert script.COHORT_B_LABEL in note
    assert "Hindsight set: yes" in note


def test_note_only_rerenders_the_same_note(
    script, spec, tmp_path: Path
) -> None:
    artifact = _minimal_artifact(script, spec, [_row()])
    artifact["generated_from"]["registration_sha256"] = (
        script.FROZEN_REGISTRATION_SHA256
    )
    output = tmp_path / "artifact.json"
    note = tmp_path / "note.md"
    script._atomic_write_json(output, artifact)

    assert (
        script.main(
            ["--note-only", "--output", str(output), "--note", str(note)]
        )
        == 0
    )

    rendered = note.read_text(encoding="utf-8")
    loaded = json.loads(output.read_text(encoding="utf-8"))
    assert rendered == script.render_note(loaded)
    assert len(HASH_TOKEN.findall(rendered)) == 1


def test_load_inventory_events_share_source_fallback(script, tmp_path: Path) -> None:
    frame = pl.DataFrame(
        {
            "wallet": [WALLET, WALLET, WALLET],
            "condition_id": [CONDITION, CONDITION, CONDITION],
            "token_symbol": ["YES", "YES", "YES"],
            "side": ["BUY", "BUY", "BUY"],
            "timestamp": [1, 2, 3],
            "log_index": [0, 1, 2],
            "tx_fingerprint": ["0xa", "0xb", "0xc"],
            "exec_price": [0.5, 0.5, 0.5],
            "cost_usd": [3.5, 4.5, 2.0],
            "signed_tokens": [7.0, 0.0, 0.0],
            "token_amount": [9.0, 9.0, 0.0],
        }
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)
    signals = pl.DataFrame({"condition_id": [CONDITION]})

    events, diagnostics = script.load_inventory_events(
        event_frame=path, signals=signals, wallets=[WALLET]
    )

    shares = sorted(
        event.shares for event in events[(WALLET, CONDITION)]
    )
    # signed_tokens wins, then token_amount, then cost_usd / exec_price.
    assert shares == pytest.approx([4.0, 7.0, 9.0])
    assert diagnostics["event_rows"] == 3


# ---------------------------------------------------------------------------
# Real engine on a tiny synthetic cohort
# ---------------------------------------------------------------------------


def _tiny_signals() -> pl.DataFrame:
    return pl.DataFrame(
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


def _tiny_cohort(script):
    signals = _tiny_signals()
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


def _tiny_event(
    *, side: str, shares: float, price: float, ts: int, log_index: int = 0
) -> InventoryEvent:
    return InventoryEvent(
        wallet=WALLET,
        condition_id=CONDITION,
        token_symbol="YES",
        side=side,
        timestamp=ts,
        log_index=log_index,
        tx_fingerprint=f"0x{log_index}",
        shares=shares,
        price=price,
        cost_usd=shares * price,
    )


def _tiny_behaviour(script, cohort, spec):
    events = {
        (WALLET, CONDITION): [
            _tiny_event(side="BUY", shares=100.0, price=0.40, ts=1_000),
            _tiny_event(side="SELL", shares=50.0, price=0.60, ts=1_500),
        ]
    }
    return script.behaviour_by_signal(
        cohort.signals, events, buckets=spec["reduction_buckets"]
    )


def test_same_second_state_includes_equal_timestamp_events(script, spec) -> None:
    signals = _tiny_signals()
    events = {
        (WALLET, CONDITION): [
            _tiny_event(side="BUY", shares=100.0, price=0.40, ts=1_000),
            _tiny_event(
                side="BUY", shares=20.0, price=0.45, ts=1_000, log_index=1
            ),
        ]
    }
    behaviour = script.behaviour_by_signal(
        signals, events, buckets=spec["reduction_buckets"]
    )
    state, result = behaviour[0]
    assert state.yes_shares == pytest.approx(120.0)
    assert result.event_count == 0
    assert result.primary == "no_action"


def test_run_delay_uses_real_engine_and_inventory_state(script, spec) -> None:
    cohort = _tiny_cohort(script)
    behaviour = _tiny_behaviour(script, cohort, spec)
    rows, counters, mismatches = script.run_delay(
        cohort, 0, spec=spec, behaviour=behaviour
    )
    assert counters["filled"] == 1
    assert mismatches == 0
    assert len(rows) == 1
    row = rows[0]
    assert row["wallet"] == WALLET
    assert row["token_id"] == TOKEN
    assert row["exit_kind"] in ("wallet_sell", "settlement")
    assert row["fees_usd"] is None
    assert row["yes_shares"] == pytest.approx(100.0)
    assert row["no_shares"] == pytest.approx(0.0)
    assert row["net_shares"] == pytest.approx(100.0)
    assert row["gross_shares"] == pytest.approx(100.0)
    assert row["hedge_ratio"] is None
    assert row["realized_pnl_usd"] == pytest.approx(0.0)
    assert row["same_side_at_signal"] == pytest.approx(100.0)
    assert row["same_side_sold"] == pytest.approx(50.0)
    assert row["reduction_fraction"] == pytest.approx(0.5)
    assert row["first_reduction_ts"] == 1_500
    assert row["first_reduction_fraction"] == pytest.approx(0.5)
    assert row["behaviour_primary"] == "reduced"
    assert row["reduced"] is True
    assert row["closed"] is False
    assert row["behaviour_event_count"] == 1
    assert row["reduction_bucket"] == "50-99pct"
    assert row["net_pnl_excl_fees_usd"] is not None


# ---------------------------------------------------------------------------
# Byte determinism of the synthetic end-to-end path
# ---------------------------------------------------------------------------


def _write_synthetic_run(script, spec, directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    cohort = _tiny_cohort(script)
    behaviour = _tiny_behaviour(script, cohort, spec)
    rows, counters, mismatches = script.run_delay(
        cohort, 0, spec=spec, behaviour=behaviour
    )
    delay_block = script._delay_block(
        delay=0,
        rows=rows,
        counters=counters,
        join_mismatches=mismatches,
        inventory_diagnostics={"event_rows": 2, "dropped_price_rows": 0},
        spec=spec,
    )
    artifact = script.assemble_artifact(
        generated_from={
            "code_version": "deadbeef",
            "factor_data_version": "sha256:" + "b" * 64,
            "event_frame_path": "var/events.parquet",
            "membership_path": "var/membership.json",
            "registration_path": "docs/registration.json",
            "registration_sha256": script.FROZEN_REGISTRATION_SHA256,
        },
        settings=script.build_settings(spec, delays=[0]),
        cohorts={
            "A": {
                "id": "A",
                "label": "point-in-time",
                "hindsight": False,
                "signals_total": 1,
                "by_month": {"2025-01": 1},
                "delays": [delay_block],
                "by_delay": script.by_delay_table([(0, rows)]),
            }
        },
        diagnostics={
            "rows_written": len(rows),
            "join_mismatches_total": mismatches,
            "fees": "not available",
        },
        method_notes=["descriptive only"],
    )
    output = directory / "artifact.json"
    trades = directory / "trades.parquet"
    note = directory / "note.md"
    script._atomic_write_json(output, artifact)
    script._atomic_write_parquet(
        trades, script.trade_rows_frame(script.sort_trade_rows(rows))
    )
    script._atomic_write_text(note, script.render_note(script._clean(artifact)))
    return output.read_bytes(), trades.read_bytes(), note.read_bytes()


def test_synthetic_run_is_byte_deterministic(script, spec, tmp_path: Path) -> None:
    first = _write_synthetic_run(script, spec, tmp_path / "first")
    second = _write_synthetic_run(script, spec, tmp_path / "second")
    assert first[0] == second[0]  # artifact JSON
    assert first[1] == second[1]  # trades parquet
    assert first[2] == second[2]  # note markdown


def test_trade_rows_sort_and_columns(script, spec) -> None:
    cohort = _tiny_cohort(script)
    behaviour = _tiny_behaviour(script, cohort, spec)
    rows, _counters, _mismatches = script.run_delay(
        cohort, 0, spec=spec, behaviour=behaviour
    )
    row = dict(rows[0])
    rows = []
    for cohort_id, delay, wallet, token in [
        ("B", 0, WALLET, TOKEN),
        ("A", 5, "0x" + "33" * 20, TOKEN + 2),
        ("A", 0, WALLET, TOKEN),
    ]:
        extra = dict(row)
        extra.update(
            cohort=cohort_id, delay_seconds=delay, wallet=wallet, token_id=token
        )
        rows.append(extra)
    ordered = script.sort_trade_rows(rows)
    assert [
        (item["cohort"], item["delay_seconds"], item["wallet"], item["token_id"])
        for item in ordered
    ] == [
        ("A", 0, WALLET, TOKEN),
        ("A", 5, "0x" + "33" * 20, TOKEN + 2),
        ("B", 0, WALLET, TOKEN),
    ]
    frame = script.trade_rows_frame(ordered)
    assert frame.columns == list(script.TRADE_COLUMNS)


def test_help_imports_without_touching_data(script) -> None:
    with pytest.raises(SystemExit) as error:
        script.main(["--help"])
    assert error.value.code == 0
