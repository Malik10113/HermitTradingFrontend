"""Convention grid runner and CLI (C2 output).

Tiny synthetic rules keep these fast; the CLI test runs the checked-in
Funding Predicts 10K file at a small path count and writes only to ``tmp_path``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import polars as pl
import pytest

from backend.data.challenge.closed_forms import zero_edge_ceiling
from backend.data.challenge.engine import SimSummary
from backend.data.challenge.grid import default_convention_grid, run_grid
from backend.data.challenge.loader import load_conflicts, load_rules, rules_hash
from backend.data.challenge.policies import FixedSharesPolicy, TargetCappedPolicy
from backend.data.challenge.rules import Conventions, FirmRules

REPO = Path(__file__).resolve().parents[2]
FP_FILE = REPO / "docs" / "challenge" / "firms" / "fundingpredicts_10k.json"
CLI_PATH = REPO / "scripts" / "challenge_grid.py"

ENTRY_CAP_CONFLICT = {
    "field": "entry_cap",
    "values": [0.85, 0.9],
    "sources": ["https://fundingpredicts.com/faq"],
}
OTHER_CONFLICT = {
    "field": "fee_rate",
    "values": [0.05, 0.1],
    "sources": ["https://fundingpredicts.com/faq"],
}


def _rules(**kw) -> FirmRules:
    base = dict(
        firm="synthetic",
        plan="grid",
        start_balance_usd=10_000.0,
        target_usd=600.0,
        max_drawdown_usd=400.0,
        drawdown_kind="static",
        drawdown_lock_at_start=False,
        fee_rate=0.05,
        max_days=10,
    )
    base.update(kw)
    return FirmRules(**base)


def _load_cli():
    spec = importlib.util.spec_from_file_location("htf_challenge_grid", CLI_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- grid -----------------------------------------------------------------


def test_grid_without_conflicts_has_4_rows_in_fixed_order():
    # Owner decisions 2026-12-18: mark is bid only (worst value), fee multiplier 1.0 only.
    grid = default_convention_grid(_rules())
    assert len(grid) == 2 * 2 * 1 * 1 * 1
    assert len(set(grid)) == len(grid)
    assert all(c.entry_cap_override is None for c in grid)
    assert all(c.mark == "bid" and c.fee_multiplier == 1.0 for c in grid)
    # breach outermost, then monitoring
    assert [(c.breach, c.monitoring) for c in grid] == [
        ("strict", "continuous"),
        ("strict", "eod"),
        ("inclusive", "continuous"),
        ("inclusive", "eod"),
    ]


def test_grid_with_entry_cap_conflict_adds_distinct_values_in_order():
    grid = default_convention_grid(_rules(), [ENTRY_CAP_CONFLICT])
    assert len(grid) == 2 * 2 * 1 * 1 * 3
    assert len(set(grid)) == len(grid)
    caps = [c.entry_cap_override for c in grid]
    assert [None, 0.85, 0.9] == list(dict.fromkeys(caps))
    # entry cap is the innermost axis
    assert caps[:3] == [None, 0.85, 0.9]
    assert grid[-1] == Conventions(
        breach="inclusive",
        monitoring="eod",
        mark="bid",
        fee_multiplier=1.0,
        entry_cap_override=0.9,
    )


def test_grid_ignores_non_entry_cap_conflicts_and_dedupes_cap_values():
    dup = {"field": "entry_cap", "values": [0.9, 0.9, 0.85], "sources": ["https://x.example/a"]}
    grid = default_convention_grid(_rules(), [OTHER_CONFLICT, dup])
    assert len(grid) == 2 * 2 * 1 * 1 * 3  # None, 0.9, 0.85 only
    assert len(set(grid)) == len(grid)
    assert [c.entry_cap_override for c in grid[:3]] == [None, 0.9, 0.85]


def test_grid_is_deterministic():
    a = default_convention_grid(_rules(), [ENTRY_CAP_CONFLICT])
    b = default_convention_grid(_rules(), [ENTRY_CAP_CONFLICT])
    assert a == b


# --- run_grid -------------------------------------------------------------

_EXPECTED_COLUMNS = (
    {"policy", "zero_edge_ceiling", "firm", "plan", "rules_hash"}
    | set(Conventions.__dataclass_fields__)
    | set(SimSummary.__dataclass_fields__)
)


def test_run_grid_columns_rows_and_policy_order():
    rules = _rules()
    grid = default_convention_grid(rules)
    policies = {
        "zeta": FixedSharesPolicy(0.5, 0.5, 200.0),
        "alpha": TargetCappedPolicy(0.5, 0.5, 200.0),
    }
    df = run_grid(rules, policies, grid, n_paths=200, seed=7)
    assert set(df.columns) == _EXPECTED_COLUMNS
    assert df.height == len(policies) * len(grid)
    assert df["policy"].to_list()[: len(grid)] == ["alpha"] * len(grid)
    assert df["policy"].to_list()[len(grid) :] == ["zeta"] * len(grid)
    assert df["firm"].unique().to_list() == ["synthetic"]
    assert df["plan"].unique().to_list() == ["grid"]
    assert df["zero_edge_ceiling"].unique().to_list() == [zero_edge_ceiling(600.0, 400.0)]
    assert df["rules_hash"].unique().to_list() == [None]  # rules built without a hash
    assert df["n_paths"].unique().to_list() == [200]
    assert df["seed"].unique().to_list() == [7]


def test_run_grid_is_deterministic_for_same_seed():
    rules = _rules()
    grid = default_convention_grid(rules, [ENTRY_CAP_CONFLICT])
    policies = {"fair": FixedSharesPolicy(0.5, 0.5, 200.0, bets_per_day=2)}
    a = run_grid(rules, policies, grid, n_paths=200, seed=11)
    b = run_grid(rules, policies, grid, n_paths=200, seed=11)
    assert a.equals(b)


def test_run_grid_keeps_undefined_values_null_not_zero():
    rules = _rules()
    grid = default_convention_grid(rules)[:2]
    # win_prob 0 at a fair price: every path loses, so no pass and no target overshoot
    df = run_grid(rules, {"loser": FixedSharesPolicy(0.5, 0.0, 200.0)}, grid, 100, 3)
    assert df["p_pass"].to_list() == [0.0, 0.0]
    assert df["mean_overshoot_target_usd"].to_list() == [None, None]
    assert df["mean_overshoot_floor_usd"].null_count() == 0


def test_run_grid_empty_policies_returns_typed_empty_frame():
    df = run_grid(_rules(), {}, default_convention_grid(_rules()), 10, 1)
    assert df.height == 0
    assert set(df.columns) == _EXPECTED_COLUMNS


# --- CLI ------------------------------------------------------------------


def test_cli_end_to_end_writes_grid_and_manifest(tmp_path: Path):
    cli = _load_cli()
    out = tmp_path / "fp"
    code = cli.main(
        [
            "--firm",
            str(FP_FILE),
            "--policy",
            "fair84=capped:0.84:0.84:715:1",
            "--policy",
            "fair50=fixed:0.5:0.5:200:1",
            "--n-paths",
            "100",
            "--seed",
            "20261218",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    grid_path = out / "grid.parquet"
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))

    df = pl.read_parquet(grid_path)
    # 2 breach x 2 monitoring x bid x fee 1.0; the FP file has no entry-cap conflict; 2 policies
    assert df.height == manifest["row_count"] == 2 * 4
    assert manifest["grid_rows_per_policy"] == 4
    assert set(df["policy"].unique().to_list()) == {"fair84", "fair50"}
    assert set(df.columns) == _EXPECTED_COLUMNS

    assert hashlib.sha256(grid_path.read_bytes()).hexdigest() == manifest["grid_sha256"]
    assert manifest["schema"] == "challenge_grid_manifest_v1"
    rules = load_rules(FP_FILE)
    assert manifest["rules_hash"] == rules.rules_hash == rules_hash(
        json.loads(FP_FILE.read_text(encoding="utf-8"))
    )
    assert manifest["firm"] == "Funding Predicts"
    assert manifest["plan"] == "Standard 10K"
    assert manifest["seed"] == 20261218
    assert manifest["n_paths"] == 100
    assert manifest["rules_path"].endswith("docs/challenge/firms/fundingpredicts_10k.json")
    assert manifest["conflicts"] == []  # resolved by the archived first-party sources
    assert [p["name"] for p in manifest["policies"]] == ["fair84", "fair50"]
    assert manifest["policies"][0]["kind"] == "capped"
    assert manifest["policies"][0]["half_spread"] == 0.0
    assert manifest["created_at"].endswith("Z")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", manifest["created_at"])
    assert manifest["git_sha"] is None or re.fullmatch(r"[0-9a-f]{40}", manifest["git_sha"])
    assert manifest["fee_convention"]["1.0"] == "published formula fee_rate*p*(1-p)"
    assert set(manifest["fee_convention"]) == {"1.0"}  # published fee only (owner decision)
    # no leftover temp files from atomic writes
    assert sorted(p.name for p in out.iterdir()) == ["grid.parquet", "manifest.json"]


def test_cli_is_deterministic_for_same_seed(tmp_path: Path):
    cli = _load_cli()
    args = ["--firm", str(FP_FILE), "--policy", "fair50=fixed:0.5:0.5:200:1", "--n-paths", "50", "--seed", "5"]
    assert cli.main(args + ["--out", str(tmp_path / "a")]) == 0
    assert cli.main(args + ["--out", str(tmp_path / "b")]) == 0
    a = json.loads((tmp_path / "a" / "manifest.json").read_text("utf-8"))
    b = json.loads((tmp_path / "b" / "manifest.json").read_text("utf-8"))
    assert a["grid_sha256"] == b["grid_sha256"]


@pytest.mark.parametrize(
    "bad",
    [
        "fair=bogus:0.5:0.5:200:1",
        "fair=fixed:1.5:0.5:200:1",
        "fair=fixed:0.5:0.5:200:0",
        "fair=fixed:0.5:0.5:200",
        "bad name=fixed:0.5:0.5:200:1",
        "fair=fixed:0.5:nan:200:1",
        "fair=fixed:0.05:0.05:200:1:0.06",  # grid-002: negative bid mark
        "fair=fixed:0.0:0.5:200:1",
        "fair=fixed:0.5:0.5:0:1",
    ],
)
def test_cli_rejects_bad_policy(bad: str, tmp_path: Path):
    cli = _load_cli()
    code = cli.main(
        ["--firm", str(FP_FILE), "--policy", bad, "--seed", "1", "--n-paths", "10", "--out", str(tmp_path / "x")]
    )
    assert code == 2
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("seed", ["-1", str(2**63)])
def test_cli_rejects_out_of_range_seed(seed: str, tmp_path: Path):  # grid-001
    cli = _load_cli()
    code = cli.main(
        ["--firm", str(FP_FILE), "--policy", "fair=fixed:0.5:0.5:200:1", "--seed", seed, "--n-paths", "10", "--out", str(tmp_path / "x")]
    )
    assert code == 2
    assert not (tmp_path / "x").exists()


def test_parse_policy_records_spec_as_parsed():
    cli = _load_cli()
    name, record, policy = cli.parse_policy("cap=capped:0.84:0.84:715:2:0.01")
    assert name == "cap"
    assert record["bets_per_day"] == 2 and record["half_spread"] == 0.01
    assert isinstance(policy, TargetCappedPolicy)
    assert policy.half_spread == 0.01


def test_loaded_conflicts_match_fp_grid_size():
    caps = [c for c in load_conflicts(FP_FILE) if c["field"] == "entry_cap"]
    assert len(default_convention_grid(load_rules(FP_FILE), caps)) == 4


def test_parse_policy_accepts_max_risk_and_rejects_non_positive():
    cli = _load_cli()
    name, record, policy = cli.parse_policy("fav=capped:0.84:0.84:715:1:0.01:100")
    assert name == "fav" and record["max_risk_usd"] == 100.0 and policy.max_risk_usd == 100.0
    _, record, policy = cli.parse_policy("fav=fixed:0.5:0.5:200:1")
    assert record["max_risk_usd"] is None and policy.max_risk_usd is None
    with pytest.raises(cli.CliError):
        cli.parse_policy("fav=fixed:0.5:0.5:200:1:0.0:0")
