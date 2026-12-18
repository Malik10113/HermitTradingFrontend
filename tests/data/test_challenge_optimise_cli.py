"""Policy search CLI (C4 output).

Runs the checked-in Funding Predicts 10K file at a small path count and writes
only to ``tmp_path``. Never touches ``var/`` and never reaches the network.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import polars as pl

from backend.data.challenge.grid import default_convention_grid
from backend.data.challenge.loader import load_conflicts, load_rules
from backend.data.challenge.optimiser import ROBUST_COLUMNS

REPO = Path(__file__).resolve().parents[2]
FP_FILE = REPO / "docs" / "challenge" / "firms" / "fundingpredicts_10k.json"
CLI_PATH = REPO / "scripts" / "challenge_optimise.py"

MANIFEST_KEYS = {
    "schema",
    "firm",
    "plan",
    "rules_path",
    "rules_hash",
    "conflicts",
    "space",
    "space_hash",
    "seed",
    "n_paths",
    "grid_cells",
    "candidate_count",
    "edge_basis",
    "edge_note",
    "objective",
    "not_modelled",
    "robust_choice",
    "git_sha",
    "created_at",
    "search_file",
    "search_rows",
    "search_sha256",
    "robust_file",
    "robust_rows",
    "robust_sha256",
    "argv",
}


def _load_cli():
    spec = importlib.util.spec_from_file_location("htf_challenge_optimise", CLI_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _argv(out: Path, *extra: str, prices=("0.5", "0.8"), edges=None) -> list[str]:
    args = ["--firm", str(FP_FILE), "--kind", "fixed", "--kind", "capped"]
    for price in prices:
        args += ["--price", price]
    args += ["--risk", "50", "--bets-per-day", "1", "--seed", "1", "--n-paths", "200", "--out", str(out)]
    for edge in edges or ():
        args += ["--edge", edge]
    return args + list(extra)


def _run_ok(tmp_path: Path, **kw) -> tuple[Path, dict]:
    cli = _load_cli()
    out = tmp_path / "out"
    returned = cli.run(_argv(out, **kw))
    assert returned == out
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    return out, manifest


def test_end_to_end_writes_three_files_and_manifest(tmp_path):
    out, manifest = _run_ok(tmp_path)
    assert {p.name for p in out.iterdir()} == {"search.parquet", "robust.parquet", "manifest.json"}
    assert set(manifest) == MANIFEST_KEYS

    rules = load_rules(FP_FILE)
    grid = default_convention_grid(rules, load_conflicts(FP_FILE))
    assert manifest["schema"] == "challenge_optimise_manifest_v1"
    assert manifest["firm"] == rules.firm and manifest["plan"] == rules.plan
    assert manifest["rules_hash"] == rules.rules_hash
    assert manifest["rules_path"] == "docs/challenge/firms/fundingpredicts_10k.json"
    assert manifest["conflicts"] == load_conflicts(FP_FILE)
    assert manifest["space"] == {
        "kinds": ["fixed", "capped"],
        "prices": [0.5, 0.8],
        "risks_usd": [50.0],
        "bets_per_day": [1],
        "edges": [0.0],
        "half_spread": 0.0,
    }
    assert manifest["seed"] == 1 and manifest["n_paths"] == 200
    assert manifest["grid_cells"] == len(grid) == 4
    assert manifest["candidate_count"] == 4
    assert manifest["edge_basis"] == "scenario"
    assert manifest["edge_note"] == "C3 edge map not built; edges are scenario inputs, not estimates"
    assert manifest["objective"] == "p_pass"
    assert manifest["not_modelled"] == [
        "dynamic programming over account state",
        "edge posterior",
        "P(paid | pass)",
    ]
    assert manifest["created_at"].endswith("Z")
    assert manifest["argv"][0] == "--firm"

    search = pl.read_parquet(out / "search.parquet")
    robust = pl.read_parquet(out / "robust.parquet")
    assert search.height == manifest["candidate_count"] * manifest["grid_cells"] == 16
    assert manifest["search_rows"] == search.height
    assert manifest["robust_rows"] == robust.height
    assert robust.columns == list(ROBUST_COLUMNS)
    assert manifest["search_sha256"] == _sha(out / "search.parquet")
    assert manifest["robust_sha256"] == _sha(out / "robust.parquet")
    assert manifest["space_hash"] and len(manifest["space_hash"]) == 64

    # One rank-1 row per edge, and the manifest carries exactly those rows.
    assert robust.filter(pl.col("rank") == 1).height == len(manifest["space"]["edges"]) == 1
    assert manifest["robust_choice"] == robust.filter(pl.col("rank") == 1).to_dicts()


def test_same_args_give_identical_parquet(tmp_path):
    cli = _load_cli()
    first = tmp_path / "first"
    second = tmp_path / "second"
    cli.run(_argv(first))
    cli.run(_argv(second))
    assert _sha(first / "search.parquet") == _sha(second / "search.parquet")
    assert _sha(first / "robust.parquet") == _sha(second / "robust.parquet")
    a = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    b = json.loads((second / "manifest.json").read_text(encoding="utf-8"))
    assert a["space_hash"] == b["space_hash"]
    assert a["search_sha256"] == b["search_sha256"]


def test_default_edge_is_zero_and_recorded_as_scenario(tmp_path):
    _, manifest = _run_ok(tmp_path)
    out = tmp_path / "out"
    search = pl.read_parquet(out / "search.parquet")
    assert set(search["edge"].to_list()) == {0.0}
    assert manifest["space"]["edges"] == [0.0]
    assert manifest["edge_basis"] == "scenario"


def test_each_edge_gets_one_rank_one_row(tmp_path):
    out = tmp_path / "out"
    cli = _load_cli()
    cli.run(_argv(out, edges=("0.0", "0.02")))
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    robust = pl.read_parquet(out / "robust.parquet")
    top = robust.filter(pl.col("rank") == 1)
    assert sorted(top["edge"].to_list()) == [0.0, 0.02]
    assert {row["edge"] for row in manifest["robust_choice"]} == {0.0, 0.02}
    assert manifest["candidate_count"] == 8
    assert manifest["search_rows"] == 8 * manifest["grid_cells"] == 32


def test_duplicate_price_exits_2(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "out"
    argv = _argv(out, prices=("0.5", "0.5"))
    assert cli.main(argv) == 2
    assert "challenge_optimise:" in capsys.readouterr().err
    assert not out.exists()


def test_n_paths_zero_exits_2(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "out"
    argv = _argv(out, "--n-paths", "0")
    # The later --n-paths wins in argparse; the value under test is 0.
    assert cli.main(argv) == 2
    assert "--n-paths must be >= 1" in capsys.readouterr().err
    assert not out.exists()


def test_price_above_entry_cap_only_exits_2(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "out"
    # FP entry cap is 0.85; a single price above it leaves no candidate.
    assert cli.main(_argv(out, prices=("0.9",))) == 2
    assert "challenge_optimise:" in capsys.readouterr().err
    assert not out.exists()


def test_non_finite_edge_exits_2(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "out"
    assert cli.main(_argv(out, "--edge", "nan")) == 2
    assert "must be finite" in capsys.readouterr().err
    assert not out.exists()


def test_seed_out_of_range_exits_2(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "out"
    argv = _argv(out)
    argv[argv.index("--seed") + 1] = str(2**63)
    assert cli.main(argv) == 2
    assert "--seed must be in" in capsys.readouterr().err
    assert not out.exists()
