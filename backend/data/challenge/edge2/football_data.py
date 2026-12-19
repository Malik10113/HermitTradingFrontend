"""football-data.co.uk closing odds (Pinnacle, Betfair Exchange) for the four leagues, mapped to
Polymarket match keys. Owner accepted the site's private-use terms for a one-off download.

Column key (football-data notes.txt): ``PSCH/PSCD/PSCA`` = Pinnacle closing home/draw/away,
``BFECH/BFECD/BFECA`` = Betfair Exchange closing home/draw/away (decimal odds). Pre-closing odds
(no ``C`` in the key, collected Friday afternoon for weekend fixtures and Tuesday afternoon for
midweek fixtures) are carried as extra sources: ``avg_preclose`` (AvgH/AvgD/AvgA, or BbAvH.. in
older files), ``max_preclose`` (MaxH/MaxD/MaxA), ``pinnacle_preclose`` (PSH/PSD/PSA) and
``betfair_preclose`` (BFEH/BFED/BFEA). Absent columns become null; invalid or empty values become
null. Nothing is estimated or filled.

Rows dated on or after the owner's 2026 cut-off are never loaded (``load_raw``): the study covers
kickoff months up to ``contracts.MAX_MONTH`` only.

Team mapping: ``team_codes.csv`` (league, code, football_data_name) maps raw team names to the
3-letter codes in Polymarket match keys. A raw fixture maps to a match key when league and both
codes agree, the football-data kickoff date is within KICKOFF_DATE_TOLERANCE_DAYS (1) of the
lifecycle's actual kickoff UTC date (not the date in the key), the key's lifecycle passes
``inputs.lifecycle_plausibility``, and exactly one key qualifies. Otherwise the fixture is unmapped
and counted in the mapping stats.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
import re
import time
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Callable, Sequence

import polars as pl

from backend.data.challenge.edge2.contracts import (
    MAX_MONTH,
    MIN_MONTH,
    OUTSIDE_HISTORY_SCHEMA,
    OUTSIDE_SCHEMA,
)
from backend.data.challenge.edge2.inputs import (
    KICKOFF_DATE_TOLERANCE_DAYS,
    LIFECYCLE_COLS,
    lifecycle_plausibility,
)

LEAGUE_FILES = {"epl": "E0", "lal": "SP1", "bun": "D1", "fl1": "F1"}
PINNACLE_STALE_FROM = "2025-07-23"

BASE_URL = "https://www.football-data.co.uk/mmz4281/{season}/{code}.csv"
USER_AGENT = "edge2-research-fetch/1.0"
FETCH_TIMEOUT_S = 30
FETCH_PAUSE_S = 1.0  # pause between real requests (not applied before the first, nor to skips)

SOURCE_COLUMNS: dict[str, tuple[str, str, str]] = {  # closing sources
    "pinnacle": ("PSCH", "PSCD", "PSCA"),
    "betfair_exchange": ("BFECH", "BFECD", "BFECA"),
}
# Pre-closing sources. Each side lists candidate header names; the first candidate present in a
# file's header is read for every row of that file (older files carry BbAv* instead of Avg*).
PRECLOSE_COLUMNS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "avg_preclose": (("AvgH", "BbAvH"), ("AvgD", "BbAvD"), ("AvgA", "BbAvA")),
    "max_preclose": (("MaxH",), ("MaxD",), ("MaxA",)),
    "pinnacle_preclose": (("PSH",), ("PSD",), ("PSA",)),
    "betfair_preclose": (("BFEH",), ("BFED",), ("BFEA",)),
}
RAW_ODDS = {  # raw column name for each (source, side)
    "pinnacle": ("pinnacle_home", "pinnacle_draw", "pinnacle_away"),
    "betfair_exchange": ("betfair_home", "betfair_draw", "betfair_away"),
    "avg_preclose": ("avg_preclose_home", "avg_preclose_draw", "avg_preclose_away"),
    "max_preclose": ("max_preclose_home", "max_preclose_draw", "max_preclose_away"),
    "pinnacle_preclose": ("pinnacle_preclose_home", "pinnacle_preclose_draw",
                          "pinnacle_preclose_away"),
    "betfair_preclose": ("betfair_preclose_home", "betfair_preclose_draw",
                         "betfair_preclose_away"),
}
# Sources whose rows are flagged stale from PINNACLE_STALE_FROM on (Pinnacle lines, closing or not).
_STALE_SOURCES = frozenset({"pinnacle", "pinnacle_preclose"})
RAW_SCHEMA: dict[str, pl.DataType] = {
    "league": pl.Utf8, "season": pl.Utf8, "kickoff_date": pl.Date,
    "home_team": pl.Utf8, "away_team": pl.Utf8, "result": pl.Utf8,
    **{raw_name: pl.Float64 for names in RAW_ODDS.values() for raw_name in names},
}
_FILE_RE = re.compile(r"^(\d{4})_([A-Z0-9]+)\.csv$")
_KEY_RE = re.compile(r"^([a-z0-9]+)-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})$")
_CODE_TO_LEAGUE = {code: league for league, code in LEAGUE_FILES.items()}
_STALE_FROM = dt.date.fromisoformat(PINNACLE_STALE_FROM)
_TEAM_CODES_PATH = Path(__file__).with_name("team_codes.csv")


def _month_start(month: str) -> dt.date:
    y, m = (int(x) for x in month.split("-"))
    return dt.date(y, m, 1)


def _next_month_start(month: str) -> dt.date:
    y, m = (int(x) for x in month.split("-"))
    return dt.date(y + (m == 12), 1 if m == 12 else m + 1, 1)


# Rows on or after this date are never loaded (owner: no 2026 data for this study).
_LOAD_BEFORE = _next_month_start(MAX_MONTH)
_WINDOW_LO = _month_start(MIN_MONTH)
_WINDOW_HI_EXCL = _next_month_start(MAX_MONTH)


def _url(season: str, code: str) -> str:
    return BASE_URL.format(season=season, code=code)


def _default_fetcher(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as resp:  # noqa: S310 - fixed host
        return resp.read()


def fetch(out_dir: Path, seasons: Sequence[str], leagues: Sequence[str] = tuple(LEAGUE_FILES), *,
          fetcher: Callable[[str], bytes] | None = None) -> list[Path]:
    """Download one CSV per (season like "2425", league) into ``out_dir``; skip files present.

    Files are named ``{season}_{code}.csv``. Existing files never reach the fetcher. A response
    that does not look like a football-data CSV raises and writes nothing."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    get = fetcher or _default_fetcher
    paths: list[Path] = []
    made_request = False
    for season in seasons:
        if not re.fullmatch(r"\d{4}", str(season)):
            raise ValueError(f"football_data: season must look like '2425', got {season!r}")
        for league in leagues:
            if league not in LEAGUE_FILES:
                raise ValueError(f"football_data: unknown league {league!r}; "
                                 f"known: {sorted(LEAGUE_FILES)}")
            code = LEAGUE_FILES[league]
            path = out_dir / f"{season}_{code}.csv"
            paths.append(path)
            if path.exists():
                continue
            if made_request:
                time.sleep(FETCH_PAUSE_S)
            body = get(_url(str(season), code))
            made_request = True
            head = body[:4096]
            if not (b"Div" in head and b"HomeTeam" in head):
                raise ValueError(f"football_data: unexpected response for {season} {code}; "
                                 "not written")
            tmp = path.with_suffix(".csv.tmp")
            tmp.write_bytes(body)
            tmp.replace(path)
    return paths


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _parse_date(text: str | None) -> dt.date | None:
    s = (text or "").strip()
    try:
        if len(s) == 10:
            return dt.datetime.strptime(s, "%d/%m/%Y").date()
        if len(s) == 8:
            return dt.datetime.strptime(s, "%d/%m/%y").date()
    except ValueError:
        return None
    return None


