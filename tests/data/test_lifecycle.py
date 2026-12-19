from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.data import lifecycle
from backend.data.timeutil import NaiveTimestampError


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def test_build_parses_kickoff_and_end_from_keyevents(dataset):
    result = lifecycle.build_match_lifecycle()
    assert result["fixtures"] == 3
    assert result["rows"] == 1  # one complete, one incomplete, one missing cache
    assert result["missing_summary"] == 1
    assert result["incomplete"] == 1
    row = lifecycle.lifecycle_for("epl-aaa-bbb-2024-10-19")
    assert row is not None
    assert row.actual_kickoff_utc.isoformat() == "2024-10-19T14:00:00+00:00"
    assert row.actual_end_utc.isoformat() == "2024-10-19T15:50:00+00:00"
    assert row.source == "espn_keyevents"
    assert row.precision == "observed"
    assert result["lifecycle_version"].startswith("sha256:")


def test_rows_without_both_wallclocks_are_omitted(dataset):
    lifecycle.build_match_lifecycle()
    assert lifecycle.lifecycle_for("epl-incomplete-2024-10-21") is None
    assert lifecycle.lifecycle_for("epl-missing-2024-10-22") is None
    assert lifecycle.lifecycle_for("never-seen") is None


def test_phase_boundaries_use_observed_timestamps(dataset):
    lifecycle.build_match_lifecycle()
    row = lifecycle.lifecycle_for("epl-aaa-bbb-2024-10-19")
    kickoff = _utc("2024-10-19T14:00:00Z")
    end = _utc("2024-10-19T15:50:00Z")
    assert lifecycle.phase_at(row, kickoff - timedelta(seconds=1)) == "pre_match"
    assert lifecycle.phase_at(row, kickoff) == "in_play"
    assert lifecycle.phase_at(row, end - timedelta(seconds=1)) == "in_play"
    assert lifecycle.phase_at(row, end) == "post_match"
    assert lifecycle.phase_at(row, end, settlement_ts=end) == "settled"
    assert lifecycle.phase_at(None, kickoff) == "unknown"


def test_market_status_uses_observed_end_and_settlement_boundaries(dataset):
    lifecycle.build_match_lifecycle()
    row = lifecycle.lifecycle_for("epl-aaa-bbb-2024-10-19")
    kickoff = _utc("2024-10-19T14:00:00Z")
    end = _utc("2024-10-19T15:50:00Z")
    settled = _utc("2024-10-19T16:05:00Z")

    assert lifecycle.market_status_at(row, kickoff) == "open"
    assert lifecycle.market_status_at(row, end - timedelta(seconds=1)) == "open"
    assert lifecycle.market_status_at(row, end) == "closed"
    assert lifecycle.market_status_at(row, settled - timedelta(seconds=1), settled) == "closed"
    assert lifecycle.market_status_at(row, settled, settled) == "settled"
    assert lifecycle.market_status_at(None, settled, settled) is None


def test_unknown_phase_disables_duration_helpers(dataset):
    lifecycle.build_match_lifecycle()
    row = lifecycle.lifecycle_for("epl-incomplete-2024-10-21")
    ts = _utc("2024-10-19T13:00:00Z")
    assert lifecycle.phase_at(row, ts) == "unknown"
    assert lifecycle.time_to_kickoff_minutes(row, ts) is None
    assert lifecycle.time_since_kickoff_minutes(row, ts) is None
    assert lifecycle.time_to_settlement_minutes(row, ts, ts) is None


def test_lifecycle_minute_helpers(dataset):
    lifecycle.build_match_lifecycle()
    row = lifecycle.lifecycle_for("epl-aaa-bbb-2024-10-19")
    before = _utc("2024-10-19T13:30:00Z")
    assert lifecycle.time_to_kickoff_minutes(row, before) == 30.0
    assert lifecycle.time_since_kickoff_minutes(row, before) == -30.0
    after = _utc("2024-10-19T14:30:00Z")
    assert lifecycle.time_since_kickoff_minutes(row, after) == 30.0
    assert lifecycle.time_to_settlement_minutes(
        row, after, _utc("2024-10-19T16:00:00Z")
    ) == 90.0
    assert lifecycle.time_to_settlement_minutes(row, after, None) is None


