"""edge2 events_cache tests (atom-owned; extend, do not delete the import smoke test).

Inputs are the checked-in synthetic summaries under ``fixtures/edge2/summary`` plus a tmp_path
Polymarket spine and lifecycle built here. Nothing reads the network, the sibling repo or var/.
"""

from __future__ import annotations

import gzip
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


# --- F1 review: lifecycle plausibility gate and event timing validation -------------------------

ALP_KICK = "2025-03-01T15:00:00Z"  # alp-bet: plausible 110-minute lifecycle in spine_and_lifecycle
ALP_KEY = "epl-alp-bet-2025-03-01"
GAM_KEY = "epl-gam-del-2025-04-05"
ALP_FILE = "eng.1_900001.json.gz"


def _lifecycle_file(tmp_path, rows, name="lc.parquet") -> Path:
    """rows: (match_key, kickoff ISO, end ISO) in UTC."""
    path = tmp_path / name
    pl.DataFrame({
        "match_key": [r[0] for r in rows],
        "actual_kickoff_utc": [_utc(r[1]) for r in rows],
        "actual_end_utc": [_utc(r[2]) for r in rows],
    }).with_columns(pl.col("actual_kickoff_utc", "actual_end_utc").cast(pl.Datetime("us", "UTC"))
                    ).write_parquet(path)
    return path


def _good_lifecycle(tmp_path, name="lc.parquet") -> Path:
    return _lifecycle_file(tmp_path, [
        (ALP_KEY, ALP_KICK, "2025-03-01T16:50:00Z"),
        (GAM_KEY, "2025-04-05T14:00:00Z", "2025-04-05T15:50:00Z"),
    ], name=name)


def _summary_subset(tmp_path, names, mutate=None) -> Path:
    """Copy checked-in summaries to a temp dir, applying ``mutate[name](payload)`` where given."""
    out = tmp_path / "summary_subset"
    out.mkdir()
    for name in names:
        with gzip.open(FIXTURES / name, "rt", encoding="utf-8") as fh:
            payload = json.load(fh)
        if mutate and name in mutate:
            payload = mutate[name](payload)
        with gzip.open(out / name, "wt", encoding="utf-8") as fh:
            json.dump(payload, fh)
    return out


def _retime(old: str, new: str):
    def apply(payload):
        hits = [ke for ke in payload.get("keyEvents") or []
                if isinstance(ke, dict) and ke.get("wallclock") == old]
        assert len(hits) == 1, f"expected one keyEvent at {old}, found {len(hits)}"
        hits[0]["wallclock"] = new
        return payload
    return apply


def _drop(wallclock: str):
    def apply(payload):
        payload["keyEvents"] = [ke for ke in payload.get("keyEvents") or []
                                if not (isinstance(ke, dict) and ke.get("wallclock") == wallclock)]
        return payload
    return apply


def _run_subset(tmp_path, lifecycle, mutate=None, names=(ALP_FILE,)):
    subset = _summary_subset(tmp_path, list(names), {ALP_FILE: mutate} if mutate else None)
    out = tmp_path / "subset_events.parquet"
    result = events_cache.build_cached_events(subset, lifecycle, out, months=["2025-03", "2025-04"])
    return events_cache.load_cached_events(out), result