def _odds(text: str | None) -> float | None:
    s = (text or "").strip()
    if not s:
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return x if math.isfinite(x) and x > 1.0 else None


def _empty(schema: dict[str, pl.DataType]) -> pl.DataFrame:
    return pl.DataFrame(schema=schema)


def load_raw(csv_dir: Path) -> pl.DataFrame:
    """All CSVs -> league, season, kickoff_date, home_team, away_team, result, and odds columns
    for every source in ``RAW_ODDS`` (closing and pre-closing; null when the column is absent)."""
    csv_dir = Path(csv_dir)
    rows: list[dict] = []
    for path in sorted(csv_dir.glob("*.csv")):
        m = _FILE_RE.match(path.name)
        if m is None or m.group(2) not in _CODE_TO_LEAGUE:
            continue
        season, code = m.group(1), m.group(2)
        league = _CODE_TO_LEAGUE[code]
        text = _decode(path.read_bytes())
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is not None:
            reader.fieldnames = [str(f).strip() for f in reader.fieldnames]
        present = set(reader.fieldnames or [])
        # (raw name, source column or None) for every odds column of this file
        columns: list[tuple[str, str | None]] = []
        for source, cols in SOURCE_COLUMNS.items():
            columns += list(zip(RAW_ODDS[source], cols))
        for source, sides in PRECLOSE_COLUMNS.items():
            for raw_name, candidates in zip(RAW_ODDS[source], sides):
                columns.append((raw_name, next((c for c in candidates if c in present), None)))
        for rec in reader:
            kickoff = _parse_date(rec.get("Date"))
            home = (rec.get("HomeTeam") or "").strip()
            away = (rec.get("AwayTeam") or "").strip()
            if kickoff is None or not home or not away or kickoff >= _LOAD_BEFORE:
                continue  # trailing blank rows, unparseable dates, and post-cut-off rows
            result = (rec.get("FTR") or "").strip().upper() or None
            if result not in (None, "H", "D", "A"):
                result = None
            row = {"league": league, "season": season, "kickoff_date": kickoff,
                   "home_team": home, "away_team": away, "result": result}
            for raw_name, col in columns:
                row[raw_name] = _odds(rec.get(col)) if col is not None else None  # absent -> None
            rows.append(row)
    if not rows:
        return _empty(RAW_SCHEMA)
    return pl.DataFrame(rows, schema=RAW_SCHEMA)


