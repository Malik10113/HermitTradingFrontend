"""Resumable ESPN scoreboard backfill for pre-2026 match lifecycles.

The 2026 ESPN summary cache is the primary source.  For fixtures the cache does
not cover, this module discovers the ESPN event through the public scoreboard
endpoint and reads the same ``keyEvents`` payload as the offline builder.

Nothing here invents a timestamp: a fixture with no unique ESPN event, or an
event missing either ``kickoff`` or ``end-regular-time`` wallclock, produces no
row.  Unknown stays unknown.

All fetched payloads are cached gzipped under ``var/raw/espn`` so a failed or
interrupted run can resume without repeating successful requests.  The cache
is keyed by league/date for scoreboards and league/event id for summaries.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, TypeVar

import duckdb

from backend import config
from backend.data import sources
from backend.data.lifecycle import duration_rejection, observed_row
from backend.data.timeutil import as_utc, parse_iso_utc

# Polymarket's league codes map to ESPN's competition slugs.
ESPN_LEAGUE_SLUGS: dict[str, str] = {
    "epl": "eng.1",
    "lal": "esp.1",
    "bun": "ger.1",
    "fl1": "fra.1",
}

SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard?dates={dates}"
SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/summary?event={event_id}"
USER_AGENT = "HermitTradingFrontend/0.1 (personal research; lifecycle backfill)"

DEFAULT_DELAY_S = 0.25
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_S = 0.5
DEFAULT_CONCURRENCY = 1
MAX_CONCURRENCY = 8
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

# Club-name decoration that carries no identity.  Both a leading and trailing
# occurrence are removed as extra aliases; exact matching still happens on the
# remaining normalised name, so this is deterministic rather than fuzzy.
_CLUB_TOKENS = frozenset(
    {"fc", "afc", "cf", "ac", "as", "ss", "ssc", "rc", "cd", "ud", "sv", "sc", "club"}
)


def normalize_team(value: object | None) -> str:
    """Lowercase ASCII team name with punctuation and runs of space removed."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKD", str(value))
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _name_variants(value: object | None) -> set[str]:
    base = normalize_team(value)
    if not base:
        return set()
    variants = {base}
    tokens = base.split()
    if len(tokens) > 1 and tokens[0] in _CLUB_TOKENS:
        variants.add(" ".join(tokens[1:]))
    if len(tokens) > 1 and tokens[-1] in _CLUB_TOKENS:
        variants.add(" ".join(tokens[:-1]))
    return variants


def _fixture_aliases(
    name: object | None, norm: object | None, code: object | None
) -> frozenset[str]:
    aliases: set[str] = set()
    aliases.update(_name_variants(norm))
    aliases.update(_name_variants(name))
    normalised_code = normalize_team(code)
    if normalised_code:
        aliases.add(normalised_code)
    return frozenset(aliases)


def _team_aliases(team: Mapping[str, Any]) -> frozenset[str]:
    aliases: set[str] = set()
    for key in ("displayName", "shortDisplayName", "name", "location"):
        aliases.update(_name_variants(team.get(key)))
    abbreviation = normalize_team(team.get("abbreviation"))
    if abbreviation:
        aliases.add(abbreviation)
    return frozenset(aliases)


@dataclass(frozen=True)
class Fixture:
    match_key: str
    league: str
    event_date: date
    home_aliases: frozenset[str]
    away_aliases: frozenset[str]


@dataclass(frozen=True)
class EspnEvent:
    event_id: str
    event_date: date
    home_aliases: frozenset[str]
    away_aliases: frozenset[str]


