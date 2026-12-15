"""Known-answer and invariant tests for the R3 driver (G3E): run_models.py and scripts/edge_r3.py.

Synthetic data only, built inline under ``tmp_path``.  The edge function is a fake that computes
``edge = y - a - fee`` from the synthetic feature rows and checks the reveal guard; everything
else (folds, play and edge models, decisions, baselines, matching, evaluation, manifest, note,
ledger) is the real code path.  Nothing here touches var/ or the sibling repo.
"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import attribution as A
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import run_models as R

ROOT = Path(__file__).resolve().parents[2]
TRAIN_MONTHS = ("2025-11", "2025-12")
TEST_MONTHS = ("2026-01", "2026-02")
ALL_MONTHS = TRAIN_MONTHS + TEST_MONTHS
REG = {"name": "R3 test registration", "effect_size_per_share": 0.05}
NOW = "2026-12-15T12:00:00Z"
N_TEST_MATCHES = 1300  # powered: every test verdict is computed, not 'underpowered'
BOOK_FEATURES = ("bid_depth_usd", "ask_depth_usd", "spread", "depth_imbalance")


def _month_start(month: str) -> int:
    import datetime as dt

    return int(dt.datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=dt.timezone.utc).timestamp())


def _matches() -> pl.DataFrame:
    rows = []
    for k, month in enumerate(ALL_MONTHS):
        kickoff = _month_start(month) + 15 * 86400 + 15 * 3600
        rows.append(
            {
                "match_key": f"m{k}-{month}",
                "league": "epl",
                "kickoff_s": kickoff,
                "end_s": kickoff + 6300,
                "lifecycle_status": "observed",
                "month": month,
            }
        )
    return C.conform(pl.DataFrame(rows), C.MATCHES_SCHEMA)


def _feature_frame(month: str, seed: int) -> pl.DataFrame:
    """Synthetic feature rows for the matches of ``month``; planted signal in ``sk_buy_usd_300s``."""

    rng = np.random.default_rng(seed)
    matches = _matches().filter(pl.col("month") == month)
    rows: list[dict] = []
    for mrow in matches.iter_rows(named=True):
        k = mrow["match_key"]
        kickoff = mrow["kickoff_s"]
        for sym in ("YES", "NO"):
            token = f"cond-{k}:{sym}"
            for step in range(40):
                ts = kickoff - 3600 + 60 * step
                m = float(rng.uniform(0.2, 0.8))
                sk = float(rng.uniform(0.0, 10.0)) if rng.uniform() < 0.5 else 0.0
                label = int(sk > 0.0 and rng.uniform() < 0.7)
                p_true = min(0.95, max(0.05, m + (0.15 if label else -0.05)))
                y = float(rng.uniform() < p_true)
                row = {
                    "token_key": token,
                    "match_key": k,
                    "ts_s": ts,
                    "step_s": 60,
                    "weight": 1.0,
                    "dense": False,
                    "trigger_kind": None,
                    "phase": "pre_match" if ts < kickoff else "in_play",
                    "month": month,
                    "league": "epl",
                    "label": label,
                    "y": y,
                    "m": m,
                    "a_obs": m + 0.01,
                    "a_obs_source": "book",
                    "fee_obs": 0.0,
                    "sk_buy_usd_300s": sk,
                }
                for name in C.MODEL_FEATURES:
                    if name == "sk_buy_usd_300s":
                        continue
                    if name == "goal_diff":
                        row[name] = int(rng.integers(-2, 3))
                        continue
                    if name in BOOK_FEATURES and month in TRAIN_MONTHS:
                        row[name] = None  # no book before 2026: all-null, dropped in training
                    elif rng.uniform() < 0.1:
                        row[name] = None
                    elif name.startswith("secs") or name.startswith("sk_") or name.startswith("taker") or name.startswith("prints"):
                        row[name] = float(rng.uniform(0.0, 50.0))
                    else:
                        row[name] = float(rng.normal())
                rows.append(row)
    schema = C.feature_schema()
    for col in schema:
        for row in rows:
            row.setdefault(col, None)
    frame = pl.DataFrame(rows, schema_overrides={c: schema[c] for c in schema}, strict=False)
    return C.conform(frame, schema)


def _write_features(root: Path, variant_dir: str) -> Path:
    feat_dir = root / variant_dir
    for i, month in enumerate(ALL_MONTHS):
        part_dir = feat_dir / f"month={month}"
        part_dir.mkdir(parents=True, exist_ok=True)
        _feature_frame(month, seed=100 + i).write_parquet(part_dir / "part-0.parquet")
    return feat_dir


def _write_base(root: Path) -> Path:
    base = root / "base"
    base.mkdir(parents=True)
    _matches().write_parquet(base / "matches.parquet")
    (base / "manifest.json").write_text(
        json.dumps({"version": "base-test-v1", "spine_version": "spine-test-v1", "months": list(ALL_MONTHS), "tape_months": list(ALL_MONTHS)}),
        encoding="utf-8",
    )
    return base


def _write_skill(root: Path) -> Path:
    skill = root / "skill"
    skill.mkdir(parents=True)
    rows = []
    for k, month in enumerate(ALL_MONTHS):
        if month not in TEST_MONTHS:
            continue
        match = f"m{k}-{month}"
        ts = _month_start(month) + 15 * 86400 + 15 * 3600 - 1800
        rows.append(
            {"wallet": "w1", "token_key": f"cond-{match}:YES", "match_key": match, "ts_s": ts,
             "price": 0.5, "usd": 10.0, "weight": 1.0, "month": month}
        )
    pl.DataFrame(rows).pipe(lambda f: C.conform(f, C.SKILLED_BUYS_SCHEMA)).write_parquet(skill / "skilled_buys.parquet")
    return skill


def _write_reg(root: Path) -> Path:
    path = root / "R3_registration.json"
    path.write_text(json.dumps(REG, sort_keys=True), encoding="utf-8")
    return path


def _fake_edge_factory(features: dict[str, pl.DataFrame], calls: list[dict]):
    """edge = y - a - fee from the synthetic feature rows; checks the reveal guard per call."""

    index = pl.concat(list(features.values())).select("token_key", "ts_s", "y", "a_obs", "fee_obs", "match_key")

    def fake(base_dir, month, decisions, *, delay_s, reveal=None):
        if reveal is None or reveal.split != month:
            raise PermissionError(f"outcome access to {month} without its reveal")
        calls.append({"month": month, "delay_s": int(delay_s), "n": decisions.height})
        if decisions.height == 0:
            return C.empty_frame(C.EDGE_ROW_SCHEMA)
        joined = decisions.select("token_key", "match_key", "ts_s").join(
            index.select("token_key", "ts_s", "y", "a_obs", "fee_obs"), on=["token_key", "ts_s"], how="left", validate="1:1"
        )
        out = joined.select(
            "token_key",
            "match_key",
            "ts_s",
            pl.lit(int(delay_s), dtype=pl.Int32).alias("delay_s"),
            (pl.col("ts_s") + int(delay_s)).alias("exec_ts_s"),
            pl.col("a_obs").alias("a"),
            pl.lit("book").alias("exec_source"),
            pl.lit(1.0).alias("fill_frac"),
            pl.lit(0.0).alias("fee_rate"),
            pl.col("fee_obs").alias("fee"),
            pl.col("y"),
            (pl.col("y") - pl.col("a_obs") - pl.col("fee_obs")).alias("edge_settle"),
            pl.lit(None, dtype=pl.Float64).alias("m_15m"),
            pl.lit(None, dtype=pl.Float64).alias("edge_15m"),
            pl.lit(None, dtype=pl.Float64).alias("m_kickoff"),
            pl.lit(None, dtype=pl.Float64).alias("edge_kickoff"),
            pl.lit(None, dtype=pl.Utf8).alias("null_reason"),
        )
        return C.conform(out, C.EDGE_ROW_SCHEMA)

    return fake


def _empty_spine(base_dir, months):
    return C.empty_frame(C.SPINE_SCHEMA)


@pytest.fixture()
def world(tmp_path):
    base = _write_base(tmp_path)
    feat = _write_features(tmp_path, "base60")
    skill = _write_skill(tmp_path)
    reg = _write_reg(tmp_path)
    features = {m: pl.read_parquet(feat / f"month={m}" / "part-0.parquet") for m in ALL_MONTHS}
    return {"tmp": tmp_path, "base": base, "feat_root": tmp_path, "skill": skill, "reg": reg,
            "ledger": tmp_path / "ledger.jsonl", "features": features}


def _run(world, *, out_name="out", n_test=N_TEST_MATCHES, calls=None, variants=("base60",), **kw):
    calls = [] if calls is None else calls
    fake = _fake_edge_factory(world["features"], calls)
    return R.run_r3(
        base_dir=world["base"],
        feat_dirs={"base60": world["feat_root"] / "base60"},
        skill_dir=world["skill"],
        registration_path=world["reg"],
        out_dir=world["tmp"] / out_name,
        ledger_path=world["ledger"],
        now_utc=NOW,
        variants=variants,
        edge_rows_fn=fake,
        spine_fn=_empty_spine,
        n_test_matches=n_test,
        copied_trades=None,
        **kw,
    ), calls


# ---------------------------------------------------------------------------
# helpers: registration hash, weighted quantile, reveal
# ---------------------------------------------------------------------------


def test_registration_hash_is_content_based(tmp_path):
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    a.write_text(json.dumps({"x": 1, "y": 2}), encoding="utf-8")
    b.write_text(json.dumps({"y": 2, "x": 1}, indent=4), encoding="utf-8")
    assert R.registration_hash(a) == R.registration_hash(b)
    b.write_text(json.dumps({"x": 1, "y": 3}), encoding="utf-8")
    assert R.registration_hash(a) != R.registration_hash(b)
    assert R.registration_hash(a).startswith("sha256:")


def test_weighted_quantile_known_answers():
    v = np.array([0.1, 0.2, 0.3, 0.4])
    ones = np.ones(4)
    assert R.weighted_quantile(v, ones, 0.9) == pytest.approx(0.4)
    assert R.weighted_quantile(v, ones, 0.5) == pytest.approx(0.2)
    # weights 1,1,1,5: total 8, target 7.2 -> the 0.4 row
    assert R.weighted_quantile(v, np.array([1.0, 1.0, 1.0, 5.0]), 0.9) == pytest.approx(0.4)
    # weight 0 rows and non-finite values are ignored
    assert R.weighted_quantile(np.array([0.9, 0.1, np.nan]), np.array([0.0, 1.0, 1.0]), 0.9) == pytest.approx(0.1)
    assert R.weighted_quantile(np.array([]), np.array([]), 0.9) is None
    with pytest.raises(ValueError):
        R.weighted_quantile(v, ones, 1.5)


def test_reveal_is_recorded_once_per_test_month_and_reused(world):
    summary1, _ = _run(world)
    lines_after_first = world["ledger"].read_text(encoding="utf-8").splitlines()
    assert len(lines_after_first) == len(TEST_MONTHS)
    summary2, _ = _run(world, out_name="out2")
    lines_after_second = world["ledger"].read_text(encoding="utf-8").splitlines()
    assert lines_after_second == lines_after_first, "re-run must reuse the first reveal records"
    records = L.read_ledger(world["ledger"])
    assert sorted(r.split for r in records) == sorted(TEST_MONTHS)
    assert all(r.universe == R.UNIVERSE for r in records)
    assert all(r.variant == f"r3_all_registered:{summary1['n_variants']}" for r in records)
    assert summary1["reveals"] == summary2["reveals"]


def test_get_or_record_reveal_reuses_first_record(tmp_path):
    path = tmp_path / "l.jsonl"
    h = "sha256:" + "a" * 64
    first = R.get_or_record_reveal(path, registration_hash=h, split="2026-01", variant="v", code_sha="s", code_dirty=False, now_utc=NOW)
    again = R.get_or_record_reveal(path, registration_hash=h, split="2026-01", variant="other", code_sha="s", code_dirty=True, now_utc=NOW)
    assert first == again
    assert len(L.read_ledger(path)) == 1
    other = R.get_or_record_reveal(path, registration_hash=h, split="2026-02", variant="v", code_sha="s", code_dirty=False, now_utc=NOW)
    assert other.reveal_index == 1 and len(L.read_ledger(path)) == 2


# ---------------------------------------------------------------------------
# leakage, hazard gate, decisions
# ---------------------------------------------------------------------------


def test_no_test_month_row_in_any_training_frame(world, monkeypatch):
    seen: list[tuple[str, frozenset]] = []
    real_fit = R.Q.fit_q_model

    def spy(train, features, **kw):
        seen.append(("train", frozenset(train["month"].unique().to_list())))
        return real_fit(train, features, **kw)

    monkeypatch.setattr(R.Q, "fit_q_model", spy)
    _run(world)
    assert len(seen) == len(TEST_MONTHS)
    for (_, months), test_month in zip(seen, TEST_MONTHS):
        assert test_month not in months
        assert months <= set(TRAIN_MONTHS) | {m for m in TEST_MONTHS if m < test_month}


def test_hazard_cut_uses_training_rows_only(world):
    summary, _ = _run(world)
    manifest = json.loads((world["tmp"] / "out" / "r3" / "base60" / "hazard_gated" / "R3_manifest.json").read_text(encoding="utf-8"))
    cuts = manifest["extra"]["hazard_cuts"]
    assert set(cuts) == set(TEST_MONTHS)
    # Recompute the 2026-01 fold cut from its training rows alone (2025-11, 2025-12, matches in split).
    split = R.H.split_matches(_matches(), R.H.make_folds(_matches())[0], embargo_s=C.EMBARGO_S)
    train = pl.concat([world["features"][m] for m in TRAIN_MONTHS]).filter(
        pl.col("match_key").is_in(sorted(split["train"])) & pl.col("y").is_not_null() & pl.col("m").is_not_null()
    )
    play = R.PM.fit_play_model(train.filter(pl.col("label").is_not_null()), list(C.MODEL_FEATURES))
    hz = R.PM.predict_hazard(play, train).to_numpy()
    expected = R.weighted_quantile(hz, train["weight"].to_numpy(), R.HAZARD_QUANTILE)
    assert cuts["2026-01"] == pytest.approx(expected, rel=1e-9)


def test_one_decision_per_token(world):
    _run(world)
    for mv in R.MODEL_VARIANTS:
        acted = pl.read_parquet(world["tmp"] / "out" / "r3" / "base60" / mv / "acted_edge_rows.parquet")
        assert acted.height == acted["token_key"].n_unique()


def test_train_rate_subsample_is_deterministic_and_reweighted(world):
    split = R.H.split_matches(_matches(), R.H.make_folds(_matches())[0], embargo_s=C.EMBARGO_S)
    feat = world["tmp"] / "base60"
    full = R._train_frame(feat, list(TRAIN_MONTHS), split["train"], train_rate=1.0, seed=7)[0]
    a = R._train_frame(feat, list(TRAIN_MONTHS), split["train"], train_rate=0.5, seed=7)[0]
    b = R._train_frame(feat, list(TRAIN_MONTHS), split["train"], train_rate=0.5, seed=7)[0]
    assert a.equals(b)
    assert 0 < a.height < full.height
    assert set(a["weight"].unique().to_list()) == {2.0}
    with pytest.raises(ValueError):
        _run(world, train_rate=0.0)


# ---------------------------------------------------------------------------
# registered outputs
# ---------------------------------------------------------------------------


def test_manifest_has_every_registered_result_and_note_renders(world):
    _run(world)
    cell = world["tmp"] / "out" / "r3" / "base60" / "ungated"
    manifest = json.loads((cell / "R3_manifest.json").read_text(encoding="utf-8"))
    tests = {v["test"] for v in manifest["verdicts"]}
    assert tests == {"T0", "T1", "T2a:copy_all", "T2a:momentum", "T2a:price_level", "T2b"}
    assert manifest["power"]["underpowered"] is False
    assert manifest["registration_hash"] == R.registration_hash(world["reg"])
    extra = manifest["extra"]
    assert {"folds", "hazard_cuts", "reveals", "delay_sensitivity", "matched_stats", "train_rate"} <= set(extra)
    assert extra["primary"] is True
    assert [f["test_month"] for f in extra["folds"]] == list(TEST_MONTHS)
    assert all(f["n_train_rows"] > 0 for f in extra["folds"])
    assert extra["folds"][0]["q"]["dropped_features"], "all-null book features must be dropped in training"
    assert {d["delay_s"] for d in extra["delay_sensitivity"]} == set(C.DELAY_SENSITIVITY_S)
    assert set(manifest["execution"]["exec_source_counts"]) == set(C.EXEC_SOURCES)
    note = (cell / "R3_note.md").read_text(encoding="utf-8")
    assert "T0" in note and "T2b" in note
    summary = json.loads((world["tmp"] / "out" / "r3" / "summary.json").read_text(encoding="utf-8"))
    assert len(summary["verdicts"]) == 2 * 6  # two model variants x six results
    assert (world["tmp"] / "out" / "r3" / "feedback.md").read_text(encoding="utf-8").startswith("# Edge feedback")


def test_dense_absent_is_recorded_and_primary_falls_back(world):
    summary, _ = _run(world, variants=R.GRID_VARIANTS)  # only base60 features exist; dense is requested
    assert summary["primary_grid"] == "base60"
    assert "base60_dense" in summary["skipped_grid_variants"]


def test_sensitivity_and_baselines_written(world):
    _, calls = _run(world)
    delays = sorted({c["delay_s"] for c in calls})
    assert set(C.DELAY_SENSITIVITY_S) <= set(delays) and C.DELAY_PRIMARY_S in delays
    base = world["tmp"] / "out" / "r3" / "base60" / "ungated" / "baselines"
    for name in ("price_level", "momentum", "copy_all"):
        assert (base / f"{name}.parquet").is_file()


def test_missing_feature_partition_fails_clearly(world):
    (world["feat_root"] / "base60" / "month=2026-02").rename(world["tmp"] / "moved")
    with pytest.raises(FileNotFoundError, match="month=2026-02"):
        _run(world)


def test_missing_skilled_buys_fails_clearly(world):
    (world["skill"] / "skilled_buys.parquet").unlink()
    with pytest.raises(FileNotFoundError, match="skilled_buys.parquet"):
        _run(world)


# ---------------------------------------------------------------------------
# attribution: markouts and cost identities
# ---------------------------------------------------------------------------


def _spine(prints: list[tuple[int, str, float]]) -> pl.DataFrame:
    rows = []
    for i, (ts, token, price) in enumerate(prints):
        cid, sym = token.split(":")
        rows.append(
            {"wallet": "w", "role": "taker", "side": "BUY", "condition_id": cid, "token_symbol": sym,
             "token_key": token, "match_key": "mx", "leg": "home", "league": "epl", "ts_s": ts,
             "log_index": i, "tx_fingerprint": 1 + i, "price": price, "shares": 1.0, "usd": price,
             "y": None, "month": "2026-01"}
        )
    return C.conform(pl.DataFrame(rows), C.SPINE_SCHEMA)


def test_markouts_are_last_print_before_horizon_minus_a():
    t = 1000
    spine = _spine([(1010, "c:YES", 0.52), (1100, "c:YES", 0.55), (1400, "c:YES", 0.60)])
    keys = pl.DataFrame({"token_key": ["c:YES"], "ts_s": [t], "a": [0.5]})
    out = R._markouts(spine, keys, coverage_end=10**12)
    assert out["markout_30s"][0] == pytest.approx(0.52 - 0.5)   # print 1010 < 1030
    assert out["markout_60s"][0] == pytest.approx(0.52 - 0.5)   # print 1010 < 1060
    assert out["markout_300s"][0] == pytest.approx(0.55 - 0.5)  # print 1100 < 1300
    assert out["markout_900s"][0] == pytest.approx(0.60 - 0.5)  # print 1400 < 1900


def test_markout_is_null_beyond_coverage_and_without_print():
    spine = _spine([(1010, "c:YES", 0.52)])
    keys = pl.DataFrame({"token_key": ["c:YES", "d:YES"], "ts_s": [1000, 1000], "a": [0.5, 0.5]})
    out = R._markouts(spine, keys, coverage_end=1100)
    assert out["markout_30s"][0] == pytest.approx(0.02)
    assert out["markout_900s"][0] is None           # 1900 is beyond coverage
    assert out["markout_30s"][1] is None           # no print on d:YES


def test_attribution_cost_identity_and_anticipated_flag():
    decisions = pl.DataFrame(
        {"token_key": ["c:YES", "c:NO"], "match_key": ["mx", "mx"], "ts_s": [1000, 1001],
         "league": ["epl", "epl"], "phase": ["in_play", "pre_match"], "label": [1, None],
         "m": [0.5, 0.25], "a_obs": [0.51, 0.26], "fee_obs": [0.0, 0.0]}
    )
    edges = pl.DataFrame(
        {"token_key": ["c:YES", "c:NO"], "match_key": ["mx", "mx"], "ts_s": [1000, 1001],
         "a": [0.52, 0.27], "fee": [0.01, 0.02], "edge_settle": [0.47, -0.29]}
    )
    spine = C.empty_frame(C.SPINE_SCHEMA)
    rows = R._attribution_rows("acted", decisions, edges, spine, coverage_end=10**12)
    assert rows.height == 2
    first, second = rows.sort("token_key").to_dicts()
    assert first["token_key"] == "c:NO" and second["token_key"] == "c:YES"
    assert second["anticipated"] is True and first["anticipated"] is None
    assert second["logit_price"] == pytest.approx(0.0, abs=1e-12)
    assert second["cost_delay"] == pytest.approx(0.52 - 0.5)
    assert second["cost_fee"] == pytest.approx(0.01)
    assert second["cost_spread_impact"] is None
    assert A.MARKOUT_HORIZONS == (30, 60, 300, 900)


# ---------------------------------------------------------------------------
# feature directory resolution and CLI
# ---------------------------------------------------------------------------


def test_resolve_feature_dir_direct_nested_and_absent(tmp_path):
    root = tmp_path / "features"
    assert R.resolve_feature_dir(root, "base60") is None
    (root / "base60" / "abc123" / "month=2026-01").mkdir(parents=True)
    assert R.resolve_feature_dir(root, "base60") == root / "base60" / "abc123"
    (root / "base60" / "def456" / "month=2026-01").mkdir(parents=True)
    with pytest.raises(ValueError, match="pin one"):
        R.resolve_feature_dir(root, "base60")
    (root / "base60_dense" / "month=2026-01").mkdir(parents=True)
    assert R.resolve_feature_dir(root, "base60_dense") == root / "base60_dense"


def test_cli_refuses_missing_registration(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("edge_r3", ROOT / "scripts" / "edge_r3.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = tmp_path / "base"
    base.mkdir()
    (base / "manifest.json").write_text("{}", encoding="utf-8")
    code = module.main(["--base", str(base), "--skill-dir", str(tmp_path), "--registration", str(tmp_path / "missing.json"),
                        "--out", str(tmp_path / "o"), "--features-root", str(tmp_path)])
    assert code == 2
    assert "registration missing" in capsys.readouterr().err


def test_logloss_known_answer_weighted_by_grid_weight():
    # Row A: match a, y=1, q=0.5, m=0.25, weight 1.  Row B: match b, y=0, q=0.2, m=0.6, weight 3.
    test = pl.DataFrame(
        {
            "match_key": ["a", "b", "c"],
            "token_key": ["t:YES", "u:YES", "v:YES"],
            "ts_s": [1, 2, 3],
            "month": ["2026-01"] * 3,
            "y": [1.0, 0.0, None],          # unresolved rows never enter the log-loss
            "q": [0.5, 0.2, 0.9],
            "m": [0.25, 0.6, 0.9],
            "weight": [1.0, 3.0, 1.0],
        }
    )
    summary = R._logloss_summary([R._log_loss_rows(test)])
    ll_q_a, ll_q_b = -math.log(0.5), -math.log(1.0 - 0.2)
    ll_m_a, ll_m_b = -math.log(0.25), -math.log(1.0 - 0.6)
    assert summary["n"] == 2
    assert summary["q"] == pytest.approx((ll_q_a * 1 + ll_q_b * 3) / 4)
    assert summary["market"] == pytest.approx((ll_m_a * 1 + ll_m_b * 3) / 4)
    per = {r["match_key"]: r for r in summary["per_match"].to_dicts()}
    assert per["a"]["ll_q"] == pytest.approx(ll_q_a)
    assert per["b"]["ll_market"] == pytest.approx(ll_m_b)
    assert summary["q"] < summary["market"]  # q beats the market on this toy


def test_no_positive_labels_runs_without_hazard(world):
    """Plan §7 G2 (no_skilled_set): all play labels 0 -> no play fit, hazard null and dropped
    by the edge model, the hazard-gated variant has no acts, the ungated model still runs."""

    feat = world["feat_root"] / "base60"
    for month in ALL_MONTHS:
        path = feat / f"month={month}" / "part-0.parquet"
        frame = pl.read_parquet(path).with_columns(pl.lit(0, dtype=pl.Int8).alias("label"))
        frame.write_parquet(path)
        world["features"][month] = frame
    summary, _ = _run(world, out_name="out_nolabels")
    manifest = json.loads((world["tmp"] / "out_nolabels" / "r3" / "base60" / "ungated" / "R3_manifest.json").read_text())
    text = json.dumps(manifest)
    assert "no_positive_labels" in text
    assert '"dropped_features": ["hazard"]' in text.replace(", ", ", ") or '"hazard"]' in text
    gated = pl.read_parquet(world["tmp"] / "out_nolabels" / "r3" / "base60" / "hazard_gated" / "acted_edge_rows.parquet")
    assert gated.height == 0


def test_max_train_rows_caps_the_training_frame(world):
    feat = world["feat_root"] / "base60"
    matches = pl.read_parquet(world["base"] / "matches.parquet")
    fold = next(f for f in H.make_folds(matches) if f.train_months)
    split = H.split_matches(matches, fold, embargo_s=C.EMBARGO_S)
    full, rate_full = R._train_frame(feat, list(fold.train_months), split["train"], train_rate=1.0, seed=7)
    capped, rate = R._train_frame(
        feat, list(fold.train_months), split["train"], train_rate=1.0, seed=7, max_train_rows=full.height // 4
    )
    assert rate_full == 1.0
    assert rate == pytest.approx((full.height // 4) / full.height)
    assert capped.height < full.height / 2
    # weight-corrected: the capped weight total estimates the full total
    assert capped["weight"].sum() == pytest.approx(full["weight"].sum(), rel=0.25)
