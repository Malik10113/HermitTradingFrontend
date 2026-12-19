"""edge2 football_data tests (atom-owned; extend, do not delete the import smoke test).

Offline only: injected fetcher, synthetic CSVs written to tmp_path, synthetic lifecycle frames.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
from pathlib import Path

import polars as pl
import pytest

from backend.data.challenge.edge2 import football_data
from backend.data.challenge.edge2.contracts import OUTSIDE_HISTORY_SCHEMA, OUTSIDE_SCHEMA

HEADER = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,PSCH,PSCD,PSCA,BFECH,BFECD,BFECA"


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return ("﻿" + "\n".join([header, *rows]) + "\n").encode("utf-8")


def _row(date: str, home: str, away: str, *, ftr: str = "H", psh: str = "", psd: str = "",
         psa: str = "", bfh: str = "", bfd: str = "", bfa: str = "", div: str = "E0") -> str:
    return f"{div},{date},20:00,{home},{away},1,0,{ftr},{psh},{psd},{psa},{bfh},{bfd},{bfa}"


def _write(directory: Path, name: str, data: bytes) -> None:
    (directory / name).write_bytes(data)


def _lifecycle_rows(rows: list[tuple[str, dt.datetime, dt.datetime]]) -> pl.DataFrame:
    return pl.DataFrame({
        "match_key": [r[0] for r in rows],
        "actual_kickoff_utc": [r[1] for r in rows],
        "actual_end_utc": [r[2] for r in rows],
    }).with_columns(pl.col("actual_kickoff_utc", "actual_end_utc").cast(pl.Datetime("us", "UTC")))


def _lifecycle(*keys: str) -> pl.DataFrame:
    """Plausible lifecycle for each key: kickoff 15:00 UTC on the key's date, 110 minutes long."""
    rows = []
    for mk in keys:
        day = dt.date.fromisoformat(mk[-10:])
        kick = dt.datetime(day.year, day.month, day.day, 15, 0, tzinfo=dt.timezone.utc)
        rows.append((mk, kick, kick + dt.timedelta(minutes=110)))
    return _lifecycle_rows(rows)


def _load_cli():
    path = Path(__file__).resolve().parents[2] / "scripts" / "fetch_football_data.py"
    spec = importlib.util.spec_from_file_location("fetch_football_data_cli", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_football_data_imports():
    assert football_data.__doc__


def test_both_date_formats_parse(tmp_path):
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/08/24", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
        _row("17/08/2024", "Fulham", "Everton", psh="2.2", psd="3.4", psa="3.6"),
    ))
    raw = football_data.load_raw(tmp_path)
    dates = dict(zip(raw["home_team"].to_list(), raw["kickoff_date"].to_list()))
    assert dates == {"Arsenal": dt.date(2024, 8, 16), "Fulham": dt.date(2024, 8, 17)}
    assert set(raw["season"].to_list()) == {"2425"}
    assert set(raw["league"].to_list()) == {"epl"}


def test_rows_from_2026_are_never_loaded(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _row("16/08/2025", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
        _row("03/01/2026", "Fulham", "Everton", psh="2.2", psd="3.4", psa="3.6"),
    ))
    raw = football_data.load_raw(tmp_path)
    assert raw.height == 1
    assert raw["kickoff_date"].max() == dt.date(2025, 8, 16)


def test_blank_trailing_rows_and_columns_are_tolerated(tmp_path):
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/08/2024", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0") + ",,,,",
        ",,,,,,,,,,,,,,",
        ",,,,,,,,,,,,,,",
    ))
    raw = football_data.load_raw(tmp_path)
    assert raw.height == 1
    assert raw["pinnacle_home"].to_list() == [2.0]


def test_latin1_file_decodes(tmp_path):
    data = ("﻿" + HEADER + "\n").encode("utf-8") + \
        _row("16/08/2024", "Málaga", "Chelsea", psh="2.0", psd="3.5", psa="4.0").encode("cp1252") + b"\n"
    _write(tmp_path, "2425_SP1.csv", data)
    raw = football_data.load_raw(tmp_path)
    assert raw["home_team"].to_list() == ["Málaga"]
    assert raw["league"].to_list() == ["lal"]


