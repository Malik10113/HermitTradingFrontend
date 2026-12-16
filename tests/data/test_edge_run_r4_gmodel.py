"""R4 driver, v4 g-model run (run_r4 model="gmodel"): outputs and schemas, variant label, Gate A
"not_available", fit_summary_by_month, invalid combinations rejected before any reveal, and default
two_group parameters unchanged.  Synthetic lots only: no tape, no network, no var/ writes (tmp_path)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import run_r4 as R4
from tests.data.edge_v2_fixtures import synthetic_lots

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
    tmp = tmp_path_factory.mktemp("gmodel")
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
        assert set(s) == {"tau", "expected_skilled", "n_p_skilled_ge_0_5", "n_bfdr_q0_2", "bfdr_q"}
        assert s["tau"] is None, "g-model fit reports no tau"
        assert isinstance(s["n_p_skilled_ge_0_5"], int)
        assert isinstance(s["n_bfdr_q0_2"], int)
        assert 0 <= s["n_bfdr_q0_2"] <= skill.filter(pl.col("month") == m).height
        assert s["bfdr_q"] == C.SKILL_BFDR_Q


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
