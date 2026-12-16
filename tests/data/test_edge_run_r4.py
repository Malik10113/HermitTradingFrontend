"""R4 driver (run_r4): outputs and schemas, reveal once per month and variant, Gate A, wash variant,
manifest fields, CLI help.  Synthetic lots only: no tape, no network, no var/ writes (tmp_path)."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import run_r4 as R4
from backend.data.copy_trade.edge import run_skill as R
from tests.data.edge_v2_fixtures import synthetic_lots

REPO = Path(__file__).resolve().parents[2]
MONTHS = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]  # burn-in 3 -> skill Apr-Jun


def _month_start(m: str) -> int:
    return int(datetime(int(m[:4]), int(m[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _multi_month_lots(*, pi: float, mu: float, n_wallets: int, lots_per_wallet: int, seed: int) -> pl.DataFrame:
    """Synthetic lots placed in each of MONTHS.  Timestamps stay within the first 27 days of the month
    and resolve one hour later, so a lot is usable from the next month start on."""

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


def _registration(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "R4_registration.json"
    path.write_text(json.dumps({"id": "R4-test", "note": "synthetic test registration"}), encoding="utf-8")
    return path


def _run(tmp_path: Path, lots: pl.DataFrame, **kwargs) -> dict:
    ledger = tmp_path / "ledger.jsonl"
    kwargs.setdefault("out_root", tmp_path / "out")
    return R4.run_r4(
        registration_path=_registration(tmp_path),
        ledger_path=ledger,
        lots=lots,
        **kwargs,
    )


def _out_dir(result: dict) -> Path:
    return Path(result["out_dir"])


@pytest.fixture(scope="module")
def lots_null() -> pl.DataFrame:
    return _multi_month_lots(pi=0.0, mu=0.1, n_wallets=400, lots_per_wallet=6, seed=11)


@pytest.fixture(scope="module")
def lots_planted() -> pl.DataFrame:
    return _multi_month_lots(pi=0.4, mu=0.2, n_wallets=80, lots_per_wallet=12, seed=21)


def test_outputs_written_with_schemas(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    result = _run(tmp_path, lots_planted)
    out = _out_dir(result)
    assert out.name == result["layer_version"][7:23]

    skill = pl.read_parquet(out / "skill_v2.parquet")
    pi = pl.read_parquet(out / "pi.parquet")
    C.check_schema(skill, C.SKILL_V2_SCHEMA)
    C.check_schema(pi, C.SKILL_PI_SCHEMA)
    assert sorted(skill["month"].unique().to_list()) == ["2026-04", "2026-05", "2026-06"]
    assert pi["month"].to_list() == ["2026-04", "2026-05", "2026-06"]
    assert skill["p_skilled"].null_count() == 0

    diag = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))
    assert {"pi_by_month", "calibration_p_skilled", "r2_skilled_set_comparison", "gate"} <= set(diag)
    assert diag["r2_skilled_set_comparison"] == "not_available"
    assert diag["calibration_p_skilled"], "calibration rows expected for skill months with lots"
    for row in diag["calibration_p_skilled"]:
        assert 0 <= row["p_skilled_decile"] <= 9
        assert row["n_lots"] > 0

    note = (out / "note.md").read_text(encoding="utf-8")
    assert "Gate A" in note and "profitable" in note  # no profit claim, but the disclaimer is present
    assert (out / "manifest.json").is_file()
    assert not (out / "price_sensitivity.parquet").exists()
    assert result["kyle_status"] == "off"


def test_kyle_on_injected_lots_is_not_available(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    result = _run(tmp_path, lots_planted, kyle=True)
    assert result["kyle_status"] == "not_available"
    assert not (_out_dir(result) / "price_sensitivity.parquet").exists()


def test_reveal_once_per_month_and_variant(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    ledger = tmp_path / "ledger.jsonl"
    reg = _registration(tmp_path)
    kwargs = dict(registration_path=reg, ledger_path=ledger, lots=lots_planted, out_root=tmp_path / "out")

    R4.run_r4(**kwargs)
    first = L.read_ledger(ledger)
    test_months = [m for m in MONTHS if m in C.TEST_MONTHS]
    assert sorted(r.split for r in first) == sorted(test_months)
    assert all(r.variant == "r4_skill_v2" for r in first)
    assert all(r.reveal_index == 1 for r in first)

    # Same variant again: the existing reveal is returned, nothing is appended.
    R4.run_r4(**kwargs)
    assert len(L.read_ledger(ledger)) == len(first)

    # A new variant on the same registration and months is a further reveal.
    R4.run_r4(**kwargs, variant="r4_alt")
    records = L.read_ledger(ledger)
    assert len(records) == 2 * len(first)
    assert sum(r.variant == "r4_alt" for r in records) == len(first)


def test_gate_a_rule() -> None:
    assert R4._gate_a([True, True, True]) == "no_skilled_population_tripped"
    assert R4._gate_a([True, False]) == "clear"
    assert R4._gate_a([True, None]) == "clear"
    assert R4._gate_a([]) == "clear"


def test_gate_a_tripped_run_continues(tmp_path: Path, lots_planted: pl.DataFrame, monkeypatch) -> None:
    # Force the fit's near_zero flags on (every skill month), keeping the real skill and pi outputs.
    real_build = R4.SB.build_skill_v2

    def forced(lots: pl.DataFrame, months):
        skill, pi = real_build(lots, months)
        return skill, pi.with_columns(pl.lit(True).alias("near_zero"))

    monkeypatch.setattr(R4.SB, "build_skill_v2", forced)
    result = _run(tmp_path, lots_planted)
    assert result["gate_a"] == "no_skilled_population_tripped"
    out = _out_dir(result)
    pi = pl.read_parquet(out / "pi.parquet")
    assert pi["near_zero"].to_list() == [True, True, True]
    assert pl.read_parquet(out / "skill_v2.parquet").height > 0, "the run continues past a tripped Gate A"
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["gate"]["gate_a"] == "no_skilled_population_tripped"
    assert set(manifest["gate"]["near_zero_by_month"].values()) == {True}


def test_null_population_run_continues(tmp_path: Path, lots_null: pl.DataFrame) -> None:
    # Real fit on a zero-edge population: the gate is whatever the fit says; the run must finish either way.
    result = _run(tmp_path, lots_null)
    assert result["gate_a"] in {"no_skilled_population_tripped", "clear"}
    out = _out_dir(result)
    assert pl.read_parquet(out / "skill_v2.parquet").height > 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["gate"]["gate_a"] == result["gate_a"]


def test_gate_a_clear_on_planted_population(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    result = _run(tmp_path, lots_planted)
    assert result["gate_a"] == "clear"


def test_wash_variant_changes_label_and_drops_flagged_lots(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    flagged = lots_planted.with_row_index("_i").with_columns((pl.col("_i") % 10 == 0).alias("wash")).drop("_i")
    base = _run(tmp_path / "plain", flagged, wash=False)
    wash = _run(tmp_path / "wash", flagged, wash=True)
    assert base["variant"] == "r4_skill_v2"
    assert wash["variant"] == "r4_wash"
    assert wash["layer_version"] != base["layer_version"]
    ledger_records = L.read_ledger(tmp_path / "wash" / "ledger.jsonl")
    assert all(r.variant == "r4_wash" for r in ledger_records)

    m_base = json.loads((_out_dir(base) / "manifest.json").read_text(encoding="utf-8"))
    m_wash = json.loads((_out_dir(wash) / "manifest.json").read_text(encoding="utf-8"))
    assert m_wash["row_counts"]["lots_fit"] < m_base["row_counts"]["lots_fit"]
    assert m_wash["row_counts"]["lots_all"] == m_base["row_counts"]["lots_all"]


def test_manifest_has_registration_hash_and_git_fields(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    reg = _registration(tmp_path)
    result = _run(tmp_path, lots_planted)
    manifest = json.loads((_out_dir(result) / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["registration_hash"] == R.registration_hash(reg)
    assert manifest["registration_hash"].startswith("sha256:")
    sha, dirty = R._code_state()
    assert manifest["git"] == {"sha": sha, "dirty": dirty}
    assert manifest["seed"] == C.SEED
    assert manifest["contracts_versions"] == {"v1": C.CONTRACTS_VERSION, "v2": C.CONTRACTS_V2_VERSION, "v3": C.CONTRACTS_V3_VERSION}
    assert manifest["inputs"]["kind"] == "injected"
    assert set(manifest["outputs"]) == {"skill_v2.parquet", "pi.parquet", "diagnostics.json", "note.md"}
    assert manifest["row_counts"]["skill_v2"] == pl.read_parquet(_out_dir(result) / "skill_v2.parquet").height


def test_max_lots_is_deterministic(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    a = _run(tmp_path / "a", lots_planted, max_lots=200)
    b = _run(tmp_path / "b", lots_planted, max_lots=200)
    assert a["row_counts"]["lots_all"] == 200
    assert a["layer_version"] == b["layer_version"]
    assert pl.read_parquet(_out_dir(a) / "skill_v2.parquet").equals(pl.read_parquet(_out_dir(b) / "skill_v2.parquet"))


def test_excluded_month_is_rejected(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    with pytest.raises(ValueError, match="excluded"):
        _run(tmp_path, lots_planted, months=["2026-10"])


def _synthetic_tape(path: Path, months: list[str], *, n_wallets: int = 30, fills_per_month: int = 200) -> None:
    """A small trader-tape parquet (TRADER_TAPE columns) in tmp_path: one taker and one maker row per fill.

    Each condition belongs to one month and one token; its settlement is constant within the token;
    ``resolved_ts`` is 10 days into its month.  Deterministic (numpy default_rng with a fixed seed)."""

    import numpy as np

    rng = np.random.default_rng(5)
    rows: list[dict] = []
    for k, m in enumerate(months):
        start = _month_start(m)
        for f in range(fills_per_month):
            slot = f % 20
            cid = f"0x{m}-c{slot:02d}"
            sym = "YES" if slot % 2 == 0 else "NO"
            ts = start + int(rng.integers(0, 20 * 86400))
            price = round(float(rng.uniform(0.1, 0.9)), 4)
            shares = float(rng.integers(5, 50))
            base = {
                "condition_id": cid, "token_symbol": sym, "match_key": f"{m}|{slot:02d}", "leg": "home",
                "league": "epl", "timestamp": ts, "log_index": f, "tx_fingerprint": k * 100000 + f + 1,
                "exec_price": price, "token_amount": shares, "cost_usd": round(price * shares, 6),
                "token_settlement": float(slot % 2), "settlement_known": True,
                "resolved_ts": start + 10 * 86400,
            }
            taker = f"0xw{int(rng.integers(0, n_wallets)):03d}"
            maker = f"0xw{int(rng.integers(0, n_wallets)):03d}"
            rows.append({**base, "wallet": taker, "role": "taker", "side": "BUY"})
            rows.append({**base, "wallet": maker, "role": "maker", "side": "SELL"})
    pl.DataFrame(rows).write_parquet(path)


def test_tape_path_end_to_end_on_synthetic_tape(tmp_path: Path, monkeypatch) -> None:
    from backend import config

    tape = tmp_path / "tape" / "trader_tape_events.parquet"
    tape.parent.mkdir(parents=True, exist_ok=True)
    _synthetic_tape(tape, ["2026-01", "2026-02", "2026-03", "2026-04"])
    monkeypatch.setattr(config, "TRADER_TAPE_EVENTS_PATH", tape)
    result = R4.run_r4(
        registration_path=_registration(tmp_path),
        out_root=tmp_path / "out",
        ledger_path=tmp_path / "ledger.jsonl",
        kyle=True,
    )
    assert result["months_processed"] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert result["skill_months"] == ["2026-04"]
    assert result["kyle_status"] == "written"
    out = _out_dir(result)
    skill = pl.read_parquet(out / "skill_v2.parquet")
    C.check_schema(skill, C.SKILL_V2_SCHEMA)
    assert skill.height > 0
    shares = skill["maker_share"].drop_nulls()
    assert shares.len() > 0 and shares.min() >= 0.0 and shares.max() <= 1.0
    assert (out / "price_sensitivity.parquet").is_file()
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["inputs"]["kind"] == "tape"
    assert manifest["inputs"]["rows"] == 2 * 4 * 200
    assert sorted(r["split"] for r in manifest["reveals"].values()) == ["2026-01", "2026-02", "2026-03", "2026-04"]


def test_streaming_tokens_match_spine_build_tokens(tmp_path: Path, monkeypatch) -> None:
    """The one-pass token build in run_r4 must equal spine.build_tokens on the same tape."""
    from backend.data.copy_trade.edge import spine as S

    tape = tmp_path / "tape" / "trader_tape_events.parquet"
    tape.parent.mkdir(parents=True, exist_ok=True)
    months = ["2026-01", "2026-02"]
    _synthetic_tape(tape, months)
    ours = R4._build_tokens(tape, months)
    reference = S.build_tokens(S.load_spine(tape, months=months), tape)
    C.check_schema(ours, C.TOKENS_SCHEMA)
    assert ours.equals(reference)


def test_wash_flags_match_skill_bayes_wash_mask() -> None:
    """The linear wash flags in run_r4 must equal skill_bayes.wash_mask (the reference) on small fills."""
    import numpy as np
    from backend.data.copy_trade.edge import skill_bayes as SB

    rng = np.random.default_rng(9)
    n = 400
    fills = pl.DataFrame(
        {
            "wallet": [f"0xw{i}" for i in rng.integers(0, 4, n)],
            "token_key": [f"t{i}" for i in rng.integers(0, 3, n)],
            "side": [("BUY" if s else "SELL") for s in rng.integers(0, 2, n)],
            "price": [float(p) for p in rng.choice([0.3, 0.5, 0.7], n)],
            "ts_s": rng.integers(0, 600, n).astype("int64"),
            "tx_fingerprint": rng.integers(0, 150, n).astype("uint64"),
            "log_index": rng.integers(0, 2, n).astype("int32"),
        }
    )
    ours = R4._wash_flags(fills, window_s=60).to_list()
    reference = SB.wash_mask(fills, window_s=60).to_list()
    assert ours == reference
    assert any(reference) and not all(reference)


def test_cli_help_smoke() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "edge_r4.py"), "--help"],
        capture_output=True, text=True, timeout=300, cwd=REPO,
    )
    assert proc.returncode == 0, proc.stderr
    for flag in ("--registration", "--out", "--ledger", "--variant", "--wash", "--kyle", "--months", "--max-lots"):
        assert flag in proc.stdout


def _one_y_per_cell(lots: pl.DataFrame) -> pl.DataFrame:
    # The exact likelihood needs one outcome per wallet x match x token cell: give every lot its own token.
    return lots.with_row_index("_i").with_columns(
        pl.format("{}#{}", pl.col("token_key"), pl.col("_i")).alias("token_key")
    ).drop("_i")


def test_v3_exact_with_floor_records_params_and_floor_counts(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    lots = _one_y_per_cell(lots_planted)
    # One wallet with a single early lot: below the floor in every skill month.
    thin = lots.sort("resolved_ts_s").head(1).with_columns(pl.lit("thin-wallet").alias("wallet"))
    lots = pl.concat([lots, thin])
    res = _run(tmp_path, lots, variant="r4_skill_v3_floor", likelihood="exact",
               min_lots=C.SKILL_V3_MIN_LOTS, min_matches=C.SKILL_V3_MIN_MATCHES)
    out = _out_dir(res)
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["params"]["likelihood"] == "exact"
    assert manifest["params"]["min_lots"] == C.SKILL_V3_MIN_LOTS
    diag = json.loads((out / "diagnostics.json").read_text())
    assert diag["likelihood"] == "exact"
    counts = diag["floor_counts_by_month"]
    assert set(counts) == set(res["skill_months"])
    pi = pl.read_parquet(out / "pi.parquet")
    for row in pi.to_dicts():
        c = counts[row["month"]]
        assert 0 <= c["n_excluded"] <= c["n_wallets"]
        assert row["n_wallets"] == c["n_wallets"] - c["n_excluded"]
    assert sum(c["n_excluded"] for c in counts.values()) >= 1, "fixture must exercise the floor"
    skill = pl.read_parquet(out / "skill_v2.parquet")
    assert skill.height > 0
    assert skill.filter(pl.col("wallet") == "thin-wallet").height == 0, "below-floor wallet is not fitted"


def test_v2_params_unchanged_by_v3_options(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    res = _run(tmp_path, lots_planted, max_lots=200)
    manifest = json.loads((_out_dir(res) / "manifest.json").read_text())
    assert not {"likelihood", "min_lots", "min_matches"} & set(manifest["params"])


def test_v3_floor_needs_both_thresholds(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    with pytest.raises(ValueError):
        _run(tmp_path, lots_planted, min_lots=20)
    with pytest.raises(ValueError):
        _run(tmp_path, lots_planted, likelihood="beta")


def test_v3_default_label_is_relabelled_to_registered_variant(tmp_path: Path, lots_planted: pl.DataFrame) -> None:
    lots = _one_y_per_cell(lots_planted)
    res = _run(tmp_path, lots, likelihood="exact")
    assert res["variant"] == R4.VARIANT_V3_EXACT
    manifest = json.loads((_out_dir(res) / "manifest.json").read_text())
    assert manifest["contracts_versions"]["v3"] == C.CONTRACTS_V3_VERSION