def test_clean_fixture_build_excludes_nothing(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    out, result = _build(tmp_path, lifecycle)
    assert result["excluded_by_reason"] == {}
    manifest = json.loads(Path(str(out) + ".manifest.json").read_text(encoding="utf-8"))
    assert manifest["excluded_by_reason"] == {}


def test_zero_minute_lifecycle_emits_no_rows_and_is_counted(tmp_path, spine_and_lifecycle):
    _, _ = spine_and_lifecycle
    lifecycle = _lifecycle_file(tmp_path, [
        (ALP_KEY, ALP_KICK, ALP_KICK),  # 0-minute duration: implausible
        (GAM_KEY, "2025-04-05T14:00:00Z", "2025-04-05T15:50:00Z"),
    ])
    out, result = _build(tmp_path, lifecycle)
    frame = events_cache.load_cached_events(out)
    assert frame.filter(pl.col("match_key") == ALP_KEY).height == 0
    assert frame.filter(pl.col("match_key") == GAM_KEY).height > 0
    assert result["excluded_by_reason"] == {"duration_out_of_range": 1}
    assert result["matched"] == 1


def test_lifecycle_72006_minutes_is_excluded(tmp_path, spine_and_lifecycle):
    _, _ = spine_and_lifecycle
    lifecycle = _lifecycle_file(tmp_path, [
        (ALP_KEY, ALP_KICK, "2025-03-06T16:50:00Z"),  # about 72,000 minutes later
        (GAM_KEY, "2025-04-05T14:00:00Z", "2025-04-05T15:50:00Z"),
    ])
    _, result = _build(tmp_path, lifecycle)
    assert result["excluded_by_reason"] == {"duration_out_of_range": 1}


def test_kickoff_date_mismatch_is_excluded(tmp_path, spine_and_lifecycle):
    _, _ = spine_and_lifecycle
    lifecycle = _lifecycle_file(tmp_path, [
        (ALP_KEY, "2025-03-05T15:00:00Z", "2025-03-05T16:50:00Z"),  # key says 2025-03-01
        (GAM_KEY, "2025-04-05T14:00:00Z", "2025-04-05T15:50:00Z"),
    ])
    out, result = _build(tmp_path, lifecycle)
    frame = events_cache.load_cached_events(out)
    assert frame.filter(pl.col("match_key") == ALP_KEY).height == 0
    assert result["excluded_by_reason"] == {"kickoff_date_mismatch": 1}


def test_halftime_before_kickoff_excludes_match_and_counts(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    frame, result = _run_subset(
        tmp_path, lifecycle, mutate=_retime("2025-03-01T15:47:00Z", "2025-03-01T14:50:00Z"))
    assert frame.height == 0
    assert result["excluded_by_reason"] == {"halftime_out_of_window": 1}
    assert result["matched"] == 0


def test_halftime_too_late_excludes_match(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    _, result = _run_subset(
        tmp_path, lifecycle, mutate=_retime("2025-03-01T15:47:00Z", "2025-03-01T16:20:00Z"))
    assert result["excluded_by_reason"] == {"halftime_out_of_window": 1}


def test_missing_halftime_excludes_match(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    frame, result = _run_subset(tmp_path, lifecycle, mutate=_drop("2025-03-01T15:47:00Z"))
    assert frame.height == 0
    assert result["excluded_by_reason"] == {"missing_halftime": 1}


def test_second_half_outside_10_to_25_minutes_after_halftime(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    # Halftime at minute 47; 16:20 is minute 80, beyond 47 + 25 = 72.
    _, result = _run_subset(
        tmp_path, lifecycle, mutate=_retime("2025-03-01T16:02:00Z", "2025-03-01T16:20:00Z"))
    assert result["excluded_by_reason"] == {"second_half_out_of_window": 1}


def test_goal_after_lifecycle_end_excludes_match(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    # Lifecycle is 110 minutes (end 16:50). Move the 16:30 goal to 17:05 = minute 125.
    frame, result = _run_subset(
        tmp_path, lifecycle, mutate=_retime("2025-03-01T16:30:00Z", "2025-03-01T17:05:00Z"))
    assert frame.height == 0
    assert result["excluded_by_reason"] == {"goal_outside_duration": 1}


def test_excluded_match_is_counted_in_manifest_and_not_as_covered(tmp_path, spine_and_lifecycle):
    _, lifecycle = spine_and_lifecycle
    subset = _summary_subset(tmp_path, [ALP_FILE], {ALP_FILE: _drop("2025-03-01T15:47:00Z")})
    out = tmp_path / "m.parquet"
    result = events_cache.build_cached_events(subset, lifecycle, out, months=["2025-03"])
    manifest = json.loads(Path(str(out) + ".manifest.json").read_text(encoding="utf-8"))
    assert manifest["excluded_by_reason"] == {"missing_halftime": 1} == result["excluded_by_reason"]
    assert result["matched"] == 0 and result["rows"] == 0
