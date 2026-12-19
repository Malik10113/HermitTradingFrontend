"""Offline tests for the grid-wide multiplicity and holdout-replication runner.

Synthetic Stage 3 artifact and trade rows only: no real tape, no network, no
wall clock. The correction math is exercised on known p-values; the runner is
exercised with the input loaders monkeypatched so the fast suite never reads
``var/factors`` or the sibling data.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend import config
from backend.data.copy_trade.entry_filter_grid import (
    GridError,
    cell_minima,
    correct_family,
    split_of_condition,
    spec_tests,
    survivors,
)
from tests.data._helpers import load_script as _load_script

VAR_ROOT = Path(config.ROOT) / "var"
PYTEST_OUTPUT = VAR_ROOT / "factors" / "_pytest_grid"
DELAYS = (0, 1, 5, 10, 15, 20, 30)
PRICE_LABELS = (
    "p000_010",
    "p010_025",
    "p025_050",
    "p050_075",
    "p075_090",
    "p090_100",
)
WALLET_LABELS = (
    "roi_le_m20",
    "roi_m20_000",
    "roi_000_020",
    "roi_020_050",
    "roi_gt_050",
)
# Post-fix Stage 3 survivor set (v2 pin, amendment_note): the unchanged rule
# (expanding, p_adj < 0.05) over all 231 specs of the rebuilt artifact.
SURVIVORS = (
    ("A", 0, "price_band", "expanding", "p010_025"),
    ("A", 0, "wallet_roi", "expanding", "roi_gt_050"),
    ("A", 1, "price_band", "expanding", "p010_025"),
    ("A", 1, "wallet_roi", "expanding", "roi_gt_050"),
    ("A", 5, "price_band", "expanding", "p000_010"),
    ("A", 5, "price_band", "expanding", "p090_100"),
    ("A", 5, "wallet_roi", "expanding", "roi_020_050"),
    ("A", 5, "wallet_roi", "expanding", "roi_gt_050"),
    ("A", 10, "price_band", "expanding", "p000_010"),
    ("A", 10, "price_band", "expanding", "p075_090"),
    ("A", 10, "price_band", "expanding", "p090_100"),
    ("A", 10, "wallet_roi", "expanding", "roi_020_050"),
    ("A", 10, "wallet_roi", "expanding", "roi_gt_050"),
    ("A", 15, "price_band", "expanding", "p010_025"),
    ("A", 20, "price_band", "expanding", "p010_025"),
    ("A", 30, "price_band", "expanding", "p010_025"),
)
#: The survivor set the v1 registration named (refused under v2 by construction).
V1_SURVIVORS = (
    ("A", 10, "price_band", "expanding", "p000_010"),
    ("A", 10, "price_band", "expanding", "p090_100"),
)


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_entry_filter_grid")


@pytest.fixture(autouse=True)
def _clean_pytest_outputs():
    yield
    shutil.rmtree(PYTEST_OUTPUT, ignore_errors=True)


def _cell(cohort: str, delay_s: int, family: str, mode: str, labels) -> dict:
    specs = []
    for index, label in enumerate(labels):
        key = (cohort, delay_s, family, mode, label)
        if cohort == "B":
            p_raw = None
            p_adj = None
        elif key in SURVIVORS:
            p_raw = 0.001 + 0.0001 * index
            p_adj = 0.01
        else:
            p_raw = 0.5 + 0.001 * index
            p_adj = 0.9
        specs.append(
            {
                "label": label,
                "coverage": {"kept": 10, "out_of_band": 5, "insufficient_history": 0},
                "evaluated": {
                    "mean_pnl_usd": 1.0,
                    "n": 10,
                    "n_resolved": 10,
                    "net_pnl_usd": 10.0,
                    "win_rate": 0.5,
                    "unresolved": 0,
                    "clustered_ci": {
                        "ci_high": 2.0,
                        "ci_low": 0.0,
                        "mean": 1.0,
                        "n_clusters": 5.0,
                    },
                    "per_condition": [],
                },
                "walk_forward": {
                    "label": label,
                    "mode": mode,
                    "months": [],
                    "selected_months": ["2025-10"],
                    "selected_n": 10,
                    "selected_net_pnl_usd": 10.0,
                },
                "paired": {
                    "lag": 0,
                    "mean": 5.0,
                    "n": 2,
                    "p_two_sided": p_raw,
                    "se": 1.0,
                    "t_stat": 2.0,
                },
                "paired_months": ["2025-10", "2025-11"],
                "p_raw": p_raw,
                "p_adj": p_adj,
            }
        )
    return {
        "family": family,
        "cohort": cohort,
        "delay_s": delay_s,
        "mode": mode,
        "n_rows": 20,
        "baseline": {"n": 20, "n_resolved": 20, "net_pnl_usd": 5.0},
        "specs": specs,
    }


def _stage3_artifact() -> dict:
    cells = []
    for family, labels in (("price_band", PRICE_LABELS), ("wallet_roi", WALLET_LABELS)):
        for cohort, modes in (("A", ("expanding", "full_sample")), ("B", ("full_sample",))):
            for delay_s in DELAYS:
                for mode in modes:
                    cells.append(_cell(cohort, delay_s, family, mode, labels))
    return {
        "schema": "copy_trade_entry_filters_v1",
        "registration_sha256": "sha256:" + "ab" * 32,
        "source": {
            "current_factor_data_version": "sha256:" + "cd" * 32,
            "trades_sha256": "sha256:" + "ef" * 32,
            "trades_rows": 85057,
        },
        "cells": cells,
    }


def _rows() -> list[dict]:
    rows: list[dict] = []
    prices = (0.05, 0.17, 0.35, 0.62, 0.82, 0.95)
    months = ("2025-09", "2025-10", "2025-11")
    # Build ids that land in both halves, then attach rows.
    ids = {"selection": [], "holdout": []}
    counter = 0
    while len(ids["selection"]) < 20 or len(ids["holdout"]) < 20:
        cid = f"0x{counter:064x}"
        ids[split_of_condition(cid)].append(cid)
        counter += 1
    for split, conditions in ids.items():
        for index, cid in enumerate(conditions):
            for month in months:
                price = prices[index % len(prices)]
                rows.append(
                    {
                        "cohort": "A",
                        "delay_seconds": 10,
                        "condition_id": cid,
                        "decision_month": month,
                        "signal_price": price,
                        "wallet_settlement_roi": 0.1,
                        "wallet_insufficient_history": False,
                        "exit_kind": "wallet_sell",
                        "holding_seconds": 60,
                        "net_pnl_excl_fees_usd": 1.0 if price < 0.1 else -0.5,
                        # Settles inside the decision month, so it never counts as prior.
                        "exit_ts": int(
                            datetime(
                                int(month[:4]), int(month[5:]), 2, tzinfo=timezone.utc
                            ).timestamp()
                        ),
                    }
                )
    return rows


# ---------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------


def test_correct_family_holm_preserves_order_and_is_monotone():
    tests = [
        {"cohort": "A", "delay_s": 0, "family": "f", "mode": "expanding",
         "label": "c", "p_raw": 0.01},
        {"cohort": "A", "delay_s": 0, "family": "f", "mode": "expanding",
         "label": "a", "p_raw": 0.04},
        {"cohort": "A", "delay_s": 0, "family": "f", "mode": "expanding",
         "label": "b", "p_raw": 0.03},
    ]
    result = correct_family(tests, method="holm", alpha=0.05)
    assert [row["label"] for row in result["tests"]] == ["c", "a", "b"]
    assert [row["p_adjusted"] for row in result["tests"]] == pytest.approx(
        [0.03, 0.06, 0.06]
    )
    assert result["family_size"] == 3
    assert result["n_reject"] == 1


def test_correct_family_bh_is_step_up():
    tests = [
        {"cohort": "A", "delay_s": 0, "family": "f", "mode": "expanding",
         "label": "a", "p_raw": 0.01},
        {"cohort": "A", "delay_s": 0, "family": "f", "mode": "expanding",
         "label": "b", "p_raw": 0.04},
        {"cohort": "A", "delay_s": 0, "family": "f", "mode": "expanding",
         "label": "c", "p_raw": 0.03},
    ]
    result = correct_family(tests, method="bh", alpha=0.05)
    assert [row["p_adjusted"] for row in result["tests"]] == pytest.approx(
        [0.03, 0.04, 0.04]
    )


def test_null_p_values_are_excluded_from_the_family():
    tests = [
        {"cohort": "B", "delay_s": 10, "family": "price_band", "mode": "full_sample",
         "label": "p000_010", "p_raw": None},
        {"cohort": "A", "delay_s": 10, "family": "price_band", "mode": "expanding",
         "label": "p000_010", "p_raw": 0.02},
    ]
    result = correct_family(tests, method="holm", alpha=0.05)
    assert result["family_size"] == 1
    assert result["n_missing"] == 1
    assert result["tests"][0]["reject"] is None


def test_spec_tests_flattens_all_cells_and_cell_minima():
    artifact = _stage3_artifact()
    tests = spec_tests(artifact)
    assert len(tests) == 231
    minima = cell_minima(tests)
    assert len(minima) == 42
    assert sum(1 for cell in minima if cell["p_raw"] is None) == 14


def test_survivors_are_the_registered_v2_set(script):
    tests = spec_tests(_stage3_artifact())
    found = survivors(tests, mode="expanding", threshold=0.05)
    assert [(t["cohort"], t["delay_s"], t["family"], t["mode"], t["label"])
            for t in found] == list(SURVIVORS)
    registration, _ = script.load_registration(script.DEFAULT_REGISTRATION)
    assert script._expected_survivors(registration) == set(SURVIVORS)
    assert ("A", 10, "price_band", "expanding", "p075_090") in set(SURVIVORS)


def _stage3_with_survivors(keys) -> dict:
    artifact = _stage3_artifact()
    for cell in artifact["cells"]:
        if cell["cohort"] == "B":
            continue
        for spec in cell["specs"]:
            key = (cell["cohort"], cell["delay_s"], cell["family"], cell["mode"], spec["label"])
            spec["p_adj"] = 0.01 if key in keys else 0.9
    return artifact


def test_v2_guard_accepts_a_stage3_fixture_with_the_new_survivor_set(script):
    registration, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    rows = _rows()
    artifact = script.build_artifact(
        registration=registration,
        registration_sha256=digest,
        stage3_artifact_path="var/x/copy_trade_entry_filters.json",
        stage3_artifact_sha256=registration["inputs"]["stage3_artifact_sha256"],
        trades_path="var/x/copy_trade_entry_attribution_trades.parquet",
        rows_sha256="sha256:" + "22" * 32,
        rows_count=len(rows),
        factor_version=registration["inputs"]["factor_data_version"],
        stage3=_stage3_with_survivors(set(SURVIVORS)),
        rows=rows,
    )
    assert len(artifact["grid"]["stage3_survivors"]) == len(SURVIVORS)


def test_v2_guard_refuses_a_stage3_fixture_with_the_old_survivor_set(script):
    registration, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    rows = _rows()
    with pytest.raises(script.RunnerError, match="survivor set differs"):
        script.build_artifact(
            registration=registration,
            registration_sha256=digest,
            stage3_artifact_path="var/x/copy_trade_entry_filters.json",
            stage3_artifact_sha256=registration["inputs"]["stage3_artifact_sha256"],
            trades_path="var/x/copy_trade_entry_attribution_trades.parquet",
            rows_sha256="sha256:" + "22" * 32,
            rows_count=len(rows),
            factor_version=registration["inputs"]["factor_data_version"],
            stage3=_stage3_with_survivors(set(V1_SURVIVORS)),
            rows=rows,
        )


def test_v2_survivor_pin_matches_the_rebuilt_stage3_artifact(script):
    from backend.data.copy_trade.entry_filter_grid import spec_tests as _spec_tests

    artifact = Path(
        os.environ.get("HTF_RERUN_1211B", "/root/HermitTradingFrontend/var/rerun_1211b")
    ) / "entry_filters" / "copy_trade_entry_filters.json"
    if not artifact.is_file():
        pytest.skip(f"rebuilt Stage 3 artifact not present at {artifact}")
    registration, _ = script.load_registration(script.DEFAULT_REGISTRATION)
    stage3 = script.load_stage3_artifact(artifact, registration=registration)
    found = survivors(_spec_tests(stage3), mode="expanding", threshold=0.05)
    observed = {(t["cohort"], t["delay_s"], t["family"], t["mode"], t["label"]) for t in found}
    assert observed == script._expected_survivors(registration)
    assert len(observed) == len(SURVIVORS)


def test_split_of_condition_is_deterministic_and_partitions():
    first = split_of_condition("0xabc")
    assert first == split_of_condition("0xabc")
    assert first in {"selection", "holdout"}
    labels = {split_of_condition(f"0x{index:064x}") for index in range(40)}
    assert labels == {"selection", "holdout"}


def test_replicate_cell_rejects_a_missing_band():
    from backend.data.copy_trade.entry_filter_grid import replicate_cell

    with pytest.raises(GridError):
        replicate_cell(
            _rows(),
            cohort="A",
            delay_s=10,
            family="price_band",
            mode="expanding",
            labels=("not_a_band",),
            min_selection_trades=10,
        )


# ---------------------------------------------------------------------------
# Registration and pins
# ---------------------------------------------------------------------------


def test_registration_hash_matches_the_runtime_pin(script):
    _, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256


def test_tampered_registration_is_rejected(script, tmp_path):
    spec = json.loads(script.DEFAULT_REGISTRATION.read_text(encoding="utf-8"))
    spec["correction"]["alpha"] = 0.10
    altered = tmp_path / "altered.json"
    altered.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script.load_registration(altered)


def test_stage3_artifact_pin_mismatch_fails_closed(script, tmp_path):
    registration, _ = script.load_registration(script.DEFAULT_REGISTRATION)
    fake = tmp_path / "stage3.json"
    fake.write_text('{"schema": "copy_trade_entry_filters_v1"}', encoding="utf-8")
    with pytest.raises(script.RunnerError, match="SHA-256"):
        script.load_stage3_artifact(fake, registration=registration)


def test_v2_registration_is_the_default_and_pins_the_amended_inputs(script):
    assert script.DEFAULT_REGISTRATION.name == (
        "copy_trade_entry_filter_grid_preregistration_v2_2026-12-11.json"
    )
    spec, digest = script.load_registration(script.DEFAULT_REGISTRATION)
    assert digest == script.FROZEN_REGISTRATION_SHA256
    assert spec["supersedes"]["hash"] == script.V1_REGISTRATION_SHA256
    pins = spec["inputs"]
    assert pins["stage1_trades_sha256"] == (
        "sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19"
    )
    assert pins["stage1_trades_rows"] == 87404
    assert pins["stage3_artifact_sha256"] == (
        "sha256:880399a63c73790eb5ca2ca2ce1a040b6b3fb71c0509a159323fd110871498f0"
    )
    # Unchanged inputs keep their v1 values.
    assert pins["stage3_registration_sha256"] == (
        "sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3"
    )


def test_v1_registration_stays_pinned_and_refuses_the_amended_rows(script, tmp_path):
    import polars as pl

    spec, digest = script.load_registration(script.V1_REGISTRATION)
    assert digest == script.V1_REGISTRATION_SHA256
    assert spec["inputs"]["stage1_trades_rows"] == 85057
    rows = tmp_path / "trades.parquet"
    pl.DataFrame({"x": [1]}).write_parquet(rows)
    with pytest.raises(script.RunnerError, match="SHA-256"):
        script.load_rows(rows, registration=spec)
    fake = tmp_path / "stage3.json"
    fake.write_text('{"schema": "copy_trade_entry_filters_v1"}', encoding="utf-8")
    with pytest.raises(script.RunnerError, match="SHA-256"):
        script.load_stage3_artifact(fake, registration=spec)


def test_tampered_v2_registration_byte_is_rejected(script, tmp_path):
    text = script.DEFAULT_REGISTRATION.read_text(encoding="utf-8")
    altered_text = text.replace('"alpha": 0.05', '"alpha": 0.06', 1)
    assert altered_text != text
    altered = tmp_path / "altered_v2.json"
    altered.write_text(altered_text, encoding="utf-8")
    with pytest.raises(script.RunnerError, match="hash mismatch"):
        script.load_registration(altered)


def test_v2_guard_accepts_the_amended_rerun_inputs(script):
    base = Path(
        os.environ.get("HTF_RERUN_1211B", "/root/HermitTradingFrontend/var/rerun_1211b")
    )
    artifact = base / "entry_filters" / "copy_trade_entry_filters.json"
    trades = base / "entry_attribution" / "copy_trade_entry_attribution_trades.parquet"
    if not (artifact.is_file() and trades.is_file()):
        pytest.skip(f"amended rerun outputs not present under {base}")
    if not config.LIFECYCLE_PATH.exists():
        # factor_data_version hashes the lifecycle artifact when present; without
        # it this checkout derives a different version and the guard refuses.
        pytest.skip(
            f"lifecycle artifact {config.LIFECYCLE_PATH} absent; "
            "factor_data_version is not comparable in this checkout"
        )
    registration, _ = script.load_registration(script.DEFAULT_REGISTRATION)
    from backend.data.versions import factor_data_version

    current = factor_data_version()
    if current != registration["inputs"]["factor_data_version"]:
        # The 2026-12-19 lifecycle rebuild (builder 1.1.0, 179 implausible pre-2026 rows
        # rejected) legitimately changed factor_data_version; the guard refusing is the
        # intended behaviour, so acceptance of the old pin is untestable in this checkout.
        pytest.skip(
            f"factor data version changed since registration ({current} != "
            f"{registration['inputs']['factor_data_version']}); rerun Stage 1 to re-pin"
        )
    script.load_stage3_artifact(artifact, registration=registration)
    assert script.load_rows(trades, registration=registration)["rows_count"] == 87404


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def test_runner_writes_deterministic_artifact_and_note(
    script, monkeypatch, tmp_path
):
    stage3 = _stage3_artifact()
    stage3_path = tmp_path / "stage3.json"
    stage3_path.write_text(json.dumps(stage3), encoding="utf-8")
    rows = _rows()
    monkeypatch.setattr(
        script,
        "load_stage3_artifact",
        lambda path, *, registration: stage3,
    )
    monkeypatch.setattr(
        script,
        "load_rows",
        lambda path, *, registration: {
            "rows": rows,
            "rows_count": len(rows),
            "rows_sha256": "sha256:" + hashlib.sha256(b"rows").hexdigest(),
        },
    )
    out = PYTEST_OUTPUT / "run"
    out.mkdir(parents=True, exist_ok=True)
    argv = [
        "--stage3-artifact",
        str(stage3_path),
        "--trades",
        str(tmp_path / "rows.parquet"),
        "--output",
        str(out / "grid.json"),
        "--note",
        str(out / "note.md"),
    ]
    assert script.main(argv) == 0
    artifact = json.loads((out / "grid.json").read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_entry_filter_grid_v1"
    assert artifact["registration_sha256"] == script.FROZEN_REGISTRATION_SHA256
    assert artifact["grid"]["primary"]["family_size"] == 154
    assert artifact["grid"]["primary"]["n_reject"] == 0
    assert artifact["grid"]["secondary_cell_minima"]["family_size"] == 28
    assert artifact["replication"]["split"]["selection"]["conditions"] > 0
    assert artifact["replication"]["split"]["holdout"]["conditions"] > 0
    outcomes = {
        entry["outcome"]
        for cell in artifact["replication"]["cells"]
        for entry in cell["outcomes"]
    }
    assert outcomes <= {"replicated", "sign_only", "not_replicated", "not_evaluable"}
    note = (out / "note.md").read_text(encoding="utf-8")
    assert "grid-wide" in note.lower()
    assert "Holdout" in note

    first = (out / "grid.json").read_bytes(), (out / "note.md").read_bytes()
    assert script.main(argv) == 0
    second = (out / "grid.json").read_bytes(), (out / "note.md").read_bytes()
    assert first == second


def _run_with_fixtures(script, monkeypatch, argv_paths):
    stage3 = _stage3_artifact()
    rows = _rows()
    monkeypatch.setattr(
        script, "load_stage3_artifact", lambda path, *, registration: stage3
    )
    monkeypatch.setattr(
        script,
        "load_rows",
        lambda path, *, registration: {
            "rows": rows,
            "rows_count": len(rows),
            "rows_sha256": "sha256:" + hashlib.sha256(b"rows").hexdigest(),
        },
    )
    out = PYTEST_OUTPUT / "recorded"
    out.mkdir(parents=True, exist_ok=True)
    argv = [
        "--stage3-artifact",
        str(argv_paths["stage3"]),
        "--trades",
        str(argv_paths["trades"]),
        "--output",
        str(out / "grid.json"),
        "--note",
        str(out / "note.md"),
    ]
    assert script.main(argv) == 0
    return json.loads((out / "grid.json").read_text(encoding="utf-8"))


def test_artifact_records_the_passed_input_paths_and_their_hashes(
    script, monkeypatch, tmp_path
):
    stage3_path = tmp_path / "stage3.json"
    stage3_path.write_text(json.dumps(_stage3_artifact()), encoding="utf-8")
    trades_path = tmp_path / "rows.parquet"
    trades_path.write_bytes(b"not read: loader is stubbed")

    artifact = _run_with_fixtures(
        script,
        monkeypatch,
        {"stage3": stage3_path, "trades": trades_path},
    )

    inputs = artifact["inputs"]
    # Outside the repo the path is recorded as given, not as a default constant.
    assert inputs["stage3_artifact"] == str(stage3_path)
    assert inputs["trades"] == str(trades_path)
    assert inputs["stage3_artifact"] != str(script.DEFAULT_STAGE3_ARTIFACT)
    assert inputs["trades"] != str(script.DEFAULT_TRADES)
    # The recorded hash is of the file actually read.
    assert inputs["stage3_artifact_sha256"] == (
        "sha256:" + hashlib.sha256(stage3_path.read_bytes()).hexdigest()
    )


def test_in_repo_paths_are_recorded_repo_relative(script):
    # Writing under the repo's var/ is forbidden for tests, so this exercises the
    # path helper directly; the runner passes every path through it.
    in_repo = script.ROOT / "var" / "rerun_1211b" / "entry_filters"
    assert script._recorded_path(in_repo / "copy_trade_entry_filters.json") == (
        "var/rerun_1211b/entry_filters/copy_trade_entry_filters.json"
    )


def test_defaults_are_the_v1_era_inputs_used_when_no_path_is_passed(script):
    # Defaults are unchanged; a default v2 run refuses on them by design.
    assert script._recorded_path(script.DEFAULT_STAGE3_ARTIFACT) == (
        "var/factors/copy_trade_entry_filters.json"
    )
    assert script._recorded_path(script.DEFAULT_TRADES) == (
        "var/factors/copy_trade_entry_attribution_trades.parquet"
    )
    args = script._parse_args([])
    assert args.stage3_artifact == script.DEFAULT_STAGE3_ARTIFACT
    assert args.trades == script.DEFAULT_TRADES


def test_default_stage3_and_trades_match_recorded_hashes_when_present(script):
    # RV-B-003 acceptance: when the default inputs exist, the sha256 the runner
    # records for them equals the file's sha256. Skips when absent.
    for path in (script.DEFAULT_STAGE3_ARTIFACT, script.DEFAULT_TRADES):
        if not path.is_file():
            pytest.skip(f"default input not present: {script._recorded_path(path)}")
    stage3_sha = "sha256:" + hashlib.sha256(
        script.DEFAULT_STAGE3_ARTIFACT.read_bytes()
    ).hexdigest()
    assert script._sha256_file(script.DEFAULT_STAGE3_ARTIFACT) == stage3_sha


def test_note_only_renders_from_the_artifact(script, monkeypatch, tmp_path):
    stage3 = _stage3_artifact()
    monkeypatch.setattr(
        script, "load_stage3_artifact", lambda path, *, registration: stage3
    )
    monkeypatch.setattr(
        script,
        "load_rows",
        lambda path, *, registration: {
            "rows": _rows(),
            "rows_count": 120,
            "rows_sha256": "sha256:" + "11" * 32,
        },
    )
    out = PYTEST_OUTPUT / "note_only"
    out.mkdir(parents=True, exist_ok=True)
    stage3_path = tmp_path / "stage3.json"
    stage3_path.write_text(json.dumps(stage3), encoding="utf-8")
    base = [
        "--stage3-artifact",
        str(stage3_path),
        "--trades",
        str(tmp_path / "rows.parquet"),
        "--output",
        str(out / "grid.json"),
        "--note",
        str(out / "note.md"),
    ]
    assert script.main(base) == 0
    (out / "note.md").unlink()
    assert script.main(["--note-only", "--output", str(out / "grid.json"),
                        "--note", str(out / "note.md")]) == 0
    assert "Grid-wide correction" in (out / "note.md").read_text(encoding="utf-8")


def test_note_only_rejects_a_foreign_artifact(script, tmp_path):
    foreign = tmp_path / "foreign.json"
    foreign.write_text(
        json.dumps({"schema": "copy_trade_entry_filter_grid_v1",
                    "registration_sha256": "sha256:" + "00" * 32}),
        encoding="utf-8",
    )
    out = PYTEST_OUTPUT / "foreign"
    out.mkdir(parents=True, exist_ok=True)
    assert script.main(["--note-only", "--output", str(foreign),
                        "--note", str(out / "note.md")]) == 2
