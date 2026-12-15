"""Event-source latency: tape jump vs ESPN wallclock, lag summaries and the live capture recorder.

Synthetic frames only; no network, no sibling repo, no var/.  The capture script is exercised
through its dry run (subprocess, no network) and through its writer/reader on a tmp directory.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import latency as L

ROOT = Path(__file__).resolve().parents[2]
CAPTURE = ROOT / "scripts" / "capture_espn_live.py"


def _capture_module():
    spec = importlib.util.spec_from_file_location("capture_espn_live", CAPTURE)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _goal(match_key: str = "epl-a-b-2026-02-01", wall: int = 1000, leg: str = "home") -> dict:
    return {
        "match_key": match_key,
        "league": "epl",
        "event_kind": "goal",
        "wallclock_s": wall,
        "team_leg": leg,
    }


def _prints(rows: list[tuple[str, str, int, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={"match_key": pl.Utf8, "leg": pl.Utf8, "ts_s": pl.Int64, "price_yes": pl.Float64},
        orient="row",
    )


def _lag_row(goals: pl.DataFrame, prints: pl.DataFrame) -> dict:
    out = L.market_jump_lags(goals, prints, jump_abs=0.03, window_s=120)
    C.check_schema(out, C.LATENCY_SCHEMA)
    assert out.height == 1
    return out.row(0, named=True)


def test_jump_after_wallclock_gives_positive_lag():
    goals = pl.DataFrame([_goal(wall=1000)])
    prints = _prints([
        ("epl-a-b-2026-02-01", "home", 800, 0.40),   # baseline (before window [880, 1120])
        ("epl-a-b-2026-02-01", "home", 1020, 0.46),  # first move >= 0.03 above baseline
        ("epl-a-b-2026-02-01", "home", 1050, 0.50),
    ])
    row = _lag_row(goals, prints)
    assert row["market_jump_s"] == 1020
    assert row["lag_s"] == pytest.approx(20.0)
    assert row["method"] == "tape_jump_vs_wallclock"
    assert row["source"] == "espn_wallclock"
    assert row["received_s"] is None


def test_no_jump_gives_null_not_zero():
    goals = pl.DataFrame([_goal(wall=1000)])
    prints = _prints([
        ("epl-a-b-2026-02-01", "home", 800, 0.40),
        ("epl-a-b-2026-02-01", "home", 1010, 0.42),  # 0.02 < jump_abs
    ])
    row = _lag_row(goals, prints)
    assert row["market_jump_s"] is None
    assert row["lag_s"] is None


def test_wrong_direction_move_is_ignored():
    goals = pl.DataFrame([_goal(wall=1000)])
    prints = _prints([
        ("epl-a-b-2026-02-01", "home", 800, 0.40),
        ("epl-a-b-2026-02-01", "home", 1020, 0.30),  # falls after a home goal
    ])
    row = _lag_row(goals, prints)
    assert row["lag_s"] is None


def test_move_before_wallclock_gives_negative_lag():
    goals = pl.DataFrame([_goal(wall=1000)])
    prints = _prints([
        ("epl-a-b-2026-02-01", "home", 800, 0.40),
        ("epl-a-b-2026-02-01", "home", 950, 0.47),  # market moved 50 s before ESPN's wallclock
    ])
    row = _lag_row(goals, prints)
    assert row["market_jump_s"] == 950
    assert row["lag_s"] == pytest.approx(-50.0)


def test_other_leg_move_is_ignored():
    goals = pl.DataFrame([_goal(wall=1000, leg="home")])
    prints = _prints([
        ("epl-a-b-2026-02-01", "home", 800, 0.40),
        ("epl-a-b-2026-02-01", "away", 1020, 0.55),  # away-leg market moves, home goal scored
    ])
    row = _lag_row(goals, prints)
    assert row["lag_s"] is None


def test_no_baseline_gives_null():
    goals = pl.DataFrame([_goal(wall=1000)])
    prints = _prints([("epl-a-b-2026-02-01", "home", 1020, 0.50)])  # nothing before the window
    row = _lag_row(goals, prints)
    assert row["lag_s"] is None


def test_jump_outside_window_is_ignored():
    goals = pl.DataFrame([_goal(wall=1000)])
    prints = _prints([
        ("epl-a-b-2026-02-01", "home", 800, 0.40),
        ("epl-a-b-2026-02-01", "home", 1121, 0.50),  # one second past wallclock + window_s
    ])
    row = _lag_row(goals, prints)
    assert row["lag_s"] is None


def test_invalid_leg_rejected():
    goals = pl.DataFrame([_goal(leg="draw")])
    with pytest.raises(ValueError):
        L.market_jump_lags(goals, _prints([]), jump_abs=0.03, window_s=120)


def test_summarise_quantiles_and_all_row():
    lags = pl.DataFrame({
        "source": ["espn_wallclock"] * 5,
        "league": ["epl"] * 5,
        "lag_s": [10.0, 20.0, 30.0, 40.0, None],
    })
    out = L.summarise_lags(lags)
    epl = out.filter((pl.col("league") == "epl")).row(0, named=True)
    assert epl["n"] == 5
    assert epl["n_null"] == 1
    assert epl["median_lag_s"] == pytest.approx(25.0)
    assert epl["p90_lag_s"] == pytest.approx(37.0)   # linear: 30 + 0.7 * 10
    assert epl["p95_lag_s"] == pytest.approx(38.5)   # linear: 30 + 0.85 * 10
    allrow = out.filter(pl.col("league") == "all").row(0, named=True)
    assert allrow["n"] == 5
    assert allrow["median_lag_s"] == pytest.approx(25.0)


def test_summarise_group_without_measurable_lag_is_null():
    lags = pl.DataFrame({"source": ["s"], "league": ["bun"], "lag_s": [None]}, schema={
        "source": pl.Utf8, "league": pl.Utf8, "lag_s": pl.Float64,
    })
    row = L.summarise_lags(lags).filter(pl.col("league") == "bun").row(0, named=True)
    assert row["n"] == 1
    assert row["n_null"] == 1
    assert row["median_lag_s"] is None
    assert row["p95_lag_s"] is None


def test_capture_dry_run_plans_urls_without_network_or_writes(tmp_path: Path):
    out = tmp_path / "raw"
    proc = subprocess.run(
        [sys.executable, str(CAPTURE), "--dry-run", "--leagues", "epl,fl1", "--dates", "20260301", "--out", str(out)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "eng.1" in proc.stdout and "fra.1" in proc.stdout
    assert "dates=20260301" in proc.stdout
    assert "HermitTradingFrontend-research" in proc.stdout
    assert not out.exists()


def test_capture_rejects_unknown_league(tmp_path: Path):
    proc = subprocess.run(
        [sys.executable, str(CAPTURE), "--dry-run", "--leagues", "nba", "--out", str(tmp_path / "x")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 2
    assert not (tmp_path / "x").exists()


def test_live_event_ids_selects_in_progress_only():
    mod = _capture_module()
    body = json.dumps({"events": [
        {"id": "1", "status": {"type": {"state": "in"}}},
        {"id": "2", "status": {"type": {"state": "post"}}},
        {"id": "3", "status": {"type": {"state": "pre"}}},
    ]}).encode()
    assert mod.live_event_ids(body) == ["1"]
    assert mod.live_event_ids(b"not json") == []


def test_publication_lags_from_synthetic_captures(tmp_path: Path):
    mod = _capture_module()
    wall = "2026-03-01T15:00:00Z"
    wall_s = 1772377200  # 2026-03-01T15:00:00Z
    first_ns = (wall_s + 7) * 1_000_000_000
    later_ns = (wall_s + 20) * 1_000_000_000

    def summary(key_ids: list[str]) -> bytes:
        return json.dumps({"keyEvents": [
            {"id": k, "type": {"type": "goal"}, "wallclock": wall} for k in key_ids
        ]}).encode()

    mod.write_capture(
        tmp_path, league="epl", kind="summary", url="u", status=200,
        body=summary(["k1"]), received_ns=first_ns, event_id="555",
    )
    mod.write_capture(
        tmp_path, league="epl", kind="summary", url="u", status=200,
        body=summary(["k1", "k2"]), received_ns=later_ns, event_id="555",
    )
    # A scoreboard capture must not contribute lags.
    mod.write_capture(
        tmp_path, league="epl", kind="scoreboard", url="u", status=200,
        body=b"{}", received_ns=later_ns,
    )

    out = mod.publication_lags(tmp_path)
    C.check_schema(out, C.LATENCY_SCHEMA)
    # Two keyEvent ids under one ESPN event: k1 first received at +7 s, k2 first at +20 s.
    assert out.height == 2
    by_received = {r["received_s"]: r for r in out.iter_rows(named=True)}
    assert set(by_received) == {wall_s + 7, wall_s + 20}
    assert all(r["wallclock_s"] == wall_s and r["match_key"] == "555" for r in by_received.values())
    lags = sorted(out.get_column("lag_s").to_list())
    assert lags == pytest.approx([7.0, 20.0])
    assert set(out.get_column("method").to_list()) == {"publication_capture"}
    assert out.get_column("market_jump_s").null_count() == 2
    assert out.get_column("received_s").to_list() == [wall_s + 7, wall_s + 20]


def test_publication_lags_empty_directory_is_empty_schema(tmp_path: Path):
    mod = _capture_module()
    out = mod.publication_lags(tmp_path)
    C.check_schema(out, C.LATENCY_SCHEMA)
    assert out.height == 0
