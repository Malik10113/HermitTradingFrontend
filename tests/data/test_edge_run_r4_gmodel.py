"""R4 driver, v4 g-model run (run_r4 model="gmodel"): outputs and schemas, variant label, Gate A
"not_available", fit_summary_by_month, invalid combinations rejected before any reveal, and default
two_group parameters unchanged.  Synthetic lots only: no tape, no network, no var/ writes (tmp_path)."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import run_r4 as R4
from backend.data.copy_trade.edge import skill_gmodel as G
from backend.data.copy_trade.edge import skill_select as SSEL
from tests.data.edge_v2_fixtures import synthetic_lots

REPO = Path(__file__).resolve().parents[2]
MONTHS = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]  # burn-in 3 -> skill Apr-Jun


def _month_start(m: str) -> int:
    return int(datetime(int(m[:4]), int(m[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _multi_month_lots(*, pi: float, mu: float, n_wallets: int, lots_per_wallet: int, seed: int) -> pl.DataFrame:
    """Synthetic lots placed in each of MONTHS (timestamps in the first 27 days, resolved one hour later)."""

    parts = []
    jan = _month_start("2026-01")
    for k, m in enumerate(MONTHS):
        base = synthetic_lots(pi=pi, mu=mu, n_wallets=n_wallets, lots_per_wallet=lots_per_wallet, seed=seed + k)
        start = _month_start(m)
        ts = start + (pl.col("ts_s") - jan) % (27 * 86400)
        part = base.with_columns(
            ts.alias("ts_s"),
            (ts + 3600).alias("resolved_ts_s"),
            pl.format("{}|{}", pl.lit(m), pl.col("match_key")).alias("match_key"),
            pl.format("{}|{}", pl.lit(m), pl.col("token_key")).alias("token_key"),
        ).drop("planted_skilled")
        parts.append(part)
    return pl.concat(parts)


def _one_y_per_cell(lots: pl.DataFrame) -> pl.DataFrame:
    # The exact likelihood (and so the g-model) needs one outcome per wallet x match x token cell.
    return lots.with_row_index("_i").with_columns(
        pl.format("{}#{}", pl.col("token_key"), pl.col("_i")).alias("token_key")
    ).drop("_i")


def _registration(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "R4_registration.json"
    path.write_text(json.dumps({"id": "R4-test", "note": "synthetic test registration"}), encoding="utf-8")
    return path


def _run(tmp_path: Path, lots: pl.DataFrame, **kwargs) -> dict:
    kwargs.setdefault("out_root", tmp_path / "out")
    return R4.run_r4(
        registration_path=_registration(tmp_path),
        ledger_path=tmp_path / "ledger.jsonl",
        lots=lots,
        **kwargs,
    )


def _out_dir(result: dict) -> Path:
    return Path(result["out_dir"])


@pytest.fixture(scope="module")
def lots_exact() -> pl.DataFrame:
    return _one_y_per_cell(_multi_month_lots(pi=0.4, mu=0.2, n_wallets=60, lots_per_wallet=12, seed=31))


@pytest.fixture(scope="module")
def gmodel_result(tmp_path_factory, lots_exact: pl.DataFrame) -> dict:
    """Wiring fixture: the divergence check (2026-12-18) is switched off so converged-fit values flow through the
    run's outputs; these fixtures' fits diverge otherwise and every month would publish nulls.  The divergence
    rule itself is pinned in tests/data/test_edge_skill_bayes_v4.py and test_edge_skill_gmodel.py."""
    tmp = tmp_path_factory.mktemp("gmodel")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(G, "_diverged", lambda g: False)
        return _run(tmp, lots_exact, likelihood="exact", model="gmodel")


def test_gmodel_run_writes_outputs_with_v4_label_and_gate_not_available(gmodel_result: dict) -> None:
    res = gmodel_result
    assert res["variant"] == R4.VARIANT_V4_GMODEL == "r4_skill_v4_gmodel"
    assert res["model"] == "gmodel"
    assert res["gate_a"] == "not_available"
    out = _out_dir(res)
    assert out.name == res["layer_version"][7:23]

    skill = pl.read_parquet(out / "skill_v2.parquet")
    pi = pl.read_parquet(out / "pi.parquet")
    C.check_schema(skill, C.SKILL_V2_SCHEMA)
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    assert skill.height > 0
    assert skill["p_skilled"].null_count() == 0
    assert pi["near_zero"].null_count() == pi.height, "g-model has no near-zero flag"
    assert pi["pi_lo90"].null_count() == pi.height and pi["pi_hi90"].null_count() == pi.height
    assert pi["tau"].null_count() == pi.height, "g-model has no fitted tau"

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["variant"] == "r4_skill_v4_gmodel"
    assert manifest["model"] == "gmodel"
    assert manifest["contracts_versions"]["v4"] == C.CONTRACTS_V4_VERSION
    assert manifest["params"]["model"] == "gmodel"
    assert manifest["params"]["edge_threshold"] == C.SKILL_EDGE_THRESHOLD
    assert manifest["gate"]["gate_a"] == "not_available"
    assert manifest["gate"]["gate_a_reason"] == "g-model has no pi interval"
    assert set(manifest["outputs"]) == {"skill_v2.parquet", "pi.parquet", "diagnostics.json", "note.md"}

    note = (out / "note.md").read_text(encoding="utf-8")
    assert "gmodel" in note and f"{C.SKILL_EDGE_THRESHOLD:.4f}" in note
    assert "not available" in note
    assert "profitable" in note  # disclaimer present


def test_gmodel_fit_summary_keys_and_integer_counts(gmodel_result: dict) -> None:
    out = _out_dir(gmodel_result)
    diag = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))
    assert diag["model"] == "gmodel"
    summary = diag["fit_summary_by_month"]
    skill = pl.read_parquet(out / "skill_v2.parquet")
    assert set(summary) == set(skill["month"].unique().to_list()) == set(gmodel_result["skill_months"])
    for m, s in summary.items():
        assert set(s) == {
            "tau", "fit_converged", "fit_iter", "expected_skilled", "n_p_skilled_ge_0_5", "n_bfdr_q0_2", "bfdr_q",
        }
        assert s["tau"] is None, "g-model fit reports no tau"
        assert isinstance(s["n_p_skilled_ge_0_5"], int)
        assert isinstance(s["n_bfdr_q0_2"], int)
        assert 0 <= s["n_bfdr_q0_2"] <= skill.filter(pl.col("month") == m).height
        assert s["bfdr_q"] == C.SKILL_BFDR_Q
        # S3-002: convergence of the g-model fit is recorded per month (copied from the pi row).
        assert isinstance(s["fit_converged"], bool)
        assert isinstance(s["fit_iter"], int) and not isinstance(s["fit_iter"], bool) and s["fit_iter"] > 0


def test_gmodel_fit_convergence_in_pi_and_note(gmodel_result: dict) -> None:
    out = _out_dir(gmodel_result)
    pi = pl.read_parquet(out / "pi.parquet").sort("month")
    summary = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))["fit_summary_by_month"]
    for row in pi.to_dicts():
        assert summary[row["month"]]["fit_converged"] == row["fit_converged"]
        assert summary[row["month"]]["fit_iter"] == row["fit_iter"]
    note = (out / "note.md").read_text(encoding="utf-8")
    assert "| fit converged | fit iter |" in note


def test_gmodel_iteration_cap_is_recorded_not_raised(tmp_path: Path, lots_exact: pl.DataFrame, monkeypatch) -> None:
    monkeypatch.setattr(C, "SKILL_GMODEL_MAX_ITER", 1)
    res = _run(tmp_path, lots_exact, likelihood="exact", model="gmodel")
    out = _out_dir(res)
    summary = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))["fit_summary_by_month"]
    assert set(summary) == set(res["skill_months"])
    for m, s in summary.items():
        assert s["fit_converged"] is False, f"capped fit must record fit_converged False for {m}"
        assert s["fit_iter"] == 1
    assert res["gate_a"] == "not_available"


def test_gmodel_expected_skilled_is_sum_of_p_skilled(gmodel_result: dict) -> None:
    out = _out_dir(gmodel_result)
    summary = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))["fit_summary_by_month"]
    skill = pl.read_parquet(out / "skill_v2.parquet")
    for m, s in summary.items():
        p = skill.filter(pl.col("month") == m)["p_skilled"]
        assert s["expected_skilled"] == pytest.approx(float(p.sum()), rel=1e-9, abs=1e-12)
        assert s["n_p_skilled_ge_0_5"] == int((p >= 0.5).sum())


def test_gmodel_note_renders_fit_summary_table(gmodel_result: dict) -> None:
    note = (_out_dir(gmodel_result) / "note.md").read_text(encoding="utf-8")
    assert "Selection diagnostics by month" in note
    for m in gmodel_result["skill_months"]:
        assert f"| {m} |" in note


def test_two_group_exact_run_has_non_null_tau(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    res = _run(tmp_path, lots_exact, likelihood="exact")
    out = _out_dir(res)
    assert res["variant"] == R4.VARIANT_V3_EXACT
    diag = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))
    assert diag["model"] == "two_group"
    summary = diag["fit_summary_by_month"]
    assert set(summary) == set(res["skill_months"])
    for m, s in summary.items():
        assert s["tau"] is not None, f"two_group fit must report tau for {m}"
        assert s["expected_skilled"] is not None
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert "v4" not in manifest["contracts_versions"]
    assert "model" not in manifest["params"]


def test_gaussian_with_gmodel_is_rejected(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    with pytest.raises(ValueError, match="requires likelihood='exact'"):
        _run(tmp_path, lots_exact, model="gmodel")  # default likelihood is gaussian
    assert not (tmp_path / "ledger.jsonl").exists(), "rejected before any reveal is recorded"


def test_floor_with_gmodel_is_rejected(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    with pytest.raises(ValueError, match="no registered variant"):
        _run(
            tmp_path,
            lots_exact,
            likelihood="exact",
            model="gmodel",
            min_lots=C.SKILL_V3_MIN_LOTS,
            min_matches=C.SKILL_V3_MIN_MATCHES,
        )
    assert not (tmp_path / "ledger.jsonl").exists(), "rejected before any reveal is recorded"


def test_unknown_model_is_rejected(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    with pytest.raises(ValueError, match="model must be one of"):
        _run(tmp_path, lots_exact, likelihood="exact", model="beta")


def test_gmodel_with_wash_is_rejected_before_reveal(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    # S3-001: wash=True would label the run r4_wash, which has no registered g-model variant.
    with pytest.raises(ValueError, match="no registered variant"):
        _run(tmp_path, lots_exact, likelihood="exact", model="gmodel", wash=True)
    assert not (tmp_path / "ledger.jsonl").exists(), "rejected before any reveal is recorded"


@pytest.mark.parametrize("label", ["r4_skill_v3_exact", "r4_skill_v2_other"])
def test_gmodel_with_unregistered_explicit_variant_is_rejected_before_reveal(
    tmp_path: Path, lots_exact: pl.DataFrame, label: str
) -> None:
    with pytest.raises(ValueError, match="no registered variant"):
        _run(tmp_path, lots_exact, likelihood="exact", model="gmodel", variant=label)
    assert not (tmp_path / "ledger.jsonl").exists(), "rejected before any reveal is recorded"


def test_gmodel_with_explicit_registered_label_is_accepted(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    res = _run(tmp_path, lots_exact, likelihood="exact", model="gmodel", variant=R4.VARIANT_V4_GMODEL)
    assert res["variant"] == R4.VARIANT_V4_GMODEL
    assert (tmp_path / "ledger.jsonl").exists()


def test_bfdr_count_matches_skill_select_and_differs_from_half_cut(gmodel_result: dict) -> None:
    # S3-006: the diagnostics' Bayes-FDR count is the one from skill_select, and it is not just the p >= 0.5 cut.
    out = _out_dir(gmodel_result)
    summary = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))["fit_summary_by_month"]
    skill = pl.read_parquet(out / "skill_v2.parquet")
    for m, s in summary.items():
        rows = skill.filter(pl.col("month") == m).select("wallet", "p_skilled")
        assert s["n_bfdr_q0_2"] == int(SSEL.bayes_fdr_select(rows, q=C.SKILL_BFDR_Q).sum())
    assert any(s["n_bfdr_q0_2"] != s["n_p_skilled_ge_0_5"] for s in summary.values()), (
        "fixture must have a month where the Bayes-FDR count and the p >= 0.5 count differ"
    )


def test_registration_v4_amendments_state_the_current_estimator() -> None:
    # S3-003: the registered text describes the smooth log-spline g-model and the constants in force.
    spec = json.loads((REPO / "docs" / "edge" / "R4_registration.json").read_text(encoding="utf-8"))
    v4_2026_12_16 = [a for a in spec["amendments"] if a["date"] == "2026-12-16" and "r4_skill_v4_gmodel" in a["change"]]
    amend_2026_12_17 = [a for a in spec["amendments"] if a["date"] == "2026-12-17"]
    assert len(v4_2026_12_16) == 1 and len(amend_2026_12_17) == 1
    for entry in (v4_2026_12_16[0], amend_2026_12_17[0]):
        text = entry["change"]
        assert str(C.SKILL_GMODEL_DF) in text
        assert str(C.SKILL_GMODEL_C0) in text
        assert str(C.SKILL_GMODEL_GRAD_TOL) in text
    assert "fitted by EM" not in v4_2026_12_16[0]["change"], "the v4 text must not describe the superseded NPMLE EM"
    assert "Efron" in v4_2026_12_16[0]["change"] and "Efron" in amend_2026_12_17[0]["change"]
    assert "not detected" in amend_2026_12_17[0]["change"], "known limit must be recorded"
    variant_text = spec["variants"]["r4_skill_v4_gmodel"]
    assert "NPMLE" not in variant_text and "Efron" in variant_text


def test_registration_2026_12_17_attributes_choices_and_lists_known_limits() -> None:
    # S5-004 / S4-001 / S4-003: DF and C0 and the F1 amendment are the orchestrator's; the owner chose smooth g.
    spec = json.loads((REPO / "docs" / "edge" / "R4_registration.json").read_text(encoding="utf-8"))
    (entry,) = [a for a in spec["amendments"] if a["date"] == "2026-12-17"]
    assert entry["by"] == "orchestrator"
    assert "smooth g" in entry["owner_decision"] and "did not choose DF" in entry["owner_decision"]
    text = entry["change"]
    assert "chosen by the orchestrator" in text
    assert "no candidate passed" in text and "0.187" in text and "0.411" in text
    assert "amended F1" in text and "0.003^2" in text
    limits = " ".join(entry["known_limits"])
    for phrase in ("0.258", "0.20", "not detected", "(not available)", "[1e-4, 1 - 1e-4]"):
        assert phrase in limits, phrase


def test_two_group_with_v4_label_is_rejected_before_reveal(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    # S5-001: the g-model label must not carry a two-group fit; rejected before any reveal is recorded.
    for likelihood in ("gaussian", "exact"):
        with pytest.raises(ValueError, match="requires model gmodel"):
            _run(tmp_path / likelihood, lots_exact, likelihood=likelihood, variant=R4.VARIANT_V4_GMODEL)
        assert not (tmp_path / likelihood / "ledger.jsonl").exists(), "rejected before any reveal is recorded"


def test_gmodel_note_describes_smooth_prior_not_npmle(gmodel_result: dict) -> None:
    # S5-005 / S4-009: the rendered note names the estimator in force, not the superseded NPMLE EM.
    note = (_out_dir(gmodel_result) / "note.md").read_text(encoding="utf-8")
    assert "NPMLE" not in note
    assert "smooth log-spline prior" in note and "Efron" in note


def test_gmodel_unconverged_run_nulls_all_fit_derived_counts(tmp_path: Path, lots_exact: pl.DataFrame, monkeypatch) -> None:
    # S5-002: a capped fit publishes no pi_mean, mu, p_skilled-derived counts or expected count.
    monkeypatch.setattr(C, "SKILL_GMODEL_MAX_ITER", 1)
    res = _run(tmp_path, lots_exact, likelihood="exact", model="gmodel")
    out = _out_dir(res)
    pi = pl.read_parquet(out / "pi.parquet")
    assert pi["pi_mean"].null_count() == pi.height and pi["mu"].null_count() == pi.height
    assert pi["fit_converged"].to_list() == [False] * pi.height
    skill = pl.read_parquet(out / "skill_v2.parquet")
    assert skill["p_skilled"].null_count() == skill.height
    assert skill["own_edge_shrunk"].null_count() == skill.height
    assert skill["own_edge_mean"].null_count() < skill.height, "non-fit wallet columns stay populated"
    diag = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))
    for m, s in diag["fit_summary_by_month"].items():
        assert s["fit_converged"] is False
        assert s["expected_skilled"] is None
        assert s["n_p_skilled_ge_0_5"] is None
        assert s["n_bfdr_q0_2"] is None
    note = (out / "note.md").read_text(encoding="utf-8")
    for m in res["skill_months"]:
        assert f"| {m} | not available | false | 1 | not available | not available | not available |" in note


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "edge_r4_cli_flags", Path(__file__).resolve().parents[2] / "scripts" / "edge_r4.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_cli_gmodel_flags_reach_run_r4(monkeypatch) -> None:
    # S3-005: the CLI forwards --likelihood exact --model gmodel; run_r4 is replaced so nothing is read.
    captured: dict = {}

    def fake_run_r4(**kwargs):
        captured.update(kwargs)
        return {"variant": R4.VARIANT_V4_GMODEL}

    monkeypatch.setattr(R4, "run_r4", fake_run_r4)
    rc = _load_cli().main(["--likelihood", "exact", "--model", "gmodel"])
    assert rc == 0
    assert captured["model"] == "gmodel"
    assert captured["likelihood"] == "exact"
    assert captured["min_lots"] is None and captured["min_matches"] is None


def test_cli_rejects_unknown_model_with_exit_2(monkeypatch, capsys) -> None:
    monkeypatch.setattr(R4, "run_r4", lambda **kwargs: pytest.fail("run_r4 must not be called"))
    with pytest.raises(SystemExit) as exc:
        _load_cli().main(["--model", "beta"])
    assert exc.value.code == 2
    assert "beta" in capsys.readouterr().err


@pytest.mark.slow
def test_gmodel_output_is_identical_for_one_and_two_workers(tmp_path: Path, lots_exact: pl.DataFrame) -> None:
    # S3-007: the per-month fits are independent, so the worker count must not change any artifact.
    # Known deviation (recorded in the S3-FIX report): own_edge_mean / own_edge_se, computed inside the
    # worker process by a polars group_by float sum, differ by about 1e-16 between workers=1 and
    # workers=2.  Every other column, and every pi column, must be exactly equal; float sums get a
    # 1e-12 relative tolerance and must have the same null pattern.
    one = _run(tmp_path / "w1", lots_exact, likelihood="exact", model="gmodel", workers=1)
    two = _run(tmp_path / "w2", lots_exact, likelihood="exact", model="gmodel", workers=2)
    import numpy as np

    a = pl.read_parquet(_out_dir(one) / "pi.parquet")
    b = pl.read_parquet(_out_dir(two) / "pi.parquet")
    assert a.equals(b), "pi.parquet differs between workers=1 and workers=2"

    a = pl.read_parquet(_out_dir(one) / "skill_v2.parquet")
    b = pl.read_parquet(_out_dir(two) / "skill_v2.parquet")
    assert a.schema == b.schema and a.height == b.height
    for col in a.columns:
        x, y = a[col], b[col]
        assert x.is_null().to_list() == y.is_null().to_list(), f"null pattern of {col} differs"
        if x.dtype == pl.Float64:
            xv = x.drop_nulls().to_numpy()
            yv = y.drop_nulls().to_numpy()
            np.testing.assert_allclose(xv, yv, rtol=1e-12, atol=1e-14, err_msg=f"skill_v2.{col}")
        else:
            assert x.equals(y), f"skill_v2.{col} differs between workers=1 and workers=2"


@pytest.mark.slow
def test_default_two_group_params_unchanged_by_model_kwarg(tmp_path: Path) -> None:
    lots = _multi_month_lots(pi=0.4, mu=0.2, n_wallets=80, lots_per_wallet=12, seed=21)
    implicit = _run(tmp_path / "implicit", lots)
    explicit = _run(tmp_path / "explicit", lots, model="two_group")
    assert implicit["layer_version"] == explicit["layer_version"]
    assert implicit["variant"] == explicit["variant"] == R4.VARIANT_DEFAULT
    m_implicit = json.loads((_out_dir(implicit) / "manifest.json").read_text(encoding="utf-8"))
    m_explicit = json.loads((_out_dir(explicit) / "manifest.json").read_text(encoding="utf-8"))
    assert m_implicit["params"] == m_explicit["params"]
    assert "model" not in m_implicit["params"] and "edge_threshold" not in m_implicit["params"]
    assert m_implicit["contracts_versions"] == {
        "v1": C.CONTRACTS_VERSION, "v2": C.CONTRACTS_V2_VERSION, "v3": C.CONTRACTS_V3_VERSION,
    }
    assert m_implicit["gate"]["gate_a"] == m_explicit["gate"]["gate_a"] in {"clear", "no_skilled_population_tripped"}


def test_cli_accepts_model_flag_help() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "edge_r4_cli", Path(__file__).resolve().parents[2] / "scripts" / "edge_r4.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    with pytest.raises(SystemExit) as exc:
        mod.main(["--help"])
    assert exc.value.code == 0
