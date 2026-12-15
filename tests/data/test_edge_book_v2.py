"""Tests for the edge v2 book additions: ``book.book_micro_asof`` and ``book.snapshot_gaps``
(roadmap §4.3, §7.1) and the freshness driver ``scripts/edge_freshness.py``.

Synthetic compact-store fixtures written under ``tmp_path`` only.  No network, no sibling repo,
no var/.  Hand-computed numbers are noted inline.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.edge import book
from backend.data.copy_trade.edge import contracts as C

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "edge_freshness.py"

T0 = int(datetime(2026, 2, 7, 15, 0, tzinfo=timezone.utc).timestamp())  # inside 2026-02 and in coverage
TOKEN_KEY = "c_home:YES"
TOKEN_ID = "tok_c_home_yes"


def _levels(levels: list[tuple[float, float]]) -> str:
    return json.dumps([{"price": str(p), "size": str(s)} for p, s in levels])


def _row(token_id: str, ts_s: int, bids, asks, *, condition_id: str = "c_home") -> dict:
    """One compact-store row with every column of the store schema (levels: bids ascending, asks descending)."""

    return {
        "token_id": token_id,
        "condition_id": condition_id,
        "market_id": "mk1",
        "market_slug": "epl-test-2026-02-07",
        "market_type": "moneyline",
        "event_date": "2026-02-07",
        "side": "token1",
        "timestamp_ms": ts_s * 1000,
        "indexed_at_ms": ts_s * 1000 + 5,
        "tick_size": 0.01,
        "book_hash": f"h{token_id}{ts_s}",
        "best_bid": bids[-1][0],
        "best_ask": asks[-1][0],
        "bid_depth": sum(s for _, s in bids),
        "ask_depth": sum(s for _, s in asks),
        "n_bid_levels": len(bids),
        "n_ask_levels": len(asks),
        "bids": _levels(bids),
        "asks": _levels(asks),
    }


def _write_store(root: Path, rows_by_league: dict[str, list[dict]], month: str = "2026-02") -> Path:
    books = root / "orderbooks_compact"
    for league, rows in rows_by_league.items():
        part = books / f"year_month={month}" / f"league={league}"
        part.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows).write_parquet(part / "data_0.parquet")
    return books


def _markets(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "markets.parquet"
    pl.DataFrame(
        {"condition_id": ["c_home"], "token1": [TOKEN_ID], "token2": ["tok_c_home_no"]}
    ).write_parquet(path)
    monkeypatch.setattr(config, "MARKETS", path)


def _q(keys: list[str], ts: list[int]) -> pl.DataFrame:
    return pl.DataFrame({"token_key": keys, "ts_s": ts}, schema={"token_key": pl.Utf8, "ts_s": pl.Int64})


def _one(frame: pl.DataFrame) -> dict:
    assert frame.height == 1
    return frame.row(0, named=True)


@pytest.fixture
def micro_store(tmp_path, monkeypatch) -> Path:
    """c_home YES book with two snapshots, 10 s apart.

    P at T0-10: best bid 0.50 x 10, best ask 0.54 x 30 (one level per side).
    C at T0:    bids 0.49 x 40, 0.50 x 30; asks 0.55 x 70, 0.54 x 10 (two levels per side).
    """

    _markets(tmp_path, monkeypatch)
    rows = [
        _row(TOKEN_ID, T0 - 10, [(0.50, 10.0)], [(0.54, 30.0)]),
        _row(TOKEN_ID, T0, [(0.49, 40.0), (0.50, 30.0)], [(0.55, 70.0), (0.54, 10.0)]),
    ]
    books = _write_store(tmp_path / "micro", {"epl": rows})
    monkeypatch.setattr(config, "BOOKS_DIR", books)
    return books


# ---------------------------------------------------------------------------
# book_micro_asof
# ---------------------------------------------------------------------------


def test_micro_schema_and_values_on_two_level_book(micro_store):
    out = book.book_micro_asof(_q([TOKEN_KEY], [T0 + 5]))
    assert out.columns == list(book.BOOK_MICRO_SCHEMA)
    r = _one(out)
    assert r["book_null_reason"] is None
    assert r["book_age_s"] == pytest.approx(5.0)
    assert r["bid"] == pytest.approx(0.50) and r["bid_size"] == pytest.approx(30.0)
    assert r["ask"] == pytest.approx(0.54) and r["ask_size"] == pytest.approx(10.0)
    # micro = (0.54*30 + 0.50*10) / 40 = 21.2 / 40 = 0.53; mid = 0.52; micro - mid = 0.01
    assert r["micro_minus_mid"] == pytest.approx(0.01, abs=1e-12)
    # asks 0.55*70 + 0.54*10 = 38.5 + 5.4
    assert r["ask_depth_usd"] == pytest.approx(43.9, abs=1e-9)


def test_ofi_sign_on_planted_bid_size_increase(micro_store):
    r = _one(book.book_micro_asof(_q([TOKEN_KEY], [T0 + 5])))
    # Same best bid price 0.50: bid size 10 -> 30 contributes +20.
    # Same best ask price 0.54: ask size 30 -> 10 (depletion) contributes +20.  Total +40.
    assert r["ofi"] == pytest.approx(40.0, abs=1e-12)
    assert r["ofi"] > 0


def test_ofi_bid_price_up_contributes_new_bid_size(micro_store, tmp_path, monkeypatch):
    # A second store where the current best bid moves up to 0.51 with size 5 and the ask is
    # unchanged (0.54 x 30 before and after).  Cont et al.: e = q_b = 5 (the bid-up term only).
    rows = [
        _row(TOKEN_ID, T0 - 10, [(0.50, 10.0)], [(0.54, 30.0)]),
        _row(TOKEN_ID, T0, [(0.51, 5.0)], [(0.54, 30.0)]),
    ]
    books = _write_store(tmp_path / "bidup", {"epl": rows})
    monkeypatch.setattr(config, "BOOKS_DIR", books)
    r = _one(book.book_micro_asof(_q([TOKEN_KEY], [T0 + 5])))
    assert r["ofi"] == pytest.approx(5.0, abs=1e-12)


def test_no_previous_snapshot_gives_null_ofi(micro_store):
    # At T0-5 the resolved snapshot is P (T0-10); nothing earlier exists, so ofi is null.
    r = _one(book.book_micro_asof(_q([TOKEN_KEY], [T0 - 5])))
    assert r["book_null_reason"] is None
    assert r["book_ts_ms"] == (T0 - 10) * 1000
    assert r["bid"] == pytest.approx(0.50)
    assert r["ofi"] is None
    # P is a single-level book: micro = (0.54*10 + 0.50*30) / 40 = 0.515...; minus mid 0.52
    assert r["micro_minus_mid"] == pytest.approx((0.54 * 10 + 0.50 * 30) / 40 - 0.52, abs=1e-12)


def test_null_outputs_when_no_snapshot(micro_store):
    # Before the first stored snapshot of the token (same month, no earlier partition data).
    r = _one(book.book_micro_asof(_q([TOKEN_KEY], [T0 - 1000])))
    assert r["book_null_reason"] == "no_snapshot"
    for col in ("book_ts_ms", "book_age_s", "bid", "ask", "bid_size", "ask_size", "micro_minus_mid", "ofi"):
        assert r[col] is None, col
    assert r["ask_depth_usd"] is None


def test_stale_snapshot_nulls_micro_and_ofi(micro_store):
    r = _one(book.book_micro_asof(_q([TOKEN_KEY], [T0 + 100])))
    assert r["book_null_reason"] == "stale"
    assert r["book_age_s"] == pytest.approx(100.0)
    assert r["micro_minus_mid"] is None and r["ofi"] is None and r["ask_depth_usd"] is None


def test_unmapped_token_and_empty_query(micro_store):
    r = _one(book.book_micro_asof(_q(["c_away:YES"], [T0 + 5])))
    assert r["book_null_reason"] == "unmapped_token"
    assert r["micro_minus_mid"] is None
    empty = book.book_micro_asof(_q([], []))
    assert empty.height == 0 and empty.columns == list(book.BOOK_MICRO_SCHEMA)


def test_micro_rejects_non_positive_stake(micro_store):
    with pytest.raises(ValueError):
        book.book_micro_asof(_q([TOKEN_KEY], [T0 + 5]), stake_usd=0.0)


# ---------------------------------------------------------------------------
# snapshot_gaps
# ---------------------------------------------------------------------------


@pytest.fixture
def gap_store(tmp_path, monkeypatch) -> Path:
    """Token A snapshots at T0, +10, +40, +160 (gaps 10, 30, 120); token B at T0, +60 (gap 60).

    League lal holds one token with a single snapshot, so its gap metrics must be null.
    """

    epl = [
        _row("tok_a", T0, [(0.50, 1.0)], [(0.60, 1.0)]),
        _row("tok_a", T0 + 10, [(0.50, 1.0)], [(0.60, 1.0)]),
        _row("tok_a", T0 + 40, [(0.50, 1.0)], [(0.60, 1.0)]),
        _row("tok_a", T0 + 160, [(0.50, 1.0)], [(0.60, 1.0)]),
        _row("tok_b", T0, [(0.40, 1.0)], [(0.70, 1.0)]),
        _row("tok_b", T0 + 60, [(0.40, 1.0)], [(0.70, 1.0)]),
    ]
    lal = [_row("tok_c", T0, [(0.30, 1.0)], [(0.80, 1.0)])]
    books = _write_store(tmp_path / "gaps", {"epl": epl, "lal": lal})
    monkeypatch.setattr(config, "BOOKS_DIR", books)
    return books


def test_snapshot_gaps_quantiles_on_planted_gaps(gap_store):
    out = book.snapshot_gaps("2026-02")
    assert out.columns == list(C.FRESHNESS_SCHEMA)
    epl = out.filter(pl.col("league") == "epl").row(0, named=True)
    assert epl["phase"] == "unknown" and epl["month"] == "2026-02"
    assert epl["n_tokens"] == 2 and epl["n_snapshots"] == 6
    # gaps sorted: 10, 30, 60, 120 (linear quantiles)
    assert epl["gap_median_s"] == pytest.approx(45.0)  # (30 + 60) / 2
    assert epl["gap_p90_s"] == pytest.approx(102.0)  # 60 + 0.7 * 60
    assert epl["gap_p99_s"] == pytest.approx(118.2)  # 60 + 0.97 * 60
    assert epl["share_gap_gt_60"] == pytest.approx(0.25)  # only 120 > 60
    # sum(min(gap, 60)) / sum(gap) = (10 + 30 + 60 + 60) / 220 = 160 / 220
    assert epl["share_time_fresh"] == pytest.approx(160.0 / 220.0)


def test_snapshot_gaps_single_snapshot_group_is_null_not_zero(gap_store):
    out = book.snapshot_gaps("2026-02")
    lal = out.filter(pl.col("league") == "lal").row(0, named=True)
    assert lal["n_tokens"] == 1 and lal["n_snapshots"] == 1
    for col in ("gap_median_s", "gap_p90_s", "gap_p99_s", "share_gap_gt_60", "share_time_fresh"):
        assert lal[col] is None, col


def test_snapshot_gaps_month_without_partition_is_empty(gap_store):
    out = book.snapshot_gaps("2026-03")
    assert out.height == 0 and out.columns == list(C.FRESHNESS_SCHEMA)


def test_snapshot_gaps_missing_store_names_dataset(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "absent")
    with pytest.raises(FileNotFoundError, match="orderbooks_compact"):
        book.snapshot_gaps("2026-02")


def test_snapshot_gaps_rejects_bad_month(gap_store):
    with pytest.raises(ValueError):
        book.snapshot_gaps("2026-13")


# ---------------------------------------------------------------------------
# scripts/edge_freshness.py
# ---------------------------------------------------------------------------


def _load_script():
    spec = importlib.util.spec_from_file_location("edge_freshness", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_help_smoke():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    assert "--months" in proc.stdout and "--out" in proc.stdout


def test_script_writes_outputs_on_fixture_store(gap_store, tmp_path):
    script = _load_script()
    out_dir = tmp_path / "freshness"
    rc = script.main(["--months", "2026-02", "--out", str(out_dir)])
    assert rc == 0
    frame = pl.read_parquet(out_dir / "freshness.parquet")
    assert frame.columns == list(C.FRESHNESS_SCHEMA)
    assert frame.height == 2
    summary = json.loads((out_dir / "freshness_summary.json").read_text())
    inputs = summary["interpretation_inputs"]
    assert inputs["n_gaps"] == 4
    assert inputs["gap_median_s"] == pytest.approx(45.0)
    assert inputs["share_time_fresh"] == pytest.approx(160.0 / 220.0)
    assert inputs["fresh_book_s"] == C.FRESH_BOOK_S


def test_script_missing_store_exits_two(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "absent")
    script = _load_script()
    rc = script.main(["--months", "2026-02", "--out", str(tmp_path / "out")])
    assert rc == 2
    assert "orderbooks_compact" in capsys.readouterr().err