def to_history(raw: pl.DataFrame) -> pl.DataFrame:
    """Long OUTSIDE_HISTORY_SCHEMA frame (one row per match and source with all three odds)."""
    frames = []
    for source, (home, draw, away) in RAW_ODDS.items():
        if raw.height == 0:
            continue
        sub = raw.filter(pl.col(home).is_not_null() & pl.col(draw).is_not_null()
                         & pl.col(away).is_not_null() & pl.col("result").is_not_null()
                         & (pl.col("kickoff_date") < _LOAD_BEFORE))  # never a 2026+ row
        frames.append(sub.select(
            pl.col("league"), pl.col("season"), pl.col("kickoff_date"),
            pl.lit(source).alias("source"),
            pl.col(home).alias("odds_home"), pl.col(draw).alias("odds_draw"),
            pl.col(away).alias("odds_away"), pl.col("result"),
            (pl.col("kickoff_date") >= _STALE_FROM).alias("stale")
            if source in _STALE_SOURCES else pl.lit(False).alias("stale"),
        ))
    if not frames:
        return _empty(OUTSIDE_HISTORY_SCHEMA)
    return pl.concat(frames).select(list(OUTSIDE_HISTORY_SCHEMA)).cast(OUTSIDE_HISTORY_SCHEMA)


@lru_cache(maxsize=1)
def _team_codes() -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    with _TEAM_CODES_PATH.open(newline="", encoding="utf-8") as fh:
        for rec in csv.DictReader(fh):
            key = (rec["league"].strip(), rec["football_data_name"].strip())
            code = rec["code"].strip()
            if key in out and out[key] != code:
                raise ValueError(f"football_data: team name {key} maps to two codes")
            out[key] = code
    return out


def _lifecycle_keys(lifecycle: pl.DataFrame) -> tuple[list[tuple[str, str, str, dt.date, str]], int]:
    """Plausible lifecycle keys with a key date in the study window: (league, home code, away code,
    actual kickoff UTC date, match_key), and the count of in-window keys that fail
    ``lifecycle_plausibility`` (those are never mapped)."""
    if lifecycle["match_key"].n_unique() != lifecycle.height:
        raise ValueError("football_data: duplicate match_key in lifecycle")
    plaus = lifecycle_plausibility(lifecycle)
    ok = dict(zip(plaus["match_key"].to_list(), plaus["lifecycle_ok"].to_list()))
    kick_day = dict(zip(lifecycle["match_key"].to_list(),
                        lifecycle["actual_kickoff_utc"].dt.date().to_list()))
    keys: list[tuple[str, str, str, dt.date, str]] = []
    implausible = 0
    for mk in lifecycle["match_key"].to_list():
        m = _KEY_RE.match(mk)
        if m is None:
            raise ValueError(f"football_data: unexpected match_key format {mk!r}")
        day = dt.date.fromisoformat(m.group(4))
        if not (_WINDOW_LO <= day < _WINDOW_HI_EXCL):
            continue
        if not ok[mk]:
            implausible += 1
            continue
        keys.append((m.group(1), m.group(2), m.group(3), kick_day[mk], mk))
    return keys, implausible