def test_pinnacle_stale_boundary_2025_07_22_vs_23(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _row("22/07/25", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
        _row("23/07/25", "Fulham", "Everton", psh="2.2", psd="3.4", psa="3.6"),
    ))
    hist = football_data.to_history(football_data.load_raw(tmp_path))
    pin = hist.filter(pl.col("source") == "pinnacle").sort("kickoff_date")
    assert pin["kickoff_date"].to_list() == [dt.date(2025, 7, 22), dt.date(2025, 7, 23)]
    assert pin["stale"].to_list() == [False, True]


def test_stale_flag_reaches_mapped_outside_rows(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _row("23/07/25", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0",
             bfh="2.1", bfd="3.6", bfa="3.9"),
    ))
    raw = football_data.load_raw(tmp_path)
    out = football_data.map_to_match_keys(raw, _lifecycle("epl-ars-che-2025-07-23"))
    assert out.schema == OUTSIDE_SCHEMA
    stale = {row["source"]: row["stale"] for row in out.iter_rows(named=True)}
    assert stale == {"pinnacle": True, "betfair_exchange": False}


def test_missing_betfair_columns_are_null(tmp_path):
    header = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,PSCH,PSCD,PSCA"
    line = "E0,16/08/2024,20:00,Arsenal,Chelsea,1,0,H,2.0,3.5,4.0"
    _write(tmp_path, "2425_E0.csv", _csv(line, header=header))
    raw = football_data.load_raw(tmp_path)
    assert raw["betfair_home"].null_count() == raw.height == 1
    assert raw["betfair_draw"].null_count() == 1 and raw["betfair_away"].null_count() == 1
    assert raw["pinnacle_home"].to_list() == [2.0]
    hist = football_data.to_history(raw)
    assert hist["source"].to_list() == ["pinnacle"]


def test_history_is_long_one_row_per_match_and_source_with_odds(tmp_path):
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/08/2024", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0",
             bfh="2.1", bfd="3.6", bfa="3.9"),
        _row("17/08/2024", "Fulham", "Everton", psh="2.2", psd="3.4", psa="3.6",
             bfh="", bfd="", bfa=""),
        _row("18/08/2024", "Wolves", "Brentford", ftr="", psh="2.5", psd="3.3", psa="2.9"),
    ))
    hist = football_data.to_history(football_data.load_raw(tmp_path))
    assert hist.schema == OUTSIDE_HISTORY_SCHEMA
    # Arsenal: pinnacle + betfair. Fulham: pinnacle only (no betfair odds). Wolves: no FTR result.
    assert hist.height == 3
    assert hist.filter(pl.col("source") == "betfair_exchange").height == 1
    row = hist.filter((pl.col("source") == "pinnacle")
                      & (pl.col("kickoff_date") == dt.date(2024, 8, 16))).row(0, named=True)
    assert (row["odds_home"], row["odds_draw"], row["odds_away"]) == (2.0, 3.5, 4.0)
    assert (row["result"], row["season"], row["league"], row["stale"]) == ("H", "2425", "epl", False)


@pytest.mark.parametrize(("day", "mapped"), [
    ("14/03/2025", False),
    ("15/03/2025", True),   # kickoff one day earlier in football-data's local date
    ("16/03/2025", True),
    ("17/03/2025", True),   # one day later
    ("18/03/2025", False),
])
def test_map_by_codes_and_one_day_tolerance(tmp_path, day, mapped):
    _write(tmp_path, "2425_E0.csv", _csv(_row(day, "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0")))
    raw = football_data.load_raw(tmp_path)
    out = football_data.map_to_match_keys(raw, _lifecycle("epl-ars-che-2025-03-16"))
    assert out.schema == OUTSIDE_SCHEMA
    assert out.height == (1 if mapped else 0)
    if mapped:
        assert out["match_key"].unique().to_list() == ["epl-ars-che-2025-03-16"]


