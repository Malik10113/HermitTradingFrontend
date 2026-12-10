"""Synthetic tests for the event-level hedging runner (v3 registration).

Every panel and tape frame is built here under ``tmp_path``; nothing reads the
real tape, the real panel or ``var/``.  The version cache is redirected so an
offline test can never touch the repository's state.  The cases pin the frozen
v3 registration, the Cohort B removal, the eligibility scopes, the
match-key-clustered contrast, the artifact shape, determinism and the note's
claim language.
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
from backend.data.copy_trade.model import COHORT_B_WALLETS

SCRIPT_PATH = Path(config.ROOT) / "scripts" / "copy_trade_event_hedging.py"
REGISTRATION_PATH = (
    Path(config.ROOT)
    / "docs"
    / "copy_trade_event_hedging_preregistration_v3_2026-12-10.json"
)
FROZEN_DIGEST = (
    "sha256:2ba12c8febc957504d083f5bb7d6479d4acf271b769853a82c092de79f8c3822"
)
BANNED_NOTE_WORDS = re.compile(
    r"\b(profitable|edge|should trade|single-leg)\b", re.IGNORECASE
)

WALLET = "0x" + "ab" * 20
COHORT_B_WALLET = COHORT_B_WALLETS[0]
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
    "tx_fingerprint": pl.UInt64,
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
    wallet: str | None = WALLET,
    condition_id: str = HOME,
    timestamp: int | None = 1000,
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
        "tx_fingerprint": log_index,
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


# ---------------------------------------------------------------------------
# Registration gate
# ---------------------------------------------------------------------------


def test_frozen_digest_rejects_a_mutated_registration(
    tmp_path, script, capsys
):
    spec = json.loads(REGISTRATION_PATH.read_text(encoding="utf-8"))
    spec["objective"] = "a quietly reworded objective"
    mutated = tmp_path / "mutated_registration.json"
    mutated.write_text(json.dumps(spec), encoding="utf-8")

    # A valid tiny panel and tape: the only reason the run can fail is the
    # digest gate, not a missing input or a schema error.
    panel, events = write_inputs(tmp_path, [panel_row()], [tape_row()])
    code = script.main(
        [
            "--registration",
            str(mutated),
            "--panel",
            str(panel),
            "--events",
            str(events),
            "--out",
            str(tmp_path / "out.json"),
            "--trades",
            str(tmp_path / "trades.parquet"),
            "--note",
            str(tmp_path / "note.md"),
        ]
    )

    stderr = capsys.readouterr().err
    assert code == 2
    assert "registration hash mismatch" in stderr
    assert "cannot read registration" not in stderr
    assert not (tmp_path / "out.json").exists()
    assert not (tmp_path / "trades.parquet").exists()
    assert not (tmp_path / "note.md").exists()


def test_registration_field_checks_reject_bad_hedge_definition(
    tmp_path, script, capsys
):
    spec = json.loads(REGISTRATION_PATH.read_text(encoding="utf-8"))
    spec["hedge_definition"]["yes_legs_threshold"] = 3
    mutated = tmp_path / "threshold_registration.json"
    mutated.write_text(json.dumps(spec), encoding="utf-8")

    panel, events = write_inputs(tmp_path, [panel_row()], [tape_row()])
    out = tmp_path / "out.json"
    trades = tmp_path / "trades.parquet"
    note = tmp_path / "note.md"
    code = script.main(
        [
            "--registration",
            str(mutated),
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
        ]
    )

    assert code == 2
    assert "yes_legs_threshold" in capsys.readouterr().err
    assert not out.exists()
    assert not trades.exists()
    assert not note.exists()


def test_cli_has_no_estimation_overrides(script):
    for flag in ("--bootstrap", "--seed", "--alpha"):
        with pytest.raises(SystemExit):
            script.main([flag, "1"])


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


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------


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
    assert artifact["schema"] == "copy_trade_event_hedging_v3"
    assert artifact["registration_digest"] == script.FROZEN_REGISTRATION_SHA256
    assert artifact["registration_digest"] == FROZEN_DIGEST
    assert artifact["data_version"].startswith("sha256:")
    assert set(artifact) >= {
        "schema",
        "registration_digest",
        "data_version",
        "git_sha",
        "inputs",
        "estimation",
        "tables",
        "missing_counts",
        "data_quality",
        "claims",
    }
    assert set(artifact["tables"]) == {
        "event_hedge_mix",
        "markout_by_event_hedge",
        "markout_difference",
        "settlement_by_event_hedge",
    }
    assert artifact["estimation"] == {
        "n_boot": 1000,
        "seed": 0,
        "alpha": 0.05,
        "cluster": "match_key",
        "interval": "percentile",
        "interval_role": "descriptive",
        "min_n": 30,
        "min_clusters": 2,
    }
    assert artifact["claims"] == {
        "profitability_claim": False,
        "significance_claim": False,
        "ml_model": False,
        "diagnostic_only": True,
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
    assert hedged[0]["insufficient_reason"] == "below_min_n_or_min_clusters"
    assert hedged[0]["cluster"] == "match_key"
    assert hedged[0]["ci_low_bp"] is None and hedged[0]["ci_high_bp"] is None

    difference = artifact["tables"]["markout_difference"][0]
    assert difference["cluster"] == "match_key"
    assert difference["comparator"] == "not event-hedged"
    assert difference["hedged_n"] == 2
    assert difference["not_hedged_n"] == 0
    assert difference["ci_low_bp"] is None and difference["ci_high_bp"] is None
    assert difference["insufficient_reason"] == "below_min_n_or_min_clusters"
    assert difference["min_n"] == 30 and difference["min_clusters"] == 2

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
    assert trade_frame["book_eligible"].to_list() == [True, True]
    assert all(trade_frame["exclusion_reason"].is_null().to_list())

    first = (out.read_bytes(), trades.read_bytes(), note.read_bytes())
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0
    second = (out.read_bytes(), trades.read_bytes(), note.read_bytes())
    assert first == second


def test_own_fill_in_the_signal_second_is_not_a_tie(tmp_path, script):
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
    # The only tape fill is the signal's own, so there is no strictly-before
    # evidence: the row is a zero-evidence exclusion, never an unhedged score.
    assert missing["no_pre_signal_events"] == 1

    row = pl.read_parquet(trades).row(0, named=True)
    assert row["tied_events"] == 0
    assert row["exclusion_reason"] == "no_pre_signal_events"
    assert row["book_eligible"] is False
    assert row["included_primary"] is False


# ---------------------------------------------------------------------------
# Exclusions, Cohort B and eligibility scopes
# ---------------------------------------------------------------------------


def exclusion_inputs(tmp_path: Path) -> tuple[Path, Path]:
    conditions = [f"0x{index:02x}" + "11" * 19 for index in range(1, 8)]
    matches = [f"epl-2026-01-0{index}-aa-bb" for index in range(1, 8)]
    panel_rows = [
        # 0: unmapped condition.
        panel_row(condition_id=UNKNOWN, timestamp=1000, markout_30=10.0),
        # 1: a second same-second fill makes a tie.
        panel_row(condition_id=conditions[0], timestamp=2000, markout_30=10.0),
        # 2: mapped, but the only fill is its own at the signal second.
        panel_row(condition_id=conditions[1], timestamp=3000, markout_30=10.0),
        # 3: book-eligible, unreachable markout, known settlement.
        panel_row(condition_id=conditions[2], timestamp=4000, markout_30=None),
        # 4: clean resolved signal.
        panel_row(condition_id=conditions[3], timestamp=5000, markout_30=10.0),
        # 5: null wallet: invalid signal row, never scored.
        panel_row(
            wallet=None,
            condition_id=conditions[4],
            timestamp=6000,
            markout_30=10.0,
        ),
        # 6: Cohort B wallet, removed before any roll-up.
        panel_row(
            wallet=COHORT_B_WALLET,
            condition_id=conditions[5],
            timestamp=7000,
            markout_30=10.0,
        ),
        # 7: book-eligible, unresolved settlement.
        panel_row(
            condition_id=conditions[6],
            timestamp=8000,
            markout_30=10.0,
            settlement=None,
            settlement_known=False,
        ),
    ]
    tape_rows = [
        # OWN fill for row 1.
        tape_row(
            condition_id=conditions[0],
            match_key=matches[0],
            leg="home",
            timestamp=2000,
        ),
        # A genuine same-second ambiguity for row 1.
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
        # OWN fill for row 2, nothing before it.
        tape_row(
            condition_id=conditions[1],
            match_key=matches[1],
            leg="home",
            timestamp=3000,
        ),
        # Pre-signal fills for the book-eligible rows.
        tape_row(
            condition_id=conditions[2],
            match_key=matches[2],
            leg="home",
            timestamp=3900,
        ),
        tape_row(
            condition_id=conditions[3],
            match_key=matches[3],
            leg="home",
            timestamp=4900,
        ),
        tape_row(
            condition_id=conditions[4],
            match_key=matches[4],
            leg="home",
            timestamp=5900,
        ),
        tape_row(
            wallet=COHORT_B_WALLET,
            condition_id=conditions[5],
            match_key=matches[5],
            leg="home",
            timestamp=6900,
        ),
        tape_row(
            condition_id=conditions[6],
            match_key=matches[6],
            leg="home",
            timestamp=7900,
        ),
    ]
    return write_inputs(tmp_path, panel_rows, tape_rows)


def test_exclusion_counts_and_scopes(tmp_path, script):
    panel, events = exclusion_inputs(tmp_path)
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    artifact = load_artifact(out)
    missing = artifact["missing_counts"]
    assert missing["unmapped_condition"] == 1
    assert missing["same_second_tie"] == 1
    assert missing["no_pre_signal_events"] == 1  # the own-fill-only row
    assert missing["invalid_signal_row"] == 1
    assert missing["cohort_b"] == 1
    assert missing["unreachable_mark"] == 1
    assert missing["unresolved_settlement"] == 1
    assert missing["invalid_price"] == 0
    assert missing["event_rows_dropped"] == 0

    quality = artifact["data_quality"]
    assert quality["panel_rows"] == 8
    assert quality["cohort_b_excluded"] == 1
    assert quality["invalid_signals"] == 1
    assert quality["mapped_signals"] == 6
    assert quality["tape_rows"] == 7
    assert quality["event_rows_kept"] == 7
    assert quality["book_eligible"] == 3  # rows 3, 4 and 7
    assert quality["primary_n"] == 2  # row 3 has no reachable markout
    assert quality["settlement_n"] == 2  # rows 3 and 4

    # Mix describes the book-eligible population only.
    mix = artifact["tables"]["event_hedge_mix"]
    assert mix["n_signals"] == 3
    assert sum(row["n"] for row in mix["by_event_hedged"]) == 3

    # Settlement excludes the unreachable-mark row's markout but keeps its PnL,
    # and counts the unresolved row without inventing a value.
    settlement = {
        row["event_hedged"]: row
        for row in artifact["tables"]["settlement_by_event_hedge"]
    }
    assert settlement[False]["n"] == 3
    assert settlement[False]["n_resolved"] == 2
    assert settlement[False]["n_unresolved"] == 1
    assert settlement[False]["total_pnl_usd"] == pytest.approx(10.0)

    trade_frame = pl.read_parquet(trades).sort("signal_row")
    assert trade_frame.height == 7  # the Cohort B row never enters
    assert trade_frame["signal_row"].to_list() == [0, 1, 2, 3, 4, 5, 7]
    assert trade_frame["exclusion_reason"].to_list() == [
        "unmapped_condition",
        "same_second_tie",
        "no_pre_signal_events",
        None,
        None,
        "invalid_signal_row",
        None,
    ]
    assert trade_frame["book_eligible"].to_list() == [
        False,
        False,
        False,
        True,
        True,
        False,
        True,
    ]
    unresolved = trade_frame.row(6, named=True)
    assert unresolved["included_primary"] is True
    assert unresolved["included_settlement"] is False
    assert unresolved["settlement_pnl_usd"] is None
    assert unresolved["markout_bp_30s"] == 10.0


def test_cohort_b_wallet_events_never_enter_a_book(tmp_path, script):
    panel, events = write_inputs(
        tmp_path,
        [panel_row(wallet=COHORT_B_WALLET, condition_id=HOME, timestamp=1000)],
        [
            tape_row(wallet=COHORT_B_WALLET, condition_id=HOME, timestamp=900),
            tape_row(
                wallet=COHORT_B_WALLET,
                condition_id=AWAY,
                leg="away",
                timestamp=950,
                log_index=1,
            ),
        ],
    )

    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    artifact = load_artifact(out)
    assert artifact["missing_counts"]["cohort_b"] == 1
    assert artifact["data_quality"]["cohort_b_excluded"] == 1
    assert artifact["data_quality"]["panel_rows"] == 1
    assert artifact["data_quality"]["book_eligible"] == 0
    assert artifact["tables"]["event_hedge_mix"]["n_signals"] == 0
    assert pl.read_parquet(trades).height == 0


def test_invalid_signals_are_counted_not_scored(tmp_path, script):
    panel, events = write_inputs(
        tmp_path,
        [
            panel_row(condition_id=HOME, timestamp=None),
            panel_row(wallet=None, condition_id=HOME, timestamp=1000),
        ],
        [tape_row(condition_id=HOME, timestamp=900)],
    )

    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    artifact = load_artifact(out)
    assert artifact["missing_counts"]["invalid_signal_row"] == 2
    assert artifact["missing_counts"]["same_second_tie"] == 0
    assert artifact["data_quality"]["invalid_signals"] == 2
    assert artifact["data_quality"]["book_eligible"] == 0
    frame = pl.read_parquet(trades)
    assert frame["exclusion_reason"].to_list() == ["invalid_signal_row"] * 2
    assert frame["book_eligible"].to_list() == [False, False]


def test_unresolvable_own_shares_are_invalid_signal_rows(tmp_path, script):
    """A signal with null or non-finite own shares is counted, never settled."""

    panel, events = write_inputs(
        tmp_path,
        [
            panel_row(condition_id=HOME, timestamp=1000, shares=None),
            panel_row(condition_id=HOME, timestamp=1001, shares=float("inf")),
            panel_row(condition_id=HOME, timestamp=1002),
        ],
        [tape_row(condition_id=HOME, timestamp=900)],
    )

    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    artifact = load_artifact(out)
    missing = artifact["missing_counts"]
    assert missing["invalid_signal_row"] == 2
    assert missing["unresolved_settlement"] == 0
    assert artifact["data_quality"]["invalid_signals"] == 2
    assert artifact["data_quality"]["book_eligible"] == 1
    assert artifact["data_quality"]["settlement_n"] == 1

    frame = pl.read_parquet(trades).sort("signal_row")
    assert frame["exclusion_reason"].to_list() == [
        "invalid_signal_row",
        "invalid_signal_row",
        None,
    ]
    assert frame["book_eligible"].to_list() == [False, False, True]


# ---------------------------------------------------------------------------
# The registered contrast
# ---------------------------------------------------------------------------


def _clustered_panel(
    tmp_path: Path, *, per_cluster: int = 15
) -> tuple[Path, Path]:
    hedged_matches = ["epl-2026-02-01-aa-bb", "epl-2026-02-02-cc-dd"]
    control_matches = ["epl-2026-03-01-ee-ff", "epl-2026-03-02-gg-hh"]
    panel_rows: list[dict[str, object]] = []
    tape_rows: list[dict[str, object]] = []
    index = 0
    for cluster_index, match_key in enumerate(hedged_matches):
        home = f"0x{cluster_index:02x}" + "aa" * 19
        away = f"0x{cluster_index:02x}" + "bb" * 19
        tape_rows.append(
            tape_row(
                condition_id=home,
                match_key=match_key,
                leg="home",
                timestamp=500,
                log_index=0,
            )
        )
        tape_rows.append(
            tape_row(
                condition_id=away,
                match_key=match_key,
                leg="away",
                timestamp=500,
                log_index=1,
            )
        )
        for step in range(per_cluster):
            index += 1
            panel_rows.append(
                panel_row(
                    condition_id=home,
                    timestamp=1000 + step,
                    markout_30=10.0,
                )
            )
    for cluster_index, match_key in enumerate(control_matches):
        home = f"0x{cluster_index + 2:02x}" + "cc" * 19
        tape_rows.append(
            tape_row(
                condition_id=home,
                match_key=match_key,
                leg="home",
                timestamp=500,
                log_index=0,
            )
        )
        for step in range(per_cluster):
            index += 1
            panel_rows.append(
                panel_row(
                    condition_id=home,
                    timestamp=1000 + step,
                    markout_30=0.0,
                )
            )
    return write_inputs(tmp_path, panel_rows, tape_rows)


def test_markout_difference_is_match_key_clustered(tmp_path, script):
    panel, events = _clustered_panel(tmp_path)
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    difference = load_artifact(out)["tables"]["markout_difference"][0]
    assert difference["cluster"] == "match_key"
    assert difference["interval"] == "percentile"
    assert difference["hedged_n"] == 30
    assert difference["not_hedged_n"] == 30
    assert difference["clusters_hedged"] == 2
    assert difference["clusters_not_hedged"] == 2
    assert difference["insufficient_reason"] is None
    assert difference["difference_bp"] == pytest.approx(10.0)
    assert difference["hedged_mean_bp"] == pytest.approx(10.0)
    assert difference["not_hedged_mean_bp"] == pytest.approx(0.0)
    assert difference["ci_low_bp"] is not None
    assert difference["ci_high_bp"] is not None
    assert difference["ci_low_bp"] <= difference["ci_high_bp"]
    assert difference["n_boot"] == 1000 and difference["seed"] == 0

    first = (out.read_bytes(), trades.read_bytes(), note.read_bytes())
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0
    assert first == (out.read_bytes(), trades.read_bytes(), note.read_bytes())


def test_bootstrap_requires_n_and_clusters(script):
    values = [float(index) for index in range(29)]
    clusters = [f"c{index % 5}" for index in range(29)]
    short = script.clustered_bootstrap(
        values,
        clusters,
        n_boot=50,
        seed=0,
        alpha=0.05,
        min_n=30,
        min_clusters=2,
    )
    assert short["ci_low_bp"] is None and short["ci_high_bp"] is None
    assert short["insufficient_reason"] == "below_min_n_or_min_clusters"

    one_cluster = script.clustered_bootstrap(
        [float(index) for index in range(40)],
        ["only"] * 40,
        n_boot=50,
        seed=0,
        alpha=0.05,
        min_n=30,
        min_clusters=2,
    )
    assert one_cluster["ci_low_bp"] is None
    assert one_cluster["insufficient_reason"] == "below_min_n_or_min_clusters"

    with pytest.raises(ValueError, match="one cluster per value"):
        script.clustered_bootstrap(
            [1.0, 2.0],
            ["only"],
            n_boot=10,
            seed=0,
            alpha=0.05,
            min_n=1,
            min_clusters=1,
        )

    values = [float(index % 7) for index in range(60)]
    clusters = [f"c{index % 3}" for index in range(60)]
    first = script.clustered_bootstrap(
        values,
        clusters,
        n_boot=200,
        seed=7,
        alpha=0.05,
        min_n=30,
        min_clusters=2,
    )
    second = script.clustered_bootstrap(
        values,
        clusters,
        n_boot=200,
        seed=7,
        alpha=0.05,
        min_n=30,
        min_clusters=2,
    )
    assert first == second
    assert first["ci_low_bp"] is not None and first["ci_high_bp"] is not None
    assert first["ci_low_bp"] <= first["ci_high_bp"]


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def test_note_has_digest_and_no_claim_words(tmp_path, script):
    panel, events = hedge_inputs(tmp_path)
    code, out, trades, note = run_cli(script, tmp_path, panel, events)
    assert code == 0

    text = note.read_text(encoding="utf-8")
    lowered = " ".join(text.lower().split())
    assert script.FROZEN_REGISTRATION_SHA256 in text
    assert FROZEN_DIGEST in text
    assert not BANNED_NOTE_WORDS.search(text)
    assert "Event hedged" in text
    assert "not event-hedged" in text
    assert "single-leg" not in lowered
    assert "signals with another same-second fill are excluded" in lowered
    assert "signals with no pre-signal fill are excluded" in lowered
