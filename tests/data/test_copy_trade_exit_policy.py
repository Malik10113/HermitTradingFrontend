"""Offline tests for the Stage 4 exit-policy runner.

Synthetic frames and hand-built rows only: no real tape, no ``var/`` read, no
network, no wall clock.  The engine test uses the real ``sltp.simulate`` on a
tiny in-process cohort, so policy resolution and row assembly are exercised
end to end.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.inventory import InventoryEvent
from tests.data._helpers import load_script as _load_script

WALLET = "0x" + "22" * 20
TOKEN = 7
CONDITION = "condition-1"
HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_exit_policy")


@pytest.fixture(scope="module")
def spec(script):
    loaded, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    return loaded


def _policy(name: str) -> dict:
    return {
        "any_sell_full": {
            "id": "any_sell_full",
            "wallet_exit_policy": "first_sell",
            "wallet_reduction_threshold": None,
        },
        "reduce_50_full": {
            "id": "reduce_50_full",
            "wallet_exit_policy": "reduction_full",
            "wallet_reduction_threshold": 0.5,
        },
        "reduce_50_proportional": {
            "id": "reduce_50_proportional",
            "wallet_exit_policy": "reduction_proportional",
            "wallet_reduction_threshold": 0.5,
        },
        "reduce_100_full": {
            "id": "reduce_100_full",
            "wallet_exit_policy": "reduction_full",
            "wallet_reduction_threshold": 1.0,
        },
        "hold_to_settlement": {
            "id": "hold_to_settlement",
            "wallet_exit_policy": "hold_to_settlement",
            "wallet_reduction_threshold": None,
        },
    }[name]


def _row(**overrides) -> dict:
    row = {
        "cohort": "A",
        "delay_seconds": 0,
        "policy": "reduce_50_full",
        "wallet": WALLET,
        "condition_id": CONDITION,
        "token_id": TOKEN,
        "signal_ts": 1_000,
        "entry_ts": 1_001,
        "exit_ts": 1_601,
        "exit_kind": "wallet_sell",
        "remainder_kind": None,
        "signal_price": 0.40,
        "signal_cost_usd": 10_000.0,
        "holding_seconds": 600,
        "shares": 100.0,
        "shares_sold": 100.0,
        "shares_settled": 0.0,
        "shares_target": 100.0,
        "fill_shortfall_shares": 0.0,
        "liquidity_partial": False,
        "wallet_exit_policy": "reduction_full",
        "wallet_reduction_threshold": 0.5,
        "wallet_reduction_fraction": 0.5,
        "wallet_at_signal_shares": 100.0,
        "policy_partial": False,
        "gross_pnl_usd": 2.0,
        "slippage_usd": 0.1,
        "net_pnl_excl_fees_usd": 1.9,
        "fees_usd": None,
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registration_schema_policies_and_pinned_digest(script, spec) -> None:
    assert spec["schema"] == script.REGISTRATION_SCHEMA
    assert script.FROZEN_REGISTRATION_SHA256 == (
        "sha256:e03767e0dc1e413b6423ff29bba54e40686c0fc8f42bebe0a6fc51b4e177ee35"
    )
    assert [policy["id"] for policy in spec["exit_policies"]] == [
        policy["id"] for policy in script.EXIT_POLICIES
    ]
    assert [policy["wallet_reduction_threshold"] for policy in spec["exit_policies"]] == [
        None,
        0.5,
        0.5,
        1.0,
        None,
    ]
    assert tuple(spec["delays_seconds"]) == script.DELAYS_SECONDS


def test_validate_registration_rejects_mutated_copy(script, spec) -> None:
    mutated = json.loads(json.dumps(spec))
    mutated["schema"] = "copy_trade_exit_policy_preregistration_v2"
    with pytest.raises(ValueError, match="schema"):
        script.validate_registration(mutated)

    mutated = json.loads(json.dumps(spec))
    mutated["delays_seconds"] = [0, 1, 2]
    with pytest.raises(ValueError, match="delay"):
        script.validate_registration(mutated)

    mutated = json.loads(json.dumps(spec))
    mutated["exit_policies"][1]["wallet_reduction_threshold"] = 0.75
    with pytest.raises(ValueError, match="threshold"):
        script.validate_registration(mutated)

    mutated = json.loads(json.dumps(spec))
    mutated["exit_policies"][2]["id"] = "reduce_50_half"
    with pytest.raises(ValueError, match=r"\.id"):
        script.validate_registration(mutated)

    mutated = json.loads(json.dumps(spec))
    mutated["claims"]["profitability_claim"] = True
    with pytest.raises(ValueError, match="profitability"):
        script.validate_registration(mutated)


def test_wrong_registration_digest_is_rejected(
    script, spec, tmp_path: Path, monkeypatch
) -> None:
    mutated = json.loads(json.dumps(spec))
    mutated["objective"] = "a different study"
    path = tmp_path / "registration.json"
    path.write_text(json.dumps(mutated), encoding="utf-8")
    monkeypatch.setattr(script, "DEFAULT_REGISTRATION", path)
    with pytest.raises(ValueError, match="hash mismatch"):
        script.load_registration(path)


# ---------------------------------------------------------------------------
# Stage 4 share rule
# ---------------------------------------------------------------------------


def test_share_rule_is_cost_over_price_for_both_sides(
    script, tmp_path: Path
) -> None:
    frame = pl.DataFrame(
        {
            "wallet": [WALLET, WALLET, WALLET, WALLET, WALLET],
            "condition_id": [CONDITION] * 5,
            "token_symbol": ["YES", "YES", "YES", "YES", "YES"],
            "side": ["BUY", "SELL", "BUY", "BUY", "BUY"],
            "timestamp": [1, 2, 3, 4, 5],
            "log_index": [0, 1, 2, 3, 4],
            "tx_fingerprint": ["0xa", "0xb", "0xc", "0xd", "0xe"],
            # signed_tokens deliberately disagrees: it must be ignored.
            "signed_tokens": [999.0, 999.0, 999.0, 999.0, 999.0],
            "exec_price": [0.5, 0.25, 0.0, 1.0, 0.4],
            "cost_usd": [50.0, -20.0, 5.0, 5.0, 0.0],
        }
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)
    signals = pl.DataFrame({"condition_id": [CONDITION]})

    events, diagnostics = script.load_inventory_events(
        event_frame=path, signals=signals, wallets=[WALLET]
    )

    built = events[(WALLET, CONDITION)]
    assert [event.shares for event in built] == pytest.approx([100.0, 80.0])
    assert [event.price for event in built] == pytest.approx([0.5, 0.25])
    assert [event.cost_usd for event in built] == pytest.approx([50.0, 20.0])
    assert diagnostics["event_rows"] == 2
    assert diagnostics["dropped_price_rows"] == 2
    assert diagnostics["dropped_share_rows"] == 1
    assert diagnostics["conditions"] == 1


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
            "resolved_ts": [3_000],
            "window_end": [3_000],
        }
    )


def _tiny_cohort(script):
    signals = _tiny_signals()
    prints = pl.DataFrame(
        {
            "token_id": [TOKEN, TOKEN, TOKEN, TOKEN],
            "timestamp": [1_001, 1_501, 1_601, 1_701],
            "exec_price": [0.41, 0.42, 0.60, 0.65],
            "cost_usd": [5_000.0, 5_000.0, 5_000.0, 5_000.0],
        }
    )
    sells = pl.DataFrame(
        {
            "wallet": [WALLET, WALLET],
            "token_id": [TOKEN, TOKEN],
            "timestamp": [1_600, 1_700],
            "exec_price": [0.60, 0.65],
            "cost_usd": [30.0, 32.5],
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


def _tiny_events() -> dict:
    return {
        (WALLET, CONDITION): [
            InventoryEvent(
                wallet=WALLET,
                condition_id=CONDITION,
                token_symbol="YES",
                side="BUY",
                timestamp=1_000,
                log_index=0,
                tx_fingerprint="0xa",
                shares=100.0,
                price=0.40,
                cost_usd=40.0,
            )
        ]
    }


def test_wallet_positions_are_signal_side_holdings(script) -> None:
    cohort = _tiny_cohort(script)
    positions = script.wallet_position_list(cohort.signals, _tiny_events())
    assert positions == [100.0]


@pytest.mark.parametrize(
    "name,kind,exit_ts,partial,fraction",
    [
        ("any_sell_full", "wallet_sell", 1_601, False, None),
        ("reduce_50_full", "wallet_sell", 1_601, False, 0.5),
        ("reduce_50_proportional", "wallet_sell", 3_000, True, 0.5),
        ("reduce_100_full", "wallet_sell", 1_701, False, 1.0),
        ("hold_to_settlement", "settlement", 3_000, False, None),
    ],
)
def test_policy_runs_resolve_the_frozen_exit(
    script, spec, name, kind, exit_ts, partial, fraction
) -> None:
    cohort = _tiny_cohort(script)
    positions = script.wallet_position_list(cohort.signals, _tiny_events())
    rows, counters, mismatches = script.run_policy(
        cohort, 0, _policy(name), positions
    )
    assert counters["filled"] == 1
    assert mismatches == 0
    assert len(rows) == 1
    row = rows[0]
    assert row["policy"] == name
    assert row["exit_kind"] == kind
    assert row["exit_ts"] == exit_ts
    assert row["policy_partial"] is partial
    assert row["wallet_reduction_fraction"] == fraction
    assert row["wallet_at_signal_shares"] == pytest.approx(100.0)
    assert row["fees_usd"] is None
    assert row["net_pnl_excl_fees_usd"] is not None
    if name == "reduce_50_proportional":
        assert row["shares_sold"] < row["shares"]
        assert row["shares_settled"] > 0.0


def test_proportional_policy_triggers_frozen_50_99_bucket(script) -> None:
    cohort = _tiny_cohort(script)
    positions = script.wallet_position_list(cohort.signals, _tiny_events())
    policy = _policy("reduce_50_proportional")
    rows, _counters, _mismatches = script.run_policy(
        cohort, 0, policy, positions
    )
    assert script.reduction_bucket(rows[0], policy) == "50_99pct"


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def test_reduction_bucket_table_excludes_unresolved_from_pnl(
    script, spec
) -> None:
    caveat = spec["reported_metrics"]["caveat"]
    policy = _policy("reduce_50_full")
    rows = [
        _row(wallet_reduction_fraction=None, exit_kind="settlement"),
        _row(wallet_reduction_fraction=0.4, exit_kind="wallet_sell"),
        _row(
            wallet_reduction_fraction=0.5,
            exit_kind="wallet_sell",
            net_pnl_excl_fees_usd=5.0,
        ),
        _row(
            wallet_reduction_fraction=0.5,
            exit_kind="unresolved",
            net_pnl_excl_fees_usd=None,
            gross_pnl_usd=None,
            slippage_usd=None,
        ),
        _row(
            wallet_reduction_fraction=1.0,
            exit_kind="wallet_sell",
            net_pnl_excl_fees_usd=2.0,
        ),
    ]
    table = {
        entry["bucket"]: entry
        for entry in script.reduction_table(rows, policy, caveat)
    }
    assert set(table) == set(script.BUCKETS)
    assert table["not_applicable"]["n"] == 1
    assert table["below_50pct"]["n"] == 1
    assert table["50_99pct"]["n"] == 2
    assert table["50_99pct"]["net_pnl_excl_fees_usd"] == pytest.approx(5.0)
    assert table["50_99pct"]["caveat"] == caveat
    assert table["100pct"]["n"] == 1
    assert table["100pct"]["net_pnl_excl_fees_usd"] == pytest.approx(2.0)
    assert table["not_applicable"]["caveat"] is None


def test_reduction_bucket_edges_are_float_safe(script) -> None:
    full = _policy("reduce_100_full")
    half = _policy("reduce_50_full")
    assert (
        script.reduction_bucket(
            _row(wallet_reduction_fraction=1.0 - 1e-12), full
        )
        == "100pct"
    )
    assert (
        script.reduction_bucket(_row(wallet_reduction_fraction=0.5 - 1e-12), half)
        == "50_99pct"
    )
    assert (
        script.reduction_bucket(_row(wallet_reduction_fraction=0.4999), half)
        == "below_50pct"
    )


def test_first_sell_rows_are_always_not_applicable(script, spec) -> None:
    policy = _policy("any_sell_full")
    rows = [_row(wallet_exit_policy="first_sell", wallet_reduction_fraction=0.9)]
    table = {
        entry["bucket"]: entry
        for entry in script.reduction_table(
            rows, policy, spec["reported_metrics"]["caveat"]
        )
    }
    assert table["not_applicable"]["n"] == 1
    assert all(
        entry["n"] == 0
        for bucket, entry in table.items()
        if bucket != "not_applicable"
    )


def test_summarise_policy_counts_unresolved_and_totals_costs(
    script, spec
) -> None:
    policy = _policy("reduce_50_full")
    rows = [
        _row(
            exit_kind="wallet_sell",
            gross_pnl_usd=4.0,
            slippage_usd=0.5,
            net_pnl_excl_fees_usd=3.5,
            policy_partial=True,
        ),
        _row(
            exit_kind="unresolved",
            gross_pnl_usd=None,
            slippage_usd=None,
            net_pnl_excl_fees_usd=None,
        ),
    ]
    summary = script.summarise_policy(
        rows, policy, spec["reported_metrics"]["caveat"]
    )
    assert summary["policy"] == "reduce_50_full"
    assert summary["n"] == 2
    assert summary["unresolved_n"] == 1
    assert summary["total_net_usd"] == pytest.approx(3.5)
    assert summary["net_pnl_usd_excluding_fees"] == pytest.approx(3.5)
    assert summary["total_gross_usd"] == pytest.approx(4.0)
    assert summary["gross_pnl_usd"] == pytest.approx(4.0)
    assert summary["total_slippage_usd"] == pytest.approx(0.5)
    assert summary["slippage_usd"] == pytest.approx(0.5)
    assert summary["policy_partial_n"] == 1
    assert summary["win_rate"] == pytest.approx(1.0)


def test_holding_time_reports_resolved_trades_only(script, spec) -> None:
    rows = [
        _row(holding_seconds=600),
        _row(
            exit_kind="unresolved",
            holding_seconds=100,
            gross_pnl_usd=None,
            slippage_usd=None,
            net_pnl_excl_fees_usd=None,
        ),
    ]
    holdings = script.holding_time(rows)
    assert holdings["mean_seconds"] == pytest.approx(600.0)
    assert holdings["median_seconds"] == pytest.approx(600.0)
    assert holdings["resolved_n"] == 1
    assert holdings["unresolved_n"] == 1

    summary = script.summarise_policy(
        rows, _policy("reduce_50_full"), spec["reported_metrics"]["caveat"]
    )
    assert summary["mean_holding_seconds"] == pytest.approx(600.0)
    assert summary["holding_seconds"] == pytest.approx(600.0)
    assert summary["median_holding_seconds"] == pytest.approx(600.0)
    assert summary["unresolved_n"] == 1


def test_common_entry_is_the_intersection_across_policies(script, spec) -> None:
    policies = [_policy("any_sell_full"), _policy("hold_to_settlement")]
    rows_by_policy = {
        "any_sell_full": [
            _row(policy="any_sell_full", signal_ts=1_000),
            _row(policy="any_sell_full", signal_ts=2_000),
        ],
        "hold_to_settlement": [
            _row(policy="hold_to_settlement", signal_ts=1_000),
            _row(policy="hold_to_settlement", signal_ts=3_000),
        ],
    }
    common = script.common_entry(
        rows_by_policy, policies, spec["reported_metrics"]["caveat"]
    )
    assert common["common_n"] == 1
    assert [entry["policy"] for entry in common["policies"]] == [
        "any_sell_full",
        "hold_to_settlement",
    ]
    assert [entry["n"] for entry in common["policies"]] == [1, 1]
    assert all(
        "net_pnl_usd_excluding_fees" in entry
        for entry in common["policies"]
    )


# ---------------------------------------------------------------------------
# Artifact and note determinism
# ---------------------------------------------------------------------------


def _write_synthetic_run(script, spec, directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    cohort = _tiny_cohort(script)
    positions = script.wallet_position_list(cohort.signals, _tiny_events())
    policies = [_policy("any_sell_full"), _policy("reduce_50_proportional")]
    summaries = {}
    counters = {}
    rows = []
    rows_by_policy = {}
    for policy in policies:
        run_rows, run_counters, mismatches = script.run_policy(
            cohort, 0, policy, positions
        )
        rows.extend(run_rows)
        rows_by_policy[policy["id"]] = run_rows
        summaries[policy["id"]] = {
            0: script.summarise_policy(
                run_rows, policy, spec["reported_metrics"]["caveat"]
            )
        }
        counters[(0, policy["id"])] = run_counters
        assert mismatches == 0
    cohort_block = script._cohort_block(
        cohort=cohort,
        delays=[0],
        policies=policies,
        summaries=summaries,
        counters=counters,
        mismatches={0: 0},
        common_entries={
            0: script.common_entry(
                rows_by_policy, policies, spec["reported_metrics"]["caveat"]
            )
        },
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
        settings=script.build_settings(spec),
        cohorts={"A": cohort_block},
        diagnostics={
            "rows_written": len(rows),
            "join_mismatches_total": 0,
            "fees": "not available",
            "inventory_events": 1,
            "warnings": [
                "Cohort B is a hindsight set, not a tradeable selector",
                "fees are unavailable",
                "no profitability claim",
            ],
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
    return output, trades, note


def test_synthetic_run_is_byte_deterministic(script, spec, tmp_path: Path) -> None:
    first = _write_synthetic_run(script, spec, tmp_path / "first")
    second = _write_synthetic_run(script, spec, tmp_path / "second")
    assert first[0].read_bytes() == second[0].read_bytes()
    assert first[1].read_bytes() == second[1].read_bytes()
    assert first[2].read_bytes() == second[2].read_bytes()


def test_note_is_renderable_and_makes_no_profit_claim(
    script, spec, tmp_path: Path
) -> None:
    _output, _trades, note = _write_synthetic_run(script, spec, tmp_path / "run")
    text = note.read_text(encoding="utf-8")
    assert len(HASH_TOKEN.findall(text)) == 1
    assert script.FROZEN_REGISTRATION_SHA256 in text
    assert "not evidence of profitability" in text
    assert "profitable" not in text.lower()
    assert "hindsight" in text.lower()
    assert "fees" in text.lower()
    assert "50-99 %" in text
    assert "any_sell_full" in text
    assert "same realised wallet trades" not in text
    assert "signal universe" in text
    assert "common-entry" in text
    assert "Entry samples (all entries)" in text


def test_artifact_carries_every_registration_table_and_metric(
    script, spec, tmp_path: Path
) -> None:
    output, _trades, _note = _write_synthetic_run(script, spec, tmp_path / "run")
    artifact = json.loads(output.read_text(encoding="utf-8"))

    keys: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                keys.add(key)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(artifact)
    for table in spec["tables"]:
        assert table in keys, f"registration table {table!r} has no artifact key"
    for metric in spec["reported_metrics"]["policy_summary"]:
        assert metric in keys, f"reported metric {metric!r} has no artifact key"

    delay = artifact["cohorts"]["A"]["delays"][0]
    for policy in delay["policy_summary"]:
        assert "net_pnl_usd_excluding_fees" in policy
    assert "common_n" in delay["common_entry"]
    assert delay["common_entry"]["common_n"] >= 0
    assert "signals" in delay["entry_sample"][0]


def test_trade_rows_sort_and_columns(script) -> None:
    rows = []
    for cohort_id, delay, policy, signal_ts, wallet, token in [
        ("B", 0, "reduce_50_full", 1_000, WALLET, TOKEN),
        ("A", 5, "any_sell_full", 1_000, "0x" + "33" * 20, TOKEN + 2),
        ("A", 0, "reduce_50_full", 1_000, WALLET, TOKEN),
        ("A", 0, "any_sell_full", 1_000, WALLET, TOKEN),
    ]:
        rows.append(
            _row(
                cohort=cohort_id,
                delay_seconds=delay,
                policy=policy,
                signal_ts=signal_ts,
                wallet=wallet,
                token_id=token,
            )
        )
    ordered = script.sort_trade_rows(list(reversed(rows)))
    assert [
        (row["cohort"], row["delay_seconds"], row["policy"], row["wallet"])
        for row in ordered
    ] == [
        ("A", 0, "any_sell_full", WALLET),
        ("A", 0, "reduce_50_full", WALLET),
        ("A", 5, "any_sell_full", "0x" + "33" * 20),
        ("B", 0, "reduce_50_full", WALLET),
    ]
    frame = script.trade_rows_frame(ordered)
    assert frame.columns == list(script.TRADE_COLUMNS)


def test_build_trade_row_carries_remainder_kind(script) -> None:
    policy = _policy("reduce_50_full")
    signal = {
        "condition_id": CONDITION,
        "signal_price": 0.40,
        "signal_cost_usd": 10_000.0,
    }

    def row_for(trade: dict) -> dict:
        return script.build_trade_row(
            cohort_id="A",
            delay_seconds=0,
            policy=policy,
            signal=signal,
            trade=trade,
            pnl_row=None,
        )

    assert row_for(_row(remainder_kind="settlement"))["remainder_kind"] == (
        "settlement"
    )
    assert row_for(_row(remainder_kind="unresolved"))["remainder_kind"] == (
        "unresolved"
    )
    assert row_for(_row(remainder_kind=None))["remainder_kind"] is None
    trade_without_key = _row()
    trade_without_key.pop("remainder_kind")
    assert row_for(trade_without_key)["remainder_kind"] is None

    frame = script.trade_rows_frame([row_for(_row(remainder_kind="unresolved"))])
    assert frame.columns == list(script.TRADE_COLUMNS)
    assert frame.columns.index("remainder_kind") == (
        frame.columns.index("exit_kind") + 1
    )
    assert frame.schema["remainder_kind"] == pl.String
    assert frame["remainder_kind"].to_list() == ["unresolved"]


# ---------------------------------------------------------------------------
# ``--note-only``
# ---------------------------------------------------------------------------


def test_note_only_reproduces_the_note(script, spec, tmp_path: Path) -> None:
    output, _trades, note = _write_synthetic_run(script, spec, tmp_path / "run")
    before = note.read_bytes()

    assert (
        script.main(
            ["--note-only", "--output", str(output), "--note", str(note)]
        )
        == 0
    )
    assert note.read_bytes() == before


def test_note_only_fails_when_the_note_cannot_be_reproduced(
    script, spec, tmp_path: Path
) -> None:
    output, _trades, note = _write_synthetic_run(script, spec, tmp_path / "run")
    note.write_text("hand-edited\n", encoding="utf-8")
    assert (
        script.main(
            ["--note-only", "--output", str(output), "--note", str(note)]
        )
        == 2
    )


def test_note_only_rejects_a_wrong_artifact_digest(
    script, spec, tmp_path: Path
) -> None:
    output, _trades, note = _write_synthetic_run(script, spec, tmp_path / "run")
    artifact = json.loads(output.read_text(encoding="utf-8"))
    artifact["generated_from"]["registration_sha256"] = "sha256:" + "f" * 64
    output.write_text(json.dumps(artifact), encoding="utf-8")

    assert (
        script.main(
            ["--note-only", "--output", str(output), "--note", str(note)]
        )
        == 2
    )


def test_help_imports_without_touching_data(script) -> None:
    with pytest.raises(SystemExit) as error:
        script.main(["--help"])
    assert error.value.code == 0
