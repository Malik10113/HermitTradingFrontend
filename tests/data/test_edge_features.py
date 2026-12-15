"""Tests for the per-month feature tables (edge/features.py).

Synthetic fixture only (``tests.data.fixtures.edge.synthetic``) under ``tmp_path``; the
base layer is built by ``pipeline.build_base`` and the skill artifacts are written by hand.
Nothing reads ``var/`` or the sibling data repository.

Hand-computed facts (see the fixture docstring and its orderbooks):
* c_home:YES, grid instants on the minute from K1 = 2026-02-07T15:00:00Z.
* Taker prints on c_home:YES: K1+1100 @0.55 (w_skill BUY), K1+1210 @0.70 (w_bidir BUY).
* Book snapshot K1+1190 for c_home:YES: best bid 0.54, best ask 0.57, mid 0.555.
  The next snapshot (K1+1300) is after t=K1+1260 and K1+1190 is 70 s old there, so the
  book is ``stale`` at K1+1260 (BOOK_STALENESS_S = 60).
* Fee era: rate 0.0 before 2026-02-18, so fee_obs is 0.0 for every 2026-02 row.
* Settlement: c_home:YES = 1 (YES wins); c2_home:NO = 1 (YES settles 0 in 2025-11).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import features as FE
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import skill_flow as SF
from tests.data.fixtures.edge import synthetic as F

MONTH_T = "2026-02"      # test month (held out, y must be null without a reveal)
MONTH_TRAIN = "2025-11"  # training month, before the book window
K1 = F.K1
T_BOOK = K1 + 1200       # fresh snapshot K1+1190 (age 10 s), last print K1+1100 @0.55
T_STALE = K1 + 1260      # snapshot K1+1190 is 70 s old -> stale; last print K1+1210 @0.70
TOKEN_YES = "c_home:YES"


def _reveal(split: str) -> C.RevealRecord:
    return C.RevealRecord(
        universe="fixture",
        registration_hash="sha256:test",
        split=split,
        reveal_index=1,
        variant="test",
        ts_utc="2026-12-15T00:00:00Z",
        code_sha="test",
        code_dirty=False,
    )


def _write_skill(skill_dir: Path, base: Path, skilled_wallets: tuple[str, ...]) -> None:
    """Hand-built SKILL and SKILLED_BUYS artifacts for both fixture months."""

    skill_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for month in (MONTH_T, MONTH_TRAIN):
        for wallet in F.WALLETS:
            skilled = wallet in skilled_wallets
            rows.append(
                {
                    "month": month, "wallet": wallet, "n_lots": None, "mean_edge": None,
                    "follower_edge": None, "follower_edge_shrunk": None, "p_value": None,
                    "q_value": None, "bidir_share": None, "bidir_cut": None,
                    "excluded_bidir": False, "skilled": skilled,
                    "weight": 0.5 if skilled else 0.0,
                }
            )
    skill = C.conform(pl.DataFrame(rows, schema={k: v for k, v in C.SKILL_SCHEMA.items()}), C.SKILL_SCHEMA)
    skill.write_parquet(skill_dir / FE.SKILL_FILE)
    spine = P.load_spine_months(base, [MONTH_TRAIN, MONTH_T])
    skilled_buys = SF.skilled_buys(spine, skill)
    skilled_buys.write_parquet(skill_dir / FE.SKILLED_FILE)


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
    skill_dir = tmp_path / "skill"
    _write_skill(skill_dir, base, skilled_wallets=("w_skill",))
    return {"base": base, "skill": skill_dir, "root": tmp_path}


def _month(env, month: str = MONTH_T, *, variant: str = "base60", reveal=None, chunk: int = 40) -> pl.DataFrame:
    out = FE.build_features_month(
        env["base"], month, variant=variant, skill_dir=env["skill"], reveal=reveal, chunk_matches=chunk
    )
    return pl.read_parquet(sorted(out.glob("part-*.parquet")))


def _row(frame: pl.DataFrame, token: str, ts: int) -> dict:
    hit = frame.filter((pl.col("token_key") == token) & (pl.col("ts_s") == ts))
    assert hit.height == 1, f"expected one row for {token} at {ts}, got {hit.height}"
    return hit.row(0, named=True)


def test_schema_equals_feature_schema(env):
    frame = _month(env)
    C.check_schema(frame, C.feature_schema())
    assert frame.height > 0
    assert set(frame["month"].unique().to_list()) == {MONTH_T}


def test_book_strict_mid_and_best_ask_known_answer(env):
    frame = _month(env)
    r = _row(frame, TOKEN_YES, T_BOOK)
    assert r["book_null_reason"] is None
    assert r["mid"] == pytest.approx(0.555)          # (0.54 + 0.57) / 2 from the K1+1190 snapshot
    assert r["last_price"] == pytest.approx(0.55)    # K1+1210 @0.70 is after t, not visible
    assert r["m"] == pytest.approx(0.555)
    assert r["a_obs"] == pytest.approx(0.57)         # best ask of the K1+1190 snapshot
    assert r["a_obs_source"] == "book"


def test_stale_book_falls_back_to_conservative_last_print(env):
    frame = _month(env)
    r = _row(frame, TOKEN_YES, T_STALE)
    assert r["book_null_reason"] == "stale"
    assert r["mid"] is None
    assert r["last_price"] == pytest.approx(0.70)    # K1+1210 @0.70 is strictly before t
    assert r["m"] == pytest.approx(0.70)             # mid null -> last print
    # Conservative: slip = max(0.70 * 10 / 10000, 0.001) = 0.001
    assert r["a_obs"] == pytest.approx(0.701)
    assert r["a_obs_source"] == "conservative_fallback"


def test_fee_is_zero_in_pre_fee_era(env):
    frame = _month(env)
    priced = frame.filter(pl.col("a_obs").is_not_null())
    assert priced.height > 0
    assert set(priced["fee_obs"].to_list()) == {0.0}   # 2026-02-07 is before 2026-02-18


def test_label_is_skilled_buy_in_next_window(env):
    frame = _month(env)
    # skilled buy at K1+1100 lies in (K1+1080, K1+1140]; nothing in (K1+1140, K1+1200]
    assert _row(frame, TOKEN_YES, K1 + 1080)["label"] == 1
    assert _row(frame, TOKEN_YES, K1 + 1140)["label"] == 0


def test_y_null_for_held_out_month_without_reveal(env):
    frame = _month(env)
    assert frame["y"].null_count() == frame.height


def test_y_filled_with_matching_reveal(env):
    frame = _month(env, reveal=_reveal(MONTH_T))
    assert _row(frame, TOKEN_YES, T_BOOK)["y"] == pytest.approx(1.0)


def test_reveal_after_null_build_rebuilds_month(env):
    # A month built without a reveal must not keep null y once the reveal exists.
    unrevealed = _month(env)
    assert unrevealed["y"].null_count() == unrevealed.height
    revealed = _month(env, reveal=_reveal(MONTH_T))
    assert _row(revealed, TOKEN_YES, T_BOOK)["y"] == pytest.approx(1.0)
    assert revealed.height == unrevealed.height


def test_reveal_for_other_split_does_not_fill_y(env):
    frame = _month(env, reveal=_reveal("2026-01"))
    assert frame["y"].null_count() == frame.height


def test_training_month_has_y_and_outside_coverage_book(env):
    frame = _month(env, MONTH_TRAIN)
    no_rows = frame.filter(pl.col("token_key") == "c2_home:NO")
    assert no_rows.height > 0
    assert set(no_rows["y"].to_list()) == {1.0}     # YES settles 0, so NO settles 1
    assert set(frame["book_null_reason"].drop_nulls().to_list()) == {"outside_coverage"}
    assert set(frame["a_obs_source"].to_list()) <= {"conservative_fallback", "unfilled"}


def test_dense_has_more_rows_than_base60(env):
    base60 = _month(env, variant="base60")
    dense = _month(env, variant="base60_dense")
    assert dense.height > base60.height
    assert "skilled_fill" in set(dense["trigger_kind"].drop_nulls().to_list())


def test_empty_skilled_set_gives_no_dense_triggers(env):
    _write_skill(env["root"] / "skill_empty", env["base"], skilled_wallets=())
    out = FE.build_features_month(
        env["base"], MONTH_T, variant="base60_dense", skill_dir=env["root"] / "skill_empty"
    )
    frame = pl.read_parquet(sorted(out.glob("part-*.parquet")))
    assert "skilled_fill" not in set(frame["trigger_kind"].drop_nulls().to_list())
    assert frame.height > 0


def test_resume_skips_complete_month(env):
    first = FE.build_features_month(env["base"], MONTH_T, variant="base60", skill_dir=env["skill"])
    marker = first / FE.SUCCESS_NAME
    part = sorted(first.glob("part-*.parquet"))[0]
    before = (marker.stat().st_mtime_ns, part.stat().st_mtime_ns)
    again = FE.build_features_month(env["base"], MONTH_T, variant="base60", skill_dir=env["skill"])
    assert again == first
    assert (marker.stat().st_mtime_ns, part.stat().st_mtime_ns) == before


def test_chunking_is_output_neutral(env):
    # The fixture has one match per month, so this exercises a single chunk for both sizes;
    # it guards the chunk plumbing, not multi-chunk ordering.
    small = _month(env, chunk=1)
    shutil.rmtree(next((env["base"] / "features").rglob("month=2026-02")))
    large = _month(env, chunk=1000)
    assert small.equals(large)


def test_read_features_scans_complete_parts(env):
    frame = _month(env)
    lazy = FE.read_features(env["base"], "base60", [MONTH_T], columns=["token_key", "ts_s", "a_obs"])
    got = lazy.collect()
    assert got.columns == ["token_key", "ts_s", "a_obs"]
    assert got.height == frame.height


def test_read_features_rejects_missing_month(env):
    with pytest.raises(FileNotFoundError):
        FE.read_features(env["base"], "base60", [MONTH_T]).collect()


def test_missing_skill_artifact_is_named(env):
    (env["skill"] / FE.SKILLED_FILE).unlink()
    with pytest.raises(FileNotFoundError, match=FE.SKILLED_FILE):
        FE.build_features_month(env["base"], MONTH_T, variant="base60", skill_dir=env["skill"])


def test_naive_month_rejected(env):
    with pytest.raises(ValueError):
        FE.build_features_month(env["base"], "2026-13", variant="base60", skill_dir=env["skill"])
