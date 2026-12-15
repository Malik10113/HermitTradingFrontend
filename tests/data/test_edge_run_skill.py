"""Tests for the skill run and R2 reveal driver (edge/run_skill.py).

Synthetic fixture only (``tests.data.fixtures.edge.synthetic``) built under ``tmp_path``; the
``backend.config`` paths are monkeypatched to the fixture, so nothing reads ``var/`` or the sibling
data repository.  The holdout ledger is always a path under ``tmp_path``.

Facts used (see the fixture docstring): M1 = 2026-02 (test month, kickoff K1), M2 = 2025-11
(training month, kickoff K2).  Taker BUYs: M2 = 2 (w_skill c2_home NO, w_bidir c2_home YES);
M1 = 7 (see ``_M1_LOT_EDGES``).  Tokens: 6.

``test_run_skill_with_skilled_set`` replaces ``skill.build_skill`` with a hand-written skill frame.
That replaces a dependency, not the code under test: the R2 wiring (skilled buys, copy-all
decisions, reveal, manifest, summary) is what is checked.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import run_skill as R
from backend.data.copy_trade.edge import skill as K
from tests.data.fixtures.edge import synthetic as F

M1 = "2026-02"
M2 = "2025-11"
UNIVERSE = "polymarket_football_moneyline_big4"
NOW = "2026-12-15T10:00:00+00:00"

# Test-month (2026-02) taker BUY lots of the fixture: (wallet, token_key, price, y, edge).
# c_draw is unresolved (y null, edge null).
_M1_LOT_EDGES = {
    ("w_skill", "c_home:YES", 0.50): (1.0, 0.50),
    ("w_bidir", "c_home:YES", 0.51): (1.0, 0.49),
    ("w_bidir", "c_home:YES", 0.70): (1.0, 0.30),
    ("w_skill", "c_away:NO", 0.62): (1.0, 0.38),
    ("w_skill", "c_home:YES", 0.55): (1.0, 0.45),
    ("w_skill", "c_draw:YES", 0.20): (None, None),
    ("w_bidir", "c_away:YES", 0.15): (0.0, -0.15),
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    paths = F.write_inputs(tmp_path / "in")
    markets = tmp_path / "markets.parquet"
    pl.DataFrame(
        {"condition_id": ["c_home"], "token1": ["tok_c_home_yes"], "token2": ["tok_c_home_no"]}
    ).write_parquet(markets)
    monkeypatch.setattr(config, "BOOKS_DIR", paths["books_dir"])
    monkeypatch.setattr(config, "MARKETS", markets)
    base = tmp_path / "base"
    P.build_base(
        base,
        events_path=paths["events"],
        lifecycle_path=paths["lifecycle"],
        match_events_path=paths["match_events"],
        fixture_map_path=paths["fixture_map"],
        books_dir=paths["books_dir"],
    )
    return {"base": base, "root": tmp_path}


def _reveal(split: str) -> C.RevealRecord:
    return C.RevealRecord(
        universe=UNIVERSE,
        registration_hash="sha256:" + "b" * 64,
        split=split,
        reveal_index=1,
        variant="test",
        ts_utc="2026-12-15T10:00:00Z",
        code_sha="c" * 40,
        code_dirty=False,
    )


def _registration(tmp_path: Path) -> Path:
    path = tmp_path / "R2_registration.json"
    path.write_text(json.dumps({"universe": UNIVERSE, "note": "fixture"}, sort_keys=True), encoding="utf-8")
    return path


def _skill_rows(months, skilled_wallet: str, skilled_month: str) -> pl.DataFrame:
    """Hand-written SKILL_SCHEMA frame: ``skilled_wallet`` is skilled in ``skilled_month`` only."""

    rows = []
    for m in months:
        for w in ("w_skill", "w_maker", "w_bidir"):
            on = (w == skilled_wallet) and (m == skilled_month)
            rows.append(
                {
                    "month": m, "wallet": w, "n_lots": 2, "mean_edge": 0.1, "follower_edge": 0.1,
                    "follower_edge_shrunk": 0.1 if on else 0.0, "p_value": 0.01, "q_value": 0.01,
                    "bidir_share": 0.0, "bidir_cut": 0.25, "excluded_bidir": False,
                    "skilled": on, "weight": 0.1 if on else 0.0,
                }
            )
    return C.conform(pl.DataFrame(rows), C.SKILL_SCHEMA)


# ---------------------------------------------------------------------------
# compact fills
# ---------------------------------------------------------------------------


def test_compact_fills_bidir_matches_full_spine_at_every_month_start(env):
    base = env["base"]
    months = [M2, M1]
    full = P.load_spine_months(base, months)
    compact = R.compact_fills(base, months)
    C.check_schema(compact, R.COMPACT_SCHEMA)
    for month in ["2025-10", "2025-11", "2025-12", "2026-01", "2026-02", "2026-03"]:
        start = int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=timezone.utc).timestamp())
        exp = K.bidir_shares(full, before_ts_s=start)
        got = K.bidir_shares(compact, before_ts_s=start)
        assert exp["wallet"].to_list() == got["wallet"].to_list(), month
        for e, g in zip(exp["bidir_share"].to_list(), got["bidir_share"].to_list()):
            if e is None:
                assert g is None, month
            else:
                assert g == pytest.approx(e, rel=1e-12, abs=1e-12), month


def test_compact_fills_known_answer_after_both_months(env):
    """w_bidir: c_home YES BUY/SELL and c2_home YES BUY/SELL are bidirectional (USD 37.96);
    the c_away YES BUY (USD 4.5) is not.  Share = 37.96 / 42.46.  w_skill never trades both ways."""

    base = env["base"]
    compact = R.compact_fills(base, [M2, M1])
    start = 1772323200  # 2026-03-01T00:00:00Z
    shares = dict(K.bidir_shares(compact, before_ts_s=start).iter_rows())
    assert shares["w_skill"] == pytest.approx(0.0)
    assert shares["w_bidir"] == pytest.approx(37.96 / 42.46, rel=1e-9)


# ---------------------------------------------------------------------------
# reveal ledger
# ---------------------------------------------------------------------------


def test_get_or_record_reveal_records_once_and_reuses(tmp_path):
    ledger = tmp_path / "holdout_ledger.jsonl"
    reg = "sha256:" + "a" * 64
    first, second = {}, {}
    for month in (M1, "2026-03"):
        first[month] = R.get_or_record_reveal(
            UNIVERSE, reg, month, variant="r2_skill", ledger_path=ledger, now_utc=NOW
        )
    for month in (M1, "2026-03"):
        second[month] = R.get_or_record_reveal(
            UNIVERSE, reg, month, variant="r2_skill", ledger_path=ledger,
            now_utc="2026-12-16T09:00:00Z",
        )
    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2  # one line per month, none added by the re-run
    for month in (M1, "2026-03"):
        assert second[month] == first[month]
        assert first[month].split == month
        assert first[month].reveal_index == 1
        assert first[month].warning is None
        assert first[month].ts_utc == "2026-12-15T10:00:00Z"
        assert re.fullmatch(r"[0-9a-f]{40}", first[month].code_sha)
    assert all(json.loads(line)["split"] in (M1, "2026-03") for line in lines)


# ---------------------------------------------------------------------------
# lots and the outcome guard
# ---------------------------------------------------------------------------


def test_build_lots_training_month_known_answer(env):
    lots = R.build_lots(env["base"], [M2], reveals={})
    C.check_schema(lots, C.LOTS_SCHEMA)
    assert lots.height == 2
    got = {(w, k): (y, e) for w, k, y, e in lots.select("wallet", "token_key", "y", "edge").iter_rows()}
    # c2_home NO settles 1 (YES settled 0): w_skill bought NO at 0.45 -> edge 0.55.
    assert got[("w_skill", "c2_home:NO")] == pytest.approx((1.0, 0.55))
    # c2_home YES settles 0: w_bidir bought YES at 0.56 -> edge -0.56.
    assert got[("w_bidir", "c2_home:YES")] == pytest.approx((0.0, -0.56))


def test_build_lots_test_month_with_reveal_matches_known_answers(env):
    reveal = {M1: _reveal(M1)}
    lots = R.build_lots(env["base"], [M1], reveals=reveal)
    C.check_schema(lots, C.LOTS_SCHEMA)
    assert lots.height == len(_M1_LOT_EDGES)
    for w, k, p, y, e in lots.select("wallet", "token_key", "price", "y", "edge").iter_rows():
        exp_y, exp_e = _M1_LOT_EDGES[(w, k, round(p, 2))]
        if exp_y is None:
            assert y is None and e is None
        else:
            assert y == pytest.approx(exp_y)
            assert e == pytest.approx(exp_e)


def test_test_month_edge_rows_need_a_reveal(env):
    with pytest.raises(PermissionError):
        R.build_lots(env["base"], [M1], reveals={})
    with pytest.raises(PermissionError):
        R.build_lots(env["base"], [M1], reveals={M1: _reveal("2026-03")})
    with pytest.raises(PermissionError):
        R.build_lots(env["base"], [M2, M1], reveals={})


# ---------------------------------------------------------------------------
# end to end
# ---------------------------------------------------------------------------


def test_run_skill_end_to_end_no_skilled_set(env):
    root = env["root"]
    out = root / "out"
    ledger = root / "ledger.jsonl"
    summary = R.run_skill(
        env["base"], out, registration_path=_registration(root), ledger_path=ledger, now_utc=NOW
    )
    assert summary["outcome"] == "no_skilled_set"
    assert summary["test_months"] == [M1]
    assert summary["copy_all_decisions"] == 0
    assert summary["exec_mix"] == {s: 0 for s in C.EXEC_SOURCES}
    assert [v["test"] for v in summary["verdicts"]] == ["T0", "T1", "T2b"]
    assert summary["verdicts"][0]["verdict"] == "underpowered"  # one test match, far below MDE
    assert summary["n_test_matches"] == 1

    ver16 = summary["layer_version"][7:23]
    skill_dir = out / "skill" / ver16
    for name in ("lots.parquet", "skill.parquet", "skilled_buys.parquet", "manifest.json"):
        assert (skill_dir / name).is_file(), name
    C.check_schema(pl.read_parquet(skill_dir / "lots.parquet"), C.LOTS_SCHEMA)
    C.check_schema(pl.read_parquet(skill_dir / "skill.parquet"), C.SKILL_SCHEMA)
    C.check_schema(pl.read_parquet(skill_dir / "skilled_buys.parquet"), C.SKILLED_BUYS_SCHEMA)
    assert pl.read_parquet(skill_dir / "skilled_buys.parquet").height == 0

    for name in ("R2_manifest.json", "R2_note.md", "r2_summary.json"):
        assert (out / "r2" / name).is_file(), name
    manifest = json.loads((out / "r2" / "R2_manifest.json").read_text(encoding="utf-8"))
    assert manifest["registration_hash"] == summary["registration_hash"]
    assert manifest["generated_utc"] == "2026-12-15T10:00:00.000000Z"
    assert manifest["ledger_reveal"]["split"] == M1
    assert manifest["extra"]["outcome"] == "no_skilled_set"

    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["split"] for x in lines] == [M1]


def test_run_skill_rerun_reuses_reveal(env):
    root = env["root"]
    ledger = root / "ledger.jsonl"
    reg = _registration(root)
    R.run_skill(env["base"], root / "out", registration_path=reg, ledger_path=ledger, now_utc=NOW)
    R.run_skill(env["base"], root / "out", registration_path=reg, ledger_path=ledger, now_utc=NOW)
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1


def test_run_skill_with_skilled_set(env, monkeypatch):
    """Skilled wallet w_skill in 2026-02 only: four skilled buys, three copy-all decisions."""

    monkeypatch.setattr(
        R.K, "build_skill",
        lambda lots, fills, months, seed=C.SEED: _skill_rows(months, "w_skill", M1),
    )
    root = env["root"]
    summary = R.run_skill(
        env["base"], root / "out", registration_path=_registration(root),
        ledger_path=root / "ledger.jsonl", now_utc=NOW,
    )
    assert summary["outcome"] == "evaluated"
    assert summary["skill_counts"][M1]["skilled"] == 1
    assert summary["per_month"][0]["n_skilled"] == 1
    ver16 = summary["layer_version"][7:23]
    buys = pl.read_parquet(root / "out" / "skill" / ver16 / "skilled_buys.parquet")
    C.check_schema(buys, C.SKILLED_BUYS_SCHEMA)
    assert buys.height == 4  # w_skill taker BUYs in 2026-02
    assert set(buys["wallet"].to_list()) == {"w_skill"}
    assert buys["weight"].to_list() == pytest.approx([0.1] * 4)
    assert summary["copy_all_decisions"] == 3  # c_home:YES, c_away:NO, c_draw:YES
    assert sum(summary["exec_mix"].values()) == 3


# ---------------------------------------------------------------------------
# reveal lookup keys on variant
# ---------------------------------------------------------------------------


def test_get_or_record_reveal_same_variant_reuses_without_append(tmp_path):
    ledger = tmp_path / "holdout_ledger.jsonl"
    reg = "sha256:" + "a" * 64
    first = R.get_or_record_reveal(UNIVERSE, reg, M1, variant="v1", ledger_path=ledger, now_utc=NOW)
    again = R.get_or_record_reveal(
        UNIVERSE, reg, M1, variant="v1", ledger_path=ledger, now_utc="2026-12-16T09:00:00Z"
    )
    assert again == first
    assert again.variant == "v1"
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1


def test_get_or_record_reveal_new_variant_records_its_own_line(tmp_path):
    ledger = tmp_path / "holdout_ledger.jsonl"
    reg = "sha256:" + "a" * 64
    assert R.L.variant_count(UNIVERSE, path=ledger) == 0
    v1 = R.get_or_record_reveal(UNIVERSE, reg, M1, variant="v1", ledger_path=ledger, now_utc=NOW)
    assert R.L.variant_count(UNIVERSE, path=ledger) == 1
    v2 = R.get_or_record_reveal(UNIVERSE, reg, M1, variant="v2", ledger_path=ledger, now_utc=NOW)
    assert v2.variant == "v2"
    assert v2.reveal_index == 2  # same registration and month: the second reveal of the key
    assert v2.warning is not None
    assert v1.reveal_index == 1 and v1.warning is None
    assert R.L.variant_count(UNIVERSE, path=ledger) == 2
    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["variant"] for x in lines] == ["v1", "v2"]
    # A re-run of either variant reuses its own record and appends nothing.
    assert R.get_or_record_reveal(UNIVERSE, reg, M1, variant="v2", ledger_path=ledger, now_utc=NOW) == v2
    assert R.get_or_record_reveal(UNIVERSE, reg, M1, variant="v1", ledger_path=ledger, now_utc=NOW) == v1
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2


def test_get_or_record_reveal_r2_default_variant_unchanged(tmp_path):
    """R2 ledger rows carry variant 'r2_skill'; an R2 call still reuses such a row."""
    ledger = tmp_path / "holdout_ledger.jsonl"
    reg = "sha256:" + "a" * 64
    assert R.REVEAL_VARIANT == "r2_skill"
    existing = _append_reveal(ledger, reg, M1, R.REVEAL_VARIANT)
    got = R.get_or_record_reveal(
        UNIVERSE, reg, M1, variant=R.REVEAL_VARIANT, ledger_path=ledger, now_utc="2026-12-16T09:00:00Z"
    )
    assert got == existing
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 1


def _append_reveal(ledger, reg, month, variant):
    return R.L.record_reveal(
        UNIVERSE, reg, month, variant=variant, code_sha="c" * 40, code_dirty=False,
        now_utc=NOW, path=ledger,
    )
