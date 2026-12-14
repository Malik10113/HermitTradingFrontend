"""L0 ESPN match events (atom A3).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.match_events.v1"


def load_match_events(path: Path | None = None, *, lag_s: int = C.ESPN_OBSERVATION_LAG_S) -> pl.DataFrame:
    """MATCH_EVENTS_SCHEMA from ESPN match_events.parquet (read-only); goals net of VAR
    'deleted-after-review'; running score after each event."""

    raise NotImplementedError


def covered_matches(path: Path | None = None) -> pl.DataFrame:
    """[match_key] with ESPN events coverage (fixture present).  Others are 'unknown'."""

    raise NotImplementedError


def event_triggers(events: pl.DataFrame) -> pl.DataFrame:
    """TRIGGER_SCHEMA rows (goal/red_card/var/penalty) at visible_ts_s."""

    raise NotImplementedError


def events_state_asof(queries: pl.DataFrame, events: pl.DataFrame, covered: pl.DataFrame) -> pl.DataFrame:
    """For queries [token_key, ts_s, match_key, leg, token_symbol]: secs_since_goal/red/var/penalty,
    goal_diff (token's side), events_null_reason ('no_events' if match not covered).  Uses events
    with visible_ts_s < ts_s only.  Output columns: token_key, ts_s, secs_since_goal, secs_since_red,
    secs_since_var, secs_since_penalty, goal_diff, events_null_reason."""

    raise NotImplementedError