@dataclass
class LifecycleBackfillReport:
    """Counters for one backfill run; every value is derived, never estimated."""

    dates_scanned: int = 0
    requests: int = 0
    cache_hits: int = 0
    matched: int = 0
    unmatched: int = 0
    incomplete: int = 0
    skipped: int = 0
    rows_written: int = 0
    fixtures: int = 0
    preserved_existing: int = 0
    concurrency: int = DEFAULT_CONCURRENCY
    coalesced: int = 0
    # Implausible observations (see lifecycle.observed_rejection) and carried
    # rows re-checked from cache.  Rejected payloads write no row.
    implausible: int = 0
    implausible_reasons: dict[str, int] = field(default_factory=dict)
    carried_rederived: int = 0
    carried_unverified: int = 0
    carried_dropped: int = 0
    errors: list[str] = field(default_factory=list)
    leagues: list[str] = field(default_factory=list)
    from_date: str | None = None
    to_date: str | None = None
    built_on: str = ""
    lifecycle_version: str | None = None
    lifecycle_version_date: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "dates_scanned": self.dates_scanned,
            "requests": self.requests,
            "cache_hits": self.cache_hits,
            "matched": self.matched,
            "unmatched": self.unmatched,
            "incomplete": self.incomplete,
            "skipped": self.skipped,
            "rows_written": self.rows_written,
            "fixtures": self.fixtures,
            "preserved_existing": self.preserved_existing,
            "concurrency": self.concurrency,
            "coalesced": self.coalesced,
            "implausible": self.implausible,
            "implausible_reasons": dict(sorted(self.implausible_reasons.items())),
            "carried_rederived": self.carried_rederived,
            "carried_unverified": self.carried_unverified,
            "carried_dropped": self.carried_dropped,
            "errors": list(self.errors),
            "leagues": list(self.leagues),
            "from_date": self.from_date,
            "to_date": self.to_date,
            "built_on": self.built_on,
            "lifecycle_version": self.lifecycle_version,
            "lifecycle_version_date": self.lifecycle_version_date,
        }


@dataclass
class BackfillResult:
    rows: list[dict[str, Any]]
    report: LifecycleBackfillReport
    input_files: list[Path]
    # Carried rows that survived re-validation; a rebuild keeps only these.
    carried: list[dict[str, Any]] = field(default_factory=list)


def _count_implausible(report: LifecycleBackfillReport, reason: str) -> None:
    report.implausible += 1
    report.implausible_reasons[reason] = report.implausible_reasons.get(reason, 0) + 1


def _cached_payload(
    fixture: Fixture,
    *,
    scoreboard_root: Path,
    source_root: Path,
    summary_root: Path,
) -> dict[str, Any] | None:
    """Cached ESPN summary for ``fixture``; never fetches.

    The event is found through the cached scoreboard for the fixture's date.  A
    missing scoreboard, an unmatched event or a missing summary yields ``None``.
    """
    espn_league = ESPN_LEAGUE_SLUGS[fixture.league]
    scoreboard = _read_gzip_json(
        scoreboard_root / f"{espn_league}_{fixture.event_date.isoformat()}.json.gz"
    )
    if scoreboard is None:
        return None
    event = _unique_event(fixture, _parse_scoreboard(scoreboard))
    if event is None:
        return None
    for path in (
        source_root / f"{fixture.league}_{event.event_id}.json.gz",
        summary_root / f"{espn_league}_{event.event_id}.json.gz",
    ):
        payload = _read_gzip_json(path)
        if payload is not None:
            return payload
    return None


def _revalidate_carried(
    carried: Iterable[Mapping[str, Any]],
    spine: Mapping[str, Fixture],
    *,
    scoreboard_root: Path,
    source_root: Path,
    summary_root: Path,
    report: LifecycleBackfillReport,
) -> list[dict[str, Any]]:
    """Re-derive or re-check rows already in the artifact, from cache only.

    A carried row with a cached summary is replaced by the row derived from it
    (or dropped when that payload is incomplete or implausible).  A carried row
    without one is kept only if its kickoff-to-end duration is plausible.
    """
    kept: list[dict[str, Any]] = []
    for row in sorted(carried, key=lambda item: str(item["match_key"])):
        key = str(row["match_key"])
        fixture = spine.get(key)
        payload = (
            _cached_payload(
                fixture,
                scoreboard_root=scoreboard_root,
                source_root=source_root,
                summary_root=summary_root,
            )
            if fixture is not None
            else None
        )
        if payload is not None:
            derived, reason = observed_row(payload, key)
            if derived is not None:
                kept.append(derived)
                report.carried_rederived += 1
                continue
            report.carried_dropped += 1
            if reason != "incomplete" and reason is not None:
                _count_implausible(report, reason)
            continue
        reason = duration_rejection(
            as_utc(row["actual_kickoff_utc"]), as_utc(row["actual_end_utc"])
        )
        if reason is None:
            kept.append(dict(row))
            report.carried_unverified += 1
            continue
        report.carried_dropped += 1
        _count_implausible(report, reason)
    return kept


class HttpError(RuntimeError):
    """A non-retryable HTTP failure, or a retryable one that ran out of tries."""

    def __init__(self, url: str, status: int | None, detail: str = "") -> None:
        self.url = url
        self.status = status
        suffix = f" ({detail})" if detail else ""
        code = f"HTTP {status}" if status is not None else "network error"
        super().__init__(f"{code} for {url}{suffix}")


