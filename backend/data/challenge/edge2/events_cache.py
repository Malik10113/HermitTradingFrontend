"""2025 ESPN goal/card/half events from the cached lifecycle-backfill summaries -> EVENT_SCHEMA parquet.

Inputs are read-only: ``var/raw/espn/summary/<espn_slug>_<event_id>.json.gz`` (the backfill cache),
the lifecycle parquet (kickoff per match) and the Polymarket match spine (team names, league, date).
A summary file is resolved to a match_key the way ``lifecycle_backfill.run_backfill`` resolved it
(league + UTC date + team-alias match, unique or nothing), using the summary's own header as the
ESPN event. Files that resolve to no match_key are counted, never guessed. No network.

Event semantics mirror ``backend.data.copy_trade.edge.match_events`` (``event_kinds``; VAR-disallowed
goals are not netted). Rows: one ``kickoff`` per covered match; ``goal``/``red_card``/``penalty``/``var``
from ``event_kinds``; ``halftime`` and ``second_half`` from the ``halftime`` and ``start-2nd-half``
keyEvents. ``is_home`` on a goal names the side credited with it (for an own goal: the side named on
the keyEvent, see ``OWN_GOAL_CREDITS_OTHER_SIDE``); on other rows it names the side of the event's
team. The running score moves only on goal rows.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data import sources
from backend.data.challenge.edge2.common import check_months
from backend.data.challenge.edge2.contracts import EVENT_SCHEMA, VERSION
from backend.data.challenge.edge2.inputs import LIFECYCLE_COLS, lifecycle_plausibility
from backend.data.copy_trade.edge.match_events import event_kinds
from backend.data.lifecycle_backfill import (
    ESPN_LEAGUE_SLUGS,
    Fixture,
    _event_fixtures,
    _parse_scoreboard,
    _unique_event,
)
from backend.data.timeutil import parse_iso_utc

BUILDER_VERSION = "challenge.edge2.events_cache.v1"
# Tests (or an explicit caller) may point the Polymarket match spine elsewhere; None = registry.
EVENTS_SPINE_PATH: Path | None = None
_SUMMARY_SUFFIX = ".json.gz"
_HALFTIME_TYPE = "halftime"
_SECOND_HALF_TYPES = frozenset({"start-2nd-half", "start-second-half"})
# Own goals. The brief's rule was "an own goal credits the OTHER side". The cached summaries
# contradict it: crediting the side named on the own-goal keyEvent reproduces the ESPN header final
# score for 927/927 summaries, the other side for 849/927 (probe 2026-12-19, see the F1-EV report).
# Default False = credit the keyEvent's side. Flip to True to reproduce the brief's literal rule.
OWN_GOAL_CREDITS_OTHER_SIDE = False
_SLUG_TO_LEAGUE = {slug: code for code, slug in ESPN_LEAGUE_SLUGS.items()}
_KIND_ORDER = ("kickoff", "goal", "red_card", "var", "penalty", "halftime", "second_half")
# Timing validation (a failing match emits no rows and is counted in ``excluded_by_reason``).
HALFTIME_MINUTE_RANGE = (44.0, 60.0)
SECOND_HALF_AFTER_HALFTIME_MIN = (10.0, 25.0)  # second_half minus halftime, in minutes


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def _fingerprint(paths: Sequence[Path]) -> str:
    """sha256 over ordered (name, size, mtime_ns) of the summary files."""
    h = hashlib.sha256()
    for p in paths:
        st = p.stat()
        h.update(f"{p.name}\t{st.st_size}\t{st.st_mtime_ns}\n".encode("utf-8"))
    return "sha256:" + h.hexdigest()


def _read_gz_json(path: Path) -> dict[str, Any] | None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, EOFError):
        return None
    return payload if isinstance(payload, dict) else None


def _month_of(ts: datetime) -> str:
    return f"{ts.year:04d}-{ts.month:02d}"


def _as_utc(ts: Any) -> datetime:
    if not isinstance(ts, datetime) or ts.tzinfo is None:
        raise ValueError(f"edge2 events: expected an aware UTC datetime, got {ts!r}")
    return ts.astimezone(timezone.utc)


def _lifecycle_kickoffs(path: Path) -> tuple[dict[str, datetime], set[str]]:
    """match_key -> actual kickoff (UTC), and the match keys with conflicting kickoff rows."""
    frame = pl.read_parquet(path, columns=["match_key", "actual_kickoff_utc"])
    seen: dict[str, set[datetime]] = {}
    for row in frame.iter_rows(named=True):
        seen.setdefault(str(row["match_key"]), set()).add(_as_utc(row["actual_kickoff_utc"]))
    kickoffs: dict[str, datetime] = {}
    conflicts: set[str] = set()
    for key, values in seen.items():
        if len(values) == 1:
            kickoffs[key] = next(iter(values))
        else:
            conflicts.add(key)
    return kickoffs, conflicts


def _lifecycle_spans(frame: pl.DataFrame) -> dict[str, float]:
    """match_key -> actual end minus actual kickoff in minutes (only where both are present)."""
    spans: dict[str, float] = {}
    for row in frame.iter_rows(named=True):
        kick, end = row["actual_kickoff_utc"], row["actual_end_utc"]
        if kick is not None and end is not None:
            spans[str(row["match_key"])] = (_as_utc(end) - _as_utc(kick)).total_seconds() / 60.0
    return spans


def _timing_reason(rows: list[dict[str, Any]], duration_min: float | None) -> str | None:
    """Why a match's event timing is implausible, or None. Checks: halftime and second half present
    and in their windows (halftime in HALFTIME_MINUTE_RANGE; second half 10-25 min after it), and
    every goal inside [0, lifecycle duration]. A halftime before kickoff fails the first check."""
    halftimes = [float(r["minute"]) for r in rows if r["kind"] == "halftime"]
    second = [float(r["minute"]) for r in rows if r["kind"] == "second_half"]
    if not halftimes:
        return "missing_halftime"
    if not second:
        return "missing_second_half"
    lo, hi = HALFTIME_MINUTE_RANGE
    if any(not (lo <= m <= hi) for m in halftimes):
        return "halftime_out_of_window"
    first_ht = min(halftimes)
    gap_lo, gap_hi = SECOND_HALF_AFTER_HALFTIME_MIN
    if any(not (first_ht + gap_lo <= m <= first_ht + gap_hi) for m in second):
        return "second_half_out_of_window"
    if duration_min is None:
        return "duration_out_of_range"
    goals = [float(r["minute"]) for r in rows if r["kind"] == "goal"]
    if any(not (0.0 <= m <= duration_min) for m in goals):
        return "goal_outside_duration"
    return None


def _side_ids(competition: dict[str, Any]) -> dict[str, str]:
    ids: dict[str, str] = {}
    for competitor in competition.get("competitors") or ():
        if not isinstance(competitor, dict):
            continue
        side = str(competitor.get("homeAway") or "").lower()
        team = competitor.get("team")
        if side in ("home", "away") and isinstance(team, dict) and team.get("id") is not None:
            ids[side] = str(team["id"])
    return ids


def _final_scores(competition: dict[str, Any]) -> tuple[int | None, int | None]:
    out: dict[str, int | None] = {"home": None, "away": None}
    for competitor in competition.get("competitors") or ():
        if not isinstance(competitor, dict):
            continue
        side = str(competitor.get("homeAway") or "").lower()
        try:
            out[side] = int(str(competitor.get("score")))
        except (TypeError, ValueError):
            out[side] = None
    return out["home"], out["away"]


def _match_rows(
    match_key: str, kickoff: datetime, payload: dict[str, Any], competition: dict[str, Any],
    stats: Counter,
) -> tuple[list[dict[str, Any]], bool]:
    """EVENT_SCHEMA rows for one covered match; second value: running score disagrees with ESPN."""
    kickoff_s = int(kickoff.timestamp())
    rows: list[dict[str, Any]] = [{
        "match_key": match_key, "event_ts_s": kickoff_s, "minute": 0.0, "kind": "kickoff",
        "is_home": None, "home_score": 0, "away_score": 0,
    }]
    ids = _side_ids(competition)
    items: list[tuple[datetime, int, str, tuple[str, ...], bool | None]] = []
    for idx, ke in enumerate(payload.get("keyEvents") or ()):
        if not isinstance(ke, dict):
            continue
        etype = (ke.get("type") or {}).get("type")
        etype = etype.strip().lower() if isinstance(etype, str) else None
        if etype == _HALFTIME_TYPE:
            kinds: tuple[str, ...] = ("halftime",)
        elif etype in _SECOND_HALF_TYPES:
            kinds = ("second_half",)
        else:
            kinds = event_kinds(etype)
        if not kinds:
            continue
        raw = ke.get("wallclock")
        try:
            ts = parse_iso_utc(raw) if isinstance(raw, str) else None
        except ValueError:
            ts = None
        if ts is None:
            stats["bad_wallclock"] += 1
            continue
        team_id = (ke.get("team") or {}).get("id") if isinstance(ke.get("team"), dict) else None
        side: bool | None = None
        if team_id is not None:
            if str(team_id) == ids.get("home"):
                side = True
            elif str(team_id) == ids.get("away"):
                side = False
        items.append((_as_utc(ts), idx, etype or "", kinds, side))
    items.sort(key=lambda item: (item[0], item[1]))

    home = away = 0
    for ts, _idx, etype, kinds, side in items:
        for kind in kinds:
            is_home = side
            if kind == "goal":
                if side is None:
                    stats["unattributed_goals"] += 1
                    is_home = None
                else:
                    flip = etype == "own-goal" and OWN_GOAL_CREDITS_OTHER_SIDE
                    is_home = (not side) if flip else side
                    if is_home:
                        home += 1
                    else:
                        away += 1
            rows.append({
                "match_key": match_key, "event_ts_s": int(ts.timestamp()),
                "minute": (ts - kickoff).total_seconds() / 60.0, "kind": kind,
                "is_home": is_home, "home_score": home, "away_score": away,
            })

    fh, fa = _final_scores(competition)
    disagree = fh is not None and fa is not None and (fh, fa) != (home, away)
    return rows, disagree


def _parse_months(months: Sequence[str]) -> list[str]:
    return check_months(months)


def build_cached_events(summary_dir: Path, lifecycle_path: Path, out_path: Path, *,
                        months: Sequence[str]) -> dict:
    """Write EVENT_SCHEMA rows for matches whose kickoff month is in ``months``; returns counts
    (summaries read, matched match keys, unmatched files, rows by kind).

    ``matched`` counts covered matches only. A resolved match whose lifecycle fails
    ``lifecycle_plausibility`` or whose event timing fails ``_timing_reason`` emits no rows and is
    counted by reason in ``excluded_by_reason`` (also in the manifest)."""
    wanted = set(_parse_months(months))
    summary_dir = Path(summary_dir)
    lifecycle_path = Path(lifecycle_path)
    out_path = Path(out_path)
    if not summary_dir.is_dir():
        raise FileNotFoundError(f"edge2 events: summary dir not found: {summary_dir} "
                                "(dataset: ESPN summary backfill cache, var/raw/espn/summary)")
    if not lifecycle_path.is_file():
        raise FileNotFoundError(f"edge2 events: lifecycle not found: {lifecycle_path} "
                                "(derived artifact var/lifecycle/match_lifecycle.parquet)")
    spine = Path(EVENTS_SPINE_PATH) if EVENTS_SPINE_PATH is not None else sources.require_file(
        "polymarket_events")

    stats: Counter = Counter()
    reasons: Counter = Counter()
    excluded: Counter = Counter()
    kickoffs, conflicts = _lifecycle_kickoffs(lifecycle_path)
    lifecycle_frame = pl.read_parquet(lifecycle_path, columns=list(LIFECYCLE_COLS))
    plausible = {r["match_key"]: r for r in
                 lifecycle_plausibility(lifecycle_frame).iter_rows(named=True)}
    spans = _lifecycle_spans(lifecycle_frame)
    # Owner: no 2026 match is loaded; lifecycle rows are filtered to the requested months first.
    in_scope = {k: v for k, v in kickoffs.items() if _month_of(v) in wanted}

    fixtures = _event_fixtures(spine, list(ESPN_LEAGUE_SLUGS))
    by_league: dict[str, list[Fixture]] = {}
    for fx in fixtures:
        by_league.setdefault(fx.league, []).append(fx)

    files = sorted(
        (p for p in summary_dir.iterdir() if p.is_file() and p.name.endswith(_SUMMARY_SUFFIX)),
        key=lambda p: p.name,
    )
    matches: dict[str, list[dict[str, Any]]] = {}
    disagree_keys: set[str] = set()
    for path in files:
        stats["files_read"] += 1
        stem = path.name[: -len(_SUMMARY_SUFFIX)]
        slug, _, event_id = stem.rpartition("_")
        league = _SLUG_TO_LEAGUE.get(slug)
        if not slug or not event_id or league is None:
            stats["unmatched_files"] += 1
            reasons["unknown_league_or_name"] += 1
            continue
        payload = _read_gz_json(path)
        if payload is None:
            stats["unmatched_files"] += 1
            reasons["bad_json"] += 1
            continue
        header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
        comps = header.get("competitions") or ()
        competition = next((c for c in comps if isinstance(c, dict)), None)
        comp_date = competition.get("date") if competition else None
        if competition is None or not isinstance(comp_date, str):
            stats["unmatched_files"] += 1
            reasons["no_header"] += 1
            continue
        events = _parse_scoreboard({"events": [{
            "id": event_id, "date": comp_date, "competitions": [competition],
        }]})
        if not events:
            stats["unmatched_files"] += 1
            reasons["no_team_ids"] += 1
            continue
        candidates = [fx for fx in by_league.get(league, ()) if _unique_event(fx, events) is not None]
        if len(candidates) != 1:
            stats["unmatched_files"] += 1
            reasons["no_fixture" if not candidates else "ambiguous_fixture"] += 1
            continue
        key = candidates[0].match_key
        if key in conflicts:
            stats["unmatched_files"] += 1
            reasons["conflicting_lifecycle"] += 1
            continue
        if key not in kickoffs:
            stats["no_lifecycle"] += 1
            continue
        if key not in in_scope:
            stats["out_of_months"] += 1
            continue
        if key in matches:
            stats["duplicate_match_files"] += 1
            continue
        verdict = plausible.get(key)
        if verdict is None or not verdict["lifecycle_ok"]:
            excluded[verdict["lifecycle_reason"] if verdict else "no_lifecycle"] += 1
            continue
        rows, disagree = _match_rows(key, in_scope[key], payload, competition, stats)
        timing = _timing_reason(rows, spans.get(key))
        if timing is not None:
            excluded[timing] += 1
            continue
        matches[key] = rows
        if disagree:
            disagree_keys.add(key)

    all_rows = [row for key in sorted(matches) for row in matches[key]]
    frame = pl.DataFrame(all_rows, schema=EVENT_SCHEMA) if all_rows else pl.DataFrame(schema=EVENT_SCHEMA)
    rows_by_kind = {k: 0 for k in _KIND_ORDER}
    for kind, n in Counter(row["kind"] for row in all_rows).items():
        rows_by_kind[kind] = n

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp)
    os.replace(tmp, out_path)
    out_sha = _sha256_file(out_path)
    spine_sha = _sha256_file(spine)
    lifecycle_sha = _sha256_file(lifecycle_path)

    result: dict[str, Any] = {
        "files_read": stats["files_read"],
        "matched": len(matches),
        "unmatched": stats["unmatched_files"],
        "rows_by_kind": rows_by_kind,
        "rows": frame.height,
        "score_disagree": len(disagree_keys),
        "no_lifecycle": stats["no_lifecycle"],
        "out_of_months": stats["out_of_months"],
        "duplicate_match_files": stats["duplicate_match_files"],
        "bad_wallclock": stats["bad_wallclock"],
        "unattributed_goals": stats["unattributed_goals"],
        "unmatched_reasons": dict(sorted(reasons.items())),
        "excluded_by_reason": dict(sorted(excluded.items())),
        "out_path": str(out_path),
        "out_sha256": out_sha,
    }
    manifest = {
        "builder_version": BUILDER_VERSION,
        "edge2_version": VERSION,
        "months": sorted(wanted),
        "counts": {k: v for k, v in result.items() if isinstance(v, int)},
        "rows_by_kind": rows_by_kind,
        "unmatched_reasons": result["unmatched_reasons"],
        "excluded_by_reason": result["excluded_by_reason"],
        "inputs": {
            "summary_dir": str(summary_dir),
            "summary_files": len(files),
            "summary_fingerprint": _fingerprint(files),
            "lifecycle_path": str(lifecycle_path),
            "lifecycle_sha256": lifecycle_sha,
            "events_spine_path": str(spine),
            "events_spine_sha256": spine_sha,
        },
        "output": {"path": str(out_path), "rows": frame.height, "sha256": out_sha},
    }
    manifest_path = Path(str(out_path) + ".manifest.json")
    tmp_manifest = manifest_path.with_name(f".{manifest_path.name}.tmp-{os.getpid()}")
    tmp_manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_manifest, manifest_path)
    result["manifest_path"] = str(manifest_path)
    return result


def load_cached_events(path: Path) -> pl.DataFrame:
    frame = pl.read_parquet(Path(path))
    missing = [c for c in EVENT_SCHEMA if c not in frame.columns]
    if missing:
        raise ValueError(f"edge2 events: {path} is missing columns {missing}")
    frame = frame.select(list(EVENT_SCHEMA)).cast(EVENT_SCHEMA)
    return frame
