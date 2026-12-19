"""football-data.co.uk closing odds (Pinnacle, Betfair Exchange) for the four leagues, mapped to
Polymarket match keys. Owner accepted the site's private-use terms for a one-off download."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

import polars as pl

LEAGUE_FILES = {"epl": "E0", "lal": "SP1", "bun": "D1", "fl1": "F1"}
PINNACLE_STALE_FROM = "2025-07-23"


def fetch(out_dir: Path, seasons: Sequence[str], leagues: Sequence[str] = tuple(LEAGUE_FILES), *,
          fetcher: Callable[[str], bytes] | None = None) -> list[Path]:
    """Download one CSV per (season like "2425", league) into ``out_dir``; skip files present."""
    raise NotImplementedError("football_data: fetch")


def load_raw(csv_dir: Path) -> pl.DataFrame:
    """All CSVs -> league, season, kickoff_date, home_team, away_team, result, and odds columns
    for pinnacle and betfair_exchange closes (null when absent)."""
    raise NotImplementedError("football_data: load_raw")


def to_history(raw: pl.DataFrame) -> pl.DataFrame:
    """Long OUTSIDE_HISTORY_SCHEMA frame (one row per match and source with all three odds)."""
    raise NotImplementedError("football_data: to_history")


def map_to_match_keys(raw: pl.DataFrame, lifecycle: pl.DataFrame) -> pl.DataFrame:
    """OUTSIDE_SCHEMA rows for raw matches that map to a Polymarket match key."""
    raise NotImplementedError("football_data: map_to_match_keys")