def fetch_json(
    url: str,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable[..., Any] = urllib.request.urlopen,
    user_agent: str = USER_AGENT,
) -> dict[str, Any]:
    """GET ``url`` and return a JSON object, retrying only transient failures.

    A mocked ``opener`` only has to return an object with ``read()`` and an
    optional ``status``; the tests use that seam and never touch the network.
    """
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    attempts = max(0, int(max_retries)) + 1
    last_detail = ""
    for attempt in range(attempts):
        status: int | None = None
        body = b""
        try:
            response = opener(request, timeout=timeout_s)
            try:
                status = int(getattr(response, "status", 200) or 200)
                body = response.read()
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            body = exc.read() if hasattr(exc, "read") else b""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            status = None
            last_detail = str(exc)

        if status is not None and 200 <= status < 300:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise HttpError(url, status, f"invalid JSON: {exc}") from exc
            if not isinstance(payload, dict):
                raise HttpError(url, status, "JSON payload is not an object")
            return payload

        if status is not None and status not in RETRYABLE_STATUSES:
            raise HttpError(url, status)

        if attempt + 1 < attempts:
            sleep(retry_backoff_s * (2**attempt))
            continue
        if status is None:
            raise HttpError(url, None, last_detail)
        raise HttpError(url, status)
    raise HttpError(url, None, "exhausted retries")  # pragma: no cover - loop returns


def _default_scoreboard_dir() -> Path:
    return Path(config.VAR_DIR) / "raw/espn/scoreboard"


def _default_summary_dir() -> Path:
    return Path(config.VAR_DIR) / "raw/espn/summary"


def _read_gzip_json(path: Path) -> dict[str, Any] | None:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, EOFError):
        return None
    return payload if isinstance(payload, dict) else None


_CACHE_WRITE_LOCK = threading.Lock()