def test_naive_timestamps_are_rejected(dataset):
    lifecycle.build_match_lifecycle()
    row = lifecycle.lifecycle_for("epl-aaa-bbb-2024-10-19")
    with pytest.raises(NaiveTimestampError):
        lifecycle.phase_at(row, datetime(2024, 10, 19, 14, 0))
    with pytest.raises(NaiveTimestampError):
        lifecycle.market_status_at(row, datetime(2024, 10, 19, 14, 0))


def test_lifecycle_can_build_with_limit_and_no_backfill(dataset):
    result = lifecycle.build_match_lifecycle(limit=1, backfill=False)
    assert result["fixtures"] == 1
    assert result["rows"] == 1
    assert result["backfill"] == "offline_cache_only"


# --- lifecycle-1.1.0: plausibility gates on observed ESPN payloads -----------

import gzip  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

from backend import config  # noqa: E402
from backend.data import versions  # noqa: E402

OBSERVED_FIXTURE = (
    Path(__file__).parent / "fixtures" / "lifecycle_observed" / "observed_payloads.json"
)


def _observed_cases() -> dict[str, dict]:
    return json.loads(OBSERVED_FIXTURE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(_observed_cases()))
def test_observed_rejection_matches_fixture_expectation(name: str) -> None:
    case = _observed_cases()[name]
    payload = case["payload"]
    kickoff, end = lifecycle.extract_wallclocks(payload)
    assert kickoff is not None and end is not None
    assert lifecycle.observed_rejection(payload, kickoff, end) == case["expect"]


def test_observed_row_accepts_controls_and_names_each_rejection() -> None:
    cases = _observed_cases()
    row, reason = lifecycle.observed_row(cases["good_kickoff_10_6_after_header"]["payload"], "m")
    assert reason is None and row is not None
    assert row["actual_kickoff_utc"] == _utc("2025-01-18T17:40:36Z")
    assert row["source"] == "espn_keyevents"
    for name, expected in (
        ("bad_zero_duration_ingest", "duration"),
        ("bad_second_half_before_kickoff", "second_half"),
        ("bad_header_offset_2_7_days", "header"),
        ("halftime_at_80", "halftime"),
    ):
        assert lifecycle.observed_row(cases[name]["payload"], "m") == (None, expected)
    assert lifecycle.observed_row({"keyEvents": []}, "m") == (None, "incomplete")


def test_missing_optional_events_and_header_never_reject() -> None:
    kickoff = _utc("2025-01-18T15:00:00Z")
    end = kickoff + timedelta(minutes=110)
    payload = {
        "keyEvents": [
            {"type": {"type": "kickoff"}, "wallclock": "2025-01-18T15:00:00Z"},
            {"type": {"type": "end-regular-time"}, "wallclock": "2025-01-18T16:50:00Z"},
        ]
    }
    assert lifecycle.observed_rejection(payload, kickoff, end) is None
    payload["header"] = {"competitions": [{"status": {}}]}
    assert lifecycle.observed_rejection(payload, kickoff, end) is None
    assert lifecycle.observed_rejection(payload, kickoff, kickoff + timedelta(minutes=99)) == "duration"


def test_second_half_without_halftime_is_not_checked() -> None:
    kickoff = _utc("2025-01-18T15:00:00Z")
    payload = {
        "keyEvents": [
            {"type": {"type": "start-2nd-half"}, "wallclock": "2025-01-18T14:00:00Z"},
        ]
    }
    assert lifecycle.observed_rejection(payload, kickoff, kickoff + timedelta(minutes=110)) is None