def test_home_away_order_must_match_the_key(tmp_path):
    _write(tmp_path, "2425_E0.csv", _csv(_row("16/03/2025", "Chelsea", "Arsenal", psh="2.0", psd="3.5", psa="4.0")))
    raw = football_data.load_raw(tmp_path)
    assert football_data.map_to_match_keys(raw, _lifecycle("epl-ars-che-2025-03-16")).height == 0


def test_unmapped_rows_are_excluded_and_reported(tmp_path):
    odds = dict(psh="2.0", psd="3.5", psa="4.0")
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/03/2025", "Arsenal", "Chelsea", **odds),      # maps to the key
        _row("16/03/2025", "Arsenal", "Everton", **odds),      # both teams known, no key
        _row("16/03/2025", "Nowhere FC", "Chelsea", **odds),   # team name not in team_codes
    ))
    raw = football_data.load_raw(tmp_path)
    lifecycle = _lifecycle("epl-ars-che-2025-03-16")
    out = football_data.map_to_match_keys(raw, lifecycle)
    assert out["match_key"].unique().to_list() == ["epl-ars-che-2025-03-16"]
    stats = football_data.mapping_stats(raw, lifecycle)
    assert stats["status_counts"] == {"mapped": 1, "unmapped_team": 1, "unmatched": 1}
    assert stats["window_raw_matches"] == 3
    assert stats["mapping_rate_keys"] == 1.0
    assert {"league": "epl", "football_data_name": "Nowhere FC"} in stats["unmapped_team_names"]


def test_fetch_skips_existing_files_and_never_calls_fetcher_for_them(tmp_path, monkeypatch):
    monkeypatch.setattr(football_data, "FETCH_PAUSE_S", 0.0)
    existing = _csv(_row("16/08/2024", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"))
    _write(tmp_path, "2425_E0.csv", existing)
    calls: list[str] = []

    def fake(url: str) -> bytes:
        calls.append(url)
        return _csv(_row("16/08/2024", "Bayern", "Dortmund", psh="1.5", psd="4.0", psa="6.0", div="D1"))

    paths = football_data.fetch(tmp_path, ["2425"], ["epl", "bun"], fetcher=fake)
    assert calls == [football_data._url("2425", "D1")]
    assert [p.name for p in paths] == ["2425_E0.csv", "2425_D1.csv"]
    assert (tmp_path / "2425_E0.csv").read_bytes() == existing
    assert (tmp_path / "2425_D1.csv").exists()


def test_fetch_rejects_non_csv_response_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(football_data, "FETCH_PAUSE_S", 0.0)
    with pytest.raises(ValueError):
        football_data.fetch(tmp_path, ["2425"], ["epl"], fetcher=lambda url: b"<html>blocked</html>")
    assert list(tmp_path.glob("*.csv")) == []


def test_cli_build_writes_parquet_and_manifest(tmp_path):
    cli = _load_cli()
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    _write(csv_dir, "2425_E0.csv", _csv(
        _row("16/03/2025", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0",
             bfh="2.1", bfd="3.6", bfa="3.9"),
        _row("16/03/2025", "Arsenal", "Everton", psh="2.0", psd="3.5", psa="4.0"),
    ))
    lc_dir = tmp_path / "lc"
    lc_dir.mkdir()
    lifecycle_path = lc_dir / "match_lifecycle.parquet"
    kick = dt.datetime(2025, 3, 16, 15, 0, tzinfo=dt.timezone.utc)
    _lifecycle_rows([("epl-ars-che-2025-03-16", kick, kick + dt.timedelta(minutes=110))]
                    ).write_parquet(lifecycle_path)

    manifest = cli.build(csv_dir, ["2425"], lifecycle_path, retrieved_at="2026-12-19T00:00:00+00:00")

    outside = pl.read_parquet(csv_dir / "outside.parquet")
    history = pl.read_parquet(csv_dir / "outside_history.parquet")
    assert outside.schema == OUTSIDE_SCHEMA
    assert history.schema == OUTSIDE_HISTORY_SCHEMA
    # outside: Arsenal-Chelsea pinnacle + betfair. history: those 2 + Arsenal-Everton pinnacle.
    assert outside.height == 2 and history.height == 3
    on_disk = json.loads((csv_dir / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk == manifest
    assert on_disk["retrieved_at"] == "2026-12-19T00:00:00+00:00"
    assert on_disk["mapping"]["status_counts"] == {"mapped": 1, "unmatched": 1}
    assert on_disk["outputs"]["outside.parquet"]["sha256"] == hashlib.sha256(
        (csv_dir / "outside.parquet").read_bytes()).hexdigest()
    assert on_disk["csv_files"][0]["name"] == "2425_E0.csv"


# --- F1 review: kickoff checked against the lifecycle, plausibility gate, 2026 guard ---------

def test_kickoff_date_is_checked_against_lifecycle_kickoff_not_the_key_date(tmp_path):
    # Key date 2025-03-16, but the lifecycle kickoff is 2025-03-17 (still plausible: 1 day).
    # football-data 15/03 is 1 day from the key date and 2 days from the kickoff: unmapped.
    # football-data 16/03 is 1 day from the kickoff: mapped.
    lifecycle = _lifecycle_rows([(
        "epl-ars-che-2025-03-16",
        dt.datetime(2025, 3, 17, 15, 0, tzinfo=dt.timezone.utc),
        dt.datetime(2025, 3, 17, 16, 50, tzinfo=dt.timezone.utc),
    )])
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("15/03/2025", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
    ))
    raw = football_data.load_raw(tmp_path)
    assert football_data.map_to_match_keys(raw, lifecycle).height == 0
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/03/2025", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
    ))
    raw = football_data.load_raw(tmp_path)
    # Pinnacle only (no betfair columns in this CSV): one outside row for the mapped match.
    assert football_data.map_to_match_keys(raw, lifecycle)["match_key"].to_list() == [
        "epl-ars-che-2025-03-16"]


def test_same_teams_with_kickoff_30_days_away_stay_unmapped(tmp_path):
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/03/2025", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
    ))
    raw = football_data.load_raw(tmp_path)
    lifecycle = _lifecycle("epl-ars-che-2025-04-15")
    assert football_data.map_to_match_keys(raw, lifecycle).height == 0
    stats = football_data.mapping_stats(raw, lifecycle)
    assert stats["status_counts"] == {"unmatched": 1}
    assert stats["mapping_rate_keys"] == 0.0


