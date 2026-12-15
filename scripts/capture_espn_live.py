#!/usr/bin/env python
"""Record ESPN live scoreboards (and summaries of live events) with receive times.

Every ``--interval`` seconds, for ``--duration`` seconds, one scoreboard request per league
(``ESPN_LEAGUE_SLUGS``), then one summary request per live event found on that scoreboard.
Each 200 body is stored gzip-compressed with a sidecar JSON that records the receive time
(``time.time_ns()``, UTC)::

    <out>/<UTC YYYYMMDD>/<league>/<kind>/<received_ns>_<event_id|scoreboard>.json.gz
    <out>/<UTC YYYYMMDD>/<league>/<kind>/<received_ns>_<event_id|scoreboard>.json

Polite: one scoreboard request per league per tick, a fixed delay between requests, a
User-Agent with no personal data, and per-league exponential backoff on HTTP or network
errors.  ``--dry-run`` prints the planned scoreboard URLs and exits without any network
access or file writes.

``publication_lags(root)`` turns recorded summaries into publication-lag rows: the first
receive time of each keyEvent id minus its ESPN wallclock.  That is an upper bound on
publication time, bounded by the capture interval.

Usage::

    uv run python scripts/capture_espn_live.py --dry-run
    uv run python scripts/capture_espn_live.py [--interval 5] [--duration 3600] [--out var/raw/espn_live]
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.lifecycle_backfill import ESPN_LEAGUE_SLUGS, SCOREBOARD_URL, SUMMARY_URL  # noqa: E402

USER_AGENT = "HermitTradingFrontend-research"
DEFAULT_OUT = Path("var/raw/espn_live")
DEFAULT_INTERVAL_S = 5.0
DEFAULT_DURATION_S = 3600.0
REQUEST_TIMEOUT_S = 20.0
REQUEST_DELAY_S = 0.25
BACKOFF_BASE_S = 5.0
BACKOFF_MAX_S = 300.0
SOURCE_LIVE = "espn_live_capture"
METHOD_PUBLICATION = "publication_capture"
_NS = 1_000_000_000


def _utc_iso(ns: int) -> str:
    return datetime.fromtimestamp(ns / _NS, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def scoreboard_url(league: str, dates: str) -> str:
    return SCOREBOARD_URL.format(league=ESPN_LEAGUE_SLUGS[league], dates=dates)


def summary_url(league: str, event_id: str) -> str:
    return SUMMARY_URL.format(league=ESPN_LEAGUE_SLUGS[league], event_id=event_id)


def live_event_ids(scoreboard_body: bytes) -> list[str]:
    """Event ids whose ESPN status state is 'in' (live) on a scoreboard body."""

    try:
        data = json.loads(scoreboard_body)
    except ValueError:
        return []  # malformed body: stored as received, no summaries requested
    ids: list[str] = []
    for ev in data.get("events", []) or []:
        state = ((ev.get("status") or {}).get("type") or {}).get("state")
        if state == "in" and ev.get("id") is not None:
            ids.append(str(ev["id"]))
    return ids


def write_capture(
    out: Path,
    *,
    league: str,
    kind: str,
    url: str,
    status: int,
    body: bytes,
    received_ns: int,
    event_id: str | None = None,
) -> Path:
    """Store one body (gzip) and its sidecar JSON.  Returns the gzip path.  Writes atomically."""

    day = datetime.fromtimestamp(received_ns / _NS, tz=timezone.utc).strftime("%Y%m%d")
    folder = out / day / league / kind
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{received_ns}_{event_id if event_id is not None else 'scoreboard'}"
    gz_path = folder / f"{stem}.json.gz"
    side_path = folder / f"{stem}.json"
    tmp_gz = gz_path.with_suffix(".gz.tmp")
    tmp_gz.write_bytes(gzip.compress(body, mtime=0))
    tmp_gz.replace(gz_path)
    sidecar = {
        "received_ns": received_ns,
        "received_utc": _utc_iso(received_ns),
        "league": league,
        "kind": kind,
        "event_id": event_id,
        "url": url,
        "http_status": status,
        "bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "body_file": gz_path.name,
        "user_agent": USER_AGENT,
    }
    tmp_side = side_path.with_suffix(".json.tmp")
    tmp_side.write_text(json.dumps(sidecar, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    tmp_side.replace(side_path)
    return gz_path


def _fetch(url: str) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:  # noqa: S310 - fixed ESPN host
        return int(resp.status), resp.read()


def capture(
    out: Path,
    leagues: list[str],
    *,
    interval_s: float,
    duration_s: float,
    dates: str,
) -> dict[str, int]:
    """Run the polling loop; returns counts of stored bodies and errors per league."""

    counts = {"bodies": 0, "errors": 0}
    backoff_until: dict[str, float] = {lg: 0.0 for lg in leagues}
    fail_count: dict[str, int] = {lg: 0 for lg in leagues}
    deadline = time.monotonic() + duration_s
    while time.monotonic() < deadline:
        tick = time.monotonic()
        for league in leagues:
            if time.monotonic() < backoff_until[league]:
                continue
            url = scoreboard_url(league, dates)
            try:
                status, body = _fetch(url)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                counts["errors"] += 1
                fail_count[league] += 1
                backoff_until[league] = time.monotonic() + min(BACKOFF_BASE_S * 2 ** (fail_count[league] - 1), BACKOFF_MAX_S)
                print(f"{_utc_iso(time.time_ns())} {league} scoreboard error: {exc}", file=sys.stderr, flush=True)
                continue
            received_ns = time.time_ns()
            if status != 200:
                counts["errors"] += 1
                fail_count[league] += 1
                backoff_until[league] = time.monotonic() + min(BACKOFF_BASE_S * 2 ** (fail_count[league] - 1), BACKOFF_MAX_S)
                continue
            fail_count[league] = 0
            write_capture(out, league=league, kind="scoreboard", url=url, status=status, body=body, received_ns=received_ns)
            counts["bodies"] += 1
            for event_id in live_event_ids(body):
                time.sleep(REQUEST_DELAY_S)
                s_url = summary_url(league, event_id)
                try:
                    s_status, s_body = _fetch(s_url)
                except (urllib.error.URLError, TimeoutError, OSError):
                    counts["errors"] += 1
                    continue
                if s_status == 200:
                    write_capture(
                        out,
                        league=league,
                        kind="summary",
                        url=s_url,
                        status=s_status,
                        body=s_body,
                        received_ns=time.time_ns(),
                        event_id=event_id,
                    )
                    counts["bodies"] += 1
                else:
                    counts["errors"] += 1
            time.sleep(REQUEST_DELAY_S)
        remaining = min(interval_s - (time.monotonic() - tick), deadline - time.monotonic())
        if remaining > 0:
            time.sleep(remaining)
    return counts


def publication_lags(root: Path) -> pl.DataFrame:
    """LATENCY_SCHEMA rows from recorded summaries: first receive time of a keyEvent id minus its wallclock.

    Upper bound on publication time: a key event may have been published before the first capture
    that contains it, so the error is bounded by the capture interval.  ``match_key`` carries the
    ESPN event id; ``event_kind`` is the keyEvent type; ``market_jump_s`` is null.
    """

    first: dict[tuple[str, str, str], tuple[int, int, str]] = {}
    for sidecar in sorted(Path(root).rglob("*.json")):
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        if meta.get("kind") != "summary":
            continue
        body = json.loads(gzip.decompress((sidecar.parent / meta["body_file"]).read_bytes()))
        received_ns = int(meta["received_ns"])
        for ke in body.get("keyEvents", []) or []:
            key_id, wall = ke.get("id"), ke.get("wallclock")
            if key_id is None or wall is None:
                continue
            wall_dt = datetime.fromisoformat(wall.replace("Z", "+00:00"))
            if wall_dt.tzinfo is None:
                raise ValueError(f"{sidecar}: keyEvent {key_id} wallclock has no timezone: {wall!r}")
            wall_s = int(wall_dt.timestamp())
            key = (meta["league"], str(meta["event_id"]), str(key_id))
            kind = str(((ke.get("type") or {}).get("type")) or "unknown")
            prev = first.get(key)
            if prev is None or received_ns < prev[0]:
                first[key] = (received_ns, wall_s, kind)
    rows = [
        {
            "source": SOURCE_LIVE,
            "league": league,
            "match_key": event_id,
            "event_kind": kind,
            "wallclock_s": wall_s,
            "received_s": received_ns // _NS,
            "market_jump_s": None,
            "lag_s": (received_ns - wall_s * _NS) / _NS,
            "method": METHOD_PUBLICATION,
        }
        for (league, event_id, _key_id), (received_ns, wall_s, kind) in sorted(first.items())
    ]
    if not rows:
        return C.empty_frame(C.LATENCY_SCHEMA)
    return C.conform(pl.from_dicts(rows, infer_schema_length=None), C.LATENCY_SCHEMA)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record ESPN live scoreboards and summaries with receive times.")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S, help="seconds between ticks (default 5)")
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_S, help="total seconds to run (default 3600)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output root (default var/raw/espn_live/)")
    parser.add_argument("--leagues", default=",".join(ESPN_LEAGUE_SLUGS), help="comma-separated league codes")
    parser.add_argument("--dates", default=None, help="scoreboard dates YYYYMMDD (default: today UTC)")
    parser.add_argument("--dry-run", action="store_true", help="print planned scoreboard URLs; no network, no writes")
    args = parser.parse_args(argv)

    leagues = [s.strip() for s in args.leagues.split(",") if s.strip()]
    unknown = [lg for lg in leagues if lg not in ESPN_LEAGUE_SLUGS]
    if not leagues or unknown:
        print(f"capture_espn_live: --leagues must be drawn from {sorted(ESPN_LEAGUE_SLUGS)}: {unknown or leagues}", file=sys.stderr)
        return 2
    if args.interval <= 0 or args.duration <= 0:
        print("capture_espn_live: --interval and --duration must be positive", file=sys.stderr)
        return 2
    dates = args.dates or datetime.now(timezone.utc).strftime("%Y%m%d")

    if args.dry_run:
        for league in leagues:
            print(f"scoreboard {league} {scoreboard_url(league, dates)}")
        print(f"summary per live event: {SUMMARY_URL.format(league='<slug>', event_id='<event_id>')}")
        print(f"interval_s={args.interval} duration_s={args.duration} out={args.out} user_agent={USER_AGENT}")
        return 0

    counts = capture(args.out, leagues, interval_s=args.interval, duration_s=args.duration, dates=dates)
    print(f"capture done bodies={counts['bodies']} errors={counts['errors']} out={args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