def _write_offline_fixture_map(path: Path, rows: list[tuple[str, str, str]]) -> None:
    table = pa.table(
        {
            "match_key": [row[0] for row in rows],
            "league": [row[1] for row in rows],
            "espn_event_id": [row[2] for row in rows],
        }
    )
    pq.write_table(table, path)


def _write_gz(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle)


@pytest.fixture()
def offline_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Offline builder inputs under tmp_path; nothing touches var/ or the data root."""
    fixture_map = tmp_path / "data/events/fixture_map.parquet"
    summary_dir = tmp_path / "data/events/espn/summary"
    out = tmp_path / "var/lifecycle/match_lifecycle.parquet"
    summary_dir.mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(config, "VAR_DIR", tmp_path / "var")
    monkeypatch.setattr(config, "FIXTURE_MAP", fixture_map)
    monkeypatch.setattr(config, "DATA_VERSIONS_PATH", tmp_path / "var/data_versions.json")
    return {"fixture_map": fixture_map, "summary_dir": summary_dir, "out": out}


def test_offline_build_drops_implausible_payloads_and_counts_reasons(offline_tree) -> None:
    cases = _observed_cases()
    rows = [
        ("epl-good-2025-01-18", "epl", "1"),
        ("epl-control-2025-01-18", "epl", "2"),
        ("epl-bad-duration-2025-01-18", "epl", "3"),
        ("epl-bad-header-2025-01-18", "epl", "4"),
        ("epl-incomplete-2025-01-18", "epl", "5"),
    ]
    _write_offline_fixture_map(offline_tree["fixture_map"], rows)
    d = offline_tree["summary_dir"]
    _write_gz(d / "epl_1.json.gz", cases["good_kickoff_10_6_after_header"]["payload"])
    _write_gz(d / "epl_2.json.gz", cases["good_halftime_67_2"]["payload"])
    _write_gz(d / "epl_3.json.gz", cases["bad_zero_duration_ingest"]["payload"])
    _write_gz(d / "epl_4.json.gz", cases["bad_header_offset_2_7_days"]["payload"])
    _write_gz(d / "epl_5.json.gz", {"keyEvents": []})

    result = lifecycle.build_match_lifecycle(
        backfill=False,
        fixture_map=offline_tree["fixture_map"],
        summary_dir=d,
        out_path=offline_tree["out"],
    )

    assert result["rows"] == 2
    assert result["implausible"] == 2
    assert result["implausible_reasons"] == {"duration": 1, "header": 1}
    assert result["incomplete"] == 1
    assert lifecycle.lifecycle_for("epl-bad-duration-2025-01-18", offline_tree["out"]) is None
    assert lifecycle.lifecycle_for("epl-bad-header-2025-01-18", offline_tree["out"]) is None
    control = lifecycle.lifecycle_for("epl-control-2025-01-18", offline_tree["out"])
    assert control is not None
    assert control.actual_kickoff_utc == _utc("2025-01-18T15:00:00Z")
    assert control.actual_end_utc == _utc("2025-01-18T16:55:00Z")
    early = lifecycle.lifecycle_for("epl-good-2025-01-18", offline_tree["out"])
    assert early is not None
    assert early.actual_kickoff_utc == _utc("2025-01-18T17:40:36Z")
    meta = pq.read_metadata(offline_tree["out"]).metadata
    assert meta[b"builder_version"] == b"lifecycle-1.1.0"


def test_builder_version_change_alters_lifecycle_version(monkeypatch: pytest.MonkeyPatch) -> None:
    assert versions.LIFECYCLE_BUILDER_VERSION == "lifecycle-1.1.0"
    token = ["same-rows"]
    current = versions.lifecycle_version(extra_tokens=token)
    monkeypatch.setattr(versions, "LIFECYCLE_BUILDER_VERSION", "lifecycle-1.0.0")
    previous = versions.lifecycle_version(extra_tokens=token)
    assert current.startswith("sha256:") and previous.startswith("sha256:")
    assert current != previous