def test_implausible_lifecycle_never_maps_and_is_counted(tmp_path):
    _write(tmp_path, "2425_E0.csv", _csv(
        _row("16/03/2025", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0"),
    ))
    raw = football_data.load_raw(tmp_path)
    kick = dt.datetime(2025, 3, 16, 15, 0, tzinfo=dt.timezone.utc)
    lifecycle = _lifecycle_rows([("epl-ars-che-2025-03-16", kick, kick)])  # 0-minute duration
    assert football_data.map_to_match_keys(raw, lifecycle).height == 0
    stats = football_data.mapping_stats(raw, lifecycle)
    assert stats["lifecycle_keys_in_window"] == 0
    assert stats["lifecycle_keys_implausible_in_window"] == 1
    assert stats["status_counts"] == {"unmatched": 1}


def test_2026_fixture_is_never_in_outside_even_with_a_2026_lifecycle_key(tmp_path):
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    _write(csv_dir, "2526_E0.csv", _csv(
        _row("03/01/2026", "Arsenal", "Chelsea", psh="2.0", psd="3.5", psa="4.0",
             bfh="2.1", bfd="3.6", bfa="3.9"),
        _row("16/08/2025", "Arsenal", "Everton", psh="2.0", psd="3.5", psa="4.0"),
    ))
    lc_dir = tmp_path / "lc"
    lc_dir.mkdir()
    lifecycle_path = lc_dir / "match_lifecycle.parquet"
    kick26 = dt.datetime(2026, 1, 3, 15, 0, tzinfo=dt.timezone.utc)
    kick25 = dt.datetime(2025, 8, 16, 15, 0, tzinfo=dt.timezone.utc)
    _lifecycle_rows([
        ("epl-ars-che-2026-01-03", kick26, kick26 + dt.timedelta(minutes=110)),
        ("epl-ars-eve-2025-08-16", kick25, kick25 + dt.timedelta(minutes=110)),
    ]).write_parquet(lifecycle_path)
    cli = _load_cli()
    manifest = cli.build(csv_dir, ["2526"], lifecycle_path, retrieved_at="2026-12-19T00:00:00+00:00")
    outside = pl.read_parquet(csv_dir / "outside.parquet")
    history = pl.read_parquet(csv_dir / "outside_history.parquet")
    # The 2026 fixture (with a plausible 2026 lifecycle key) appears in neither file.
    assert "epl-ars-che-2026-01-03" not in outside["match_key"].to_list()
    assert outside["kickoff_date"].max() < dt.date(2026, 1, 1)
    assert outside["match_key"].to_list() == ["epl-ars-eve-2025-08-16"]
    assert history.height == 1  # pinnacle only, 2025 row; the 2026 row was never loaded
    assert history["kickoff_date"].max() < dt.date(2026, 1, 1)
    assert manifest["lifecycle"]["implausible_by_reason"] == {}
    assert manifest["mapping"]["lifecycle_keys_in_window"] == 1  # the 2026 key is out of window


# --- round 2: pre-closing sources (avg / max / pinnacle / betfair before the close) -----------

PRE_HEADER = ("Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,PSH,PSD,PSA,PSCH,PSCD,PSCA,"
              "AvgH,AvgD,AvgA,MaxH,MaxD,MaxA,BFEH,BFED,BFEA,BFECH,BFECD,BFECA")
PRE_SOURCES = {"avg_preclose", "max_preclose", "pinnacle_preclose", "betfair_preclose"}


def _keyed(header: str, date: str, home: str, away: str, *, ftr: str = "H", **vals: str) -> str:
    """One CSV line laid out by header names; unnamed cells stay empty."""
    values = {"Div": "E0", "Date": date, "Time": "20:00", "HomeTeam": home, "AwayTeam": away,
              "FTHG": "1", "FTAG": "0", "FTR": ftr, **vals}
    return ",".join(values.get(col, "") for col in header.split(","))


def test_preclose_columns_parse_into_the_new_sources(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _keyed(PRE_HEADER, "16/08/2025", "Arsenal", "Chelsea",
               PSH="2.0", PSD="3.5", PSA="4.0", PSCH="1.9", PSCD="3.6", PSCA="4.2",
               AvgH="2.05", AvgD="3.4", AvgA="3.9", MaxH="2.2", MaxD="3.7", MaxA="4.4",
               BFEH="2.1", BFED="3.6", BFEA="3.9", BFECH="2.12", BFECD="3.7", BFECA="3.95"),
        header=PRE_HEADER))
    raw = football_data.load_raw(tmp_path)
    assert raw.row(0, named=True)["avg_preclose_home"] == 2.05
    assert raw.row(0, named=True)["max_preclose_away"] == 4.4
    assert raw.row(0, named=True)["pinnacle_preclose_draw"] == 3.5
    assert raw.row(0, named=True)["betfair_preclose_home"] == 2.1
    hist = football_data.to_history(raw)
    assert set(hist["source"].to_list()) == {"pinnacle", "betfair_exchange"} | PRE_SOURCES
    by_source = {r["source"]: r for r in hist.iter_rows(named=True)}
    assert (by_source["avg_preclose"]["odds_home"], by_source["avg_preclose"]["odds_draw"],
            by_source["avg_preclose"]["odds_away"]) == (2.05, 3.4, 3.9)
    assert by_source["pinnacle"]["odds_home"] == 1.9  # closing columns are unchanged
    assert by_source["betfair_exchange"]["odds_home"] == 2.12
    assert by_source["pinnacle_preclose"]["odds_away"] == 4.0
    assert {r["result"] for r in hist.iter_rows(named=True)} == {"H"}
    assert hist.schema == OUTSIDE_HISTORY_SCHEMA


