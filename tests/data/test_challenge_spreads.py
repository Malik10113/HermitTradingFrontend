"""Half-spread per price band (challenge input): module and CLI on synthetic stores.

Every fixture is written under ``tmp_path``; the store root and the lifecycle file
are passed explicitly, so nothing reads the sibling repository or ``var/``.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.data.challenge import spreads as S
from backend.data.lifecycle import LIFECYCLE_SCHEMA

REPO = Path(__file__).resolve().parents[2]
MONTH = "2026-04"
BASE_MS = int(datetime(2026, 4, 10, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
KICKOFF_MS = int(datetime(2026, 4, 10, 15, 0, tzinfo=timezone.utc).timestamp() * 1000)
MATCH_A = "epl-aaa-bbb-2026-04-10"
MATCH_C = "epl-ccc-ddd-2026-04-10"
IN_PLAY_MS = S.IN_PLAY_WINDOW_S * 1000


def _row(
    token: str,
    ts_ms: int,
    bid: float | None,
    ask: float | None,
    *,
    slug: str = f"{MATCH_A}-aaa",
    market_type: str = "moneyline",
    indexed: int = 0,
    book_hash: str = "h",
) -> dict:
    # Mirrors the store's file columns: no league or year_month (those come from the path).
    return {
        "token_id": token,
        "condition_id": f"cond-{token}",
        "market_slug": slug,
        "market_type": market_type,
        "timestamp_ms": ts_ms,
        "indexed_at_ms": indexed,
        "book_hash": book_hash,
        "best_bid": bid,
        "best_ask": ask,
    }


def _write_store(root: Path, rows: list[dict], *, month: str = MONTH, league: str = "epl") -> None:
    schema = pa.schema(
        [
            ("token_id", pa.string()),
            ("condition_id", pa.string()),
            ("market_slug", pa.string()),
            ("market_type", pa.string()),
            ("timestamp_ms", pa.int64()),
            ("indexed_at_ms", pa.int64()),
            ("book_hash", pa.string()),
            ("best_bid", pa.float64()),
            ("best_ask", pa.float64()),
        ]
    )
    path = root / f"year_month={month}" / f"league={league}" / "data_0.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=schema) if rows else pa.Table.from_pylist([], schema=schema)
    pq.write_table(table, path)


def _band(df: pl.DataFrame, band_lo: float, phase: str, weight: str = "snapshot") -> dict:
    hit = df.filter(
        (pl.col("band_lo").round(6) == round(band_lo, 6))
        & (pl.col("phase") == phase)
        & (pl.col("weight_mode") == weight)
    )
    assert hit.height == 1, (band_lo, phase, weight, hit.height)
    return hit.row(0, named=True)


def _store(tmp_path: Path, rows: list[dict]) -> Path:
    root = tmp_path / "orderbooks"
    _write_store(root, rows)
    return root


# ---------------------------------------------------------------------------
# Band membership and the half-spread itself
# ---------------------------------------------------------------------------


def test_band_edges_lower_in_upper_out(tmp_path):
    rows = [
        _row("tok-low", BASE_MS, 0.09, 0.11),  # mid 0.10 -> first band
        _row("tok-top", BASE_MS, 0.89, 0.91),  # mid 0.90 -> outside [0.10, 0.90)
    ]
    root = _store(tmp_path, rows)
    df = S.half_spread_bands([MONTH], books_dir=root, leagues=("epl",))
    assert _band(df, 0.10, "all")["n_snapshots"] == 1
    assert _band(df, 0.85, "all")["n_snapshots"] == 0
    assert df.filter(pl.col("phase") == "all")["n_snapshots"].sum() == 1


def test_exact_half_spread_and_band_bounds(tmp_path):
    rows = [_row("tok-a", BASE_MS, 0.40, 0.50)]  # mid 0.45 -> band [0.45, 0.50), half 0.05
    root = _store(tmp_path, rows)
    df = S.half_spread_bands([MONTH], books_dir=root, leagues=("epl",))
    got = _band(df, 0.45, "all")
    assert got["band_hi"] == pytest.approx(0.50)
    assert got["half_spread_median"] == pytest.approx(0.05, abs=1e-12)
    assert got["half_spread_p90"] == pytest.approx(0.05, abs=1e-12)
    assert got["n_tokens"] == 1


def test_invalid_rows_are_excluded_and_counted(tmp_path):
    rows = [
        _row("tok-ok", BASE_MS, 0.49, 0.51),  # valid, band 0.50
        _row("tok-null", BASE_MS, None, 0.51),  # null side: no mid, manifest only
        _row("tok-cross", BASE_MS, 0.60, 0.40),  # crossed, mid 0.50 -> counted in band 0.50
        _row("tok-out", BASE_MS, 0.0, 0.20),  # side outside (0,1), mid 0.10 -> band 0.10
    ]
    root = _store(tmp_path, rows)
    col = S.collect([MONTH], books_dir=root, leagues=("epl",))
    stats = col.month_stats[0]
    assert stats["null_side"] == 1
    assert stats["invalid_rows"] == 2
    assert stats["ok"] == 1
    df = S.summarise(col, weight="snapshot")
    assert _band(df, 0.50, "all")["n_excluded_invalid"] == 1
    assert _band(df, 0.50, "all")["n_snapshots"] == 1
    assert _band(df, 0.10, "all")["n_excluded_invalid"] == 1
    assert _band(df, 0.10, "all")["n_snapshots"] == 0


def test_wide_half_spread_excluded_from_quantiles(tmp_path):
    rows = [
        _row("tok-wide", BASE_MS, 0.10, 0.70),  # half 0.30 > 0.25, mid 0.40
        _row("tok-tight", BASE_MS, 0.38, 0.42),  # half 0.02, mid 0.40
    ]
    root = _store(tmp_path, rows)
    df = S.half_spread_bands([MONTH], books_dir=root, leagues=("epl",))
    got = _band(df, 0.40, "all")
    assert got["n_excluded_wide"] == 1
    assert got["n_snapshots"] == 1
    assert got["half_spread_median"] == pytest.approx(0.02, abs=1e-12)


def test_non_moneyline_and_unlisted_league_excluded(tmp_path):
    root = tmp_path / "orderbooks"
    _write_store(
        root,
        [
            _row("tok-ml", BASE_MS, 0.49, 0.51),
            _row("tok-total", BASE_MS, 0.49, 0.51, market_type="total"),
        ],
    )
    _write_store(root, [_row("tok-bun", BASE_MS, 0.49, 0.51)], league="bun")  # not requested
    col = S.collect([MONTH], books_dir=root, leagues=("epl",))
    assert col.month_stats[0]["raw_rows"] == 1  # only tok-ml: total market and unrequested league dropped
    df = S.summarise(col, weight="snapshot")
    assert _band(df, 0.50, "all")["n_snapshots"] == 1


def test_duplicate_token_timestamp_counted_once(tmp_path):
    rows = [
        _row("tok-d", BASE_MS, 0.49, 0.51, indexed=1, book_hash="a"),
        _row("tok-d", BASE_MS, 0.49, 0.51, indexed=2, book_hash="b"),
    ]
    root = _store(tmp_path, rows)
    col = S.collect([MONTH], books_dir=root, leagues=("epl",))
    assert col.month_stats[0]["duplicates_dropped"] == 1
    assert _band(S.summarise(col), 0.50, "all")["n_snapshots"] == 1


def test_token_hour_weighting(tmp_path):
    # Token A: three snapshots in one UTC hour, half-spreads 0.01 / 0.02 / 0.03.
    # Token B: one snapshot in the same hour, half-spread 0.10.
    rows = [
        _row("tok-a", BASE_MS + 1000, 0.49, 0.51),
        _row("tok-a", BASE_MS + 2000, 0.48, 0.52),
        _row("tok-a", BASE_MS + 3000, 0.47, 0.53),
        _row("tok-b", BASE_MS + 4000, 0.40, 0.60),
    ]
    root = _store(tmp_path, rows)
    col = S.collect([MONTH], books_dir=root, leagues=("epl",))
    df = S.summarise(col, weight="snapshot")
    snap = _band(df, 0.50, "all", "snapshot")
    assert snap["n_snapshots"] == 4
    assert snap["half_spread_median"] == pytest.approx(0.025, abs=1e-9)
    th = S.summarise(col, weight="token_hour")
    got = _band(th, 0.50, "all", "token_hour")
    assert got["n_snapshots"] == 4
    assert got["n_tokens"] == 2
    assert got["half_spread_median"] == pytest.approx(0.06, abs=1e-9)  # median of {0.02, 0.10}


def test_phase_assignment_pre_in_play_post_unknown(tmp_path):
    k = KICKOFF_MS
    rows = [
        _row("tok-pre", k - 60_000, 0.49, 0.51),  # pre_match
        _row("tok-live", k + 60_000, 0.49, 0.51),  # in_play
        _row("tok-edge", k + IN_PLAY_MS, 0.49, 0.51),  # in_play (window is inclusive)
        _row("tok-post", k + IN_PLAY_MS + 1000, 0.49, 0.51),  # post: only in "all"
        _row("tok-unk", k - 60_000, 0.49, 0.51, slug=f"{MATCH_C}-ccc"),  # no kickoff row
    ]
    root = _store(tmp_path, rows)
    col = S.collect([MONTH], books_dir=root, leagues=("epl",), kickoff_ms_by_match={MATCH_A: k})
    df = S.summarise(col, weight="snapshot")
    assert _band(df, 0.50, "pre_match")["n_snapshots"] == 1
    assert _band(df, 0.50, "in_play")["n_snapshots"] == 2
    assert _band(df, 0.50, "unknown")["n_snapshots"] == 1
    assert _band(df, 0.50, "all")["n_snapshots"] == 5


def test_no_kickoff_map_means_all_unknown(tmp_path):
    rows = [_row("tok-pre", KICKOFF_MS - 60_000, 0.49, 0.51)]
    root = _store(tmp_path, rows)
    df = S.half_spread_bands([MONTH], books_dir=root, leagues=("epl",))
    assert _band(df, 0.50, "pre_match")["n_snapshots"] == 0
    assert _band(df, 0.50, "unknown")["n_snapshots"] == 1
    assert _band(df, 0.50, "all")["n_snapshots"] == 1


def test_empty_month_returns_schema_frame(tmp_path):
    root = tmp_path / "orderbooks"
    _write_store(root, [])
    df = S.half_spread_bands([MONTH], books_dir=root, leagues=("epl",))
    assert df.height == 0
    assert df.columns == [name for name, _ in S.OUTPUT_COLUMNS]
    assert dict(zip(df.columns, df.dtypes)) == dict(S.OUTPUT_COLUMNS)


def test_empty_band_is_null_not_zero(tmp_path):
    rows = [_row("tok-a", BASE_MS, 0.49, 0.51)]
    root = _store(tmp_path, rows)
    df = S.half_spread_bands([MONTH], books_dir=root, leagues=("epl",))
    got = _band(df, 0.85, "all")
    assert got["n_snapshots"] == 0
    assert got["half_spread_median"] is None
    assert got["half_spread_p90"] is None


def test_missing_store_raises_naming_dataset(tmp_path):
    with pytest.raises(FileNotFoundError, match="polymarket_orderbooks_compact"):
        S.half_spread_bands([MONTH], books_dir=tmp_path / "absent", leagues=("epl",))


def test_missing_month_dir_raises(tmp_path):
    root = tmp_path / "orderbooks"
    _write_store(root, [_row("tok-a", BASE_MS, 0.49, 0.51)])
    with pytest.raises(FileNotFoundError, match="polymarket_orderbooks_compact"):
        S.half_spread_bands(["2026-05"], books_dir=root, leagues=("epl",))


def test_month_format_is_validated(tmp_path):
    root = _store(tmp_path, [])
    with pytest.raises(ValueError):
        S.half_spread_bands(["2026/04"], books_dir=root, leagues=("epl",))


def test_kickoffs_resolve_from_lifecycle_file(tmp_path):
    lc = tmp_path / "match_lifecycle.parquet"
    kickoff = datetime.fromtimestamp(KICKOFF_MS / 1000, tz=timezone.utc)
    table = pa.Table.from_pylist(
        [
            {
                "match_key": MATCH_A,
                "actual_kickoff_utc": kickoff,
                "actual_end_utc": kickoff,
                "source": "espn_keyevents",
                "precision": "observed",
                "lifecycle_version": "test",
            }
        ],
        schema=LIFECYCLE_SCHEMA,
    )
    pq.write_table(table, lc)
    assert S.kickoffs_from_lifecycle(lc) == {MATCH_A: KICKOFF_MS}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_cli():
    spec = importlib.util.spec_from_file_location("challenge_spreads_cli", REPO / "scripts" / "challenge_spreads.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_writes_bands_and_manifest(tmp_path):
    cli = _load_cli()
    root = tmp_path / "orderbooks"
    rows = [
        _row("tok-a", BASE_MS + 1000, 0.49, 0.51),
        _row("tok-b", KICKOFF_MS - 60_000, 0.40, 0.60, slug=f"{MATCH_A}-aaa"),
    ]
    for league in S.DEFAULT_LEAGUES:
        _write_store(root, rows if league == "epl" else [], league=league)
    lc = tmp_path / "match_lifecycle.parquet"
    kickoff = datetime.fromtimestamp(KICKOFF_MS / 1000, tz=timezone.utc)
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "match_key": MATCH_A,
                    "actual_kickoff_utc": kickoff,
                    "actual_end_utc": kickoff,
                    "source": "espn_keyevents",
                    "precision": "observed",
                    "lifecycle_version": "test",
                }
            ],
            schema=LIFECYCLE_SCHEMA,
        ),
        lc,
    )
    out = tmp_path / "out"
    code = cli.main(
        [
            "--month",
            MONTH,
            "--weight",
            "both",
            "--out",
            str(out),
            "--books-dir",
            str(root),
            "--lifecycle-path",
            str(lc),
        ]
    )
    assert code == 0
    bands = pl.read_parquet(out / "bands.parquet")
    assert set(bands["weight_mode"].unique().to_list()) == {"snapshot", "token_hour"}
    assert bands.height == 2 * 16 * 4
    assert bands.columns == [name for name, _ in S.OUTPUT_COLUMNS]
    # Both rows have mid 0.50 and both precede the 15:00 kickoff of MATCH_A.
    assert _band(bands, 0.50, "pre_match", "snapshot")["n_snapshots"] == 2
    assert _band(bands, 0.50, "in_play", "snapshot")["n_snapshots"] == 0
    assert _band(bands, 0.50, "all", "snapshot")["n_snapshots"] == 2
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["version"] == S.SPREADS_VERSION
    assert manifest["months"] == [MONTH]
    assert manifest["phase"]["joined"] is True
    assert manifest["totals"]["raw_rows"] == 2
    assert manifest["generated_at"].endswith("Z")
    assert manifest["outputs"]["bands.parquet"]["rows"] == bands.height
    assert manifest["months_detail"][0]["files"][0]["size_bytes"] > 0


def test_cli_missing_store_exits_2(tmp_path, capsys):
    cli = _load_cli()
    code = cli.main(
        [
            "--month",
            MONTH,
            "--out",
            str(tmp_path / "out"),
            "--books-dir",
            str(tmp_path / "absent"),
            "--lifecycle-path",
            str(tmp_path / "unused.parquet"),
        ]
    )
    assert code == 2
    assert "polymarket_orderbooks_compact" in capsys.readouterr().err
