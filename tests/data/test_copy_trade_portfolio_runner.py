"""Offline tests for the portfolio-reporting runner.

Synthetic trades and an injected cohort result only: no real tape, no ``var/``
read, no network, no wall clock.  The runner's simulation seam is monkeypatched,
so the fast suite never runs ``sltp.simulate`` over the real signal universe.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import portfolio
from tests.data._helpers import load_script as _load_script

FORBIDDEN_NOTE_WORDS = ("profit", "edge", "works")
HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
T_JAN1_0000 = 1767225600
T_JAN1_0030 = 1767227400
T_JAN1_0100 = 1767229200
T_JAN1_0130 = 1767231000
T_JAN3_0000 = 1767398400
BASE = 100_000.0
FACTOR_VERSION = "sha256:" + "ab" * 32
FROZEN_MEMBERSHIP_VERSION = (
    "sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a"
)
STALE_VERSION = "sha256:" + "cd" * 32
VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest"


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_portfolio")


@pytest.fixture(autouse=True)
def _clean_pytest_outputs():
    """Keep every generated test artifact under var/ and remove it after."""

    yield
    shutil.rmtree(PYTEST_OUTPUT, ignore_errors=True)


def _out_dir(path: Path) -> Path:
    digest = hashlib.sha1(str(path).encode()).hexdigest()[:12]
    out = PYTEST_OUTPUT / digest
    out.mkdir(parents=True, exist_ok=True)
    return out


def _membership(out: Path, version: str = FROZEN_MEMBERSHIP_VERSION) -> Path:
    path = out / "membership.json"
    path.write_text(
        json.dumps(
            {"schema": "walkforward_consistency_v1", "data_version": version}
        ),
        encoding="utf-8",
    )
    return path


def _cohort(cohort_id: str) -> SimpleNamespace:
    return SimpleNamespace(cohort_id=cohort_id)


def _cell_rows(cohort_id: str, sizing_mode: str) -> list[dict]:
    """Three synthetic trades: +200, unresolved 0, +50; -100 in between.

    ``fixed_fraction`` halves every notional so the two cells differ.
    """

    scale = 1.0 if sizing_mode == "fixed_stake" else 0.5
    common = {
        "cohort": cohort_id,
        "sizing_mode": sizing_mode,
        "remainder_kind": None,
    }
    return [
        {
            **common,
            "trade_index": 0,
            "wallet": "0x" + "11" * 20,
            "token_id": 7,
            "condition_code": 3,
            "entry_ts": T_JAN1_0000,
            "exit_ts": T_JAN1_0100,
            "entry_cost_usd": 1_000.0 * scale,
            "realized_net_usd": 200.0 * scale,
            "exit_kind": "wallet_sell",
            "holding_seconds": T_JAN1_0100 - T_JAN1_0000,
        },
        {
            **common,
            "trade_index": 1,
            "wallet": "0x" + "22" * 20,
            "token_id": 8,
            "condition_code": 4,
            "entry_ts": T_JAN1_0030,
            "exit_ts": T_JAN3_0000,
            "entry_cost_usd": 2_000.0 * scale,
            "realized_net_usd": -100.0 * scale,
            "exit_kind": "settlement",
            "holding_seconds": T_JAN3_0000 - T_JAN1_0030,
        },
        {
            **common,
            "trade_index": 2,
            "wallet": "0x" + "33" * 20,
            "token_id": 9,
            "condition_code": 5,
            "entry_ts": T_JAN1_0130,
            "exit_ts": T_JAN3_0000,
            "entry_cost_usd": 1_500.0 * scale,
            "realized_net_usd": 50.0 * scale,
            "exit_kind": "wallet_sell",
            "holding_seconds": T_JAN3_0000 - T_JAN1_0130,
        },
    ]


@pytest.fixture
def fake_matrix(monkeypatch, script):
    """Replace the data loader and the simulation with fixed synthetic rows."""

    def fake_prepare(*, event_frame, membership):
        return {"A": _cohort("A"), "B": _cohort("B")}, {}

    def fake_cell(cohort, sizing_mode, *, delay_s, sizing):
        assert delay_s == 30
        # The runner hands every cell the loaded registration, caps included.
        assert sizing["caps"]["max_position_fraction"] == 0.05
        assert sizing["caps"]["token_usd"] == 5_000.0
        return _cell_rows(cohort.cohort_id, sizing_mode)

    monkeypatch.setattr(script, "prepare_cohorts", fake_prepare)
    monkeypatch.setattr(script, "cell_trades", fake_cell)
    # Provenance is injected: the unit suite never hashes the sibling data.
    monkeypatch.setattr(script, "factor_data_version", lambda: FACTOR_VERSION)
    monkeypatch.setattr(script, "code_version", lambda: "test-code-version")
    return script


def _paths(
    path: Path, *, membership_version: str = FROZEN_MEMBERSHIP_VERSION
) -> list[str]:
    out = _out_dir(path)
    return [
        "--output",
        str(out / "portfolio.json"),
        "--trades-output",
        str(out / "trades.parquet"),
        "--note",
        str(out / "note.md"),
        "--membership",
        str(_membership(out, membership_version)),
    ]


def _run(
    script,
    path: Path,
    extra: list[str] | None = None,
    *,
    membership_version: str = FROZEN_MEMBERSHIP_VERSION,
) -> int:
    return script.main(_paths(path, membership_version=membership_version) + list(extra or []))


def _artifact(path: Path) -> dict:
    return json.loads((_out_dir(path) / "portfolio.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# CLI and registration
# ---------------------------------------------------------------------------


def test_help_exits_zero_without_reading_data(script, monkeypatch, capsys):
    def boom(**kwargs):  # pragma: no cover - must never run
        raise AssertionError("--help read data")

    monkeypatch.setattr(script, "prepare_cohorts", boom)
    monkeypatch.setattr(script, "cell_trades", boom)
    with pytest.raises(SystemExit) as excinfo:
        script.main(["--help"])
    assert excinfo.value.code == 0
    assert "copy-trade matrix" in capsys.readouterr().out


def test_registration_loads_the_frozen_hash(script):
    spec, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    assert spec["matrix"]["delay_seconds"] == 30


def test_registration_hash_mismatch_exits_nonzero(
    script, monkeypatch, tmp_path, capsys
):
    spec = json.loads(script.DEFAULT_REGISTRATION.read_text(encoding="utf-8"))
    spec["capital"]["base_usd"] = 50_000.0
    altered = tmp_path / "altered_registration.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(script, "DEFAULT_REGISTRATION", altered)

    code = _run(script, tmp_path)
    assert code == 2
    captured = capsys.readouterr()
    assert str(altered) in captured.err
    assert "hash mismatch" in captured.err


# ---------------------------------------------------------------------------
# Artifact shape
# ---------------------------------------------------------------------------


def test_artifact_shape_and_matrix(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    artifact = _artifact(tmp_path)
    assert set(artifact) == {
        "schema",
        "registration_sha256",
        "generated_from",
        "capital",
        "matrix",
        "cells",
        "fees",
    }
    assert artifact["schema"] == "copy_trade_portfolio_v1"
    assert artifact["registration_sha256"] == fake_matrix.FROZEN_REGISTRATION_SHA256
    generated = artifact["generated_from"]
    assert set(generated) == {
        "code_version",
        "factor_data_version",
        "event_frame_path",
        "membership_path",
        "membership_data_version",
        "membership_expected_data_version",
        "membership_sha256",
        "membership_stale",
        "registration_sha256",
        "sizing",
        "sizing_registration_sha256",
    }
    assert generated["code_version"] == "test-code-version"
    assert generated["factor_data_version"] == FACTOR_VERSION
    assert generated["registration_sha256"] == fake_matrix.FROZEN_REGISTRATION_SHA256
    assert generated["event_frame_path"].endswith("trader_tape_events.parquet")
    assert generated["membership_path"].endswith("membership.json")
    assert generated["membership_data_version"] == FROZEN_MEMBERSHIP_VERSION
    assert (
        generated["membership_expected_data_version"] == FROZEN_MEMBERSHIP_VERSION
    )
    assert HASH_TOKEN.fullmatch(generated["membership_sha256"])
    assert generated["membership_stale"] is False
    # The frozen panel version is a different namespace from the factor inputs;
    # their inequality is expected and is never treated as staleness.
    assert generated["factor_data_version"] != generated["membership_data_version"]
    assert generated["sizing"] == {
        "fixed_stake_usd": 1_000.0,
        "fraction": 0.01,
        "risk_fraction": 0.005,
        "fill_model": "wallet_only",
        "caps": {
            "max_position_fraction": 0.05,
            "signal_notional_fraction": 0.05,
            "token_usd": 5_000.0,
            "market_usd": 10_000.0,
            "total_open_cost_usd": 50_000.0,
            "max_concurrent_positions": 100,
        },
        "bankroll": {"base_usd": 100_000.0},
    }
    assert HASH_TOKEN.fullmatch(generated["sizing_registration_sha256"])
    assert artifact["capital"] == {
        "base_usd": BASE,
        "basis": "closed_trade_realized_net_pnl_only",
        "open_positions_marked": False,
    }
    assert artifact["matrix"] == {
        "delay_seconds": 30,
        "profile": "frictionless",
        "exit_policy": "first_sell",
    }
    assert artifact["fees"] == "null_not_available"
    keys = [(cell["cohort"], cell["sizing_mode"]) for cell in artifact["cells"]]
    assert keys == [
        ("A", "fixed_stake"),
        ("A", "fixed_fraction"),
        ("A", "risk_to_stop"),
        ("B", "fixed_stake"),
        ("B", "fixed_fraction"),
        ("B", "risk_to_stop"),
    ]


def test_evaluable_cell_metrics(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    cell = _artifact(tmp_path)["cells"][0]
    assert cell["status"] == "ok"
    assert cell["reason"] is None
    summary = cell["summary"]
    assert summary["n_trades"] == 3
    assert summary["n_unresolved"] == 0
    assert summary["final_equity_usd"] == BASE + 150.0
    assert summary["total_return_pct"] == pytest.approx(0.15)
    assert summary["peak_open_positions"] == 2
    assert summary["n_daily_rows"] == 2
    assert summary["max_drawdown_usd"] == pytest.approx(50.0)
    assert cell["equity_curve"][-1]["equity_usd"] == BASE + 150.0
    # The 3_500 entry-only tick, not an exit row, is the true peak. The
    # artifact rounds floats to six decimals.
    assert summary["peak_utilization"] == pytest.approx(
        3500.0 / (BASE + 200.0), abs=1e-6
    )
    assert summary["intervals_skipped_nonpositive_equity"] == 0


def test_risk_to_stop_is_not_applicable_without_metrics(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    cells = [
        cell
        for cell in _artifact(tmp_path)["cells"]
        if cell["sizing_mode"] == "risk_to_stop"
    ]
    assert len(cells) == 2
    for cell in cells:
        assert cell["status"] == "not_applicable"
        assert cell["reason"] == "no_stop_in_exit_policy"
        assert cell["summary"] is None
        assert cell["daily_returns"] is None
        assert cell["equity_curve"] is None
        assert cell["drawdown"] is None
        assert cell["utilisation"] is None
        assert cell["concurrency"] is None


def test_cell_trades_rejects_risk_to_stop(script):
    with pytest.raises(script.RunnerError):
        script.cell_trades(_cohort("A"), "risk_to_stop", delay_s=30)


def test_selection_narrows_the_matrix(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path, ["--cohort", "B", "--sizing", "fixed_stake"]) == 0
    artifact = _artifact(tmp_path)
    assert [(cell["cohort"], cell["sizing_mode"]) for cell in artifact["cells"]] == [
        ("B", "fixed_stake")
    ]


def test_sizing_choice_accepts_risk_to_stop_as_not_applicable(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path, ["--sizing", "risk_to_stop"]) == 0
    artifact = _artifact(tmp_path)
    assert [(cell["cohort"], cell["sizing_mode"]) for cell in artifact["cells"]] == [
        ("A", "risk_to_stop"),
        ("B", "risk_to_stop"),
    ]
    for cell in artifact["cells"]:
        assert cell["status"] == "not_applicable"
        assert cell["reason"] == "no_stop_in_exit_policy"


def test_stale_membership_fails_closed_without_the_flag(fake_matrix, tmp_path, capsys):
    code = _run(fake_matrix, tmp_path, membership_version=STALE_VERSION)

    assert code == 2
    captured = capsys.readouterr()
    assert STALE_VERSION in captured.err
    assert FROZEN_MEMBERSHIP_VERSION in captured.err
    assert "Stage 1 feasibility registration" in captured.err
    assert "--allow-stale-membership" in captured.err
    out = _out_dir(tmp_path)
    assert not (out / "portfolio.json").exists()
    assert not (out / "trades.parquet").exists()
    assert not (out / "note.md").exists()


def test_frozen_membership_pin_matches_the_stage1_registration(script):
    stage1_path = (
        Path(config.ROOT)
        / "docs"
        / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
    )
    stage1 = json.loads(stage1_path.read_text(encoding="utf-8"))
    assert (
        stage1["data"]["membership_artifact_data_version"]
        == script.FROZEN_MEMBERSHIP_DATA_VERSION
        == FROZEN_MEMBERSHIP_VERSION
    )


def test_stale_membership_is_recorded_and_flagged_when_allowed(
    fake_matrix, tmp_path
):
    assert (
        _run(
            fake_matrix,
            tmp_path,
            ["--allow-stale-membership"],
            membership_version=STALE_VERSION,
        )
        == 0
    )
    artifact = _artifact(tmp_path)
    generated = artifact["generated_from"]
    assert generated["membership_data_version"] == STALE_VERSION
    assert (
        generated["membership_expected_data_version"] == FROZEN_MEMBERSHIP_VERSION
    )
    assert generated["membership_stale"] is True
    note = (_out_dir(tmp_path) / "note.md").read_text(encoding="utf-8")
    assert "Membership equals the frozen Stage 1 artifact: **no**" in note
    assert "membership_stale" in note


def test_output_outside_var_is_rejected_before_any_write(
    fake_matrix, tmp_path, monkeypatch, capsys
):
    def boom(**kwargs):  # pragma: no cover - must never run
        raise AssertionError("rejected output path still read data")

    monkeypatch.setattr(fake_matrix, "prepare_cohorts", boom)
    outside = tmp_path / "portfolio.json"
    code = fake_matrix.main(
        [
            "--output",
            str(outside),
            "--trades-output",
            str(_out_dir(tmp_path) / "trades.parquet"),
            "--note",
            str(_out_dir(tmp_path) / "note.md"),
        ]
    )
    assert code == 2
    assert "outside" in capsys.readouterr().err
    assert not outside.exists()


def test_base_usd_default_matches_the_registration(fake_matrix, tmp_path):
    spec = json.loads(
        fake_matrix.DEFAULT_REGISTRATION.read_text(encoding="utf-8")
    )
    default = inspect.signature(portfolio.summarise_portfolio).parameters[
        "base_usd"
    ].default
    assert default == spec["capital"]["base_usd"] == BASE

    assert _run(fake_matrix, tmp_path) == 0
    assert _artifact(tmp_path)["capital"]["base_usd"] == BASE
    assert _artifact(tmp_path)["cells"][0]["summary"]["base_usd"] == BASE


def test_sizing_registration_mismatch_exits_nonzero(
    fake_matrix, tmp_path, monkeypatch, capsys
):
    spec = json.loads(fake_matrix.SIZING_REGISTRATION.read_text(encoding="utf-8"))
    spec["sizing"]["fraction"] = 0.02
    altered = tmp_path / "altered_sizing.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(fake_matrix, "SIZING_REGISTRATION", altered)

    assert _run(fake_matrix, tmp_path) == 2
    assert "fraction" in capsys.readouterr().err
    assert not (_out_dir(tmp_path) / "portfolio.json").exists()


def _drifted_sizing(script, tmp_path, mutate) -> Path:
    spec = json.loads(script.SIZING_REGISTRATION.read_text(encoding="utf-8"))
    mutate(spec["sizing"])
    altered = tmp_path / "drifted_sizing.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    return altered


def test_drifted_token_cap_is_rejected_before_simulation(
    fake_matrix, tmp_path, monkeypatch, capsys
):
    def boom(**kwargs):  # pragma: no cover - must never run
        raise AssertionError("drifted cap still read data")

    monkeypatch.setattr(fake_matrix, "prepare_cohorts", boom)
    altered = _drifted_sizing(
        fake_matrix, tmp_path, lambda s: s["caps"].__setitem__("token_usd", 6_000.0)
    )
    monkeypatch.setattr(fake_matrix, "SIZING_REGISTRATION", altered)

    assert _run(fake_matrix, tmp_path) == 2
    captured = capsys.readouterr()
    assert "sizing.caps.token_usd" in captured.err
    assert not (_out_dir(tmp_path) / "portfolio.json").exists()


def test_drifted_bankroll_is_rejected_before_simulation(
    fake_matrix, tmp_path, monkeypatch, capsys
):
    def boom(**kwargs):  # pragma: no cover - must never run
        raise AssertionError("drifted bankroll still read data")

    monkeypatch.setattr(fake_matrix, "prepare_cohorts", boom)
    altered = _drifted_sizing(
        fake_matrix,
        tmp_path,
        lambda s: s["bankroll"].__setitem__("base_usd", 50_000.0),
    )
    monkeypatch.setattr(fake_matrix, "SIZING_REGISTRATION", altered)

    assert _run(fake_matrix, tmp_path) == 2
    captured = capsys.readouterr()
    assert "sizing.bankroll.base_usd" in captured.err
    assert not (_out_dir(tmp_path) / "portfolio.json").exists()


class _Prints:
    def reset(self) -> None:
        pass


def _synthetic_cohort(cohort_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        cohort_id=cohort_id,
        signal_frame=None,
        prints=_Prints(),
        sells=None,
        paths=None,
    )


def test_cell_trades_uses_every_registered_sizing_and_cap_value(script, monkeypatch):
    captured: dict = {}

    def fake_simulate(**kwargs):
        captured.update(kwargs)
        return {"trades": [], "profiles": {"frictionless": {"_trade_rows": {}}}}

    monkeypatch.setattr(script.sltp, "simulate", fake_simulate)
    sizing = {
        "fixed_stake_usd": 1_000.0,
        "fraction": 0.01,
        "risk_fraction": 0.005,
        "fill_model": "wallet_only",
        "caps": {
            "max_position_fraction": 0.07,
            "signal_notional_fraction": 0.09,
            "token_usd": 5_000.0,
            "market_usd": 10_000.0,
            "total_open_cost_usd": 50_000.0,
            "max_concurrent_positions": 100,
        },
        "bankroll": {"base_usd": 100_000.0},
    }
    assert (
        script.cell_trades(
            _synthetic_cohort("A"), "fixed_stake", delay_s=30, sizing=sizing
        )
        == []
    )
    spec = captured["sizing"]
    # 0.07 / 0.09 differ from the dataclass defaults, so the values can only
    # have come from the registration handed to the cell.
    assert spec.max_position_fraction == 0.07
    assert spec.signal_notional_fraction == 0.09
    assert spec.fixed_stake_usd == 1_000.0
    assert spec.fraction == 0.01
    assert spec.risk_fraction == 0.005


def test_cell_trades_defaults_to_the_pinned_registration(script, monkeypatch):
    captured: dict = {}

    def fake_simulate(**kwargs):
        captured.update(kwargs)
        return {"trades": [], "profiles": {"frictionless": {"_trade_rows": {}}}}

    monkeypatch.setattr(script.sltp, "simulate", fake_simulate)
    assert script.cell_trades(_synthetic_cohort("A"), "fixed_fraction", delay_s=30) == []
    spec = captured["sizing"]
    assert spec.max_position_fraction == 0.05
    assert spec.signal_notional_fraction == 0.05


# ---------------------------------------------------------------------------
# Determinism and note
# ---------------------------------------------------------------------------


def test_two_runs_are_byte_identical(fake_matrix, tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    # Both runs must cite the same membership file, so its recorded path does
    # not differ; the artifact byte-for-byte equality then covers the rest.
    shared = ["--membership", str(_out_dir(first) / "membership.json")]
    assert _run(fake_matrix, first, shared) == 0
    assert _run(fake_matrix, second, shared) == 0
    for name in ("portfolio.json", "trades.parquet", "note.md"):
        assert (_out_dir(first) / name).read_bytes() == (_out_dir(second) / name).read_bytes()


def test_artifact_json_is_canonical(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    raw = (_out_dir(tmp_path) / "portfolio.json").read_text(encoding="utf-8")
    canonical = (
        json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")) + "\n"
    )
    assert raw == canonical


def test_note_only_reproduces_the_note_byte_for_byte(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    out = _out_dir(tmp_path)
    original = (out / "note.md").read_bytes()
    (out / "note.md").unlink()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 0
    assert (out / "note.md").read_bytes() == original


def test_note_only_rejects_a_wrong_digest(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    out = _out_dir(tmp_path)
    artifact = _artifact(tmp_path)
    artifact["registration_sha256"] = "sha256:" + "0" * 64
    (out / "portfolio.json").write_text(
        json.dumps(artifact, sort_keys=True), encoding="utf-8"
    )
    note = out / "note.md"
    before = note.read_bytes()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 2
    assert note.read_bytes() == before


def test_note_only_rejects_a_missing_provenance_block(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    out = _out_dir(tmp_path)
    artifact = _artifact(tmp_path)
    del artifact["generated_from"]["sizing"]
    (out / "portfolio.json").write_text(
        json.dumps(artifact, sort_keys=True), encoding="utf-8"
    )
    note = out / "note.md"
    before = note.read_bytes()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 2
    assert note.read_bytes() == before


def test_note_only_rejects_sizing_without_caps(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    out = _out_dir(tmp_path)
    artifact = _artifact(tmp_path)
    del artifact["generated_from"]["sizing"]["caps"]
    (out / "portfolio.json").write_text(
        json.dumps(artifact, sort_keys=True), encoding="utf-8"
    )
    note = out / "note.md"
    before = note.read_bytes()
    assert fake_matrix.main(["--note-only"] + _paths(tmp_path)) == 2
    assert note.read_bytes() == before


def test_note_has_no_claim_wording(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    prose = HASH_TOKEN.sub("", (_out_dir(tmp_path) / "note.md").read_text(encoding="utf-8"))
    lowered = prose.lower()
    found = [word for word in FORBIDDEN_NOTE_WORDS if word in lowered]
    assert found == []


def test_note_covers_every_cell_and_the_boundary(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    note = (_out_dir(tmp_path) / "note.md").read_text(encoding="utf-8")
    for cohort in ("A", "B"):
        for mode in ("fixed_stake", "fixed_fraction"):
            assert f"Cohort {cohort} — {mode}" in note
    assert "not_applicable" in note
    assert "no_stop_in_exit_policy" in note
    assert "hindsight set" in note
    assert "before fees" in note
    assert "not a recommendation" in note
    assert "Data version: `" + FACTOR_VERSION + "`" in note
    assert "Code version: `test-code-version`" in note
    assert "trader_tape_events.parquet" in note
    assert "Membership equals the frozen Stage 1 artifact: yes" in note
    assert "Membership data version: `" + FROZEN_MEMBERSHIP_VERSION + "`" in note
    assert "Frozen Stage 1 membership version: `" + FROZEN_MEMBERSHIP_VERSION + "`" in note
    assert "intervals_skipped_nonpositive_equity" in note
    assert "Sizing pins: fixed stake 1,000.00 USD" in note
    assert "Cap pins: max position 5.00 % of bankroll" in note
    assert "token 5,000.00 USD" in note
    assert "bankroll 100,000.00 USD" in note


# ---------------------------------------------------------------------------
# Trade rows
# ---------------------------------------------------------------------------


def test_trade_rows_fail_closed_without_the_net_table(script):
    with pytest.raises(script.RunnerError, match="_trade_rows"):
        script.trade_rows(
            "A", "fixed_stake", {"trades": [], "profiles": {"frictionless": {}}}
        )
    with pytest.raises(script.RunnerError, match="no closed net row"):
        script.trade_rows(
            "A",
            "fixed_stake",
            {
                "trades": [
                    {
                        "trade_index": 0,
                        "wallet": "w",
                        "token_id": 1,
                        "condition_code": 1,
                        "entry_ts": 1,
                        "exit_ts": 2,
                        "entry_cost_usd": 10.0,
                        "exit_kind": "wallet_sell",
                        "holding_seconds": 1,
                    }
                ],
                "profiles": {"frictionless": {"_trade_rows": {}}},
            },
        )


def test_unresolved_trade_books_zero_net(script):
    rows = script.trade_rows(
        "A",
        "fixed_stake",
        {
            "trades": [
                {
                    "trade_index": 4,
                    "wallet": "w",
                    "token_id": 1,
                    "condition_code": 1,
                    "entry_ts": 10,
                    "exit_ts": 20,
                    "entry_cost_usd": 10.0,
                    "exit_kind": "unresolved",
                    "holding_seconds": 10,
                }
            ],
            "profiles": {"frictionless": {"_trade_rows": {4: {"net": 999.0}}}},
        },
    )
    assert rows[0]["realized_net_usd"] == 0.0


def test_trade_rows_carry_remainder_kind(script):
    def _trade(index: int, exit_kind: str, **extra) -> dict:
        return {
            "trade_index": index,
            "wallet": "w",
            "token_id": 1,
            "condition_code": 1,
            "entry_ts": 10,
            "exit_ts": 20,
            "entry_cost_usd": 10.0,
            "exit_kind": exit_kind,
            "holding_seconds": 10,
            **extra,
        }

    result = {
        "trades": [
            _trade(0, "settlement", remainder_kind="settlement"),
            _trade(1, "unresolved", remainder_kind="unresolved"),
            _trade(2, "wallet_sell"),
        ],
        "profiles": {
            "frictionless": {
                "_trade_rows": {
                    0: {"net": 5.0, "closed": 1},
                    2: {"net": -1.0, "closed": 1},
                }
            }
        },
    }
    rows = script.trade_rows("A", "fixed_stake", result)
    assert [row["remainder_kind"] for row in rows] == [
        "settlement",
        "unresolved",
        None,
    ]
    frame = script.trade_frame(rows)
    assert "remainder_kind" in frame.columns
    assert frame.schema["remainder_kind"] == pl.String
    assert frame["remainder_kind"].to_list() == ["settlement", "unresolved", None]


def test_trade_frame_schema_and_frozen_order(script):
    rows = list(reversed(_cell_rows("A", "fixed_stake"))) + _cell_rows(
        "B", "fixed_fraction"
    )
    frame = script.trade_frame(rows)
    assert frame.columns == list(script.TRADE_COLUMNS)
    assert frame.schema == script.TRADE_SCHEMA
    ordered = frame.select(
        ["cohort", "sizing_mode", "exit_ts", "wallet", "token_id"]
    ).rows()
    assert ordered == sorted(ordered)
    assert frame.filter(pl.col("cohort") == "B").height == 3


def test_trades_parquet_is_written(fake_matrix, tmp_path):
    assert _run(fake_matrix, tmp_path) == 0
    frame = pl.read_parquet(_out_dir(tmp_path) / "trades.parquet")
    assert frame.columns == list(fake_matrix.TRADE_COLUMNS)
    assert frame.height == 4 * 3
    # Two fixed_stake cells at +150 and two fixed_fraction cells at +75.
    assert frame["realized_net_usd"].sum() == pytest.approx(2 * 150.0 + 2 * 75.0)