def _match(raw: pl.DataFrame, lifecycle: pl.DataFrame) -> list[dict]:
    """One record per raw match: status in {mapped, unmapped_team, unmatched, ambiguous}."""
    codes = _team_codes()
    by_teams: dict[tuple[str, str, str], list[tuple[dt.date, str]]] = {}
    for league, hc, ac, kick, mk in _lifecycle_keys(lifecycle)[0]:
        by_teams.setdefault((league, hc, ac), []).append((kick, mk))
    out = []
    for rec in raw.iter_rows(named=True):
        league, kickoff = rec["league"], rec["kickoff_date"]
        if not (_WINDOW_LO <= kickoff < _WINDOW_HI_EXCL):
            continue  # outside the study window: not part of the mapping report
        hc = codes.get((league, rec["home_team"]))
        ac = codes.get((league, rec["away_team"]))
        base = {"league": league, "season": rec["season"], "kickoff_date": kickoff,
                "home_team": rec["home_team"], "away_team": rec["away_team"],
                "record": rec, "match_key": None}
        if hc is None or ac is None:
            out.append({**base, "status": "unmapped_team"})
            continue
        hits = [mk for kick, mk in by_teams.get((league, hc, ac), [])
                if abs((kick - kickoff).days) <= KICKOFF_DATE_TOLERANCE_DAYS]
        if len(hits) == 1:
            out.append({**base, "status": "mapped", "match_key": hits[0]})
        elif not hits:
            out.append({**base, "status": "unmatched"})
        else:
            out.append({**base, "status": "ambiguous"})
    return out


def map_to_match_keys(raw: pl.DataFrame, lifecycle: pl.DataFrame) -> pl.DataFrame:
    """OUTSIDE_SCHEMA rows for raw matches that map to a plausible Polymarket match key. Kickoffs
    on or after the 2026 cut-off are never written (a guard on top of ``load_raw``)."""
    rows = []
    for m in _match(raw, lifecycle):
        if m["status"] != "mapped" or m["kickoff_date"] >= _LOAD_BEFORE:
            continue
        rec = m["record"]
        for source, (h, d, a) in RAW_ODDS.items():
            if rec[h] is None or rec[d] is None or rec[a] is None:
                continue
            rows.append({
                "match_key": m["match_key"], "source": source,
                "odds_home": rec[h], "odds_draw": rec[d], "odds_away": rec[a],
                "stale": bool(source in _STALE_SOURCES and m["kickoff_date"] >= _STALE_FROM),
                "kickoff_date": m["kickoff_date"],
            })
    if not rows:
        return _empty(OUTSIDE_SCHEMA)
    return pl.DataFrame(rows, schema=OUTSIDE_SCHEMA)


def mapping_stats(raw: pl.DataFrame, lifecycle: pl.DataFrame) -> dict:
    """Manifest figures for the study window: matched match rates and unmapped team names.
    ``lifecycle_keys_implausible_in_window`` keys can never be mapped and are left out of the
    key denominator."""
    matches = _match(raw, lifecycle)
    counts: dict[str, int] = {}
    for m in matches:
        counts[m["status"]] = counts.get(m["status"], 0) + 1
    n = len(matches)
    mapped = counts.get("mapped", 0)
    keys, implausible = _lifecycle_keys(lifecycle)
    covered = {m["match_key"] for m in matches if m["status"] == "mapped"}
    unmapped_names = sorted({(m["league"], name) for m in matches if m["status"] == "unmapped_team"
                             for name in (m["home_team"], m["away_team"])
                             if (m["league"], name) not in _team_codes()})
    return {
        "window_raw_matches": n,
        "status_counts": dict(sorted(counts.items())),
        "mapping_rate_raw_matches": (mapped / n) if n else None,
        "lifecycle_keys_in_window": len(keys),
        "lifecycle_keys_implausible_in_window": implausible,
        "lifecycle_keys_with_outside": len(covered),
        "mapping_rate_keys": (len(covered) / len(keys)) if keys else None,
        "unmapped_team_names": [{"league": lg, "football_data_name": nm}
                                for lg, nm in unmapped_names],
    }
