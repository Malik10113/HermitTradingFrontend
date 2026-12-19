"""edge2 events_cache tests (atom-owned; extend, do not delete the import smoke test).

Inputs are the checked-in synthetic summaries under ``fixtures/edge2/summary`` plus a tmp_path
Polymarket spine and lifecycle built here. Nothing reads the network, the sibling repo or var/.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.challenge.edge2 import events_cache
from backend.data.challenge.edge2.contracts import EVENT_SCHEMA

FIXTURES = Path(__file__).parent / "fixtures" / "edge2" / "summary"
REPO = Path(__file__).resolve().parents[2]


def test_events_cache_imports():
    assert events_cache.__doc__


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def _epoch(text: str) -> int:
    return int(_utc(text).timestamp())


@pytest.fixture
def spine_and_lifecycle(tmp_path, monkeypatch):
    spine = tmp_path / "polymarket_events.parquet"
    pl.DataFrame({
        "match_key": ["epl-alp-bet-2025-03-01", "epl-gam-del-2025-04-05", "epl-eps-zet-2025-03-08"],
        "league": ["epl", "epl", "epl"],
        "event_date": [date(2025, 3, 1), date(2025, 4, 5), date(2025, 3, 8)],
        "home_name": ["Alpha FC", "Gamma City", "Epsilon Athletic"],
        "away_name": ["Beta United", "Delta Rovers", "Zeta Town"],
        "home_norm": ["alpha", "gamma city", "epsilon athletic"],
        "away_norm": ["beta united", "delta rovers", "zeta town"],
        "home_code": ["alp", "gam", "eps"],
        "away_code": ["bet", "del", "zet"],
    }).write_parquet(spine)
    lifecycle = tmp_path / "match_lifecycle.parquet"
    pl.DataFrame({
        "match_key": ["epl-alp-bet-2025-03-01", "epl-gam-del-2025-04-05"],
        "actual_kickoff_utc": [_utc("2025-03-01T15:00:00Z"), _utc("2025-04-05T14:00:00Z")],
        "actual_end_utc": [_utc("2025-03-01T16:50:00Z"), _utc("2025-04-05T15:50:00Z")],
        "source": ["espn_keyevents", "espn_keyevents"],
        "precision": ["observed", "observed"],
        "lifecycle_version": ["test", "test"],
    }).with_columns(pl.col("actual_kickoff_utc", "actual_end_utc").cast(pl.Datetime("us", "UTC"))
                    ).write_parquet(lifecycle)
    monkeypatch.setattr(events_cache, "EVENTS_SPINE_PATH", spine)
    return spine, lifecycle


def _build(tmp_path, lifecycle, months=("2025-03", "2025-04"), name="events.parquet"):
    out = tmp_path / name
    result = events_cache.build_cached_events(FIXTURES, lifecycle, out, months=list(months))
    return out, result


def _match_rows(frame: pl.DataFrame, key: str) -> list[dict]:
    return frame.filter(pl.col("match_key") == key).sort("event_ts_s", maintain_order=True).to_dicts()


def test_schema_is_exact_and_counts_reported(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, result = _build(tmp_path, lifecycle)
    frame = events_cache.load_cached_events(out)
    assert dict(frame.schema) == EVENT_SCHEMA
    assert result["files_read"] == 5
    assert result["matched"] == 2  # Alpha-Beta and Gamma-Delta
    assert result["unmatched"] == 2  # unknown teams, and the non-edge2 league slug
    assert result["unmatched_reasons"] == {"no_fixture": 1, "unknown_league_or_name": 1}
    assert result["no_lifecycle"] == 1  # Epsilon-Zeta resolves to a fixture with no kickoff
    assert result["out_of_months"] == 0
    assert result["rows"] == frame.height
    assert sum(result["rows_by_kind"].values()) == frame.height


def test_goals_own_goal_penalty_and_running_score(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, result = _build(tmp_path, lifecycle)
    rows = _match_rows(events_cache.load_cached_events(out), "epl-alp-bet-2025-03-01")
    kinds = [(r["kind"], r["is_home"], r["home_score"], r["away_score"]) for r in rows]
    assert kinds == [
        ("kickoff", None, 0, 0),
        ("goal", True, 1, 0),       # 15:10 goal by the home side
        ("goal", False, 1, 1),      # 15:20 own goal, keyEvent side away -> credited away
        ("red_card", False, 1, 1),  # 15:30 red card, away side
        ("goal", True, 2, 1),       # 15:40 penalty scored -> goal ...
        ("penalty", True, 2, 1),    # ... and the penalty kind, same score
        ("halftime", None, 2, 1),
        ("second_half", None, 2, 1),
        ("penalty", False, 2, 1),   # 16:20 penalty missed
        ("var", True, 2, 1),        # 16:25 deleted-after-review: kind var, not netted
        ("goal", True, 3, 1),       # 16:30 header goal
    ]
    assert result["score_disagree"] == 0
    assert rows[-1]["home_score"] == 3 and rows[-1]["away_score"] == 1  # ESPN final 3-1


def test_own_goal_switch_reproduces_brief_rule_and_is_counted(tmp_path, spine_and_lifecycle, monkeypatch):
    _, lifecycle = spine_and_lifecycle
    monkeypatch.setattr(events_cache, "OWN_GOAL_CREDITS_OTHER_SIDE", True)
    out, result = _build(tmp_path, lifecycle)
    rows = _match_rows(events_cache.load_cached_events(out), "epl-alp-bet-2025-03-01")
    own = [r for r in rows if r["kind"] == "goal"][1]
    assert own["is_home"] is True and own["home_score"] == 2 and own["away_score"] == 0
    assert rows[-1]["home_score"] == 4 and rows[-1]["away_score"] == 0
    assert result["score_disagree"] == 1  # disagreement is counted, the match is not dropped
    assert events_cache.load_cached_events(out).filter(pl.col("match_key") == "epl-alp-bet-2025-03-01").height == len(rows)


def test_kickoff_row_minute_and_timestamps(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, _ = _build(tmp_path, lifecycle)
    frame = events_cache.load_cached_events(out)
    kick = frame.filter((pl.col("match_key") == "epl-alp-bet-2025-03-01") & (pl.col("kind") == "kickoff"))
    assert kick.height == 1
    row = kick.to_dicts()[0]
    assert row["event_ts_s"] == _epoch("2025-03-01T15:00:00Z")
    assert row["minute"] == 0.0 and row["is_home"] is None
    assert frame.filter(pl.col("kind") == "kickoff").height == 2  # one per covered match
    goal = _match_rows(frame, "epl-alp-bet-2025-03-01")[1]
    assert goal["minute"] == pytest.approx(10.0)
    assert goal["event_ts_s"] == _epoch("2025-03-01T15:10:00Z")


def test_halftime_and_second_half_carry_running_score(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, _ = _build(tmp_path, lifecycle)
    rows = _match_rows(events_cache.load_cached_events(out), "epl-gam-del-2025-04-05")
    assert [(r["kind"], r["minute"], r["home_score"], r["away_score"]) for r in rows] == [
        ("kickoff", 0.0, 0, 0),
        ("halftime", 47.0, 0, 0),
        ("second_half", 62.0, 0, 0),
    ]


def test_month_filter_excludes_matches_and_counts_them(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, result = _build(tmp_path, lifecycle, months=("2025-03",))
    frame = events_cache.load_cached_events(out)
    assert frame.filter(pl.col("match_key") == "epl-gam-del-2025-04-05").height == 0
    assert set(frame["match_key"].unique().to_list()) == {"epl-alp-bet-2025-03-01"}
    assert result["matched"] == 1
    assert result["out_of_months"] == 1


def test_2026_months_are_refused(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    with pytest.raises(ValueError, match="2026"):
        events_cache.build_cached_events(FIXTURES, lifecycle, tmp_path / "x.parquet", months=["2026-01"])


def test_manifest_hashes_and_determinism(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, result = _build(tmp_path, lifecycle, name="a.parquet")
    manifest = json.loads(Path(str(out) + ".manifest.json").read_text(encoding="utf-8"))
    assert manifest["output"]["sha256"] == result["out_sha256"]
    assert manifest["output"]["sha256"].startswith("sha256:")
    assert manifest["inputs"]["summary_files"] == 5
    assert manifest["counts"]["matched"] == 2
    out2, result2 = _build(tmp_path, lifecycle, name="b.parquet")
    assert result2["out_sha256"] == result["out_sha256"]


def test_cli_month_range_parses():
    spec = importlib.util.spec_from_file_location("build_edge2_events", REPO / "scripts" / "build_edge2_events.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.parse_months("2024-11..2025-02") == ["2024-11", "2024-12", "2025-01", "2025-02"]
    assert module.parse_months("2025-03,2025-07") == ["2025-03", "2025-07"]
    default = module.parse_months("2024-08..2025-12")
    assert default[0] == "2024-08" and default[-1] == "2025-12" and len(default) == 17