def test_bb_average_is_read_when_avg_columns_are_absent(tmp_path):
    header = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,BbAvH,BbAvD,BbAvA"
    _write(tmp_path, "1920_E0.csv", _csv(
        _keyed(header, "16/08/2019", "Arsenal", "Chelsea", BbAvH="2.3", BbAvD="3.2", BbAvA="3.1"),
        header=header))
    hist = football_data.to_history(football_data.load_raw(tmp_path))
    assert hist["source"].to_list() == ["avg_preclose"]
    row = hist.row(0, named=True)
    assert (row["odds_home"], row["odds_draw"], row["odds_away"]) == (2.3, 3.2, 3.1)


def test_missing_preclose_columns_yield_no_rows_and_blank_cells_stay_null(tmp_path):
    closing_only = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,PSCH,PSCD,PSCA"
    _write(tmp_path, "2425_E0.csv", _csv(
        _keyed(closing_only, "16/08/2024", "Arsenal", "Chelsea", PSCH="1.9", PSCD="3.6", PSCA="4.2"),
        header=closing_only))
    raw = football_data.load_raw(tmp_path)
    assert raw["avg_preclose_home"].null_count() == raw.height == 1
    assert raw["betfair_preclose_away"].null_count() == 1
    assert set(football_data.to_history(raw)["source"].to_list()) == {"pinnacle"}
    # Column present, cell blank: that source has no row for the match; the others still do.
    _write(tmp_path, "2425_E0.csv", _csv(
        _keyed(PRE_HEADER, "16/08/2024", "Arsenal", "Chelsea", PSH="2.0", PSD="3.5", PSA="4.0",
               AvgH="", AvgD="", AvgA=""),
        header=PRE_HEADER))
    sources = set(football_data.to_history(football_data.load_raw(tmp_path))["source"].to_list())
    assert "avg_preclose" not in sources and "pinnacle_preclose" in sources


