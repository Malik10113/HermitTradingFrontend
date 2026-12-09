"""Synthetic tests for the event-level hedging runner.

Every panel and tape frame is built here under ``tmp_path``; nothing reads the
real tape, the real panel or ``var/``.  The version cache is redirected so an
offline test can never touch the repository's state.  The cases pin the frozen
registration, the exclusion counts, the clustered bootstrap, the artifact
shape, determinism and the note's claim language.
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

SCRIPT_PATH = Path(config.ROOT) / "scripts" / "copy_trade_event_hedging.py"
REGISTRATION_PATH = (
    Path(config.ROOT)
    / "docs"
    / "copy_trade_event_hedging_preregistration_2026-12-09.json"
)
BANNED_NOTE_WORDS = re.compile(
    r"\b(profitable|edge|should trade)\b", re.IGNORECASE
)

WALLET = "0x" + "ab" * 20
MATCH = "epl-2026-01-01-ars-che"
HOME = "0x" + "01" * 20
AWAY = "0x" + "02" * 20
UNKNOWN = "0x" + "ff" * 20

PANEL_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.String,
    "condition_id": pl.String,
    "timestamp": pl.Int64,
    "markout_bp_5s": pl.Float64,
    "markout_bp_15s": pl.Float64,
    "markout_bp_30s": pl.Float64,
    "markout_bp_60s": pl.Float64,
    "markout_bp_300s": pl.Float64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "shares": pl.Float64,
    "cost_usd": pl.Float64,
    "token_symbol": pl.String,
    "exec_price": pl.Float64,
    "league": pl.String,
    "role": pl.String,
}
TAPE_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.String,
    "condition_id": pl.String,
    "match_key": pl.String,
    "leg": pl.String,
    "timestamp": pl.Int64,
    "log_index": pl.Int64,
    "tx_fingerprint": pl.String,
    "token_symbol": pl.String,
    "side": pl.String,
    "signed_tokens": pl.Float64,
    "exec_price": pl.Float64,
    "cost_usd": pl.Float64,
}


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "htf_event_hedging_runner", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    """Never let a test write the repository's version cache or ``var/``."""

    monkeypatch.setattr(
        config, "VAR_DIR", tmp_path / "isolated_var"
    )
    monkeypatch.setattr(
        config, "DATA_VERSIONS_PATH", tmp_path / "isolated_var" / "versions.json"
    )


def panel_row(
    *,
    wallet: str = WALLET,
    condition_id: str = HOME,
    timestamp: int = 1000,
    markout_30: float | None = 10.0,
    settlement: float | None = 1.0,
    settlement_known: bool = True,
    shares: float = 10.0,
    cost_usd: float = 5.0,
    token_symbol: str = "YES",
    exec_price: float = 0.5,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "timestamp": timestamp,
        "markout_bp_5s": 1.0,
        "markout_bp_15s": 2.0,
        "markout_bp_30s": markout_30,
        "markout_bp_60s": 3.0,
        "markout_bp_300s": 4.0,
        "token_settlement": settlement,
        "settlement_known": settlement_known,
        "shares": shares,
        "cost_usd": cost_usd,
        "token_symbol": token_symbol,
        "exec_price": exec_price,
        "league": "epl",
        "role": "signal",
    }


def tape_row(
    *,
    wallet: str = WALLET,
    condition_id: str = HOME,
    match_key: str = MATCH,
    leg: str = "home",
    timestamp: int = 900,
    log_index: int = 0,
    token_symbol: str = "YES",
    side: str = "BUY",
    signed_tokens: float | None = 10.0,
    exec_price: float = 0.5,
    cost_usd: float = 5.0,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "match_key": match_key,
        "leg": leg,
        "timestamp": timestamp,
        "log_index": log_index,
        "tx_fingerprint": f"0x{log_index:04x}",
        "token_symbol": token_symbol,
        "side": side,
        "signed_tokens": signed_tokens,
        "exec_price": exec_price,
        "cost_usd": cost_usd,
    }