def _write_gzip_json(path: Path, payload: Mapping[str, Any]) -> Path:
    # Cache writes are small and local; one lock avoids two workers ever
    # replacing the same path (and keeps the temp file unique by thread id).
    # The gzip header mtime and filesystem mtime are pinned so the same payload
    # always produces the same data-version fingerprint.
    with _CACHE_WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
        with open(tmp, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as handle:
                handle.write(
                    json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(
                        "utf-8"
                    )
                )
        os.utime(tmp, ns=(0, 0))
        os.replace(tmp, path)
    return path


def _as_date(value: object | None) -> date | None:
    if isinstance(value, datetime):
        return as_utc(value).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return parse_iso_utc(value).date()
        except ValueError:
            return None
    return None


def _event_fixtures(events_path: Path, leagues: Iterable[str]) -> list[Fixture]:
    """Read the Polymarket match spine, tolerating older fixture schemas."""
    con = duckdb.connect()
    try:
        cursor = con.execute("SELECT * FROM read_parquet(?)", [str(events_path)])
        columns = [item[0] for item in cursor.description]
        raw_rows = cursor.fetchall()
    finally:
        con.close()

    wanted = set(leagues)
    fixtures: list[Fixture] = []
    seen: set[str] = set()
    for values in raw_rows:
        row = dict(zip(columns, values))
        match_key = row.get("match_key")
        league = row.get("league")
        event_date = _as_date(row.get("event_date"))
        if not match_key or not league or event_date is None:
            continue
        league = str(league).lower()
        if league not in wanted:
            continue
        match_key = str(match_key)
        if match_key in seen:
            continue
        seen.add(match_key)
        fixtures.append(
            Fixture(
                match_key=match_key,
                league=league,
                event_date=event_date,
                home_aliases=_fixture_aliases(
                    row.get("home_name"), row.get("home_norm"), row.get("home_code")
                ),
                away_aliases=_fixture_aliases(
                    row.get("away_name"), row.get("away_norm"), row.get("away_code")
                ),
            )
        )
    return sorted(fixtures, key=lambda item: (item.event_date, item.league, item.match_key))


def _parse_scoreboard(payload: Mapping[str, Any]) -> list[EspnEvent]:
    events: list[EspnEvent] = []
    seen: set[str] = set()
    for raw in payload.get("events") or ():
        if not isinstance(raw, dict):
            continue
        event_id = raw.get("id")
        if event_id is None:
            continue
        event_id = str(event_id)
        if event_id in seen:
            continue
        event_date = _as_date(raw.get("date"))
        competitions = raw.get("competitions") or ()
        competition = next(
            (item for item in competitions if isinstance(item, dict)), None
        )
        if competition is None:
            continue
        if event_date is None:
            event_date = _as_date(competition.get("date"))
        if event_date is None:
            continue
        home: Mapping[str, Any] | None = None
        away: Mapping[str, Any] | None = None
        for competitor in competition.get("competitors") or ():
            if not isinstance(competitor, dict):
                continue
            side = str(competitor.get("homeAway") or "").lower()
            team = competitor.get("team")
            if not isinstance(team, dict):
                continue
            if side == "home":
                home = team
            elif side == "away":
                away = team
        if home is None or away is None:
            continue
        seen.add(event_id)
        events.append(
            EspnEvent(
                event_id=event_id,
                event_date=event_date,
                home_aliases=_team_aliases(home),
                away_aliases=_team_aliases(away),
            )
        )
    return events


def _matches_side(fixture_aliases: frozenset[str], event_aliases: frozenset[str]) -> bool:
    return bool(fixture_aliases and event_aliases and fixture_aliases & event_aliases)


def _unique_event(fixture: Fixture, events: Iterable[EspnEvent]) -> EspnEvent | None:
    candidates: dict[str, EspnEvent] = {}
    for event in events:
        if event.event_date != fixture.event_date:
            continue
        normal = _matches_side(fixture.home_aliases, event.home_aliases) and _matches_side(
            fixture.away_aliases, event.away_aliases
        )
        reversed_ = _matches_side(fixture.home_aliases, event.away_aliases) and _matches_side(
            fixture.away_aliases, event.home_aliases
        )
        if normal or reversed_:
            candidates[event.event_id] = event
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    return None


class _Requester:
    """A polite, thread-safe JSON requester with a global start-rate limit."""

    def __init__(
        self,
        fetcher: Callable[[str], dict[str, Any]],
        *,
        delay_s: float,
        sleep: Callable[[float], None],
        clock: Callable[[], float],
    ) -> None:
        self.fetcher = fetcher
        self.delay_s = max(0.0, float(delay_s))
        self.sleep = sleep
        self.clock = clock
        self._lock = threading.Lock()
        self._next_start = 0.0
        self.request_count = 0
        self.start_times: list[float] = []

    def get(self, url: str) -> dict[str, Any]:
        # Reserve a start slot under the lock.  Holding the lock while sleeping
        # makes the delay global rather than per worker; the network call itself
        # runs outside the lock so concurrency is preserved.
        with self._lock:
            now = self.clock()
            if self.delay_s > 0:
                remaining = self._next_start - now
                if remaining > 0:
                    self.sleep(remaining)
                    now = self.clock()
            self.start_times.append(now)
            self._next_start = now + self.delay_s
            self.request_count += 1
        return self.fetcher(url)


_T = TypeVar("_T")


class _Coalescer:
    """In-run singleflight: one call per key, shared by duplicate workers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._futures: dict[str, Future[_T]] = {}

    def run(self, key: str, call: Callable[[], _T]) -> tuple[_T, bool]:
        with self._lock:
            future = self._futures.get(key)
            owner = future is None
            if owner:
                future = Future()
                self._futures[key] = future
        assert future is not None
        if owner:
            try:
                value = call()
            except BaseException as exc:  # propagate to waiters, then re-raise
                future.set_exception(exc)
                raise
            future.set_result(value)
            return value, False
        return future.result(), True


def run_backfill(
    *,
    events_path: Path | None = None,
    scoreboard_dir: Path | None = None,
    summary_dir: Path | None = None,
    source_summary_dir: Path | None = None,
    skip_match_keys: Iterable[str] = (),
    from_date: date | None = None,
    to_date: date | None = None,
    leagues: Iterable[str] | None = None,
    limit: int | None = None,
    delay_s: float = DEFAULT_DELAY_S,
    concurrency: int = DEFAULT_CONCURRENCY,
    refresh: bool = False,
    fetcher: Callable[[str], dict[str, Any]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_backoff_s: float = DEFAULT_RETRY_BACKOFF_S,
    today: date | None = None,
    carried_rows: Iterable[Mapping[str, Any]] = (),
) -> BackfillResult:
    """Fetch missing pre-2026 lifecycles and return rows plus counters.

    ``skip_match_keys`` are fixtures already covered by an observed cached
    summary or by an existing lifecycle artifact; they are never re-fetched.
    ``carried_rows`` are rows already in the artifact: they are re-validated from
    cached payloads only (see :func:`_revalidate_carried`) and returned in
    ``BackfillResult.carried``.
    ``concurrency`` parallelises summary fetches inside each date group; the
    rate limiter is shared, so the configured delay is global rather than per
    worker.  Rows and counters are aggregated in the main thread.
    """
    events = Path(events_path) if events_path is not None else sources.require_file("polymarket_events")
    scoreboard_root = Path(scoreboard_dir) if scoreboard_dir is not None else _default_scoreboard_dir()
    summary_root = Path(summary_dir) if summary_dir is not None else _default_summary_dir()
    source_root = Path(source_summary_dir) if source_summary_dir is not None else Path(config.ESPN_SUMMARY_DIR)

    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ValueError("from_date must be <= to_date")
    if concurrency < 1 or concurrency > MAX_CONCURRENCY:
        raise ValueError(
            f"concurrency must be between 1 and {MAX_CONCURRENCY}, got {concurrency}"
        )

    selected = _normalise_leagues(leagues)
    report = LifecycleBackfillReport(
        leagues=selected,
        from_date=from_date.isoformat() if from_date else None,
        to_date=to_date.isoformat() if to_date else None,
        built_on=(today or date.today()).isoformat(),
        concurrency=concurrency,
    )

    fixtures = _event_fixtures(events, selected)
    spine = {item.match_key: item for item in fixtures}
    if from_date is not None:
        fixtures = [item for item in fixtures if item.event_date >= from_date]
    if to_date is not None:
        fixtures = [item for item in fixtures if item.event_date <= to_date]

    protected = {str(key) for key in skip_match_keys}
    candidates = [item for item in fixtures if item.match_key not in protected]
    report.skipped = len(fixtures) - len(candidates)
    report.fixtures = len(candidates)
    if limit is not None:
        candidates = candidates[:limit]
        report.fixtures = len(candidates)

    default_fetcher = fetcher
    if default_fetcher is None:

        def default_fetcher(url: str) -> dict[str, Any]:
            return fetch_json(
                url,
                timeout_s=timeout_s,
                max_retries=max_retries,
                retry_backoff_s=retry_backoff_s,
                sleep=sleep,
            )

    requester = _Requester(default_fetcher, delay_s=delay_s, sleep=sleep, clock=clock)
    coalescer = _Coalescer()
    report_lock = threading.Lock()

    def note_cache_hit() -> None:
        with report_lock:
            report.cache_hits += 1

    def process_fixture(
        fixture: Fixture,
        event: EspnEvent,
        league_code: str,
        espn_league: str,
    ) -> tuple[str, dict[str, Any] | None, Path | None, str | None, str | None]:
        try:
            (payload, summary_path), coalesced = coalescer.run(
                f"summary:{espn_league}:{event.event_id}",
                lambda: _load_summary(
                    league_code,
                    espn_league,
                    event.event_id,
                    source_root=source_root,
                    cache_root=summary_root,
                    refresh=refresh,
                    requester=requester,
                    report=report,
                    report_lock=report_lock,
                ),
            )
        except Exception as exc:  # noqa: BLE001 - one bad payload must not abort the run
            return (
                "failed",
                None,
                None,
                f"summary {league_code} event {event.event_id}: {exc}",
                None,
            )
        if coalesced:
            with report_lock:
                report.coalesced += 1
        if payload is None:
            return (
                "failed",
                None,
                summary_path,
                f"summary {league_code} event {event.event_id}: fetch failed",
                None,
            )
        row, reason = observed_row(payload, fixture.match_key)
        if row is None:
            if reason == "incomplete":
                return "incomplete", None, summary_path, None, None
            return "implausible", None, summary_path, None, reason
        return "row", row, summary_path, None, None

    grouped: dict[tuple[str, date], list[Fixture]] = {}
    for fixture in candidates:
        grouped.setdefault((fixture.league, fixture.event_date), []).append(fixture)

    rows: list[dict[str, Any]] = []
    input_files: list[Path] = []
    errors: list[str] = []
    executor = (
        ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="lifecycle-backfill")
        if concurrency > 1
        else None
    )
    try:
        for (league_code, event_date), group in sorted(grouped.items()):
            report.dates_scanned += 1
            espn_league = ESPN_LEAGUE_SLUGS[league_code]
            scoreboard_path = scoreboard_root / f"{espn_league}_{event_date.isoformat()}.json.gz"
            scoreboard = _read_gzip_json(scoreboard_path) if not refresh else None
            if scoreboard is not None:
                note_cache_hit()
            else:
                try:
                    scoreboard = requester.get(
                        SCOREBOARD_URL.format(
                            league=espn_league, dates=event_date.strftime("%Y%m%d")
                        )
                    )
                    _write_gzip_json(scoreboard_path, scoreboard)
                except HttpError as exc:
                    errors.append(f"scoreboard {league_code} {event_date}: {exc}")
                    continue
            input_files.append(scoreboard_path)
            events_for_date = _parse_scoreboard(scoreboard)

            matched: list[tuple[Fixture, EspnEvent]] = []
            for fixture in group:
                event = _unique_event(fixture, events_for_date)
                if event is None:
                    report.unmatched += 1
                    continue
                report.matched += 1
                matched.append((fixture, event))

            if executor is not None and len(matched) > 1:
                futures = [
                    executor.submit(process_fixture, fixture, event, league_code, espn_league)
                    for fixture, event in matched
                ]
                outcomes = [future.result() for future in futures]
            else:
                outcomes = [
                    process_fixture(fixture, event, league_code, espn_league)
                    for fixture, event in matched
                ]

            for kind, row, summary_path, error, reason in outcomes:
                if summary_path is not None:
                    input_files.append(summary_path)
                if error is not None:
                    errors.append(error)
                if kind == "incomplete":
                    report.incomplete += 1
                elif kind == "implausible" and reason is not None:
                    _count_implausible(report, reason)
                elif kind == "row" and row is not None:
                    rows.append(row)
                    report.rows_written += 1
    finally:
        if executor is not None:
            executor.shutdown(wait=True)

    report.requests = requester.request_count
    rows.sort(key=lambda item: item["match_key"])
    carried = _revalidate_carried(
        carried_rows,
        spine,
        scoreboard_root=scoreboard_root,
        source_root=source_root,
        summary_root=summary_root,
        report=report,
    )
    report.errors = sorted(errors)
    # Include every cache file for the selected leagues, not only the ones read
    # this run, so a no-op rerun computes the same lifecycle version.
    input_files.extend(
        _cached_input_files(scoreboard_root, summary_root, source_root, selected)
    )
    # Deterministic input order and no duplicate fingerprints.
    unique_inputs = sorted({path for path in input_files}, key=str)
    return BackfillResult(
        rows=rows, report=report, input_files=unique_inputs, carried=carried
    )


def _cached_input_files(
    scoreboard_root: Path,
    summary_root: Path,
    source_root: Path,
    leagues: Iterable[str],
) -> list[Path]:
    paths: set[Path] = set()
    for league in leagues:
        espn_league = ESPN_LEAGUE_SLUGS[league]
        paths.update(scoreboard_root.glob(f"{espn_league}_*.json.gz"))
        paths.update(summary_root.glob(f"{espn_league}_*.json.gz"))
        paths.update(source_root.glob(f"{league}_*.json.gz"))
    return sorted((path for path in paths if path.is_file()), key=str)


def _normalise_leagues(leagues: Iterable[str] | None) -> list[str]:
    if leagues is None:
        return list(ESPN_LEAGUE_SLUGS)
    selected: list[str] = []
    for raw in leagues:
        value = str(raw).strip().lower()
        if not value:
            continue
        if value not in ESPN_LEAGUE_SLUGS:
            raise ValueError(
                f"unknown league '{raw}'; expected one of {', '.join(ESPN_LEAGUE_SLUGS)}"
            )
        if value not in selected:
            selected.append(value)
    return selected or list(ESPN_LEAGUE_SLUGS)


def _load_summary(
    league_code: str,
    espn_league: str,
    event_id: str,
    *,
    source_root: Path,
    cache_root: Path,
    refresh: bool,
    requester: _Requester,
    report: LifecycleBackfillReport,
    report_lock: threading.Lock,
) -> tuple[dict[str, Any] | None, Path]:
    # The 2026 source cache uses Polymarket league codes; the backfill cache
    # uses ESPN competition slugs, matching the scoreboard cache.
    source_path = source_root / f"{league_code}_{event_id}.json.gz"
    cache_path = cache_root / f"{espn_league}_{event_id}.json.gz"
    if not refresh:
        for path in (source_path, cache_path):
            payload = _read_gzip_json(path)
            if payload is not None:
                with report_lock:
                    report.cache_hits += 1
                return payload, path
    try:
        payload = requester.get(
            SUMMARY_URL.format(league=espn_league, event_id=event_id)
        )
    except HttpError:
        return None, cache_path
    _write_gzip_json(cache_path, payload)
    return payload, cache_path