def test_pinnacle_preclose_stale_boundary_matches_the_closing_pinnacle(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _keyed(PRE_HEADER, "22/07/2025", "Arsenal", "Chelsea", PSH="2.0", PSD="3.5", PSA="4.0",
               AvgH="2.0", AvgD="3.5", AvgA="4.0"),
        _keyed(PRE_HEADER, "23/07/2025", "Fulham", "Everton", PSH="2.2", PSD="3.4", PSA="3.6",
               AvgH="2.2", AvgD="3.4", AvgA="3.6"),
        header=PRE_HEADER))
    hist = football_data.to_history(football_data.load_raw(tmp_path))
    pp = hist.filter(pl.col("source") == "pinnacle_preclose").sort("kickoff_date")
    assert pp["stale"].to_list() == [False, True]
    avg = hist.filter(pl.col("source") == "avg_preclose").sort("kickoff_date")
    assert avg["stale"].to_list() == [False, False]  # only Pinnacle lines go stale


def test_preclose_rows_map_to_match_keys_with_stale_flags(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _keyed(PRE_HEADER, "23/07/2025", "Arsenal", "Chelsea", PSH="2.0", PSD="3.5", PSA="4.0",
               AvgH="2.05", AvgD="3.4", AvgA="3.9"),
        header=PRE_HEADER))
    raw = football_data.load_raw(tmp_path)
    out = football_data.map_to_match_keys(raw, _lifecycle("epl-ars-che-2025-07-23"))
    assert out.schema == OUTSIDE_SCHEMA
    stale = {r["source"]: r["stale"] for r in out.iter_rows(named=True)}
    assert stale == {"pinnacle_preclose": True, "avg_preclose": False}
    assert out.filter(pl.col("source") == "avg_preclose")["odds_home"].to_list() == [2.05]


def test_preclose_2026_rows_are_never_loaded(tmp_path):
    _write(tmp_path, "2526_E0.csv", _csv(
        _keyed(PRE_HEADER, "03/01/2026", "Arsenal", "Chelsea", PSH="2.0", PSD="3.5", PSA="4.0",
               AvgH="2.0", AvgD="3.5", AvgA="4.0", MaxH="2.1", MaxD="3.6", MaxA="4.1"),
        header=PRE_HEADER))
    raw = football_data.load_raw(tmp_path)
    assert raw.height == 0
    assert football_data.to_history(raw).height == 0