def write_inputs(
    root: Path,
    panel_rows: list[dict[str, object]],
    tape_rows: list[dict[str, object]],
) -> tuple[Path, Path]:
    panel = root / "panel.parquet"
    events = root / "events.parquet"
    pl.DataFrame(panel_rows, schema=PANEL_SCHEMA, orient="row").write_parquet(panel)
    pl.DataFrame(tape_rows, schema=TAPE_SCHEMA, orient="row").write_parquet(events)
    return panel, events


def run_cli(
    script,
    root: Path,
    panel: Path,
    events: Path,
    *extra: str,
) -> tuple[int, Path, Path, Path]:
    out = root / "out.json"
    trades = root / "trades.parquet"
    note = root / "note.md"
    code = script.main(
        [
            "--registration",
            str(REGISTRATION_PATH),
            "--panel",
            str(panel),
            "--events",
            str(events),
            "--out",
            str(out),
            "--trades",
            str(trades),
            "--note",
            str(note),
            *extra,
        ]
    )
    return code, out, trades, note


def load_artifact(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_pinned_digest_rejects_a_mutated_registration(tmp_path, script):
    spec = json.loads(REGISTRATION_PATH.read_text(encoding="utf-8"))
    spec["objective"] = "a quietly reworded objective"
    mutated = tmp_path / "mutated_registration.json"
    mutated.write_text(json.dumps(spec), encoding="utf-8")

    out = tmp_path / "out.json"
    trades = tmp_path / "trades.parquet"
    note = tmp_path / "note.md"
    code = script.main(
        [
            "--registration",
            str(mutated),
            "--panel",
            str(tmp_path / "missing_panel.parquet"),
            "--events",
            str(tmp_path / "missing_events.parquet"),
            "--out",
            str(out),
            "--trades",
            str(trades),
            "--note",
            str(note),
        ]
    )

    assert code == 2
    assert not out.exists()
    assert not trades.exists()
    assert not note.exists()


def test_registration_field_checks_reject_bad_hedge_definition(
    tmp_path, script, capsys
):
    spec = json.loads(REGISTRATION_PATH.read_text(encoding="utf-8"))
    spec["hedge_definition"]["yes_legs_threshold"] = 3
    mutated = tmp_path / "threshold_registration.json"
    mutated.write_text(json.dumps(spec), encoding="utf-8")

    out = tmp_path / "out.json"
    trades = tmp_path / "trades.parquet"
    note = tmp_path / "note.md"
    code = script.main(
        [
            "--registration",
            str(mutated),
            "--panel",
            str(tmp_path / "missing_panel.parquet"),
            "--events",
            str(tmp_path / "missing_events.parquet"),
            "--out",
            str(out),
            "--trades",
            str(trades),
            "--note",
            str(note),
        ]
    )

    assert code == 2
    assert "yes_legs_threshold" in capsys.readouterr().err
    assert not out.exists()
    assert not trades.exists()
    assert not note.exists()


def test_dry_run_writes_no_files(tmp_path, script):
    panel, events = write_inputs(
        tmp_path,
        [panel_row()],
        [tape_row()],
    )

    code, out, trades, note = run_cli(
        script, tmp_path, panel, events, "--dry-run"
    )

    assert code == 0
    assert not out.exists()
    assert not trades.exists()
    assert not note.exists()
    assert not (tmp_path / "isolated_var").exists()


def hedge_inputs(tmp_path: Path) -> tuple[Path, Path]:
    return write_inputs(
        tmp_path,
        [
            panel_row(condition_id=HOME, timestamp=1000, markout_30=4.0),
            panel_row(condition_id=AWAY, timestamp=1000, markout_30=-2.0),
        ],
        [
            tape_row(condition_id=HOME, leg="home", timestamp=900),
            tape_row(
                condition_id=AWAY,
                leg="away",
                timestamp=950,
                log_index=1,
            ),
        ],
    )


def test_synthetic_end_to_end_and_deterministic(tmp_path, script):
    panel, events = hedge_inputs(tmp_path)

    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0
    assert out.exists() and trades.exists() and note.exists()

    artifact = load_artifact(out)
    assert artifact["schema"] == "copy_trade_event_hedging_v1"
    assert artifact["registration_digest"] == script.FROZEN_REGISTRATION_SHA256
    assert artifact["data_version"].startswith("sha256:")
    assert set(artifact["tables"]) == {
        "event_hedge_mix",
        "markout_by_event_hedge",
        "settlement_by_event_hedge",
    }

    mix = artifact["tables"]["event_hedge_mix"]
    assert mix["n_signals"] == 2
    assert mix["by_event_hedged"] == [
        {"event_hedged": False, "n": 0},
        {"event_hedged": True, "n": 2},
    ]
    assert mix["by_legs_held"][2] == {"legs_held": 2, "n": 2}

    markout = artifact["tables"]["markout_by_event_hedge"]
    hedged = [row for row in markout if row["event_hedged"]]
    assert hedged[0]["n"] == 2
    assert hedged[0]["mean_bp"] == pytest.approx(1.0)
    assert hedged[0]["insufficient_reason"] == "n_below_min_n"
    assert hedged[0]["ci_low_bp"] is None and hedged[0]["ci_high_bp"] is None

    settlement = {
        row["event_hedged"]: row
        for row in artifact["tables"]["settlement_by_event_hedge"]
    }
    assert settlement[True]["n_resolved"] == 2
    assert settlement[True]["total_pnl_usd"] == pytest.approx(10.0)
    assert settlement[True]["mean_pnl_usd"] == pytest.approx(5.0)

    trade_frame = pl.read_parquet(trades)
    assert trade_frame.height == 2
    assert trade_frame["event_hedged"].to_list() == [True, True]
    assert all(trade_frame["exclusion_reason"].is_null().to_list())

    first = (out.read_bytes(), trades.read_bytes(), note.read_bytes())
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0
    second = (out.read_bytes(), trades.read_bytes(), note.read_bytes())
    assert first == second


def test_own_fill_in_the_signal_second_is_not_excluded(tmp_path, script):
    panel, events = write_inputs(
        tmp_path,
        [panel_row(condition_id=HOME, timestamp=1000, markout_30=4.0)],
        [tape_row(condition_id=HOME, leg="home", timestamp=1000)],
    )

    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    missing = load_artifact(out)["missing_counts"]
    assert missing["same_second_tie"] == 0
    assert missing["event_rows_dropped"] == 0

    row = pl.read_parquet(trades).row(0, named=True)
    assert row["tied_events"] == 0
    assert row["exclusion_reason"] is None
    assert row["included_primary"] is True


def exclusion_inputs(tmp_path: Path) -> tuple[Path, Path]:
    conditions = ["0x" + f"{index:02x}" * 20 for index in range(1, 5)]
    matches = [f"epl-2026-01-0{index}-aa-bb" for index in range(1, 5)]
    panel_rows = [
        panel_row(condition_id=UNKNOWN, timestamp=1000, markout_30=10.0),
        panel_row(condition_id=conditions[0], timestamp=2000, markout_30=10.0),
        panel_row(condition_id=conditions[1], timestamp=3000, markout_30=None),
        panel_row(
            condition_id=conditions[2],
            timestamp=4000,
            markout_30=10.0,
            settlement=None,
            settlement_known=False,
        ),
    ]
    tape_rows = [
        tape_row(
            condition_id=conditions[0],
            match_key=matches[0],
            leg="home",
            timestamp=2000,
        ),
        # A second fill by the same wallet and match in the signal's second is
        # a genuine ambiguity; the signal's own fill above is not.
        tape_row(
            condition_id=conditions[0],
            match_key=matches[0],
            leg="home",
            timestamp=2000,
            log_index=1,
            signed_tokens=4.0,
            exec_price=0.6,
            cost_usd=2.4,
        ),
        # An unusable row: counted as a drop, never as an exclusion.
        tape_row(
            condition_id=conditions[0],
            match_key=matches[0],
            leg="home",
            timestamp=2500,
            log_index=2,
            exec_price=1.0,
        ),
        tape_row(
            condition_id=conditions[1],
            match_key=matches[1],
            leg="home",
            timestamp=2900,
        ),
        tape_row(
            condition_id=conditions[2],
            match_key=matches[2],
            leg="home",
            timestamp=3900,
        ),
    ]
    return write_inputs(tmp_path, panel_rows, tape_rows)


def test_exclusion_counts_increment_once(tmp_path, script):
    panel, events = exclusion_inputs(tmp_path)
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    missing = load_artifact(out)["missing_counts"]
    assert missing["unmapped_condition"] == 1
    assert missing["same_second_tie"] == 1
    assert missing["unreachable_mark"] == 1
    assert missing["unresolved_settlement"] == 1
    # The drop counter reports invalid tape rows, not the sum of exclusions.
    assert missing["invalid_price"] == 1
    assert missing["event_rows_dropped"] == 1
    assert missing["event_rows_dropped"] != (
        missing["unmapped_condition"]
        + missing["same_second_tie"]
        + missing["unreachable_mark"]
    )

    artifact = load_artifact(out)
    settlement = {
        row["event_hedged"]: row
        for row in artifact["tables"]["settlement_by_event_hedge"]
    }
    assert settlement[False]["n_unresolved"] == 1
    assert settlement[False]["n_resolved"] == 3
    assert settlement[False]["total_pnl_usd"] == pytest.approx(15.0)

    trade_frame = pl.read_parquet(trades).sort("signal_row")
    assert trade_frame["exclusion_reason"].to_list() == [
        "unmapped_condition",
        "same_second_tie",
        "unreachable_mark",
        None,
    ]
    # The unresolved row still has a real markout and is never zero-filled.
    unresolved = trade_frame.row(3, named=True)
    assert unresolved["included_primary"] is True
    assert unresolved["included_settlement"] is False
    assert unresolved["settlement_pnl_usd"] is None
    assert unresolved["markout_bp_30s"] == 10.0


def test_bootstrap_requires_n_and_clusters():
    script = _load_script()
    values = [float(index) for index in range(29)]
    clusters = [f"c{index % 5}" for index in range(29)]
    short = script.clustered_bootstrap(
        values, clusters, n_boot=50, seed=0, alpha=0.05
    )
    assert short["ci_low_bp"] is None and short["ci_high_bp"] is None
    assert short["insufficient_reason"] == "n_below_min_n"

    one_cluster = script.clustered_bootstrap(
        [float(index) for index in range(40)],
        ["only"] * 40,
        n_boot=50,
        seed=0,
        alpha=0.05,
    )
    assert one_cluster["ci_low_bp"] is None
    assert one_cluster["insufficient_reason"] == "fewer_than_two_clusters"

    values = [float(index % 7) for index in range(60)]
    clusters = [f"c{index % 3}" for index in range(60)]
    first = script.clustered_bootstrap(
        values, clusters, n_boot=200, seed=7, alpha=0.05
    )
    second = script.clustered_bootstrap(
        values, clusters, n_boot=200, seed=7, alpha=0.05
    )
    assert first == second
    assert first["ci_low_bp"] is not None and first["ci_high_bp"] is not None
    assert first["ci_low_bp"] <= first["ci_high_bp"]


def test_note_has_digest_and_no_claim_words(tmp_path, script):
    panel, events = hedge_inputs(tmp_path)
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    text = note.read_text(encoding="utf-8")
    assert script.FROZEN_REGISTRATION_SHA256 in text
    assert "sha256:323c5964cd9f05ab35c7e926a0487b1231943c5bcb208502ae4a27edc0cdcdcf" in text
    assert not BANNED_NOTE_WORDS.search(text)
    assert "Event hedged" in text
