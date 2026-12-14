"""Known-answer tests for the L0 fill spine (edge/spine.py).

All inputs are the frozen synthetic fixture written under ``tmp_path``; nothing reads
``var/`` or the sibling data repository.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import spine as S
from backend.data.copy_trade.research.io import sha256_file
from tests.data.fixtures.edge import synthetic as F

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def paths(tmp_path):
    return F.write_inputs(tmp_path / "in")


@pytest.fixture()
def spine_frame(paths):
    return S.load_spine(paths["events"])


def _one(frame: pl.DataFrame, **where) -> dict:
    sel = frame
    for key, value in where.items():
        sel = sel.filter(pl.col(key) == value)
    assert sel.height == 1, f"expected one row for {where}, got {sel.height}"
    return sel.row(0, named=True)


# ---------------------------------------------------------------------------
# load_spine
# ---------------------------------------------------------------------------


def test_spine_row_counts_and_schema(spine_frame):
    C.check_schema(spine_frame, C.SPINE_SCHEMA)
    assert spine_frame.height == 24  # 12 fills x (taker + maker)
    assert spine_frame.filter(pl.col("role") == "taker").height == 12
    assert spine_frame.filter(pl.col("role") == "maker").height == 12


def test_spine_known_answer_taker_row(spine_frame):
    # Fill at K1-3000: w_skill taker BUY 20 @ 0.50 on c_home YES, which settles 1.
    k1 = F.K1
    taker = _one(spine_frame, ts_s=k1 - 3000, role="taker")
    assert taker["wallet"] == "w_skill"
    assert taker["side"] == "BUY"
    assert taker["token_key"] == "c_home:YES"
    assert taker["token_symbol"] == "YES"
    assert taker["match_key"] == F.M1
    assert taker["league"] == "epl"
    assert taker["leg"] == "home"
    assert taker["price"] == pytest.approx(0.50)
    assert taker["shares"] == pytest.approx(20.0)
    assert taker["usd"] == pytest.approx(10.0)
    assert taker["y"] == pytest.approx(1.0)
    assert taker["month"] == "2026-02"


def test_spine_maker_mirror_row(spine_frame):
    maker = _one(spine_frame, ts_s=F.K1 - 3000, role="maker")
    assert maker["wallet"] == "w_maker"
    assert maker["side"] == "SELL"
    assert maker["token_key"] == "c_home:YES"
    assert maker["price"] == pytest.approx(0.50)
    assert maker["shares"] == pytest.approx(20.0)


def test_unresolved_rows_are_null_y(spine_frame):
    draw = spine_frame.filter(pl.col("token_key") == "c_draw:YES")
    assert draw.height == 2  # one fill, taker + maker
    assert draw["y"].null_count() == 2


def test_month_filter(paths):
    feb = S.load_spine(paths["events"], months=["2026-02"])
    nov = S.load_spine(paths["events"], months=["2025-11"])
    assert feb.height == 18  # 9 M1 fills
    assert nov.height == 6  # 3 M2 fills
    assert set(nov["match_key"]) == {F.M2}
    assert set(feb["month"]) == {"2026-02"}


def test_invalid_month_rejected(paths):
    with pytest.raises(ValueError):
        S.load_spine(paths["events"], months=["2026-13"])


def test_duplicate_rows_are_dropped_and_counted(paths, tmp_path):
    tape = pl.read_parquet(paths["events"])
    dup = pl.concat([tape, tape.head(1)])
    dup_path = tmp_path / "dup_events.parquet"
    dup.write_parquet(dup_path)
    spine = S.load_spine(dup_path)
    assert spine.height == 24
    counts = S.reconcile(spine, dup_path)
    assert counts["tape_rows"] == 25
    assert counts["tape_dedupe_keys"] == 24
    assert counts["duplicates_dropped"] == 1
    assert counts["spine_equals_tape_keys"] is True


def test_missing_events_path_names_dataset(tmp_path):
    with pytest.raises(FileNotFoundError, match="trader_tape_events"):
        S.load_spine(tmp_path / "absent.parquet")


# ---------------------------------------------------------------------------
# lifecycle
# ---------------------------------------------------------------------------


def test_lifecycle_frame_epoch_seconds(paths):
    life = S.load_lifecycle_frame(paths["lifecycle"])
    C.check_schema  # noqa: B018 - keep the import meaningful for readers
    assert life.columns == ["match_key", "kickoff_s", "end_s"]
    row = _one(life, match_key=F.M1)
    assert life.schema["kickoff_s"] == pl.Int64
    assert row["kickoff_s"] == F.K1
    assert row["end_s"] == F.END1


def test_missing_lifecycle_names_dataset(tmp_path):
    with pytest.raises(FileNotFoundError, match="match_lifecycle"):
        S.load_lifecycle_frame(tmp_path / "absent.parquet")


def test_naive_lifecycle_timestamps_rejected(tmp_path):
    from datetime import datetime

    path = tmp_path / "naive.parquet"
    pl.DataFrame(
        {
            "match_key": ["m"],
            "actual_kickoff_utc": [datetime(2026, 2, 7, 15, 0)],
            "actual_end_utc": [datetime(2026, 2, 7, 16, 45)],
        }
    ).write_parquet(path)
    with pytest.raises(ValueError, match="UTC"):
        S.load_lifecycle_frame(path)


# ---------------------------------------------------------------------------
# tokens
# ---------------------------------------------------------------------------


def test_tokens_known_answers(paths, spine_frame):
    tokens = S.build_tokens(spine_frame, paths["events"])
    C.check_schema(tokens, C.TOKENS_SCHEMA)
    assert tokens.height == 6
    assert set(tokens["token_key"]) == {
        "c_home:YES", "c_away:NO", "c_draw:YES", "c_away:YES", "c2_home:NO", "c2_home:YES",
    }
    draw = _one(tokens, token_key="c_draw:YES")
    assert draw["resolved"] is False
    assert draw["y"] is None
    assert draw["resolved_ts_s"] is None
    home = _one(tokens, token_key="c_home:YES")
    assert home["y"] == pytest.approx(1.0)
    assert home["resolved"] is True
    assert home["resolved_ts_s"] == F.RESOLVED1
    away_no = _one(tokens, token_key="c_away:NO")
    assert away_no["y"] == pytest.approx(1.0)
    assert away_no["leg"] == "away"
    m2_no = _one(tokens, token_key="c2_home:NO")
    assert m2_no["y"] == pytest.approx(1.0)
    assert m2_no["resolved_ts_s"] == F.RESOLVED2


def test_tokens_reject_inconsistent_settlement(paths, spine_frame):
    broken = spine_frame.with_columns(
        pl.when((pl.col("ts_s") == F.K1 - 3000) & (pl.col("role") == "taker"))
        .then(0.0)
        .otherwise(pl.col("y"))
        .alias("y")
    )
    with pytest.raises(ValueError, match="_n_y"):
        S.build_tokens(broken, paths["events"])


# ---------------------------------------------------------------------------
# matches
# ---------------------------------------------------------------------------


def test_matches_observed_and_month(paths, spine_frame):
    life = S.load_lifecycle_frame(paths["lifecycle"])
    matches = S.build_matches(spine_frame, life)
    C.check_schema(matches, C.MATCHES_SCHEMA)
    m1 = _one(matches, match_key=F.M1)
    assert m1["lifecycle_status"] == "observed"
    assert m1["kickoff_s"] == F.K1
    assert m1["end_s"] == F.END1
    assert m1["league"] == "epl"
    assert m1["month"] == "2026-02"
    m2 = _one(matches, match_key=F.M2)
    assert m2["lifecycle_status"] == "observed"
    assert m2["kickoff_s"] == F.K2
    assert m2["month"] == "2025-11"


def test_match_absent_from_lifecycle_is_unknown(paths, spine_frame):
    life = S.load_lifecycle_frame(paths["lifecycle"]).filter(pl.col("match_key") == F.M1)
    matches = S.build_matches(spine_frame, life)
    m2 = _one(matches, match_key=F.M2)
    assert m2["lifecycle_status"] == "unknown"
    assert m2["kickoff_s"] is None
    assert m2["end_s"] is None
    # no nominal duration: month falls back to the first observed fill (2025-11-15 19:45Z)
    assert m2["month"] == "2025-11"


# ---------------------------------------------------------------------------
# last print
# ---------------------------------------------------------------------------


def _query(*pairs):
    return pl.DataFrame({"token_key": [p[0] for p in pairs], "ts_s": [p[1] for p in pairs]})


def test_last_print_is_strictly_before_query_second(spine_frame):
    k1 = F.K1
    queries = _query(
        ("c_home:YES", k1 + 1210),  # print at the same second is NOT visible: previous print 0.55
        ("c_home:YES", k1 + 1211),  # print at k1+1210 is now visible: 0.70
        ("c_home:YES", k1 - 3000),  # exact first print: nothing before it
        ("c_home:YES", k1 - 2999),  # sees the k1-3000 print: 0.50
        ("c_away:NO", k1 - 600),
        ("c_away:NO", k1 - 599),
    )
    out = S.last_print_asof(spine_frame, queries)
    C.check_schema(out, C.LAST_PRINT_SCHEMA)
    rows = out.to_dicts()
    assert rows[0]["last_price"] == pytest.approx(0.55)
    assert rows[0]["last_print_ts_s"] == k1 + 1100
    assert rows[0]["print_null_reason"] is None
    assert rows[1]["last_price"] == pytest.approx(0.70)
    assert rows[1]["last_print_ts_s"] == k1 + 1210
    assert rows[2]["last_price"] is None
    assert rows[2]["last_print_ts_s"] is None
    assert rows[2]["print_null_reason"] == "no_prior_print"
    assert rows[3]["last_price"] == pytest.approx(0.50)
    assert rows[3]["last_print_ts_s"] == k1 - 3000
    assert rows[4]["print_null_reason"] == "no_prior_print"
    assert rows[5]["last_price"] == pytest.approx(0.62)


def test_last_print_same_second_tie_takes_highest_log_index(spine_frame):
    k1 = F.K1
    base = spine_frame.filter(pl.col("token_key") == "c_home:YES").head(1)
    extra = pl.concat(
        [
            base.with_columns(
                pl.lit(k1 + 1300, dtype=pl.Int64).alias("ts_s"),
                pl.lit(100, dtype=pl.Int32).alias("log_index"),
                pl.lit(0.60).alias("price"), pl.lit("taker").alias("role"),
            ),
            base.with_columns(
                pl.lit(k1 + 1300, dtype=pl.Int64).alias("ts_s"),
                pl.lit(101, dtype=pl.Int32).alias("log_index"),
                pl.lit(0.61).alias("price"), pl.lit("taker").alias("role"),
            ),
        ]
    )
    spine = pl.concat([spine_frame, extra.select(spine_frame.columns)]).sort(S._SPINE_SORT)
    out = S.last_print_asof(spine, _query(("c_home:YES", k1 + 1301)))
    row = out.row(0, named=True)
    assert row["last_price"] == pytest.approx(0.61)
    assert row["last_print_ts_s"] == k1 + 1300


def test_last_print_preserves_query_order(spine_frame):
    k1 = F.K1
    queries = _query(
        ("c_away:YES", k1 + 4001),
        ("c_home:YES", k1 + 1211),
        ("c2_home:NO", F.K2 - 900),  # first print on this token: no prior print
        ("c_home:YES", k1 + 1211),
    )
    out = S.last_print_asof(spine_frame, queries)
    assert out["token_key"].to_list() == queries["token_key"].to_list()
    assert out["ts_s"].to_list() == queries["ts_s"].to_list()
    assert out["last_price"].to_list()[0] == pytest.approx(0.15)
    assert out["last_price"].to_list()[2] is None
    assert out["print_null_reason"].to_list()[2] == "no_prior_print"


# ---------------------------------------------------------------------------
# reconcile and write
# ---------------------------------------------------------------------------


def test_reconcile_equals_raw_tape_counts(paths, spine_frame):
    counts = S.reconcile(spine_frame, paths["events"])
    assert counts == {
        "tape_rows": 24,
        "tape_fills": 12,
        "tape_dedupe_keys": 24,
        "duplicates_dropped": 0,
        "spine_rows": 24,
        "spine_fills": 12,
        "spine_tokens": 6,
        "spine_matches": 2,
        "unresolved_rows": 2,
        "unresolved_tokens": 1,
        "spine_equals_tape_keys": True,
    }


def test_write_spine_is_byte_identical_and_versioned(paths, tmp_path):
    a = S.write_spine(tmp_path / "a", events_path=paths["events"], lifecycle_path=paths["lifecycle"])
    b = S.write_spine(tmp_path / "b", events_path=paths["events"], lifecycle_path=paths["lifecycle"])
    assert a == b
    version = a["version"]
    assert version.startswith("sha256:")
    name = version[7:23]
    dir_a = tmp_path / "a" / name
    dir_b = tmp_path / "b" / name
    assert sorted(p.name for p in dir_a.iterdir()) == [
        "manifest.json", "matches.parquet", "spine.parquet", "tokens.parquet",
    ]
    for file in ("spine.parquet", "tokens.parquet", "matches.parquet", "manifest.json"):
        assert sha256_file(dir_a / file) == sha256_file(dir_b / file), file
    for file, meta in a["outputs"].items():
        assert meta["sha256"] == sha256_file(dir_a / file)
    C.check_schema(pl.read_parquet(dir_a / "spine.parquet"), C.SPINE_SCHEMA)
    C.check_schema(pl.read_parquet(dir_a / "tokens.parquet"), C.TOKENS_SCHEMA)
    C.check_schema(pl.read_parquet(dir_a / "matches.parquet"), C.MATCHES_SCHEMA)
    manifest = json.loads((dir_a / "manifest.json").read_text())
    assert manifest["version"] == version
    assert manifest["counts"]["unresolved_rows"] == 2
    assert manifest["counts"]["matches_observed"] == 2
    assert manifest["counts"]["matches_unknown"] == 0


def test_write_spine_missing_inputs_fail(paths, tmp_path):
    with pytest.raises(FileNotFoundError, match="trader_tape_events"):
        S.write_spine(tmp_path / "out", events_path=tmp_path / "absent.parquet", lifecycle_path=paths["lifecycle"])
    with pytest.raises(FileNotFoundError, match="match_lifecycle"):
        S.write_spine(tmp_path / "out", events_path=paths["events"], lifecycle_path=tmp_path / "absent.parquet")


def test_cli_writes_manifest(paths, tmp_path):
    out = tmp_path / "cli"
    proc = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts" / "edge_spine.py"),
            "--events", str(paths["events"]), "--lifecycle", str(paths["lifecycle"]), "--out", str(out),
        ],
        capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    manifest = json.loads(proc.stdout)
    assert (out / manifest["version"][7:23] / "manifest.json").is_file()
